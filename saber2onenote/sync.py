"""Keep Saber's notes and a OneNote notebook the same, in both directions.

For every note the last common state is remembered, stroke by stroke. Comparing
both sides with it shows what was added or erased where, so that writing from
both sides can be combined. Three rules keep notes safe:

* a Saber note is copied to the backup folder before it is changed;
* a missing note or page is never deleted on the other side without asking;
* everything on a OneNote page that didn't come from Saber is left alone.
"""

import hashlib
import json
import math
import os
import re
import shutil
import time
from dataclasses import dataclass, field, replace
from pathlib import Path

from . import bson, graph, ink, onenote, saber, thumbnail, to_saber
from .pages import (
    FULL_SCALE, HIMETRIC_PER_PX, LEFT_PX, TOP_PX, Options, build_page, page_scale,
)

SABER_TOLERANCE = 2.0  # Saber units
ONENOTE_TOLERANCE = 2.5  # OneNote pixels
KEEP_BACKUPS = 30 * 24 * 3600
MANY = 10  # strokes that don't vanish by accident


@dataclass
class Report:
    to_onenote: int = 0
    to_saber: int = 0
    merged: int = 0
    failed: int = 0
    waiting: int = 0
    questions: list = field(default_factory=list)

    @property
    def changes(self):
        return self.to_onenote + self.to_saber + self.merged


# --- recognising strokes -------------------------------------------------------------------


def _shape(points, color, highlighter):
    """[first point, last point, bounding box, colour, highlighter]"""
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    numbers = (*points[0][:2], *points[-1][:2], min(xs), min(ys), max(xs), max(ys))
    return [*(round(n, 2) for n in numbers), color, int(highlighter)]


def _saber_shape(stroke):
    points = ink.centerline(stroke) if stroke.shape else stroke.points
    return _shape(points, stroke.color, stroke.is_highlighter)


def _onenote_shape(stroke):
    r, g, b = stroke.color
    return _shape(stroke.points, r << 16 | g << 8 | b, stroke.highlighter)


def _distance(a, b, moved=False):
    if a[8:] != b[8:]:
        return math.inf
    if moved:  # compare the form only, not the place
        a = [v - a[4 + i % 2] for i, v in enumerate(a[:8])]
        b = [v - b[4 + i % 2] for i, v in enumerate(b[:8])]
    return max(abs(x - y) for x, y in zip(a[:8], b[:8]))


