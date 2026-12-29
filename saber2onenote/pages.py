"""Lay a Saber page out as a OneNote page and package it for upload."""

import hashlib
from dataclasses import dataclass, field
from html import escape

from PIL import Image as PILImage

from . import images, ink, richtext

HIMETRIC_PER_PX = 2540 / 96
LEFT_PX, TOP_PX = 48, 120  # OneNote's default body position, below the title
# 21 himetric per unit makes Saber's 1000-unit page as wide as A4 paper.
FULL_SCALE = 21.0
MAX_IMAGE_PARTS = 4  # Graph takes 6 parts: the page, the ink and 4 files
MAX_REQUEST = 3_900_000  # Graph rejects requests over 4 MB


class PageTooLarge(Exception):
    pass


@dataclass
class Options:
    pressure: bool = True
    paper: str = "auto"  # auto, always or never
    max_request: int = MAX_REQUEST
    max_images: int = MAX_IMAGE_PARTS
    shrink_to_fit: bool = True  # online ink has a coordinate limit


@dataclass
class Payload:
    title: str
    html: str
    inkml: str | None
    parts: list  # (name, mime type, bytes)
    strokes: int
    warnings: list = field(default_factory=list)

    @property
    def size(self):
        ink_size = len(self.inkml.encode()) if self.inkml else 0
        return len(self.html.encode()) + ink_size + sum(len(p[2]) for p in self.parts)

    @property
    def digest(self):
        h = hashlib.sha256(self.title.encode())
        for chunk in (self.html.encode(), (self.inkml or "").encode()):
            h.update(hashlib.sha256(chunk).digest())
        for _, _, data in self.parts:
            h.update(hashlib.sha256(data).digest())
        return h.hexdigest()


def convert_note(note, options=None):
    """Yield (page number, Payload or PageTooLarge) for every non-blank page."""
    options = options or Options()
    used = [(i, p) for i, p in enumerate(note.pages, 1) if not p.is_empty]
    for number, page in used:
        title = note.name if len(used) == 1 else f"{note.name} ({number})"
        try:
            yield number, build_page(note, page, title, options)
        except PageTooLarge as e:
            yield number, e


def page_scale(page):
    """Himetric per Saber unit, small enough for online ink's coordinates."""
    return min(
        FULL_SCALE,
        (ink.MAX_COORD - LEFT_PX * HIMETRIC_PER_PX) / page.width,
        (ink.MAX_COORD - TOP_PX * HIMETRIC_PER_PX) / page.height,
    )


def build_page(note, page, title, options):
    warnings = []
    left, top = LEFT_PX * HIMETRIC_PER_PX, TOP_PX * HIMETRIC_PER_PX
    scale = page_scale(page) if options.shrink_to_fit else FULL_SCALE
    px = scale / HIMETRIC_PER_PX  # OneNote pixels per Saber unit

    pictures = _pictures(note, page, options, warnings)
    text = ""
    if page.has_text:
        text = _text_block(note, page, px)

    # Shrink pictures first, then thin out ink points, until the page fits.
    for density, quality in ((2, 88), (1.5, 82), (1, 75), (0.7, 60)):
        parts, tags = _encode_pictures(
            pictures, page, px, density, quality, warnings, options.max_images)
        html = _html(title, tags, text)
        picture_size = sum(len(p[2]) for p in parts)
        if not pictures or picture_size < options.max_request * 0.6:
            break
    for tolerance in (0, 1, 2, 4, 8):
        inkml, clamped = None, 0
        if page.strokes:
            inkml, clamped = ink.build_inkml(
                page.strokes, scale, left, top, options.pressure, tolerance
            )
        payload = Payload(title, html, inkml, parts, len(page.strokes), warnings)
        if payload.size < options.max_request:
            break
    else:
        raise PageTooLarge(
            f"{payload.size / 1e6:.1f} MB, over OneNote's 4 MB limit for one page"
        )
    if tolerance:
        warnings.append("ink was simplified slightly to fit OneNote's 4 MB limit")
    if clamped:
        warnings.append("ink that ran off the page was moved to its edge")
    return payload


