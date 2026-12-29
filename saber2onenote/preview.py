"""Draw upload payloads in a local HTML file, so they can be checked first."""

import base64
import re
import xml.etree.ElementTree as ET
from html import escape

from .ink import MAX_FORCE, width_factor
from .pages import HIMETRIC_PER_PX

_INK = "{http://www.w3.org/2003/InkML}"
_ID = "{http://www.w3.org/XML/1998/namespace}id"


def inkml_to_svg(inkml):
    """Render the InkML itself (not the Saber note) as an SVG overlay."""
    root = ET.fromstring(inkml.encode("utf-8"))
    brushes = {
        "#" + b.get(_ID): {p.get("name"): p.get("value") for p in b}
        for b in root.iter(f"{_INK}brush")
    }
    out, bottom = [], 0
    for trace in root.iter(f"{_INK}trace"):
        brush = brushes[trace.get("brushRef")]
        points = [tuple(map(int, c.split())) for c in trace.text.split(",")]
        width = int(brush["width"])
        opacity = 1 - int(brush["transparency"]) / 255
        blend = ";mix-blend-mode:darken" if brush["rasterOp"] == "maskPen" else ""
        out.append(
            f'<g stroke="{brush["color"]}" style="opacity:{opacity:.3f}{blend}">'
        )
        # Start a new path whenever the width changes noticeably.
        run, run_width = [points[0]], None
        for a, b in zip(points, points[1:]):
            w = round(width * width_factor((a[2] + b[2]) / 2 / MAX_FORCE))
            if run_width is not None and abs(w - run_width) > max(1, run_width * 0.06):
                out.append(_path(run, run_width))
                run, run_width = [a], None
            run_width = w if run_width is None else run_width
            run.append(b)
        out.append(_path(run, run_width))
        out.append("</g>")
        bottom = max(bottom, max(p[1] for p in points) + width)
    px = bottom / HIMETRIC_PER_PX
    return "".join(out), px


def _path(points, width):
    d = "M" + "L".join(f"{x} {y}" for x, y, _ in points)
    return f'<path d="{d}" stroke-width="{width}"/>'


def render_html(name, payloads):
    """payloads is a list of Payload. Returns a standalone HTML document."""
    sheets = []
    for payload in payloads:
        body = re.search(r"<body[^>]*>(.*)</body>", payload.html, re.S).group(1)
        for part, mime, data in payload.parts:
            uri = f"data:{mime};base64,{base64.b64encode(data).decode()}"
            body = body.replace(f'src="name:{part}"', f'src="{uri}"')
        svg, height = inkml_to_svg(payload.inkml) if payload.inkml else ("", 0)
        size = 32767 / HIMETRIC_PER_PX
        for top, tall in re.findall(r"top:(\d+)px;width:\d+px;height:(\d+)px", payload.html):
            height = max(height, int(top) + int(tall))
        sheets.append(
            f'<section style="height:{max(600, height + 40):.0f}px"><h2>{escape(payload.title)}</h2>'
            f'{body}<svg viewBox="0 0 32767 32767" style="width:{size:.1f}px;height:{size:.1f}px">'
            f"{svg}</svg></section>"
        )
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>{escape(name)} – OneNote preview</title>
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; style-src 'unsafe-inline'">
<style>
body {{ margin: 0; padding: 24px; background: #ececec; }}
section {{ position: relative; width: 900px; margin: 0 auto 24px; background: #fff; overflow: hidden;
  font: 11pt Calibri, Carlito, sans-serif; }}
section > h2 {{ position: absolute; left: 48px; top: 28px; margin: 0; font: 20pt "Calibri Light", Calibri, Carlito, sans-serif; }}
svg {{ position: absolute; left: 0; top: 0; fill: none; stroke-linecap: round; stroke-linejoin: round;
  pointer-events: none; mix-blend-mode: multiply; }}
section:has(img) svg {{ mix-blend-mode: normal; }}
ul, ol {{ margin: 0; }}
</style></head><body>
{"".join(sheets)}
</body></html>
"""