def _match(old, new, tolerance, movable=()):
    """Return {index in old: index in new} for the same strokes. old may hold None."""
    cell = tolerance * 2
    grid = {}
    for j, shape in enumerate(new):
        grid.setdefault((shape[0] // cell, shape[1] // cell), []).append(j)
    found, used = {}, set()
    for i, shape in enumerate(old):
        if shape is None:
            continue
        cx, cy = shape[0] // cell, shape[1] // cell
        near = [j for dx in (-1, 0, 1) for dy in (-1, 0, 1)
                for j in grid.get((cx + dx, cy + dy), ()) if j not in used]
        best = min(near, key=lambda j: _distance(shape, new[j]), default=None)
        if best is not None and _distance(shape, new[best]) <= tolerance:
            found[i] = best
            used.add(best)
    movable = [j for j in movable if j not in used]
    for i, shape in enumerate(old):
        if not movable or shape is None or i in found:
            continue
        best = min(movable, key=lambda j: _distance(shape, new[j], moved=True))
        if _distance(shape, new[best], moved=True) <= tolerance:
            found[i] = best
            movable.remove(best)
    return found


# --- a Saber note that can be changed --------------------------------------------------------


class SaberNote:
    def __init__(self, path, key, library):
        self.path, self.key, self.library = path, key, library
        self.raw = path.read_bytes()
        self.stat = _stat(path)
        folder = key.rpartition("/")[0]
        asset = lambda index: path.with_name(f"{path.name}.{index}").read_bytes()  # noqa: E731
        try:
            is_bson = path.suffix.lower() == ".sbn2"
            self.note = saber.parse_note(self.raw, is_bson, asset, path.stem, folder, key)
            self.doc = bson.loads(self.raw) if is_bson else None
        except saber.SaberError:
            raise
        except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError) as e:
            raise saber.SaberError(f"could not read this note: {e}") from e
        # Only touch formats whose details are known.
        version = (self.doc or {}).get("v") or 0
        self.saved_by_saber = True
        self.editable = 13 <= version <= saber.NEWEST_KNOWN_VERSION
        self.changed = False
        if self.editable:
            scratch = saber.Note("", "", "", [])
            for raw, page in zip(self.doc["z"], self.note.pages):
                pairs = [(item, saber._strokes([item], scratch)) for item in raw.get("s") or []]
                page.raw = raw
                page.items = [item for item, parsed in pairs if parsed]
                page.strokes = [parsed[0] for _, parsed in pairs if parsed]
        else:
            for page in self.note.pages:
                page.raw, page.items = None, [None] * len(page.strokes)

    @property
    def digest(self):
        return hashlib.sha256(self.raw).hexdigest()

    def add_asset(self, data):
        inline = self.doc.get("a")
        if inline is not None:
            inline.append(data)
            return len(inline) - 1
        used = [i.get("a") for page in self.doc["z"]
                for i in [*(page.get("i") or []), *([page["b"]] if page.get("b") else [])]]
        index = max([i for i in used if i is not None], default=-1) + 1
        while self.path.with_name(f"{self.path.name}.{index}").exists():
            index += 1
        write_file(self.path.with_name(f"{self.path.name}.{index}"), data)
        return index

    def save(self):
        """Write the note back, unless Saber has saved it in the meantime."""
        if not self.changed:
            return
        if _stat(self.path) != self.stat:
            raise graph.GraphError("the note was just changed in Saber; trying again later")
        backup(self.path, self.key)
        self.raw = bson.dumps(self.doc)
        write_file(self.path, self.raw)
        self.stat = _stat(self.path)
        self.changed = False
        write_thumbnail(self.path)


def _stat(path):
    info = path.stat()
    return [info.st_mtime_ns, info.st_size]


def write_file(path, data):
    """Replace a file in one step, so that nobody ever sees half of it."""
    temporary = graph.CONFIG_DIR / "writing.tmp"
    temporary.parent.mkdir(parents=True, exist_ok=True)
    temporary.write_bytes(data)
    try:
        os.replace(temporary, path)
    except OSError:  # on another drive, or briefly locked by OneDrive
        path.write_bytes(data)


def write_thumbnail(path):
    try:
        note = saber.find_notes(path)[0].read()
        write_file(path.with_name(path.name + ".p"), thumbnail.render(note))
    except Exception:  # only a picture; the note itself is fine
        pass


def backup(path, key):
    folder = graph.CONFIG_DIR / "backups"
    target = folder / time.strftime("%Y-%m-%d %H.%M.%S") / key
    target.parent.mkdir(parents=True, exist_ok=True)
    for file in [path, *path.parent.glob(f"{_glob_escape(path.name)}.[0-9]*")]:
        shutil.copy2(file, target.with_name(file.name))
    for old in folder.iterdir():
        if old.is_dir() and time.time() - old.stat().st_mtime > KEEP_BACKUPS:
            shutil.rmtree(old, ignore_errors=True)


def _glob_escape(name):
    return re.sub(r"([*?[])", r"[\1]", name)


# --- the sync ----------------------------------------------------------------------------------


class Sync:
    def __init__(self, client, library, notebook, reporter, settle=10):
        """notebook is the name of an open notebook; settle is how many seconds a
        note must have been left alone in Saber before it is synced."""
        self.client, self.library, self.reporter = client, Path(library), reporter
        self.settle = settle
        self.group = client.notebook(notebook)
        name = hashlib.sha256(f"{self.library.absolute()}|{self.group}".encode()).hexdigest()[:16]
        self.file = graph.CONFIG_DIR / f"sync-{name}.json"
        try:
            self.state = json.loads(self.file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            self.state = {"notes": {}, "folders": {}}
        self.report = Report()
        self.made_sections = {}
        self.new_pages = set()

    def save_state(self):
        graph.write_private(self.file, json.dumps(self.state))

    # --- one round ---

    def run(self):
        notes = self.state["notes"]
        self.sections, listed = self.client.tree(self.group)
        self.pages = {p["id"]: p for p in listed}
        files = self.find_files()
        known = [p["id"] for record in notes.values() for p in record["pages"]]
        if len(known) >= 5 and not any(i in self.pages for i in known):
            raise graph.GraphError("OneNote hasn't loaded the notebook yet. Open it in OneNote")
        if len(notes) >= 5 and not any(key in files for key in notes):
            raise graph.GraphError("Saber's notes can't be found at the moment")
        if not notes:
            self.adopt(files)
        self.follow_renames(files)

        linked = {p["id"] for record in notes.values() for p in record["pages"]}
        fresh = {}
        for page in listed:
            if page["id"] not in linked:
                fresh[page["id"]] = page
        todo = [k for k in files if k not in self.state.get("copies", [])]
        todo += [k for k in notes if k not in files]
        todo.sort(key=lambda key: [saber.natural(part) for part in key.split("/")])
        total = len(todo) + len(fresh)
        for index, key in enumerate(todo):
            self.reporter.check()
            self.reporter.progress(index, total)
            self.guard(key, lambda: self.sync_note(key, files.get(key)))
        for index, page in enumerate(fresh.values(), len(todo)):
            self.reporter.check()
            self.reporter.progress(index, total)
            self.guard(page["title"], lambda: self.new_saber_note(page))
        self.put_in_order()
        self.reporter.progress(total, total)
        for key, record in notes.items():
            if record.get("question"):
                self.report.questions.append(
                    {"key": key, "kind": record["question"]["kind"], "name": Path(key).stem})
        self.save_state()
        return self.report

    def guard(self, name, action):
        try:
            started = time.monotonic()
            action()
            took = time.monotonic() - started
            if took > 10:
                self.reporter.say(f"{name}: that took {took:.0f} seconds")
        except (graph.GraphError, saber.SaberError, OSError) as e:
            self.report.failed += 1
            self.reporter.say(f"{name}: {e}")

    def find_files(self):
        """{key: path} of all notes in Saber's folder."""
        files = {}
        for source in saber.find_notes(self.library):
            if not source.key.lower().endswith(".sba"):
                files[source.key] = self.library / source.key
        return files

    def adopt(self, files):
        """Take over what was sent or brought over by hand before sync was turned on."""
        sent = graph.History().pages
        for name, entry in sent.items():
            _, key, number = name.rsplit("|", 2)
            if key in files and entry["page"] in self.pages:
                record = self.state["notes"].setdefault(key, {"stat": None, "pages": []})
                record["pages"].append(self.page_record(entry["page"], int(number) - 1))
                section = self.pages[entry["page"]]["section"]
                self.state["folders"].setdefault(section, key.rpartition("/")[0])
        linked = {p["id"] for r in self.state["notes"].values() for p in r["pages"]}
        from .jobs import _Saved

        saved = _Saved(self.library, True)
        prefix = f"{self.library.absolute()}|.sbn2|"
        copies = []
        for name, entry in saved.notes.items():
            if name.startswith(prefix) and entry["file"] in files:
                ids = name.removeprefix(prefix).split(" ")
                if any(i in linked for i in ids):
                    copies.append(entry["file"])  # the original is synced already
                elif all(i in self.pages for i in ids) and len(ids) == 1:
                    self.state["notes"][entry["file"]] = {
                        "stat": None, "pages": [self.page_record(ids[0], 0)]}
                    linked.update(ids)
        self.state["copies"] = copies

    def follow_renames(self, files):
        """Recognise notes that were renamed or moved in Saber."""
        notes = self.state["notes"]
        missing = {r["digest"]: k for k, r in notes.items() if k not in files and r.get("digest")}
        if not missing:
            return
        for key, path in files.items():
            if key in notes:
                continue
            old = missing.pop(hashlib.sha256(path.read_bytes()).hexdigest(), None)
            if old is None:
                continue
            record = notes[key] = notes.pop(old)
            record.pop("question", None)
            if Path(key).stem != Path(old).stem:
                for page in record["pages"]:
                    if page["id"] in self.pages:
                        title = _title(key, page["index"], len(record["pages"]))
                        self.guard(key, lambda p=page, t=title: self.client.change_page(
                            p["id"], title=t))
                        page["modified"] = None
            self.save_state()

    @staticmethod
    def page_record(page_id, index):
        return {"id": page_id, "index": index, "modified": None, "strokes": [], "images": [],
                "text": None}

    # --- one note ---

    def sync_note(self, key, path):
        notes = self.state["notes"]
        record = notes.get(key)
        if record and record.get("question"):
            # The question answers itself when the missing half turns up again.
            gone = self.missing(record)
            if path and not gone and record["question"]["kind"] != "page_gone_in_saber":
                del record["question"]
            else:
                return
        if path is None:
            self.ask(key, record, "gone_in_saber")
            return
        stat = _stat(path)
        if (not record or record["stat"] != stat) and time.time() - stat[0] / 1e9 < self.settle:
            self.report.waiting += 1
            return
        if record is None:
            record = {"stat": None, "pages": []}

        if any(self.sections.get(p.get("section"), ((), False))[1] for p in record["pages"]):
            return  # a password-protected section hides its pages
        gone = self.missing(record)
        if gone:
            self.ask(key, record, "gone_in_onenote" if len(gone) == len(record["pages"])
                     else "page_gone_in_onenote", [p["id"] for p in gone])
            return
        onenote_changed = any(
            p["modified"] is None or self.pages[p["id"]]["modified"] != p["modified"]
            for p in record["pages"])
        if record["stat"] == stat and not onenote_changed:
            return
        note = SaberNote(path, key, self.library)
        if record.get("digest") == note.digest and not onenote_changed:
            record["stat"] = stat
            return
        if all(p.is_empty for p in note.note.pages) and not record["pages"]:
            return
        notes[key] = record
        self.merge(note, record)

    def missing(self, record):
        return [p for p in record["pages"] if p["id"] not in self.pages]

    def ask(self, key, record, kind, pages=()):
        record["question"] = {"kind": kind, "pages": list(pages)}
        self.save_state()

    def merge(self, note, record):
        """Bring one note and its OneNote pages to the same state."""
        pages = note.note.pages
        note.saved_by_saber = record.get("digest") != note.digest
        places = self.place_pages(record["pages"], pages)
        lost = [r for r, index in zip(record["pages"], places) if index is None]
        if lost and record["pages"]:
            self.ask(note.key, record, "page_gone_in_saber", [r["id"] for r in lost])
            return
        plans = []
        for page_record, index in zip(record["pages"], places):
            page_record["index"] = index
            listed = self.pages[page_record["id"]]
            page_record["section"] = listed["section"]
            theirs = self.client.read_page("", page_record["id"], self.reporter.check)
            plans.append(PagePlan(self, note, pages[index], page_record, theirs, listed["modified"]))
        for plan in plans:
            plan.prepare()
        pulled = any(p.pulls for p in plans)
        pushed = any(p.pushes for p in plans)

        note.save()  # first, because everything after it can simply be repeated
        for plan in plans:
            plan.push()
        used = {r["index"] for r in record["pages"]}
        for index, page in enumerate(pages):
            if index not in used and not page.is_empty:
                self.reporter.check()
                self.new_onenote_page(note, page, index, record)
                pushed = True
        self.renumber(note, record)
        record["stat"], record["digest"] = note.stat, note.digest
        self.save_state()
        if pulled and pushed:
            self.report.merged += 1
            self.reporter.say(f"{note.key}: combined")
        elif pulled:
            self.report.to_saber += 1
            self.reporter.say(f"{note.key}: updated in Saber")
        elif pushed:
            self.report.to_onenote += 1
            self.reporter.say(f"{note.key}: updated in OneNote")
        for message in {m for p in plans for m in p.messages}:
            self.reporter.say(f"{note.key}: {message}")

    def renumber(self, note, record):
        """Keep "Name (1)", "Name (2)" right, unless the page was renamed in OneNote."""
        used = sum(not p.is_empty for p in note.note.pages)
        name = re.escape(Path(note.key).stem)
        for page in record["pages"]:
            listed = self.pages.get(page["id"])
            title = _title(note.key, page["index"], used)
            if listed and listed["title"] != title and re.fullmatch(
                    rf"{name}( \(\d+\))?", listed["title"]):
                fresh = page["modified"] is not None
                self.client.change_page(page["id"], title=title)
                if fresh:
                    page["modified"] = self.client.modified(page["id"])

    @staticmethod
    def place_pages(records, pages):
        """Find each known page again, even if pages were added or moved before it."""
        shapes = [[_saber_shape(s) for s in p.strokes] for p in pages]
        scores = []
        for r, record in enumerate(records):
            base = [pair["s"] for pair in record["strokes"] if pair["s"]]
            for i, mine in enumerate(shapes):
                same = len(_match(base, mine, SABER_TOLERANCE)) if base and mine else 0
                if same and same >= len(base) * 0.3:
                    scores.append((same / len(base), i == record["index"], r, i))
        places, used = [None] * len(records), set()
        for _, _, r, i in sorted(scores, reverse=True):
            if places[r] is None and i not in used:
                places[r] = i
                used.add(i)
        for r, record in enumerate(records):  # blank or fully rewritten pages
            if places[r] is None and record["index"] < len(pages) and record["index"] not in used:
                places[r] = record["index"]
                used.add(record["index"])
        return places

    def put_in_order(self):
        """Sort pages like Saber does (Lecture 2 before Lecture 10), but only in
        sections whose pages were still in the order in which sync made them."""
        if self.state.get("ordered") and not self.new_pages:
            return
        places = {}
        for key, record in self.state["notes"].items():
            for page in record["pages"]:
                places.setdefault(page.get("section"), {})[page["id"]] = (key, page["index"])
        for section, ours in places.items():
            def wanted(ids, ours=ours):
                mine = [i for i in ids if i in ours]
                natural = lambda i: (saber.natural(ours[i][0]), ours[i][1])  # noqa: E731
                old = [i for i in mine if i not in self.new_pages]
                if old != sorted(old, key=natural) and old != sorted(old, key=ours.get):
                    return ids  # somebody arranged them by hand
                ordered = iter(sorted(mine, key=natural))
                return [next(ordered) if i in ours else i for i in ids]

            if section in self.sections or section in self.state["folders"]:
                try:
                    self.client.arrange(section, wanted)
                except graph.GraphError:
                    pass  # the order is a nicety
        self.state["ordered"] = True

    # --- new things ---

    def section_for(self, folder):
        """The OneNote section for a Saber folder: nested folders become section groups."""
        for section, known in self.state["folders"].items():
            if known == folder and section in self.sections and not self.sections[section][1]:
                return section
        if folder not in self.made_sections:
            *groups, name = folder.split("/") if folder else ["Notes"]
            parent = self.group
            for group in groups:
                parent = self.client.group(parent, group)
            self.made_sections[folder] = self.client.section(parent, name)
        section = self.made_sections[folder]
        self.state["folders"].setdefault(section, folder)
        return section

    def new_onenote_page(self, note, page, index, record):
        section = self.section_for(note.key.rpartition("/")[0])
        used = sum(not p.is_empty for p in note.note.pages)
        title = _title(note.key, index, used)
        options = Options(shrink_to_fit=False, max_request=10**9, max_images=1000)
        payload = build_page(note.note, replace_strokes(page, []), title, options)
        frame = Frame({})
        strokes = [frame.to_onenote(s) for s in page.strokes]
        page_id = self.client.create_page(section, payload, strokes)["id"]
        self.new_pages.add(page_id)
        page_record = self.page_record(page_id, index)
        page_record["section"] = section
        page_record["frame"] = {"left": LEFT_PX, "top": TOP_PX, "scale": FULL_SCALE}
        record["pages"].append(page_record)
        self.save_state()  # so that an interruption can't lead to a second copy
        for message in payload.warnings:
            self.reporter.say(f"{note.key}: {message}")
        theirs = self.client.read_page("", page_id)  # not interrupted: the page gets finished
        plan = PagePlan(self, note, page, page_record, theirs, self.client.modified(page_id))
        plan.prepare(only_link=True)

    def new_saber_note(self, listed):
        """Turn a page that somebody made in OneNote into a Saber note."""
        names, locked = self.sections[listed["section"]]
        if locked:
            return
        page = self.client.read_page(listed["title"], listed["id"], self.reporter.check)
        if page.is_empty:
            return
        folder = self.state["folders"].get(listed["section"])
        if folder is None:
            folder = next(
                (key.rpartition("/")[0] for key, r in self.state["notes"].items()
                 if any(p.get("section") == listed["section"] for p in r["pages"])), None)
        if folder is None:
            folder = "" if names == ("Notes",) else "/".join(map(to_saber.safe_filename, names))
            self.state["folders"][listed["section"]] = folder
        directory = self.library / folder
        directory.mkdir(parents=True, exist_ok=True)
        path = unused_path(directory, to_saber.safe_filename(listed["title"] or "Untitled"))
        key = path.relative_to(self.library).as_posix()
        write_file(path, bson.dumps({
            "v": saber.NEWEST_KNOWN_VERSION, "ni": 0, "b": None, "p": "",
            "l": to_saber._line_height([page]), "lt": 3,
            "z": [{"w": saber.DEFAULT_WIDTH, "h": saber.DEFAULT_HEIGHT}], "c": 0}))
        note = SaberNote(path, key, self.library)
        record = self.state["notes"][key] = {
            "stat": None, "pages": [self.page_record(listed["id"], 0)]}
        page_record = record["pages"][0]
        page_record["section"] = listed["section"]
        page_record["frame"] = Frame.around(page)
        plan = PagePlan(self, note, note.note.pages[0], page_record, page, listed["modified"])
        plan.prepare()
        for picture in page.pictures:
            item = plan.saber_image(picture) if picture.background else None
            if item:
                plan.page.raw.setdefault("i", []).insert(0, item)
                page_record["images"].append(
                    {"s": [round(item[k], 1) for k in "xywh"], "o": None})
                plan.make_room([item["x"] + item["w"]], [item["y"] + item["h"]])
                note.changed = True
        note.save()
        record["stat"], record["digest"] = note.stat, note.digest
        self.save_state()
        self.report.to_saber += 1
        self.reporter.say(f"{key}: new in Saber")
        for message in page.warnings + plan.messages:
            self.reporter.say(f"{key}: {message}")

    # --- answers ---

    def answer(self, key, delete):
        """Settle a question: delete the other half too, or bring the missing one back."""
        self.sections, listed = self.client.tree(self.group)
        self.pages = {p["id"]: p for p in listed}
        record = self.state["notes"].get(key)
        if not record or not record.get("question"):
            return
        kind, ids = record["question"]["kind"], record["question"]["pages"]
        path = self.library / key
        if kind == "gone_in_saber":
            present = [p["id"] for p in record["pages"] if p["id"] in self.pages]
            del self.state["notes"][key]  # bringing it back: the pages count as new
            if delete:
                for page_id in present:
                    self.client.delete(page_id)
        elif kind == "gone_in_onenote" and delete:
            backup(path, key)
            for file in [path, *path.parent.glob(f"{_glob_escape(path.name)}.*")]:
                file.unlink()
            del self.state["notes"][key]
        elif kind == "page_gone_in_saber":
            record["pages"] = [p for p in record["pages"] if p["id"] not in ids]
            for page_id in ids:
                if delete and page_id in self.pages:
                    self.client.delete(page_id)
        else:
            gone = [p for p in record["pages"] if p["id"] in ids or not ids]
            record["pages"] = [p for p in record["pages"] if p not in gone]
            if delete:
                note = SaberNote(path, key, self.library)
                if note.editable:
                    indexes = {p["index"] for p in gone}
                    note.doc["z"] = [z for i, z in enumerate(note.doc["z"]) if i not in indexes]
                    for page in record["pages"]:
                        page["index"] -= sum(i < page["index"] for i in indexes)
                    note.changed = True
                    note.save()
            record.pop("question")
            record["stat"] = None
        if key in self.state["notes"]:
            self.state["notes"][key].pop("question", None)
            self.state["notes"][key].update(stat=None, digest=None)
        self.save_state()


def _title(key, index, count):
    name = Path(key).stem
    return name if count <= 1 else f"{name} ({index + 1})"


def unused_path(directory, name):
    taken = {p.name.casefold() for p in directory.iterdir()}
    candidate, number = f"{name}.sbn2", 1
    while candidate.casefold() in taken:
        number += 1
        candidate = f"{name} ({number}).sbn2"
    return directory / candidate


def replace_strokes(page, strokes):
    return replace(page, strokes=strokes)


# --- one page ------------------------------------------------------------------------------------


class Frame:
    """Where a Saber page lies on its OneNote page."""

    def __init__(self, record, page=None):
        saved = record.get("frame") or {}
        self.left, self.top = saved.get("left", LEFT_PX), saved.get("top", TOP_PX)
        self.scale = saved.get("scale", FULL_SCALE)
        self.px = self.scale / HIMETRIC_PER_PX

    @staticmethod
    def around(page):
        """The frame for a page made in OneNote, where writing can start anywhere."""
        xs = [x for s in page.strokes for x, _, _ in s.points] + [p.x for p in page.pictures]
        ys = [y for s in page.strokes for _, y, _ in s.points] + [p.y for p in page.pictures]
        ys += [line.y for line in page.lines]
        return {"left": to_saber._edge(min(xs, default=LEFT_PX), float(LEFT_PX)),
                "top": to_saber._edge(min(ys, default=TOP_PX), float(TOP_PX)),
                "scale": FULL_SCALE}

    def x(self, x):
        return (x - self.left) / self.px

    def y(self, y):
        return (y - self.top) / self.px

    def to_onenote(self, stroke):
        width, _, color, transparency, raster = ink.brush_for(stroke, self.scale)
        points = [(self.left + x * self.px, self.top + y * self.px, f)
                  for x, y, f in ink.centerline(stroke)]
        if len(points) == 1:
            x, y, f = points[0]
            points.append((x + 0.04, y, f))
        return onenote.InkStroke(
            points, width / HIMETRIC_PER_PX, tuple(bytes.fromhex(color[1:])),
            transparency / 255, raster == "maskPen")


class PagePlan:
    """Works out and carries out the changes for one page."""

    def __init__(self, sync, note, page, record, theirs, modified):
        self.sync, self.note, self.page, self.record = sync, note, page, record
        self.theirs, self.modified = theirs, modified
        if not record.get("frame"):
            # Pages sent by hand were shrunk if they were very tall.
            record["frame"] = {"left": LEFT_PX, "top": TOP_PX, "scale": page_scale(page)}
        self.frame = Frame(record)
        self.pulls = self.pushes = False
        self.messages = []
        self.add, self.erase, self.delete = [], set(), []
        self.pictures, self.lines = [], []
        self.waiting = []  # pairs whose OneNote half exists only after push()

    def prepare(self, only_link=False):
        self.prepare_strokes(only_link)
        self.prepare_images(only_link)
        self.prepare_text(only_link)
        self.record["modified"] = self.modified

    # --- strokes ---

    def prepare_strokes(self, only_link):
        record, page, theirs = self.record, self.page, self.theirs.strokes
        pairs = record["strokes"]
        mine_now = [_saber_shape(s) for s in page.strokes]
        theirs_now = [_onenote_shape(s) for s in theirs]
        floating = [j for j, s in enumerate(theirs) if s.floating]
        in_mine = _match([p["s"] for p in pairs], mine_now, SABER_TOLERANCE)
        in_theirs = _match([p["o"] for p in pairs], theirs_now, ONENOTE_TOLERANCE, floating)
        new_mine = [i for i in range(len(mine_now)) if i not in in_mine.values()]
        new_theirs = [j for j in range(len(theirs_now)) if j not in in_theirs.values()]

        # If all of what sync last added to Saber is missing, the note was open in
        # Saber at that time and was saved over it. That isn't erasing.
        # It is put back once; if it goes missing again, somebody did erase it.
        batches, again = {}, set()
        for i, pair in enumerate(pairs):
            if pair.get("new"):
                batches.setdefault(pair["new"], []).append(i in in_mine)
        overwritten = {b for b, there in batches.items() if not any(there)}
        erased_there = [i for i, p in enumerate(pairs) if p["o"] and p["s"] and i not in in_theirs]
        known = sum(1 for p in pairs if p["o"] and p["s"])
        # Ink that couldn't be read, or a page that is suddenly blank, may simply
        # not have loaded in OneNote yet.
        trust = not self.theirs.warnings and not (
            len(erased_there) == known >= MANY and not theirs)
        if erased_there and not trust:
            self.messages.append("writing is missing in OneNote; nothing was erased in Saber")

        kept, gone_items = [], []
        for i, pair in enumerate(pairs):
            here, there = in_mine.get(i), in_theirs.get(i)
            if here is not None:
                pair["s"] = mine_now[here]
            if there is not None:
                pair["o"] = theirs_now[there]
            if pair["s"] is None:  # erased in Saber, but couldn't be in OneNote
                if there is not None:
                    kept.append(pair)
            elif here is None and there is None:
                pass  # erased on both sides
            elif here is None:
                if pair.get("new") in overwritten:
                    new_theirs.append(there)
                    again.add(there)
                elif theirs[there].source is None:
                    kept.append({"s": None, "o": pair["o"]})
                    self.messages.append("some erased writing is part of a text box in OneNote "
                                         "and stays there")
                else:
                    self.erase.add(there)
            elif there is None and pair["o"] is not None and trust and self.note.editable:
                gone_items.append(here)
            else:
                if self.note.saved_by_saber:
                    pair.pop("new", None)  # Saber has saved the note with these strokes in it
                kept.append(pair)

        # The same stroke can be new on both sides, after a first or interrupted sync.
        expected = [self.frame.to_onenote(page.strokes[i]) for i in new_mine]
        same = _match([_onenote_shape(s) for s in expected], [theirs_now[j] for j in new_theirs],
                      ONENOTE_TOLERANCE)
        for a, b in same.items():
            kept.append({"s": mine_now[new_mine[a]], "o": theirs_now[new_theirs[b]]})
        new_theirs = [j for b, j in enumerate(new_theirs) if b not in same.values()]
        push = [a for a in range(len(new_mine)) if a not in same]
        if only_link:
            for a in push:  # OneNote changed it beyond recognition; leave it alone
                kept.append({"s": mine_now[new_mine[a]], "o": None})
            if new_theirs:
                self.modified = None  # somebody is writing: look again next time
            record["strokes"] = kept
            return
        for a in push:
            pair = {"s": mine_now[new_mine[a]], "o": None}
            kept.append(pair)
            self.add.append(expected[a])
            self.waiting.append((pair, _onenote_shape(expected[a])))

        if gone_items:
            removed = {id(page.items[i]) for i in gone_items}
            page.raw["s"] = [item for item in page.raw["s"] if id(item) not in removed]
            self.pulls = self.note.changed = True
        if new_theirs and self.note.editable:
            batch = f"{time.time():.3f}"
            index = self.record["index"]
            for j in new_theirs:
                item = to_saber.convert_stroke(theirs[j], self.frame.x, self.frame.y)
                points = item.pop("p")
                raw = {"shape": None, "p": [to_saber.pack_point(*p) for p in points],
                       "i": index, **item}
                page.raw.setdefault("s", []).append(raw)
                (stroke,) = saber._strokes([raw], saber.Note("", "", "", []))
                pair = {"s": _saber_shape(stroke), "o": theirs_now[j]}
                kept.append(pair if j in again else {**pair, "new": batch})
                self.make_room([p[0] for p in points], [p[1] for p in points])
            self.pulls = self.note.changed = True
        elif new_theirs:
            self.messages.append("made with an old version of Saber. Open the note in Saber, write "
                                 "something and save it to receive changes from OneNote")
        self.pushes = self.pushes or bool(self.add or self.erase)
        record["strokes"] = kept

    def make_room(self, xs, ys):
        """OneNote pages have no edges; let the Saber page grow with the writing."""
        for name, edge in (("w", max(xs)), ("h", max(ys))):
            if edge > self.page.raw.get(name, 0):
                self.page.raw[name] = float(math.ceil(edge + 40))
        if min(xs) < 0 or min(ys) < 0:
            self.messages.append("some writing lies above or left of the page and isn't "
                                 "visible in Saber")

    # --- pictures ---

    def prepare_images(self, only_link):
        pairs, page = self.record["images"], self.page
        theirs = [p for p in self.theirs.pictures if not p.background]
        boxes = [self.image_box(i) for i in page.images]
        mine_now = [[round(v, 1) for v in box[1:]] for box in boxes]
        theirs_now = [
            [*(round(v or 0, 1) for v in ((p.x, p.y) if p.source else (0, 0))), round(p.width or 0, 1),
             round(p.height or 0, 1), "" if p.source else hashlib.sha256(p.data).hexdigest()]
            for p in theirs]

        def pair_up(old, new, tolerance):
            found, used = {}, set()
            for i, a in enumerate(old):
                for j, b in enumerate(new):
                    if a and j not in used and a[4:] == b[4:] and all(
                            abs(x - y) <= tolerance for x, y in zip(a[:4], b[:4])):
                        found[i] = j
                        used.add(j)
                        break
            return found

        in_mine = pair_up([p["s"] for p in pairs], mine_now, 2)
        in_theirs = pair_up([p["o"] for p in pairs], theirs_now, 2.5)
        new_mine = [i for i in range(len(mine_now)) if i not in in_mine.values()]
        new_theirs = [j for j in range(len(theirs)) if j not in in_theirs.values()]
        kept, gone, again = [], [], set()
        for i, pair in enumerate(pairs):
            here, there = in_mine.get(i), in_theirs.get(i)
            if here is not None and (there is not None or pair["o"] is None):
                if self.note.saved_by_saber:
                    pair.pop("new", None)
                kept.append(pair)
            elif here is not None:
                gone.append(here)
            elif there is not None:
                if pair.get("new"):  # saved over, like strokes can be
                    new_theirs.append(there)
                    again.add(there)
                elif theirs[there].source:
                    self.delete.append(theirs[there].source)
                    self.pushes = True
                elif pair["s"] is not None:
                    kept.append({"s": None, "o": pair["o"]})
                else:
                    kept.append(pair)

        f = self.frame
        expected = [[f.left + x * f.px, f.top + y * f.px, w * f.px, h * f.px, ""]
                    for x, y, w, h in (mine_now[i] for i in new_mine)]
        same = pair_up(expected, [theirs_now[j] for j in new_theirs], 3)
        for a, b in same.items():
            kept.append({"s": mine_now[new_mine[a]], "o": theirs_now[new_theirs[b]]})
        push = [i for a, i in enumerate(new_mine) if a not in same]
        new_theirs = [j for b, j in enumerate(new_theirs) if b not in same.values()]
        for i in push:
            pair = {"s": mine_now[i], "o": None}
            kept.append(pair)
            if not only_link:
                made = self.picture_for(boxes[i])
                if made:  # else it can't be read, and stays in Saber only
                    self.pictures += made
                    self.pushes = True
                    x, y, w, h = mine_now[i]
                    pair["o"] = [round(v, 1) for v in (
                        f.left + x * f.px, f.top + y * f.px, w * f.px, h * f.px)] + [""]
        if gone and self.note.editable:
            removed = {id(page.raw["i"][i]) for i in gone}
            page.raw["i"] = [item for item in page.raw["i"] if id(item) not in removed]
            self.pulls = self.note.changed = True
        if new_theirs and self.note.editable and not only_link:
            for j in new_theirs:
                item = self.saber_image(theirs[j])
                if item:
                    page.raw.setdefault("i", []).append(item)
                    pair = {"s": [round(item[k], 1) for k in "xywh"], "o": theirs_now[j]}
                    kept.append(pair if j in again else {**pair, "new": True})
                    self.make_room([item["x"] + item["w"]], [item["y"] + item["h"]])
                    self.pulls = self.note.changed = True
        self.record["images"] = kept

    def image_box(self, image):
        from .pages import _pictures

        alone = replace(self.page, images=[image], background=None)
        found = _pictures(self.note.note, alone, Options(paper="never"), [])
        return found[0] if found else (image, image.x, image.y, image.width, image.height)

    def picture_for(self, box):
        from .pages import _encode_pictures, _html, Payload
        from .desktop import _from_payload

        parts, tags = _encode_pictures([box], self.page, self.frame.px, 2, 88, self.messages, 1000)
        return _from_payload(Payload("", _html("", tags, ""), None, parts, 0)).pictures

    def saber_image(self, picture):
        builder = to_saber._Builder()
        opened = builder.open_picture(picture)
        self.messages += builder.warnings
        if not opened:
            return None
        picture, data, (extension, (nw, nh)) = opened
        doc, f = self.note.doc, self.frame
        doc["ni"] = (doc.get("ni") or 0) + 1
        return {
            "id": doc["ni"] - 1, "e": extension, "i": self.record["index"], "v": True, "f": 1,
            "x": float(f.x(picture.x)), "y": float(f.y(picture.y)),
            "w": float(picture.width / f.px), "h": float(picture.height / f.px),
            "sw": float(nw), "sh": float(nh), "nw": float(nw), "nh": float(nh),
            "a": self.note.add_asset(data)}

    # --- typed text ---

    def prepare_text(self, only_link):
        page, theirs = self.page, self.theirs
        lines = [line for line in theirs.lines if line.ops]
        their_text = ["".join(t for t, _ in line.ops).strip() for line in lines]
        their_look = json.dumps([[line.ops, line.block] for line in lines], sort_keys=True)
        mine = [op for op in page.text] if page.has_text else []
        my_look = _delta_look(mine)
        my_text = [t.strip() for t in "".join(
            op["insert"] for op in mine if isinstance(op.get("insert"), str)).split("\n") if t.strip()]
        base = self.record["text"]
        mark = {"s": _short(my_look), "o": _short(their_look), "lines": their_text}
        if base is None:
            same = [_plain(t) for t in my_text] == [_plain(t) for t in their_text]
            mine_changed, theirs_changed = (False, False) if same else (
                bool(my_text), bool(their_text))
        else:
            mine_changed, theirs_changed = base["s"] != mark["s"], base["o"] != mark["o"]
        if only_link or not (mine_changed or theirs_changed):
            self.record["text"] = mark
            return
        push = mine_changed
        if theirs_changed and not self.note.editable:
            theirs_changed = False
        if theirs_changed:
            if mine_changed:  # both: keep Saber's text and add what is new in OneNote
                known = {_plain(t) for t in my_text + ((base or {}).get("lines") or [])}
                lines = [line for line, t in zip(lines, their_text) if _plain(t) not in known]
            converted = self.saber_text(lines, fresh=not mine_changed) if lines else None
            if mine_changed:
                page.raw["q"] = mine + (converted or [])
            elif converted:
                page.raw["q"] = converted
            else:
                page.raw.pop("q", None)
            page.text = page.raw.get("q") or []
            self.pulls = self.note.changed = True
            mark["s"] = _short(_delta_look(page.text if page.has_text else []))
        if push:
            boxes = theirs.outlines or []
            if any(not simple for _, simple in boxes):
                self.messages.append("typed text wasn't updated in OneNote, because its text box "
                                     "also holds a table, picture or file")
            else:
                self.delete += [box for box, _ in boxes if box]
                self.lines = self.onenote_lines()
                self.pushes = True
                mark["o"] = None  # known after push()
        self.record["text"] = mark

    def saber_text(self, lines, fresh):
        builder = to_saber._Builder()
        builder.line_height = self.note.doc.get("l") or 40
        if not fresh:  # goes right below the existing text
            lines = [replace(line, box=0, y=-1e6) for line in lines]
        width = self.page.raw.get("w") or saber.DEFAULT_WIDTH
        return builder.text(list(lines), self.frame.y, 0, width)

    def onenote_lines(self):
        from .pages import _text_block

        if not self.page.has_text:
            return []
        page = onenote.OneNotePage("")
        block = _text_block(self.note.note, self.page, self.frame.px)
        onenote.read_html(f"<body>{block}</body>", page)
        return [replace(line, x=line.x - LEFT_PX + self.frame.left, y=line.y - TOP_PX + self.frame.top)
                for line in page.lines]

    # --- doing it ---

    def push(self):
        if not self.pushes:
            return
        strokes = self.theirs.strokes
        rewrite = {}
        for item in {strokes[j].source for j in self.erase}:
            left = [s for j, s in enumerate(strokes) if s.source == item and j not in self.erase]
            if left:
                rewrite[item] = left
            else:
                self.delete.append(item)
        client = self.sync.client
        page_id = self.record["id"]
        client.change_page(page_id, self.add, rewrite, self.delete, self.pictures, self.lines)

        after = client.read_page("", page_id, self.sync.reporter.check)
        now = [_onenote_shape(s) for s in after.strokes]
        pairs = self.record["strokes"]
        wanted = {id(pair): shape for pair, shape in self.waiting}
        targets = [wanted.get(id(p), p["o"]) for p in pairs]
        found = _match(targets, now, ONENOTE_TOLERANCE,
                       [j for j, s in enumerate(after.strokes) if s.floating])
        for i, pair in enumerate(pairs):
            if i in found:
                pair["o"] = now[found[i]]
        if self.record["text"]["o"] is None:
            lines = [line for line in after.lines if line.ops]
            self.record["text"]["o"] = _short(
                json.dumps([[line.ops, line.block] for line in lines], sort_keys=True))
            self.record["text"]["lines"] = [
                "".join(t for t, _ in line.ops).strip() for line in lines]
        # Strokes nobody knows were written in this very moment; look again soon.
        busy = len(found) < len(now)
        self.record["modified"] = None if busy else client.modified(page_id)


def _short(text):
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:24]


def _delta_look(delta):
    """Typed text in a form that doesn't depend on how it was cut into pieces."""
    out = []
    for op in delta:
        text, attributes = op.get("insert"), op.get("attributes") or {}
        for piece in re.split(r"(\n)", text) if isinstance(text, str) else [str(text)]:
            if out and piece and piece != "\n" and out[-1][0] != "\n" and out[-1][1] == attributes:
                out[-1][0] += piece
            elif piece:
                out.append([piece, attributes])
    while out and out[-1] == ["\n", {}]:
        out.pop()
    return json.dumps(out, sort_keys=True)


def _plain(text):
    return re.sub(r"[\W_]+", "", text).casefold()
