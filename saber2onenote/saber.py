"""Read Saber notes (.sbn2, .sbn, .sba) into plain Python objects."""

import base64
import io
import json
import math
import re
import struct
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from . import bson

NEWEST_KNOWN_VERSION = 19
DEFAULT_WIDTH, DEFAULT_HEIGHT = 1000.0, 1400.0
BLACK = 0xFF000000

# Saber draws tools in this order, so highlighters sit below pens.
TOOL_ORDER = ["Highlighter", "fountainPen", "ballpointPen", "Pencil", "ShapePen"]


class SaberError(Exception):
    pass


@dataclass
class Stroke:
    tool: str
    color: int  # ARGB
    points: list  # (x, y, pressure or None)
    size: float = 10.0
    thinning: float = 0.5
    streamline: float = 0.5
    pressure_enabled: bool = True
    simulate_pressure: bool = True
    shape: str | None = None  # None, "circle" or "rect"
    geometry: tuple = ()  # (cx, cy, r) or (left, top, width, height)

    @property
    def is_highlighter(self):
        return self.tool == "Highlighter"


@dataclass
class Image:
    extension: str
    data: bytes
    x: float
    y: float
    width: float
    height: float
    fit: int = 1
    pdf_page: int = 0


@dataclass
class Page:
    width: float
    height: float
    strokes: list = field(default_factory=list)
    images: list = field(default_factory=list)
    background: Image | None = None
    text: list = field(default_factory=list)  # Quill delta operations

    @property
    def has_text(self):
        return any(
            not isinstance(op.get("insert"), str) or op["insert"].strip()
            for op in self.text
        )

    @property
    def is_empty(self):
        return not (self.strokes or self.images or self.background or self.has_text)


@dataclass
class Note:
    name: str
    folder: str
    key: str
    pages: list
    paper_color: int | None = None
    paper_pattern: str = ""
    line_height: int = 40
    line_thickness: int = 3
    warnings: list = field(default_factory=list)


@dataclass
class Source:
    """A note that has been found but not read yet."""

    name: str
    folder: str  # path relative to the scanned folder, "/"-separated
    key: str
    load: object

    def read(self):
        try:
            raw, is_bson, asset = self.load()
            return parse_note(raw, is_bson, asset, self.name, self.folder, self.key)
        except SaberError:
            raise
        except (OSError, zipfile.BadZipFile, ValueError, TypeError, KeyError,
                AttributeError, IndexError, struct.error) as e:
            raise SaberError(f"could not read this note: {e}") from e


# --- finding notes -----------------------------------------------------------


def natural(name):
    """Sort key that puts Lecture 2 before Lecture 10."""
    return [(int(part), "") if part.isdecimal() else (-1, part)
            for part in re.split(r"(\d+)", name.casefold())]


def find_notes(path):
    """Return a list of Sources for a note file, an archive or a folder."""
    path = Path(path)
    if path.is_dir():
        found = []
        for file in sorted(path.rglob("*")):
            if not file.is_file() or _is_hidden(file.relative_to(path)):
                continue
            if file.suffix.lower() in (".sbn2", ".sbn", ".sba"):
                # Saber keeps both files while migrating; .sbn2 is the newer one.
                if file.suffix.lower() == ".sbn" and file.with_suffix(".sbn2").exists():
                    continue
                folder = file.parent.relative_to(path).as_posix()
                found += _sources_for_file(file, "" if folder == "." else folder)
        return found
    if not path.is_file():
        raise SaberError(f"no such file or folder: {path}")
    return _sources_for_file(path, "")


def _is_hidden(relative):
    return any(part.startswith(".") for part in relative.parts)


