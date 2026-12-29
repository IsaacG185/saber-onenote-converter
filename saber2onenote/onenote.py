"""Read what Microsoft Graph returns for a OneNote page: HTML plus InkML."""

import copy
import math
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from email import message_from_bytes
from html.parser import HTMLParser

HIMETRIC = {"himetric": 1.0, "cm": 1000.0, "mm": 100.0, "in": 2540.0, "pt": 2540 / 72,
            "px": 2540 / 96, "pc": 2540 / 6}
PX = 96 / 2540  # OneNote pixels per himetric
CALIBRI_LINE = 1.22  # line height as a multiple of the font size


@dataclass
class InkStroke:
    points: list  # (x px, y px, force 0..1 or None)
    width: float  # px
    color: tuple  # (r, g, b)
    transparency: float = 0.0  # 0 is opaque, 1 invisible
    highlighter: bool = False
    source: str | None = None  # the drawing in OneNote that it belongs to
    floating: bool = False  # its place on the page is only estimated


@dataclass
class Picture:
    url: str
    x: float
    y: float
    width: float | None
    height: float | None
    data: bytes = b""
    source: str | None = None
    background: bool = False


@dataclass
class TextLine:
    ops: list  # [(text, Quill attributes)]
    block: dict  # Quill attributes for the whole line
    x: float
    y: float
    height: float
    box: int
    font: float = 11 * 96 / 72
    width: float = 624.0


@dataclass
class OneNotePage:
    title: str
    strokes: list = field(default_factory=list)
    pictures: list = field(default_factory=list)
    lines: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    outlines: list | None = None  # text boxes: [(id, whether it holds only text)]

    @property
    def is_empty(self):
        return not (self.strokes or self.pictures
                    or any(t.strip() for line in self.lines for t, _ in line.ops))

    def warn(self, message):
        if message not in self.warnings:
            self.warnings.append(message)


def parse_page(title, body, content_type):
    """body is the reply to GET .../pages/{id}/content?includeinkML=true."""
    page = OneNotePage(title)
    html = ""
    for text in _parts(body, content_type):
        found = list(_ink_documents(text))
        if found:
            for document in found:
                page.strokes += parse_ink(document, page.warn)
        elif re.search(r"<html|<body", text, re.I):
            html = text
    read_html(html, page)
    if not page.strokes and re.search(r"<!--\s*InkNode is not supported", html):
        page.warn(
            "has handwriting that OneNote did not hand over. In OneNote for Windows, "
            "select it, right-click, choose 'Treat selected ink as drawing', sync, and retry"
        )
    return page


def _parts(body, content_type):
    if not (content_type or "").lower().startswith("multipart/"):
        return [body.decode("utf-8", "replace")]
    message = message_from_bytes(
        b"Content-Type: " + content_type.encode("latin-1", "replace") + b"\r\n\r\n" + body)
    if not message.is_multipart():
        return [body.decode("utf-8", "replace")]
    return [
        part.get_payload(decode=True).decode("utf-8-sig", "replace")
        for part in message.walk() if not part.is_multipart()
    ]


# --- ink ------------------------------------------------------------------------


def _ink_documents(text):
    """A reply can hold several <ink> documents, one after another."""
    for match in re.finditer(r"<((?:[\w.-]+:)?)ink[\s>].*?</\1ink\s*>", text, re.S):
        yield match.group(0)


def _name(element):
    return element.tag.rsplit("}", 1)[-1] if isinstance(element.tag, str) else ""


def _id(element):
    return element.get("{http://www.w3.org/XML/1998/namespace}id") or element.get("id")


def _number(value, default=0.0):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


@dataclass
class _Channel:
    name: str
    factor: float  # raw value to himetric, or to 0..1 for force


_DEFAULT_CHANNELS = [_Channel("X", 1), _Channel("Y", 1), _Channel("F", 1 / 32767)]


