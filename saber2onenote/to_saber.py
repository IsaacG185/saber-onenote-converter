"""Lay OneNote pages out as a Saber note and write it as .sba or .sbn2."""

import hashlib
import io
import math
import re
import statistics
import struct
import zipfile
from dataclasses import dataclass, field

from PIL import Image as PILImage
from PIL import ImageOps

from . import bson, images, saber
from .ink import width_factor
from .pages import FULL_SCALE, HIMETRIC_PER_PX, LEFT_PX, TOP_PX

UNITS = HIMETRIC_PER_PX / FULL_SCALE  # Saber units per OneNote pixel
WIDTH, HEIGHT = saber.DEFAULT_WIDTH, saber.DEFAULT_HEIGHT
THINNING = 0.5
NEUCHA_WIDTH = 0.38  # average letter width of Saber's font, relative to its size
NATIVE_FORMATS = {"PNG": ".png", "JPEG": ".jpg", "GIF": ".gif", "WEBP": ".webp", "BMP": ".bmp"}


@dataclass
class SaberFile:
    document: dict
    assets: list = field(default_factory=list)
    warnings: list = field(default_factory=list)

    def sba(self):
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("main.sbn2", bson.dumps(self.document))
            for i, data in enumerate(self.assets):
                z.writestr(f"main.sbn2.{i}", data)
        return out.getvalue()


def build_note(onenote_pages):
    """Turn one or more OneNotePage objects into a single Saber note."""
    note = _Builder()
    for page in onenote_pages:
        note.line_height = _line_height(onenote_pages)
        note.add(page)
    return note.finish()


def _line_height(onenote_pages):
    """Saber has one line spacing per note, so match the most typical text."""
    pitches = [
        line.height * UNITS for page in onenote_pages for line in page.lines
        if line.ops and "header" not in line.block
    ]
    return min(100, max(16, round(statistics.median(pitches)))) if pitches else 40