def _pictures(note, page, options, warnings):
    """Return [(source, x, y, w, h)] in Saber units, back to front."""
    pictures = []
    if page.background:
        try:
            size = images.natural_size(page.background)
            box = images.fit_background(
                size, (page.width, page.height), page.background.fit
            )
            pictures.append((page.background, *box))
        except images.ImageError as e:
            warnings.append(f"background left out: {e}")
    else:
        color = 0xFFFCFCFC if note.paper_color is None else note.paper_color
        coloured = min(color >> 16 & 255, color >> 8 & 255, color & 255) < 0xF5
        wanted = coloured or (options.paper == "always" and note.paper_pattern)
        if wanted and options.paper != "never":

            def draw(density):
                return images.paper(page, color, note.paper_pattern, note.line_height,
                                    note.line_thickness, density)

            pictures.append((draw, 0, 0, page.width, page.height))
        elif coloured:
            warnings.append("coloured paper left out; light ink may be hard to see")
    for image in page.images:
        w, h = image.width, image.height
        try:
            if w <= 0 or h <= 0:
                nw, nh = images.natural_size(image)
                fit = min(1, page.width / nw, page.height / nh)
                w, h = nw * fit, nh * fit
            pictures.append((image, image.x, image.y, w, h))
        except images.ImageError as e:
            warnings.append(f"image left out: {e}")
    return pictures


def _encode_pictures(pictures, page, px, density, quality, warnings, max_images):
    rendered = []
    for source, x, y, w, h in pictures:
        try:
            if callable(source):
                im = source(px * density)
            else:
                im = images.render(source, w * px * density, h * px * density)
            rendered.append((im, x, y, w, h))
        except images.ImageError as e:
            message = f"image left out: {e}"
            if message not in warnings:
                warnings.append(message)

    if len(rendered) > max_images:
        k = px * density
        sheet = PILImage.new("RGBA", (round(page.width * k), round(page.height * k)))
        for im, x, y, w, h in rendered:
            im = im.resize((max(1, round(w * k)), max(1, round(h * k))), PILImage.LANCZOS)
            layer = PILImage.new("RGBA", sheet.size)
            layer.paste(im, (round(x * k), round(y * k)))
            sheet.alpha_composite(layer)
        rendered = [(sheet, 0, 0, page.width, page.height)]
        message = "more than 4 images on the page, so they were merged into one"
        if message not in warnings:
            warnings.append(message)

    parts, tags = [], []
    for i, (im, x, y, w, h) in enumerate(rendered):
        data, mime = images.encode(im, quality)
        parts.append((f"image{i}", mime, data))
        tags.append(
            f'<img src="name:image{i}" alt="" style="position:absolute;'
            f"left:{max(0, round(LEFT_PX + x * px))}px;top:{max(0, round(TOP_PX + y * px))}px;"
            f'width:{max(1, round(w * px))}px;height:{max(1, round(h * px))}px"/>'
        )
    return parts, tags


def _text_block(note, page, px):
    lh = note.line_height * px
    body = richtext.delta_to_html(page.text, lh)
    return (
        f'<div style="position:absolute;left:{round(LEFT_PX + lh * 0.5)}px;'
        f"top:{round(TOP_PX + lh * 1.2)}px;"
        f'width:{max(50, round(page.width * px - lh))}px">{body}</div>'
    )


def _html(title, tags, text):
    return (
        "<!DOCTYPE html>\n<html><head>"
        f"<title>{escape(title)}</title>"
        '<meta http-equiv="Content-Type" content="text/html; charset=utf-8"/></head>\n'
        f'<body data-absolute-enabled="true">{"".join(tags)}{text}</body></html>'
    )
