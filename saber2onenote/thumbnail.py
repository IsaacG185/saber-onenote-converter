"""The small preview picture that Saber shows for each note (name.sbn2.p)."""

import base64
import io

from . import images, ink
from .pages import Options, _pictures

WIDTH = 720


def render(note):
    """Return a PNG of the top of the first page, as Saber would draw it."""
    import resvg_py

    page = note.pages[0]
    k = WIDTH / page.width
    height = min(page.height, max(_bottom(page, note) + page.height * 0.1, page.height * 0.2))
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
           f'width="{WIDTH}" height="{round(height * k)}" viewBox="0 0 {page.width} {height}">'
           '<rect width="100%" height="100%" fill="#fcfcfc"/>']
    for source, x, y, w, h in _pictures(note, page, Options(paper="always"), []):
        try:
            im = source(k) if callable(source) else images.render(source, w * k, h * k)
        except images.ImageError:
            continue
        data = io.BytesIO()
        im.save(data, "PNG")
        out.append(f'<image x="{x}" y="{y}" width="{w}" height="{h}" preserveAspectRatio="none" '
                   f'xlink:href="data:image/png;base64,{base64.b64encode(data.getvalue()).decode()}"/>')
    out += _text(page, note.line_height)
    for stroke in page.strokes:
        out.append(_stroke(stroke))
    out.append("</svg>")
    return bytes(resvg_py.svg_to_bytes(svg_string="".join(out)))


def _bottom(page, note):
    bottoms = [0.0]
    for stroke in page.strokes:
        bottoms.append(max(y for _, y, _ in ink.centerline(stroke)))
    bottoms += [i.y + i.height for i in page.images]
    if page.background:
        bottoms.append(page.height)
    if page.has_text:
        lines = "".join(op["insert"] for op in page.text if isinstance(op.get("insert"), str))
        bottoms.append((lines.rstrip().count("\n") + 2.4) * note.line_height)
    return max(bottoms)


def _stroke(stroke):
    points = ink.centerline(stroke)
    width, _, color, transparency, raster = ink.brush_for(stroke, 100)
    opacity = 1 - transparency / 255
    style = ' style="mix-blend-mode:darken"' if raster == "maskPen" else ""
    out, run, last = [], [points[0]], None
    for a, b in zip(points, points[1:] or points):
        factor = ink.width_factor((a[2] + b[2]) / 2)
        if last is not None and abs(factor - last) > 0.08:
            out.append((run, last))
            run, last = [a], None
        last = factor if last is None else last
        run.append(b)
    out.append((run, last or 1.0))
    paths = "".join(
        '<path d="M{}" stroke-width="{:.2f}"/>'.format(
            "L".join(f"{x:.1f} {y:.1f}" for x, y, _ in part), width / 100 * factor)
        for part, factor in out)
    return (f'<g fill="none" stroke="{color}" stroke-linecap="round" stroke-linejoin="round" '
            f'opacity="{opacity:.2f}"{style}>{paths}</g>')


def _text(page, line_height):
    from html import escape

    text = "".join(op["insert"] for op in page.text if isinstance(op.get("insert"), str))
    for i, line in enumerate(text.split("\n")[:60]):
        if line.strip():
            yield (f'<text x="{line_height * 0.5}" y="{line_height * (1.9 + i)}" '
                   f'font-family="Segoe UI, Arial, sans-serif" '
                   f'font-size="{line_height * 0.6}">{escape(line)}</text>')