def _sources_for_file(file, folder):
    suffix = file.suffix.lower()
    key = f"{folder}/{file.name}" if folder else file.name
    if suffix in (".sbn2", ".sbn"):
        return [Source(file.stem, folder, key, lambda: _load_loose(file))]
    if suffix == ".sba":
        return [Source(file.stem, folder, key, lambda: _load_sba(file.read_bytes()))]
    if suffix == ".zip":  # Saber exports several notes at once as a zip of .sba files
        sources = []
        try:
            members = zipfile.ZipFile(file).namelist()
        except zipfile.BadZipFile as e:
            raise SaberError(f"{file.name} is not a readable zip file") from e
        if members:
            for member in sorted(members):
                if member.lower().endswith(".sba"):
                    inner = Path(member)
                    parent = inner.parent.as_posix()
                    sources.append(
                        Source(
                            inner.stem,
                            "" if parent == "." else parent,
                            f"{key}!{member}",
                            lambda m=member: _load_from_zip(file, m),
                        )
                    )
        if not sources:
            raise SaberError(f"{file.name} contains no .sba notes")
        return sources
    if suffix == ".sbe":
        raise SaberError(
            ".sbe files are Saber's encrypted sync copies. "
            "Export the note from the Saber app instead."
        )
    raise SaberError(f"{file.name} is not a Saber note (.sbn2, .sbn, .sba or .zip)")


def _load_loose(file):
    def asset(index):
        return file.with_name(f"{file.name}.{index}").read_bytes()

    return file.read_bytes(), file.suffix.lower() == ".sbn2", asset


def _load_from_zip(file, member):
    with zipfile.ZipFile(file) as z:
        return _load_sba(z.read(member))


def _load_sba(data):
    archive = zipfile.ZipFile(io.BytesIO(data))
    main = next(
        (n for n in archive.namelist() if re.search(r"\.sbn2?$", n, re.I)), None
    )
    if main is None:
        raise SaberError("the .sba archive has no note inside")
    return (
        archive.read(main),
        main.lower().endswith("2"),
        lambda index: archive.read(f"{main}.{index}"),
    )


# --- parsing -----------------------------------------------------------------


def parse_note(raw, is_bson, asset, name="note", folder="", key=""):
    doc = bson.loads(raw) if is_bson else json.loads(raw.decode("utf-8"))
    if isinstance(doc, list):  # the very first format: just a list of strokes
        doc = {"s": doc}
    if not isinstance(doc, dict):
        raise SaberError("unrecognised note contents")

    version = doc.get("v") or 0
    note = Note(
        name=name,
        folder=folder,
        key=key or name,
        pages=[],
        paper_color=None if doc.get("b") is None else int(doc["b"]) & 0xFFFFFFFF,
        paper_pattern=doc.get("p") or "",
        line_height=doc.get("l") or 40,
        line_thickness=doc.get("lt") or 3,
    )
    if version > NEWEST_KNOWN_VERSION:
        note.warnings.append(
            f"saved by a newer Saber (format {version}); some content may be missing"
        )

    inline = doc.get("a")
    assets = _Assets(None if inline is None else [_to_bytes(a) for a in inline], asset)

    fallback = (doc.get("w") or DEFAULT_WIDTH, doc.get("h") or DEFAULT_HEIGHT)
    for page in doc.get("z") or []:
        if isinstance(page, list):
            note.pages.append(
                Page(float(page[0] or fallback[0]), float(page[1] or fallback[1]))
            )
            continue
        parsed = Page(
            float(page.get("w") or DEFAULT_WIDTH), float(page.get("h") or DEFAULT_HEIGHT)
        )
        parsed.strokes = _strokes(page.get("s"), note)
        parsed.images = _images(page.get("i"), assets, note)
        if page.get("b") is not None:
            parsed.background = next(iter(_images([page["b"]], assets, note)), None)
        parsed.text = page.get("q") or []
        note.pages.append(parsed)

    # Before version 8, strokes and images were stored outside their pages.
    def page_at(index):
        if not 0 <= index < 10000:
            raise SaberError("invalid page number")
        while index >= len(note.pages):
            note.pages.append(Page(*map(float, fallback)))
        return note.pages[index]

    for item in doc.get("s") or []:
        page_at(item.get("i") or 0).strokes += _strokes([item], note)
    for item in doc.get("i") or []:
        page_at(item.get("i") or 0).images += _images([item], assets, note)

    for page in note.pages:
        page.strokes.sort(key=_stroke_order)
    return note


