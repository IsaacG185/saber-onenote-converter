"""Convert Saber's typed text (a Quill delta) to the HTML OneNote accepts."""

import re
from html import escape

# OneNote has no line-height setting. Calibri lines are 1.22 times the font size
# tall, so sizes are capped and the rest of each ruled line is added as a margin.
_LINE = 1.22
_TEXT_SIZE = 0.7
_HEADING_SIZES = {1: 0.8, 2: 0.76}
_COLOR = re.compile(r"#[0-9a-fA-F]{6}([0-9a-fA-F]{2})?")


def _css_color(value):
    if not isinstance(value, str) or not _COLOR.fullmatch(value):
        return None
    return "#" + value[-6:]  # Quill writes #AARRGGBB


def _inline(text, attributes):
    html = escape(text, quote=False)
    leading = len(html) - len(html.lstrip(" "))
    html = ("\u00a0" * leading + html[leading:]).replace("\t", "\u00a0" * 4)
    if not html:
        return ""
    styles = []
    if attributes.get("bold"):
        styles.append("font-weight:bold")
    if attributes.get("italic"):
        styles.append("font-style:italic")
    decoration = [
        css
        for name, css in (("underline", "underline"), ("strike", "line-through"))
        if attributes.get(name)
    ]
    if decoration:
        styles.append("text-decoration:" + " ".join(decoration))
    color = _css_color(attributes.get("color"))
    if color:
        styles.append(f"color:{color}")
    highlight = _css_color(attributes.get("background"))
    if highlight:
        styles.append(f"background-color:{highlight}")
    if attributes.get("code"):
        styles.append("font-family:Consolas")
    if styles:
        html = f'<span style="{";".join(styles)}">{html}</span>'
    if attributes.get("script") in ("sub", "super"):
        tag = "sub" if attributes["script"] == "sub" else "sup"
        html = f"<{tag}>{html}</{tag}>"
    link = attributes.get("link")
    if isinstance(link, str) and re.match(r"(https?|mailto):", link, re.I):
        html = f'<a href="{escape(link)}">{html}</a>'
    return html


def _lines(delta):
    """Yield (html, line attributes). Quill puts line styles on the newline."""
    current = []
    for op in delta:
        text, attributes = op.get("insert"), op.get("attributes") or {}
        if not isinstance(text, str):
            current.append("[embedded item not converted]")
            continue
        pieces = text.split("\n")
        for i, piece in enumerate(pieces):
            if piece:
                current.append(_inline(piece, attributes))
            if i < len(pieces) - 1:
                yield "".join(current), attributes
                current = []
    if current:
        yield "".join(current), {}


def delta_to_html(delta, line_height_px):
    """line_height_px is the distance between ruled lines on the final page."""

    def spacing(factor, extra=0.0):
        points = line_height_px * 0.75
        return (
            f"font-size:{points * factor:.1f}pt;margin-top:0pt;"
            f"margin-bottom:{points * max(0, 1 - factor * _LINE + extra):.1f}pt"
        )

    html, stack = [], []  # stack holds the list tags that are open

    def close_lists(depth=0):
        while len(stack) > depth:
            html.append(f"</li></{stack.pop()}>")

    lines = list(_lines(delta))
    for i, (content, attributes) in enumerate(lines):
        following = lines[i + 1][1] if i + 1 < len(lines) else {}
        kind = attributes.get("list")
        if kind:
            tag = "ol" if kind == "ordered" else "ul"
            depth = min(int(attributes.get("indent") or 0), 8) + 1
            close_lists(depth)
            if len(stack) == depth and stack[-1] != tag:
                close_lists(depth - 1)
            if len(stack) == depth:
                html.append(f'</li><li style="{spacing(_TEXT_SIZE)}">')
            while len(stack) < depth:
                stack.append(tag)
                html.append(f'<{tag}><li style="{spacing(_TEXT_SIZE)}">')
            box = {"checked": "\u2611 ", "unchecked": "\u2610 "}.get(kind, "")
            html.append(box + content)
            continue

        close_lists()
        styles = []
        header = attributes.get("header")
        if header:
            styles += [
                spacing(_HEADING_SIZES.get(header, 0.73)),
                "font-weight:bold",
                "text-decoration:underline",
            ]
        else:
            # Saber leaves a gap below each code block.
            ends_code = attributes.get("code-block") and not following.get("code-block")
            styles.append(spacing(_TEXT_SIZE, 0.8 if ends_code else 0))
        if attributes.get("code-block"):
            styles.append("font-family:Consolas")
        if attributes.get("blockquote"):
            styles += ["font-style:italic", "color:#666666"]
        if attributes.get("align") in ("center", "right"):
            styles.append(f"text-align:{attributes['align']}")
        indent = "\u00a0" * 6 * int(attributes.get("indent") or 0)
        html.append(f'<p style="{";".join(styles)}">{indent}{content or "<br/>"}</p>')
    close_lists()
    return "".join(html)
