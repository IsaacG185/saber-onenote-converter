"""The conversions themselves, shared by the app and the command line."""

import json
import re
import threading
import time
from dataclasses import dataclass, field, replace
from pathlib import Path

from . import bson, graph, preview, saber, to_saber
from .pages import Options, PageTooLarge, convert_note


class Cancelled(Exception):
    pass


class Reporter:
    """How a job talks to whoever started it. The app replaces these methods."""

    def __init__(self):
        self._stop = threading.Event()

    def say(self, message):
        print(message)

    def progress(self, done, total):
        """total is 0 while the amount of work is still unknown."""

    def cancel(self):
        self._stop.set()

    def check(self):
        if self._stop.is_set():
            raise Cancelled

    def sleep(self, seconds):
        # Waiting in short steps keeps Ctrl+C and the app's Stop button quick.
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            self._stop.wait(min(left, 0.5))
            self.check()


@dataclass
class Result:
    done: int = 0
    skipped: int = 0
    failed: int = 0
    files: list = field(default_factory=list)


def connect(get_token, reporter):
    return graph.OneNote(get_token, sleep=reporter.sleep, show=reporter.say)


def find_all(paths, keep_names=False):
    """Collect notes from several files and folders.

    With keep_names, the name of each chosen folder counts as a Saber folder too,
    unless it is the folder that holds all of Saber's notes.
    """
    sources = []
    for path in map(Path, paths):
        found = saber.find_notes(path)
        if keep_names and path.is_dir() and path.name and path.name.casefold() != "saber":
            for source in found:
                source.folder = f"{path.name}/{source.folder}".rstrip("/")
                source.key = f"{path.name}/{source.key}"
        sources += found
    if not sources:
        raise saber.SaberError("no Saber notes found in " + ", ".join(str(p) for p in paths))
    return sources


# --- Saber to OneNote --------------------------------------------------------------


def _payloads(sources, options, reporter, result):
    """Yield (source, page number, payload), reporting problems as they come up."""
    for index, source in enumerate(sources):
        reporter.check()
        reporter.progress(index, len(sources))
        reporter.say(source.key)
        try:
            note = source.read()
        except saber.SaberError as e:
            reporter.say(f"  FAILED: {e}")
            result.failed += 1
            continue
        for warning in note.warnings:
            reporter.say(f"  note: {warning}")
        if all(page.is_empty for page in note.pages):
            reporter.say("  blank note, skipped")
        for number, payload in convert_note(note, options):
            reporter.check()
            if isinstance(payload, PageTooLarge):
                reporter.say(f"  page {number} FAILED: {payload}")
                result.failed += 1
                continue
            for warning in payload.warnings:
                reporter.say(f"  page {number}: {warning}")
            yield source, number, payload
    reporter.progress(len(sources), len(sources))


def make_previews(sources, output, options=None, reporter=None):
    reporter, result = reporter or Reporter(), Result()
    current, payloads = None, []

    def flush():
        if not payloads:
            return
        # Keep the original extension: a.sbn and a.sba may sit side by side.
        relative = current.key.replace("!", "/").split("/")
        target = Path(output).joinpath(*[p for p in relative if p not in ("", "..", ".")])
        target = target.with_name(target.name + ".html")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(preview.render_html(current.name, payloads), encoding="utf-8")
        result.files.append(target)
        result.done += 1

    for source, _, payload in _payloads(sources, options or Options(), reporter, result):
        if source is not current:
            flush()
            current, payloads = source, []
        payloads.append(payload)
    flush()
    return result


def upload(client, sources, notebook, section=None, options=None, force=False,
           verify=False, reporter=None):
    """Create a OneNote page for every page of every note. May raise SignInExpired."""
    reporter, result = reporter or Reporter(), Result()
    options = replace(options or Options(), **client.limits)
    history = graph.History()
    notebook_id = client.notebook(notebook)
    sections = {}
    for source, number, payload in _payloads(sources, options, reporter, result):
        name = graph.clean_name(section or source.folder.replace("/", " - ") or "Notes")
        if name.casefold() not in sections:
            sections[name.casefold()] = client.section(notebook_id, name)
        section_id = sections[name.casefold()]

        before = history.get(section_id, source.key, number)
        if before and not force:
            if not client.page_exists(before["page"]):
                before = None  # it was deleted in OneNote, so make it again
            elif before["digest"] == payload.digest:
                reporter.say(f"  page {number}: already uploaded")
                result.skipped += 1
                continue
            else:
                reporter.say(f"  page {number}: changed since last time, adding a new copy")
        try:
            page = client.create_page(section_id, payload)
        except graph.SignInExpired:
            raise
        except graph.GraphError as e:
            reporter.say(f"  page {number} FAILED: {e}")
            result.failed += 1
            continue
        history.put(section_id, source.key, number, payload.digest, page["id"])
        result.done += 1
        reporter.say(f"  page {number}: created ({payload.strokes} strokes)")
        if verify and payload.strokes:
            count = client.count_ink(page["id"])
            if count is None:
                reporter.say("    could not read the page back")
            else:
                reporter.say(f"    OneNote reports {count} of {payload.strokes} strokes")
    return result