class _Builder:
    def __init__(self):
        self.pages, self.assets, self.asset_index = [], [], {}
        self.warnings, self.next_image = [], 0
        self.line_height = 40

    def warn(self, message):
        if message not in self.warnings:
            self.warnings.append(message)

    def finish(self):
        return SaberFile(
            {
                "v": saber.NEWEST_KNOWN_VERSION,
                "ni": self.next_image,
                "b": None,
                "p": "",
                "l": self.line_height,
                "lt": 3,
                "z": self.pages or [{"w": WIDTH, "h": HEIGHT}],
                "c": 0,
            },
            self.assets,
            self.warnings,
        )

    def add(self, page):
        for message in page.warnings:
            self.warn(message)
        pictures = [p for p in (self.open_picture(p) for p in page.pictures) if p]
        if not (page.strokes or pictures or page.lines):
            return

        # OneNote pages have no edges, so find where the content is.
        reach = [
            (min(p[0] for p in s.points), min(p[1] for p in s.points),
             max(p[0] for p in s.points), max(p[1] for p in s.points))
            for s in page.strokes
        ]
        reach += [(p.x, p.y, p.x + p.width, p.y + p.height) for p, _, _ in pictures]
        left, top = float(LEFT_PX), float(TOP_PX)
        if reach:
            left = _edge(min(r[0] for r in reach), left)
            top = _edge(min(r[1] for r in reach), top)
        if page.lines:
            top = _edge(min(line.y for line in page.lines), top)
        width = WIDTH
        if reach:
            needed = (max(r[2] for r in reach) - left) * UNITS
            if needed > WIDTH * 1.02:
                width = needed + 20
        height = width * HEIGHT / WIDTH

        def ux(x):
            return (x - left) * UNITS

        def uy(y):
            return (y - top) * UNITS

        spans = [(uy(r[1]), uy(r[3])) for r in reach]
        spans += [(uy(line.y), uy(line.y + line.height)) for line in page.lines]
        ranges = _split(spans, height)

        strokes = [convert_stroke(s, ux, uy) for s in page.strokes]
        strokes.sort(key=lambda s: s["ty"] != "Highlighter")
        for start, end in ranges:
            index = len(self.pages)
            out = {"w": float(width), "h": float(height)}
            inked = []
            for stroke in strokes:
                for run in _clip(stroke["p"], start, end):
                    inked.append({
                        "shape": None,
                        "p": [pack_point(x, y - start, p) for x, y, p in run],
                        "i": index,
                        **{k: v for k, v in stroke.items() if k != "p"},
                    })
            if inked:
                out["s"] = inked
            placed = []
            for picture, data, info in pictures:
                item = self.place(picture, data, info, ux(picture.x), uy(picture.y),
                                  start, end, index)
                if item:
                    placed.append(item)
            # A picture that fills the page, such as a PDF printout, becomes the
            # page's background so that writing on it doesn't move it.
            if placed and "s" in out and _fills(placed[0], width, height):
                out["b"] = placed.pop(0)
            if placed:
                out["i"] = placed
            text = self.text(
                [line for line in page.lines if start <= uy(line.y) < end], uy, start, width)
            if text:
                out["q"] = text
            if len(out) > 2:
                self.pages.append(out)

        if any(line.x - LEFT_PX > 120 for line in page.lines if line.ops):
            self.warn("typed text was moved to the left margin; Saber can't place text boxes")

    # --- pictures ---

    def open_picture(self, picture):
        if not picture.data:
            return None
        try:
            with PILImage.open(io.BytesIO(picture.data)) as im:
                extension = NATIVE_FORMATS.get(im.format)
                data = picture.data
                if extension is None:
                    out = io.BytesIO()
                    im.convert("RGBA").save(out, "PNG")
                    extension, data = ".png", out.getvalue()
            size = images.natural_size(
                saber.Image(extension, data, 0, 0, 0, 0))
        except Exception as e:  # Pillow raises many different types for bad files
            self.warn(f"a picture could not be read and was left out ({e})")
            return None
        w, h = picture.width, picture.height
        if not w and not h:
            w, h = size
        w = w or h * size[0] / size[1]
        h = h or w * size[1] / size[0]
        picture.width, picture.height = w, h
        return picture, data, (extension, size)

    def place(self, picture, data, info, x, y, start, end, index):
        extension, (nw, nh) = info
        w, h = picture.width * UNITS, picture.height * UNITS
        top, bottom = max(y, start), min(y + h, end)
        if bottom - top < 1:
            return None
        if bottom - top < h - 1:  # the picture runs over a page break
            with PILImage.open(io.BytesIO(data)) as im:
                im = ImageOps.exif_transpose(im).convert("RGBA")
                a, b = round((top - y) / h * nh), round((bottom - y) / h * nh)
                im = im.crop((0, a, nw, max(a + 1, b)))
            data, mime = images.encode(im, 92)
            extension = ".png" if mime == "image/png" else ".jpg"
            nw, nh, y, h = *im.size, top, bottom - top
        digest = hashlib.sha256(data).digest()
        if digest not in self.asset_index:
            self.asset_index[digest] = len(self.assets)
            self.assets.append(data)
        self.next_image += 1
        return {
            "id": self.next_image - 1, "e": extension, "i": index, "v": True, "f": 1,
            "x": float(x), "y": float(y - start), "w": float(w), "h": float(h),
            "sw": float(nw), "sh": float(nh), "nw": float(nw), "nh": float(nh),
            "a": self.asset_index[digest],
        }

    # --- text ---

    def text(self, lines, uy, start, width):
        """Saber has one text layer per page; blank lines put text at its height."""
        if not any(line.ops for line in lines):
            return None
        lh = self.line_height
        per_row = max(1, (width - lh) / (NEUCHA_WIDTH * 0.7 * lh))
        delta, row, box, overlap = [], 0, None, False

        def add(text, attributes):
            attributes = {k: v for k, v in attributes.items() if v}
            if delta and delta[-1].get("attributes", {}) == attributes:
                delta[-1]["insert"] += text
            else:
                delta.append({"insert": text, **({"attributes": attributes} if attributes else {})})

        while lines and not lines[-1].ops:
            lines.pop()
        for line in lines:
            if line.box != box:
                box = line.box
                target = round((uy(line.y) - start - 1.2 * lh) / lh)
                overlap |= target < row - 2
                if target > row:
                    add("\n" * (target - row), {})
                    row = target
            for text, attributes in line.ops:
                add(text, attributes)
            add("\n", line.block)
            row += max(1, math.ceil(sum(len(t) for t, _ in line.ops) / per_row))
            if "header" not in line.block and line is not lines[-1]:
                gap = round(line.height * UNITS / lh) - 1  # a large space after it
                if gap > 0:
                    add("\n" * gap, {})
                    row += gap
        if overlap:
            self.warn("side-by-side text boxes were placed one below the other")
        return delta


def _edge(content, normal):
    """Keep OneNote's usual margin unless something sticks out past it."""
    return normal if content >= normal - 12 else max(0.0, content - 8)


def _fills(item, width, height):
    return (
        abs(item["x"]) < width * 0.02 and abs(item["y"]) < height * 0.02
        and abs(item["w"] - width) < width * 0.02 and abs(item["h"] - height) < height * 0.02
    )