def parse_ink(xml, warn=lambda message: None):
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as e:
        warn(f"some handwriting could not be read ({e})")
        return []

    contexts, brushes = {}, {}
    for element in root.iter():
        if _name(element) == "context":
            contexts[_id(element)] = _channels(element)
        elif _name(element) == "brush":
            brushes[_id(element)] = {
                p.get("name"): (p.get("value"), p.get("units"))
                for p in element if _name(p) == "brushProperty"
            }
    first_context = next(iter(contexts.values()), None)

    strokes = []
    # Trace groups nest and pass their brush and context down.
    stack = [(root, None, None)]
    while stack:
        element, brush, context = stack.pop()
        brush = element.get("brushRef") or brush
        context = element.get("contextRef") or context
        if _name(element) == "trace":
            if element.get("type") == "penUp":
                continue
            channels = contexts.get((context or "").lstrip("#")) or first_context
            points = _trace_points(element.text or "", channels)
            if points:
                strokes.append(_stroke(points, brushes.get((brush or "").lstrip("#"), {})))
        else:
            stack += [(child, brush, context) for child in reversed(element)]
    return strokes


def _channels(context):
    resolutions = {}
    for p in context.iter():
        if _name(p) == "channelProperty" and p.get("name") == "resolution":
            unit = (p.get("units") or "").removeprefix("1/")
            resolutions[p.get("channel")] = (_number(p.get("value")), unit)
    channels = []
    for c in context.iter():
        if _name(c) != "channel":
            continue
        name = c.get("name")
        if name in ("X", "Y"):
            value, unit = resolutions.get(name, (0, ""))
            if value > 0 and unit in HIMETRIC:
                factor = HIMETRIC[unit] / value
            else:
                factor = HIMETRIC.get(c.get("units"), 1.0)
        else:
            factor = 1 / (_number(c.get("max")) or 32767)
        channels.append(_Channel(name, factor))
    names = [c.name for c in channels]
    return channels if "X" in names and "Y" in names else None


_VALUE = re.compile(r"([!'\"]?)\s*(-?(?:\d+\.?\d*|\.\d+))")


def _trace_points(text, channels):
    """Decode a trace, including InkML's optional difference encoding."""
    points, state = [], {}
    for chunk in text.split(","):
        values = _VALUE.findall(chunk)
        if len(values) < 2:
            continue
        layout = channels or _DEFAULT_CHANNELS
        decoded = {}
        for i, (channel, (prefix, raw)) in enumerate(zip(layout, values)):
            mode, last, velocity = state.get(i, ("!", 0.0, 0.0))
            mode, value = prefix or mode, float(raw)
            if mode == "'":
                velocity, value = value, last + value
            elif mode == '"':
                velocity += value
                value = last + velocity
            state[i] = (mode, value, velocity)
            decoded[channel.name] = value * channel.factor
        if "X" not in decoded or "Y" not in decoded:
            continue
        force = decoded.get("F")
        points.append((decoded["X"] * PX, decoded["Y"] * PX,
                       None if force is None else min(1.0, max(0.0, force))))
    return points


def _stroke(points, brush):
    def value(name, default):
        found = brush.get(name, (None, None))[0]
        return default if found is None else found

    size = max(
        _number(raw) * HIMETRIC.get(unit, 1.0)
        for raw, unit in (brush.get("width", (0, None)), brush.get("height", (0, None)))
    ) or 53  # about 0.5 mm when the brush says nothing
    match = re.fullmatch(r"#?([0-9a-fA-F]{6})", str(value("color", "#000000")).strip())
    rgb = tuple(bytes.fromhex(match.group(1))) if match else (0, 0, 0)
    if str(value("ignorePressure", "false")).lower() in ("true", "1"):
        points = [(x, y, None) for x, y, _ in points]
    return InkStroke(
        points=points,
        width=size * PX,
        color=rgb,
        transparency=min(1.0, max(0.0, _number(value("transparency", 0)) / 255)),
        highlighter=str(value("rasterOp", "copyPen")).lower() == "maskpen",
    )


# --- text and pictures ------------------------------------------------------------


@dataclass
class _Node:
    tag: str
    attrs: dict
    children: list = field(default_factory=list)