def _stroke_order(stroke):
    tool = TOOL_ORDER.index(stroke.tool) if stroke.tool in TOOL_ORDER else 99
    return tool, stroke.color if stroke.is_highlighter else 0


def _strokes(items, note):
    strokes = []
    for item in items or []:
        shape = item.get("shape")
        geometry = ()
        points = []
        if shape == "circle":
            geometry = tuple(float(item.get(k) or 0) for k in ("cx", "cy", "r"))
            drawable = geometry[2] > 0
        elif shape == "rect":
            geometry = tuple(float(item.get(k) or 0) for k in ("rl", "rt", "rw", "rh"))
            drawable = geometry[2] > 0 and geometry[3] > 0
        else:
            shape = None
            dx, dy = item.get("ox") or 0, item.get("oy") or 0
            points = [_point(p, dx, dy) for p in item.get("p") or []]
            points = [p for p in points if math.isfinite(p[0]) and math.isfinite(p[1])]
            drawable = bool(points)
        if not drawable or not all(map(math.isfinite, geometry)):
            continue

        tool = item.get("ty") or ("ShapePen" if shape else "fountainPen")
        if tool == "Pen":
            tool = "fountainPen"
        if tool not in TOOL_ORDER:
            _warn_once(note, f"unknown pen type {tool!r} treated as a fountain pen")
            tool = "fountainPen"
        streamline = item.get("sl")
        strokes.append(
            Stroke(
                tool=tool,
                color=BLACK if item.get("c") is None else int(item["c"]) & 0xFFFFFFFF,
                points=points,
                size=float(_default(item.get("s"), 10.0)),
                thinning=float(_default(item.get("t"), 0.5)),
                streamline=0.0 if tool == "ShapePen" else float(_default(streamline, 0.5)),
                pressure_enabled=_default(item.get("pe"), True),
                simulate_pressure=_default(item.get("sp"), True),
                shape=shape,
                geometry=geometry,
            )
        )
    return strokes


def _default(value, default):
    return default if value is None else value


def _warn_once(note, message):
    if message not in note.warnings:
        note.warnings.append(message)


def _point(raw, dx, dy):
    if isinstance(raw, dict):
        return raw["x"] + dx, raw["y"] + dy, _pressure(raw.get("p"))
    values = struct.unpack(f"<{len(raw) // 4}f", raw)
    return values[0] + dx, values[1] + dy, _pressure(values[2] if len(values) > 2 else None)


def _pressure(value):
    return value if value is not None and math.isfinite(value) else None


class _Assets:
    def __init__(self, inline, external):
        self.inline = inline
        self.external = external
        self.cache = {}

    def get(self, index):
        index = int(index)
        if self.inline is not None:
            return self.inline[index]
        if index not in self.cache:
            self.cache[index] = self.external(index)
        return self.cache[index]


def _to_bytes(value):
    if isinstance(value, str):
        return base64.b64decode(value)
    return bytes(value)


def _images(items, assets, note):
    images = []
    for item in items or []:
        try:
            if item.get("a") is not None:
                data = assets.get(item["a"])
            elif isinstance(item.get("b"), str):
                data = item["b"].encode("utf-8")
            else:
                data = bytes(item["b"])
        except (OSError, KeyError, IndexError, TypeError):
            _warn_once(
                note,
                "an image or PDF is missing; keep the .sbn2.0, .sbn2.1 … files "
                "next to the note, or export it from Saber as .sba",
            )
            continue
        x, y, w, h = (float(item.get(k) or 0) for k in ("x", "y", "w", "h"))
        images.append(
            Image(
                extension=(item.get("e") or ".jpg").lower(),
                data=data,
                x=x,
                y=y,
                width=w,
                height=h,
                fit=_default(item.get("f"), 1),
                pdf_page=item.get("pdfi") or 0,
            )
        )
    return images