def _split(spans, height):
    """Cut a long page into Saber pages, between items wherever possible."""
    bottom, start, ranges = max(b for _, b in spans), 0.0, []
    # Tall items, such as a line down the margin, would hide every gap. They can
    # be cut in two, so only the rest decide where a page may end.
    merged = []
    for a, b in sorted(s for s in spans if s[1] - s[0] < height * 0.25):
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    while bottom > start + height * 1.02:
        ends = [b for _, b in merged if start + height * 0.5 <= b < start + height]
        end = ends[-1] + 0.01 if ends else start + height
        ranges.append((start, end))
        # Skip empty space instead of making blank pages from it.
        upcoming = min(a for a, b in spans if b > end)
        start = max(end, upcoming - 40)
    ranges.append((start, math.inf))
    return ranges


# --- ink ------------------------------------------------------------------------


def convert_stroke(stroke, ux, uy):
    has_force = any(f is not None for _, _, f in stroke.points)
    points = []
    for x, y, force in stroke.points:
        pressure = None
        if has_force:
            factor = width_factor(0.5 if force is None else force)
            pressure = min(1.0, max(0.0, 0.5 - (1 - factor) / (2 * THINNING)))
        points.append((ux(x), uy(y), pressure))
    points = _keep_corners(points)

    alpha = 1 - stroke.transparency
    if stroke.highlighter:
        # Saber always draws highlighters at 100/255 opacity, so undo that to
        # find the colour that ends up looking the same on white paper.
        tool = "Highlighter"
        seen = [255 - (255 - c) * alpha for c in stroke.color]
        rgb = [min(255, max(0, round(255 - (255 - c) * 2.55))) for c in seen]
        argb = 100
    else:
        tool, rgb, argb = "fountainPen" if has_force else "ballpointPen", stroke.color, round(alpha * 255)
    out = {
        "p": points,
        "ty": tool,
        "pe": has_force,
        "c": argb << 24 | rgb[0] << 16 | rgb[1] << 8 | rgb[2],
        "s": float(max(0.5, stroke.width * UNITS)),
        "sl": 0.0,  # the points are final, so Saber mustn't smooth them again
        "sp": False,
    }
    return out


def _keep_corners(points, near=2.0):
    """Saber curves through its points, which would turn a square into a blob.

    Extra points right beside each sharp corner keep the curve from spreading.
    """
    out = [points[0]]
    for a, b, c in zip(points, points[1:], points[2:]):
        before = math.hypot(b[0] - a[0], b[1] - a[1])
        after = math.hypot(c[0] - b[0], c[1] - b[1])
        sharp = before and after and (
            (b[0] - a[0]) * (c[0] - b[0]) + (b[1] - a[1]) * (c[1] - b[1])
        ) < 0.6 * before * after
        if sharp and before > near * 4:
            out.append((*(q + (p - q) * near / before for p, q in zip(a[:2], b[:2])), b[2]))
        out.append(b)
        if sharp and after > near * 4:
            out.append((*(q + (p - q) * near / after for p, q in zip(c[:2], b[:2])), b[2]))
    if len(points) > 1:
        out.append(points[-1])
    return out


def pack_point(x, y, pressure):
    values = (x, y) if pressure is None else (x, y, pressure)
    return struct.pack(f"<{len(values)}f", *values)


def _clip(points, start, end):
    """Yield the parts of a stroke that lie between two heights."""
    if all(start <= p[1] < end for p in points):
        yield points
        return
    run = []

    def crossing(a, b, y):
        t = (y - a[1]) / (b[1] - a[1])
        pressure = None if a[2] is None else a[2] + (b[2] - a[2]) * t
        return a[0] + (b[0] - a[0]) * t, y, pressure

    previous = None
    for point in points:
        inside = start <= point[1] < end
        if previous is not None:
            was_inside = start <= previous[1] < end
            if was_inside and not inside:
                run.append(crossing(previous, point, start if point[1] < start else end))
                yield run
                run = []
            elif inside and not was_inside:
                run = [crossing(previous, point, start if previous[1] < start else end)]
            elif not inside and (previous[1] < start) != (point[1] < start):
                yield [crossing(previous, point, start), crossing(previous, point, end)]
        if inside:
            run.append(point)
        previous = point
    if run:
        yield run


# --- file names -------------------------------------------------------------------


def safe_filename(name):
    """A name that Saber, Windows, macOS and Linux all accept."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", name)
    name = re.sub(r"\s+", " ", name).strip()[:100].strip(" .")
    if re.fullmatch(r"(con|prn|aux|nul|com\d|lpt\d)(\..*)?", name, re.I):
        name = "_" + name
    return name or "Untitled"