class _Tree(HTMLParser):
    VOID = {"br", "img", "meta", "link", "hr", "input", "col"}
    SKIP = {"head", "script", "style"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = _Node("root", {})
        self.open = [self.root]

    def handle_starttag(self, tag, attrs):
        node = _Node(tag, {k: v or "" for k, v in attrs})
        if len(self.open) < 200:
            self.open[-1].children.append(node)
        if tag not in self.VOID:
            self.open.append(node)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in self.VOID:
            self.open.pop()

    def handle_endtag(self, tag):
        for i in range(len(self.open) - 1, 0, -1):
            if self.open[i].tag == tag:
                del self.open[i:]
                return

    def handle_data(self, data):
        if len(self.open) < 200:
            self.open[-1].children.append(data)


def _style(node):
    pairs = (part.split(":", 1) for part in node.attrs.get("style", "").split(";") if ":" in part)
    return {k.strip().lower(): v.strip() for k, v in pairs}


def _px(value, default=None):
    match = re.match(r"\s*(-?\d+(?:\.\d+)?)\s*(px|pt|in|cm|mm)?", value or "")
    if not match:
        return default
    return float(match.group(1)) * HIMETRIC[match.group(2) or "px"] * PX


@dataclass
class _Context:
    attributes: dict = field(default_factory=dict)
    font: float = 11 * 96 / 72
    margin: float = 0.0
    kind: str | None = None
    indent: int = -1


_INLINE = {"b": "bold", "strong": "bold", "i": "italic", "em": "italic", "cite": "italic",
           "u": "underline", "del": "strike", "strike": "strike", "s": "strike"}
_NAMED = {"black": "#000000", "white": "#ffffff", "red": "#ff0000", "green": "#008000",
          "blue": "#0000ff", "yellow": "#ffff00", "orange": "#ffa500", "purple": "#800080",
          "gray": "#808080", "grey": "#808080", "lime": "#00ff00", "cyan": "#00ffff",
          "magenta": "#ff00ff", "brown": "#a52a2a", "navy": "#000080", "teal": "#008080"}


def _color(value):
    value = (value or "").strip().lower()
    return value if re.fullmatch(r"#[0-9a-f]{6}", value) else _NAMED.get(value)


def read_html(html, page):
    tree = _Tree()
    tree.feed(html)
    tree.close()
    _Reader(page).block(tree.root, _Context())
    tops = {}
    for line in page.lines:
        tops[line.box] = min(line.y, tops.get(line.box, line.y))
    page.lines.sort(key=lambda line: (tops[line.box], line.box))  # keeps order in a box


class _Reader:
    def __init__(self, page):
        self.page = page
        self.boxes = 0
        self.x, self.y, self.width, self.box = 48.0, 120.0, 624.0, 0
        self.ops = []
        self.in_row = False
        self.count = 0  # lines written so far

    def new_box(self, x, y, width):
        self.boxes += 1
        self.x, self.y, self.width, self.box = x, y, width, self.boxes

    def flush(self, context, block=None, force=False):
        """Finish the current line, if there is one."""
        if self.in_row:
            return
        ops, self.ops = self.ops, []
        if ops:
            ops[-1] = (ops[-1][0].rstrip(), ops[-1][1])
            ops = [op for op in ops if op[0]]
        if not ops and not force:
            return
        block = dict(block or {})
        if context.kind:
            block["list"] = context.kind
            if context.indent > 0:
                block["indent"] = min(context.indent, 8)
        text = sum(len(t) for t, _ in ops)
        rows = max(1, math.ceil(text * context.font * 0.49 / max(self.width, 40)))
        height = context.font * CALIBRI_LINE + context.margin
        self.page.lines.append(TextLine(
            ops, block, self.x, self.y, height, self.box, context.font, self.width))
        self.y += rows * context.font * CALIBRI_LINE + context.margin
        self.count += 1

    def styled(self, node, context):
        style = _style(node)
        context = copy.copy(context)
        attributes = context.attributes = dict(context.attributes)
        if node.tag in _INLINE:
            attributes[_INLINE[node.tag]] = True
        if node.tag in ("sub", "sup"):
            attributes["script"] = "sub" if node.tag == "sub" else "super"
        if "font-weight" in style:
            weight = style["font-weight"]
            attributes["bold"] = weight.startswith("bold") or _number(weight) >= 600
        if "font-style" in style:
            attributes["italic"] = style["font-style"].startswith("italic")
        decoration = style.get("text-decoration", "")
        if "underline" in decoration:
            attributes["underline"] = True
        if "line-through" in decoration:
            attributes["strike"] = True
        color = _color(style.get("color"))
        if color:
            # Black is Saber's default, and leaving it out keeps dark mode working.
            attributes["color"] = None if color == "#000000" else color
        if style.get("vertical-align") in ("super", "sub"):
            attributes["script"] = style["vertical-align"]
        background = _color(style.get("background-color") or style.get("background"))
        if background and node.tag in ("span", "p", "li"):
            attributes["background"] = None if background == "#ffffff" else background
        context.font = min(200, max(4, _px(style.get("font-size"), context.font)))
        if node.tag in ("p", "li", "h1", "h2", "h3", "h4", "h5", "h6"):
            context.margin = max(0, _px(style.get("margin-top"), 0)) + max(
                0, _px(style.get("margin-bottom"), 0))
        if node.tag == "a" and re.match(r"(https?|mailto|onenote):", node.attrs.get("href", "")):
            attributes["link"] = node.attrs["href"]
        return context, style

    def text(self, data, context):
        data = re.sub(r"[ \t\r\n]+", " ", data)
        if not self.ops:
            data = data.lstrip(" ")
        data = data.replace("\u00a0", " ")
        if data:
            attributes = {k: v for k, v in context.attributes.items() if v}
            self.ops.append((data, attributes))

    def block(self, node, context):
        for child in node.children:
            if isinstance(child, str):
                self.text(child, context)
                continue
            tag = child.tag
            if tag in _Tree.SKIP:
                continue
            inner, style = self.styled(child, context)
            absolute = style.get("position") == "absolute"
            if tag == "br":
                if self.in_row:
                    self.ops.append((" ", {}))
                else:
                    self.flush(inner, force=True)
            elif tag == "img":
                self.picture(child, style, absolute, inner)
            elif tag in ("object", "iframe"):
                self.embedded(child, inner)
            elif tag == "div":
                self.flush(context)
                saved = self.x, self.y, self.width, self.box
                if absolute:
                    self.new_box(_px(style.get("left"), 48.0), _px(style.get("top"), 120.0),
                                 _px(style.get("width"), 624.0))
                self.block(child, inner)
                self.flush(inner)
                if absolute:
                    self.x, self.y, self.width, self.box = saved
            elif tag in ("ul", "ol"):
                self.flush(context)
                inner.kind = "ordered" if tag == "ol" else "bullet"
                if style.get("list-style-type") == "none" and tag == "ul":
                    inner.kind = None
                inner.indent = context.indent + 1
                self.block(child, inner)
            elif tag in ("p", "li", "h1", "h2", "h3", "h4", "h5", "h6"):
                self.flush(context)
                self.paragraph(child, inner, style)
            elif tag == "table":
                self.table(child, inner)
            else:
                self.block(child, inner)

    def paragraph(self, node, context, style):
        tags = node.attrs.get("data-tag", "")
        if "to-do" in tags:
            context.kind = "checked" if "completed" in tags else "unchecked"
            context.indent = max(0, context.indent)
        block = {}
        if node.tag[0] == "h":
            block["header"] = min(3, int(node.tag[1]))
        if style.get("text-align") in ("center", "right"):
            block["align"] = style["text-align"]
        before = self.count
        self.block(node, context)
        self.flush(context, block, force=self.count == before)

    def table(self, node, context):
        if self.in_row:  # a table inside a table cell
            self.block(node, context)
            return
        self.flush(context)
        self.page.warn("a table was turned into plain lines of text")
        rows = [node]
        while rows:
            row = rows.pop(0)
            if row.tag != "tr":
                rows = [c for c in row.children if isinstance(c, _Node)] + rows
                continue
            self.in_row = True
            cells = [c for c in row.children if isinstance(c, _Node) and c.tag in ("td", "th")]
            for i, cell in enumerate(cells):
                if i:
                    self.ops.append((" | ", {}))
                self.block(cell, self.styled(cell, context)[0])
            self.in_row = False
            self.flush(context, force=True)

    def picture(self, node, style, absolute, context):
        width = _px(node.attrs.get("width")) or _px(style.get("width"))
        height = _px(node.attrs.get("height")) or _px(style.get("height"))
        url = node.attrs.get("data-fullres-src") or node.attrs.get("src", "")
        if absolute:
            x, y = _px(style.get("left"), 48.0), _px(style.get("top"), 120.0)
        else:
            self.flush(context)
            x, y = self.x, self.y
            self.y += height or 0
            self.boxes += 1  # text after a picture is lined up afresh
            self.box = self.boxes
        self.page.pictures.append(Picture(url, x, y, width, height))

    def embedded(self, node, context):
        if node.tag == "iframe":
            url = node.attrs.get("data-original-src") or node.attrs.get("src", "")
            if re.match(r"https?:", url):
                self.ops.append((url, {"link": url}))
            return
        name = node.attrs.get("data-attachment") or "file"
        self.ops.append((f"[attached file: {name}]", {}))
        self.page.warn(f"attached file not converted: {name}")