# --- OneNote to Saber --------------------------------------------------------------


def download(client, notebook, output, sections=None, page=None, page_ids=None,
             join_numbered=False, loose=False, force=False, reporter=None):
    """Save OneNote pages as Saber notes. May raise SignInExpired.

    notebook is one of client.notebooks(); sections is a list of (names, id) as
    client.sections() gives them, or None for all; page and page_ids limit it to one title or to certain pages.
    """
    reporter, result = reporter or Reporter(), Result()
    saved = _Saved(Path(output), loose)
    reporter.progress(0, 0)
    work = []
    for path, section_id in sections if sections is not None else client.sections(notebook["id"]):
        reporter.check()
        found = client.pages(section_id)
        if page_ids is not None:
            found = [p for p in found if p["id"] in page_ids]
        for title, group in _group(found, page, join_numbered):
            work.append((path, title, group))
    last = None
    for index, (path, title, group) in enumerate(work):
        reporter.check()
        reporter.progress(index, len(work))
        if path != last:
            reporter.say("/".join(path))
            last = path
        folder = [to_saber.safe_filename(p) for p in (notebook["displayName"], *path)]
        _download_note(client, saved, folder, title, group, force, reporter, result)
    reporter.progress(len(work), len(work))
    return result


def _group(found, wanted, join_numbered):
    """Return [(note title, [OneNote pages in order])]."""
    groups = {}
    for page in found:
        title = (page.get("title") or "").strip() or "Untitled"
        number = re.fullmatch(r"(.+) \((\d+)\)", title) if join_numbered else None
        name = number.group(1) if number else title
        if wanted and wanted.casefold() not in (title.casefold(), name.casefold()):
            continue
        key = name if number else page["id"]
        groups.setdefault(key, (name, []))[1].append((int(number.group(2)) if number else 0, page))
    return [(name, [p for _, p in sorted(pages, key=lambda pair: pair[0])])
            for name, pages in groups.values()]


def _download_note(client, saved, folder, title, group, force, reporter, result):
    key = " ".join(sorted(p["id"] for p in group))
    stamp = " ".join(p.get("lastModifiedDateTime") or "" for p in group)
    if not force and saved.is_current(key, stamp):
        reporter.say(f"  {title}: unchanged")
        result.skipped += 1
        return
    try:
        converted = [client.read_page(title, item["id"], reporter.check) for item in group]
        if all(page.is_empty for page in converted):
            problems = [w for page in converted for w in page.warnings]
            if problems:
                raise graph.GraphError(f"nothing to save: {'; '.join(problems)}")
            reporter.say(f"  {title}: blank page, skipped")
            return
        note = to_saber.build_note(converted)
        target = saved.write(key, stamp, folder, title, note)
    except graph.SignInExpired:
        raise
    except graph.GraphError as e:
        reporter.say(f"  {title} FAILED: {e}")
        result.failed += 1
        return
    result.done += 1
    result.files.append(target)
    strokes = sum(len(page.strokes) for page in converted)
    reporter.say(f"  {title}: {strokes} strokes, {len(note.document['z'])} page(s) "
                 f"-> {target.name}")
    for warning in note.warnings:
        reporter.say(f"    {warning}")


def downloaded_into(folder):
    """Keys of the notes in Saber's folder that came from OneNote."""
    saved, prefix = _Saved(Path(folder), True), f"{Path(folder).absolute()}|.sbn2|"
    return {note["file"] for key, note in saved.notes.items() if key.startswith(prefix)}


class _Saved:
    """Writes notes, and remembers which file came from which OneNote page."""

    def __init__(self, root, loose):
        self.root = root.absolute()
        self.extension = ".sbn2" if loose else ".sba"
        # Kept out of the output folder, because that may be Saber's own.
        self.index = graph.CONFIG_DIR / "downloaded.json"
        try:
            self.notes = json.loads(self.index.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            self.notes = {}

    def _key(self, key):
        return f"{self.root}|{self.extension}|{key}"

    def is_current(self, key, stamp):
        note = self.notes.get(self._key(key))
        return bool(note and note["modified"] == stamp and (self.root / note["file"]).exists())

    def write(self, key, stamp, folder, title, note):
        directory = self.root.joinpath(*folder)
        directory.mkdir(parents=True, exist_ok=True)
        name, number = to_saber.safe_filename(title), 1
        # Never replace a file: it may be another note, or one edited in Saber.
        taken = {p.name.casefold() for p in directory.iterdir()}
        target = directory / (name + self.extension)
        while target.name.casefold() in taken:
            number += 1
            target = directory / f"{name} ({number}){self.extension}"
        if self._key(key) in self.notes:
            note.warnings.append("downloaded before, so this is a new copy")
        if self.extension == ".sba":
            target.write_bytes(note.sba())
        else:
            for i, data in enumerate(note.assets):
                target.with_name(f"{target.name}.{i}").write_bytes(data)
            target.write_bytes(bson.dumps(note.document))
            from .sync import write_thumbnail

            write_thumbnail(target)
        self.notes[self._key(key)] = {
            "modified": stamp, "file": target.relative_to(self.root).as_posix()}
        graph.write_private(self.index, json.dumps(self.notes, indent=1))
        return target
