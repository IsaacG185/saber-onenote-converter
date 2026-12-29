"""Use the OneNote program on this computer. Windows only; needs no sign-in.

DesktopOneNote offers the same methods as graph.OneNote, so that jobs.py can
work with either of them.
"""

import base64
import hashlib
import os
import re
import subprocess
import sys
import threading
import xml.etree.ElementTree as ET
from html import escape
from pathlib import Path

from . import graph, onenote

NS = "http://schemas.microsoft.com/office/onenote/2013/onenote"
ONE = f"{{{NS}}}"
ET.register_namespace("one", NS)
PT = 72 / 96  # points per pixel; OneNote's pages are measured in points
GROUP = "Saber"  # the section group that keeps Saber's sections together

NOTEBOOKS, SECTIONS, PAGES, SELF = 2, 3, 4, 0
SECTION_GROUP, SECTION = 2, 3


class DesktopError(graph.GraphError):
    pass


def available():
    """Whether the OneNote program (not the old Windows 10 app) is installed."""
    if sys.platform != "win32":
        return False
    import winreg

    try:
        winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, r"OneNote.Application\CLSID"))
    except OSError:
        return False
    return True


# --- the helper program ----------------------------------------------------------------


def _helper():
    """The compiled bridge.cs: the packaged one, or one made on the spot."""
    here = Path(__file__).parent
    packaged = here / "OneNoteBridge.exe"
    if packaged.exists():
        return packaged
    source = here / "bridge.cs"
    digest = hashlib.sha256(source.read_bytes()).hexdigest()[:12]
    target = graph.CONFIG_DIR / f"OneNoteBridge-{digest}.exe"
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        compile_helper(target)
    return target


def compile_helper(target):
    """Compile bridge.cs with the C# compiler that every Windows has."""
    windows = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    folders = [windows / "Microsoft.NET" / kind / "v4.0.30319"
               for kind in ("Framework64", "Framework")]
    folder = next((f for f in folders if (f / "csc.exe").exists()), None)
    if folder is None:
        raise DesktopError("Windows' .NET Framework is missing")
    result = subprocess.run(
        [str(folder / "csc.exe"), "/nologo", "/optimize", "/target:exe", f"/out:{target}",
         f"/lib:{folder / 'WPF'}", "/r:PresentationCore.dll", "/r:WindowsBase.dll",
         "/r:System.Xaml.dll", str(Path(__file__).with_name("bridge.cs"))],
        capture_output=True, text=True, errors="replace",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode:
        raise DesktopError(f"the OneNote helper could not be built: {result.stdout.strip()}")


class Bridge:
    """Runs the helper and exchanges requests with it."""

    def __init__(self, command=None):
        self.command = command
        self.process = None
        self.lock = threading.Lock()

    def call(self, name, *arguments):
        return self.call_many(name, *arguments)[0]

    def call_many(self, name, *arguments):
        request = "\t".join(
            [name, *(base64.b64encode(str(a).encode()).decode() for a in arguments)])
        with self.lock:
            if self.process is None or self.process.poll() is not None:
                self.process = subprocess.Popen(
                    self.command or [str(_helper())],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            try:
                self.process.stdin.write(request.encode() + b"\n")
                self.process.stdin.flush()
                reply = self.process.stdout.readline()
            except OSError:
                reply = b""
            if not reply:
                self.process = None
                raise DesktopError("the connection to OneNote broke off; please try again")
        status, *values = reply.decode().rstrip("\r\n").split("\t")
        values = [base64.b64decode(v).decode() for v in values]
        if status != "OK":
            raise _error(*values)
        return values

    def close(self):
        """End the helper. While it runs, OneNote can't close completely."""
        with self.lock:
            if self.process:
                try:
                    self.process.stdin.close()
                    self.process.wait(10)
                except (OSError, subprocess.TimeoutExpired):
                    self.process.kill()
                self.process.stdout.close()
                self.process = None


def _error(code, message):
    known = {
        "0x80042030": "OneNote has a message open. Close it in OneNote and try again.",
        "0x80010001": "OneNote is busy. Wait a moment and try again.",
        "0x8001010A": "OneNote is busy. Wait a moment and try again.",
        "0x80080005": "OneNote didn't start. Open OneNote yourself and try again.",
    }
    text = known.get(code, "OneNote couldn't do that")
    error = DesktopError(f"{text} ({code}: {message.strip()})")
    error.code = code
    return error


# --- OneNote ----------------------------------------------------------------------------


class DesktopOneNote:
    # The program has no upload limits, so pages needn't be squeezed.
    limits = {"max_request": 200_000_000, "max_images": 100}

    def __init__(self, bridge=None):
        self.bridge = bridge or Bridge()

    def close(self):
        self.bridge.close()

    def _hierarchy(self, start, scope):
        return ET.fromstring(self.bridge.call("hierarchy", start, scope))

    # --- notebooks and sections ---

    def notebooks(self):
        found = []
        for item in self._hierarchy("", NOTEBOOKS).iter(f"{ONE}Notebook"):
            name = item.get("nickname") or item.get("name") or "Notebook"
            found.append({"id": item.get("ID"), "displayName": name})
        return found

    def notebook(self, name):
        """Where new sections go: a section group in the notebook with this name."""
        notebooks = self.notebooks()
        for item in notebooks:
            if item["displayName"].casefold() == name.casefold():
                if name.casefold() == GROUP.casefold():
                    return item["id"]
                return self.bridge.call("open", GROUP, item["id"], SECTION_GROUP)
        names = ", ".join(n["displayName"] for n in notebooks) or "none"
        raise DesktopError(f"the notebook {name!r} isn't open in OneNote. Open notebooks: {names}")

    def section(self, parent_id, name):
        return self.bridge.call("open", f"{graph.clean_name(name)}.one", parent_id, SECTION)

    def sections(self, notebook_id):
        def walk(node, path):
            for child in node:
                if child.get("isRecycleBin") == "true" or child.get("isInRecycleBin") == "true":
                    continue
                if child.tag == f"{ONE}Section" and child.get("locked") != "true":
                    yield (*path, child.get("name")), child.get("ID")
                elif child.tag == f"{ONE}SectionGroup":
                    yield from walk(child, (*path, child.get("name")))

        yield from walk(self._hierarchy(notebook_id, SECTIONS), ())

    def pages(self, section_id):
        return [
            {"id": p.get("ID"), "title": p.get("name"),
             "lastModifiedDateTime": p.get("lastModifiedTime")}
            for p in self._hierarchy(section_id, PAGES).iter(f"{ONE}Page")
            if p.get("isInRecycleBin") != "true"
        ]

    def page_exists(self, page_id):
        try:
            return self._hierarchy(page_id, SELF).get("isInRecycleBin") != "true"
        except DesktopError:
            return False

    def is_running(self):
        """Whether OneNote is open; asking doesn't start it."""
        return self.bridge.call("running") == "1"

    def tree(self, group_id):
        """Return ({section id: (names, locked)}, [pages]) for everything in a group."""
        sections, pages = {}, []

        def walk(node, path):
            for child in node:
                if child.get("isRecycleBin") == "true" or child.get("isInRecycleBin") == "true":
                    continue
                if child.tag == f"{ONE}SectionGroup":
                    walk(child, (*path, child.get("name")))
                elif child.tag == f"{ONE}Section":
                    section = child.get("ID")
                    sections[section] = (*path, child.get("name")), child.get("locked") == "true"
                    pages.extend(
                        {"id": p.get("ID"), "title": p.get("name") or "", "section": section,
                         "modified": p.get("lastModifiedTime")}
                        for p in child.iter(f"{ONE}Page") if p.get("isInRecycleBin") != "true")

        walk(self._hierarchy(group_id, PAGES), ())
        return sections, pages

    def group(self, parent_id, name):
        return self.bridge.call("open", graph.clean_name(name), parent_id, SECTION_GROUP)

    def modified(self, page_id):
        return self._hierarchy(page_id, SELF).get("lastModifiedTime")

    def delete(self, item_id):
        """Move a page to the notebook's recycle bin."""
        self.bridge.call("delete", item_id)

    # --- writing ---

    def create_page(self, section_id, payload, strokes=None):
        page = _from_payload(payload)
        if strokes is not None:
            page.strokes = strokes

        drawings = self.bridge.call("ink", _ink_text(page.strokes)) if page.strokes else ""
        page_id = self.bridge.call("newpage", section_id)
        try:
            root = ET.fromstring(self.bridge.call("getpage", page_id))
            fill_page(root, page, drawings)
            try:
                self._update(root)
            except DesktopError:
                pictures = root.findall(f"{ONE}Image[@backgroundImage]")
                if not pictures:
                    raise
                for picture in pictures:  # an ordinary picture is always accepted
                    del picture.attrib["backgroundImage"]
                self._update(root)
        except graph.GraphError:
            self.bridge.call("delete", page_id)  # don't leave the empty page behind
            raise
        return {"id": page_id}

    def change_page(self, page_id, add=(), rewrite=None, delete=(), pictures=(), lines=(),
                    title=None):
        """Change parts of a page and leave everything else on it alone.

        add is a list of strokes; rewrite maps a drawing's ID to the strokes that
        it should hold from now on; delete lists the IDs of things to remove.
        """
        root = ET.Element(f"{ONE}Page", {"ID": page_id})
        if title is not None:
            now = ET.fromstring(self.bridge.call("getpage", page_id)).find(f"{ONE}Title")
            texts = [] if now is None else list(now.iter(f"{ONE}T"))
            if texts:
                texts[0].text = escape(title, quote=False)
                root.append(now)
        for item, strokes in (rewrite or {}).items():
            _add_drawings(root, self.bridge.call("ink", _ink_text(strokes, split=False)), item)
        page = onenote.OneNotePage("", strokes=[], pictures=list(pictures), lines=list(lines))
        drawings = self.bridge.call("ink", _ink_text(list(add))) if add else ""
        _fill_body(root, page, drawings)
        if len(root):
            self._update(root)
        for item in delete:
            self.bridge.call("deletecontent", page_id, item)

    def _update(self, root):
        self.bridge.call("update", ET.tostring(root, encoding="unicode"))

    def count_ink(self, page_id):
        return len(self.read_page("", page_id).strokes)

    # --- reading ---

    def read_page(self, title, page_id, check=lambda: None):
        root = ET.fromstring(self.bridge.call("getpage", page_id))
        return parse_page_xml(title, root, self._read_ink, check)

    def _read_ink(self, drawings):
        texts = []
        for start in range(0, len(drawings), 200):
            texts += self.bridge.call_many("readink", *drawings[start:start + 200])
        return [text[1:] if text.startswith("+") else None for text in texts]

    def arrange(self, section_id, wanted):
        """Put a section's pages in order. wanted turns [page IDs] into a new order."""
        section = self._hierarchy(section_id, PAGES)
        pages = {p.get("ID"): p for p in section.findall(f"{ONE}Page")}
        order = wanted(list(pages))
        if order == list(pages):
            return
        for page in pages.values():
            section.remove(page)
        section.extend(pages[i] for i in order)
        self.bridge.call("arrange", ET.tostring(section, encoding="unicode"))


def _from_payload(payload):
    page = onenote.OneNotePage(payload.title)
    onenote.read_html(payload.html, page)
    if payload.inkml:
        page.strokes = onenote.parse_ink(payload.inkml)
    parts = {name: data for name, _, data in payload.parts}
    for picture in page.pictures:
        picture.data = parts[picture.url.removeprefix("name:")]
    return page


# --- from our page to OneNote's XML --------------------------------------------------------


def _ink_text(strokes, split=True):
    """Describe strokes for the helper, in groups that lie close together.

    Each group becomes one drawing in OneNote, which is about a line of writing.
    OneNote gets slow with many small drawings, and one big one would make every
    click select the whole page.
    """
    lines, box, count = [], None, 0
    for stroke in strokes:
        pad, reach = stroke.width / 2 + 5, 60
        xs, ys = [p[0] for p in stroke.points], [p[1] for p in stroke.points]
        mine = min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad
        near = box and not split or box and count < 150 and (
            mine[0] <= box[2] + reach and mine[2] >= box[0] - reach and mine[1] <= box[3] and mine[3] >= box[1])
        if near:
            box = (min(box[0], mine[0]), min(box[1], mine[1]),
                   max(box[2], mine[2]), max(box[3], mine[3]))
            count += 1
        else:
            if box:
                lines.append("-")
            box, count = mine, 1
        r, g, b = stroke.color
        alpha = round(255 * (1 - stroke.transparency))
        even = all(p[2] is None for p in stroke.points)
        points = " ".join(
            f"{x:.3f} {y:.3f} {0.5 if f is None else f:.4f}" for x, y, f in stroke.points)
        lines.append(f"{stroke.width:.4f} {r} {g} {b} {alpha} {int(stroke.highlighter)} "
                     f"{int(even)} {points}")
    return "\n".join(lines)


def _add(parent, tag, text=None, **attributes):
    node = ET.SubElement(parent, f"{ONE}{tag}", {k: str(v) for k, v in attributes.items()})
    node.text = text
    return node


def _place(node, x, y, width, height, by_user=False):
    _add(node, "Position", x=f"{x * PT:.2f}", y=f"{y * PT:.2f}")
    size = _add(node, "Size", width=f"{max(1, width * PT):.2f}", height=f"{max(1, height * PT):.2f}")
    if by_user:
        size.set("isSetByUser", "true")


def fill_page(root, page, drawings):
    """Add everything to the XML of a new page. drawings is the helper's reply."""
    title = root.find(f"{ONE}Title")
    if title is None:
        title = _add(root, "Title")
    text = title.find(f".//{ONE}T")
    if text is None:
        text = _add(_add(title, "OE"), "T")
    text.text = escape(page.title, quote=False)
    _fill_body(root, page, drawings)


def _fill_body(root, page, drawings):
    for picture in page.pictures:
        image = _add(root, "Image")
        # A picture that fills the page is paper: writing on it shouldn't move it.
        if (picture.x, picture.y) == (48, 120) and picture.width >= 700 and drawings:
            image.set("backgroundImage", "true")
        _place(image, picture.x, picture.y, picture.width, picture.height, by_user=True)
        _add(image, "Data", base64.b64encode(picture.data).decode())

    boxes = {}
    for line in page.lines:
        boxes.setdefault(line.box, []).append(line)
    for lines in boxes.values():
        outline = _add(root, "Outline")
        _place(outline, lines[0].x, lines[0].y, lines[0].width,
               sum(line.height for line in lines), by_user=True)
        children = _add(outline, "OEChildren")
        for line in lines:
            _write_line(children, line)

    _add_drawings(root, drawings)


def _add_drawings(root, drawings, item=None):
    for line in drawings.splitlines():
        x, y, width, height, data = line.split(" ")
        drawing = _add(root, "InkDrawing")
        if item:
            drawing.set("objectID", item)
        _place(drawing, *map(float, (x, y, width, height)))
        _add(drawing, "Data", data)


def _write_line(parent, line):
    for _ in range(line.block.get("indent", 0)):
        parent = _add(_add(parent, "OE"), "OEChildren") if not len(parent) else (
            parent[-1].find(f"{ONE}OEChildren") if parent[-1].find(f"{ONE}OEChildren") is not None
            else _add(parent[-1], "OEChildren"))
    size = line.font * PT
    space = max(0.0, (line.height - line.font * onenote.CALIBRI_LINE) * PT)
    entry = _add(parent, "OE", spaceBefore="0.0", spaceAfter=f"{space:.1f}",
                 style=f"font-family:Calibri;font-size:{size:.1f}pt")
    if line.block.get("align"):
        entry.set("alignment", line.block["align"])
    kind = line.block.get("list")
    if kind == "ordered":
        _add(_add(entry, "List"), "Number", numberSequence="0", numberFormat="##.",
             fontSize=f"{size:.1f}")
    elif kind:
        _add(_add(entry, "List"), "Bullet", bullet="2", fontSize=f"{size:.1f}")
    _add(entry, "T", "".join(_write_run(text, a) for text, a in line.ops))


def _write_run(text, attributes):
    styles = []
    if attributes.get("bold"):
        styles.append("font-weight:bold")
    if attributes.get("italic"):
        styles.append("font-style:italic")
    decoration = [css for name, css in (("underline", "underline"), ("strike", "line-through"))
                  if attributes.get(name)]
    if decoration:
        styles.append("text-decoration:" + " ".join(decoration))
    if attributes.get("color"):
        styles.append(f"color:{attributes['color']}")
    if attributes.get("background"):
        styles.append(f"background:{attributes['background']}")
    if attributes.get("script"):
        styles.append(f"vertical-align:{attributes['script']}")
    html = escape(text, quote=False)
    if styles:
        html = f"<span style='{';'.join(styles)}'>{html}</span>"
    if attributes.get("link"):
        html = f'<a href="{escape(attributes["link"])}">{html}</a>'
    return html


# --- from OneNote's XML to our page --------------------------------------------------------


def _numbers(node, tag, *names):
    child = node.find(f"{ONE}{tag}")
    if child is None:
        return None
    return [float(child.get(name) or 0) / PT for name in names]


def parse_page_xml(title, root, read_ink, check=lambda: None):
    """read_ink turns a list of drawings (base64) into the helper's text for each,
    or None for those that can't be read."""
    page = onenote.OneNotePage(title)
    reader = _XmlReader(root, page)
    top_level = root.findall(f"{ONE}Image")
    onenote.read_html(reader.html(), page)
    for picture in page.pictures:
        node, picture.data = reader.images[int(picture.url.removeprefix("bin:"))]
        picture.background = node.get("backgroundImage") == "true"
        if node in top_level:
            picture.source = node.get("objectID")
    page.outlines = [
        (o.get("objectID"), not any(
            c.tag.removeprefix(ONE) in ("Table", "Image", "InkWord", "InsertedFile", "MediaFile")
            for c in o.iter()))
        for o in root.findall(f"{ONE}Outline")]

    check()
    nodes = [n for n in root.iter() if n.tag in (f"{ONE}InkDrawing", f"{ONE}InkWord")]
    filled = [n for n in nodes if (n.findtext(f"{ONE}Data") or "").strip()]
    texts = read_ink(["".join(n.findtext(f"{ONE}Data").split()) for n in filled]) if filled else []
    ink = {id(n): text for n, text in zip(filled, texts)}
    check()

    for node in root.iter(f"{ONE}InkDrawing"):
        _read_drawings(page, [node], _numbers(node, "Position", "x", "y"),
                       _numbers(node, "Size", "width", "height"), ink)
    # Writing that OneNote took for text lies inside text boxes. Its words share
    # one coordinate system, so they keep their arrangement.
    for outline in root.iter(f"{ONE}Outline"):
        words = list(outline.iter(f"{ONE}InkWord"))
        if words:
            _read_drawings(page, words, _numbers(outline, "Position", "x", "y"), None, ink)
    return page


def _read_drawings(page, nodes, position, size, ink):
    drawings = []
    for node in nodes:
        text = ink.get(id(node))
        if text is None:
            page.warn("some handwriting could not be read")
        elif text:
            header, *lines = text.splitlines()
            drawings.append((list(map(float, header.split())), lines, node.get("objectID")))
    if not drawings:
        return
    left = min(box[0] for box, _, _ in drawings)
    top = min(box[1] for box, _, _ in drawings)
    x, y = position or (left, top)
    scale = 1.0
    if size and drawings[0][0][2] > 1 and drawings[0][0][3] > 1:
        # A drawing that was resized in OneNote keeps its original points.
        ratios = size[0] / drawings[0][0][2], size[1] / drawings[0][0][3]
        average = (ratios[0] + ratios[1]) / 2
        if abs(average - 1) > 0.05 and 0.05 < average < 20:
            scale = average
    for _, lines, source in drawings:
        for line in lines:
            stroke = _read_stroke(line, x, y, left, top, scale)
            stroke.floating = size is None
            stroke.source = None if stroke.floating else source
            page.strokes.append(stroke)


def _read_stroke(line, x, y, left, top, scale):
    width, r, g, b, alpha, highlighter, even, *rest = map(float, line.split())
    points = [
        (x + (px - left) * scale, y + (py - top) * scale, None if even else force)
        for px, py, force in zip(rest[0::3], rest[1::3], rest[2::3])
    ]
    return onenote.InkStroke(points, width * scale, (int(r), int(g), int(b)),
                             1 - alpha / 255, bool(highlighter))


class _XmlReader:
    """Rewrites a page as the kind of HTML that onenote.read_html understands."""

    def __init__(self, root, page):
        self.root, self.page = root, page
        self.images = []  # (element, bytes)
        self.styles = {s.get("index"): s for s in root.iter(f"{ONE}QuickStyleDef")}
        self.tags = {t.get("index"): t for t in root.iter(f"{ONE}TagDef")}

    def html(self):
        out = []
        for node in self.root:
            if node.tag == f"{ONE}Image":
                out.append(self.image(node))
            elif node.tag == f"{ONE}Outline":
                x, y = _numbers(node, "Position", "x", "y") or (48, 120)
                width = (_numbers(node, "Size", "width") or [624])[0]
                out.append(f'<div style="position:absolute;left:{x:.1f}px;top:{y:.1f}px;'
                           f'width:{width:.1f}px">{self.children(node, 0)}</div>')
            elif node.tag in (f"{ONE}InsertedFile", f"{ONE}MediaFile"):
                self.attachment(node)
        return f"<body>{''.join(out)}</body>"

    def children(self, node, depth):
        group = node.find(f"{ONE}OEChildren")
        return "" if group is None else "".join(self.entry(oe, depth) for oe in group)

    def entry(self, oe, depth):
        style = self.styles.get(oe.get("quickStyleIndex"))
        css, tag = [], "p"
        if style is not None:
            if re.fullmatch(r"h[1-6]", style.get("name") or ""):
                tag = style.get("name")
            if style.get("fontSize"):
                css.append(f"font-size:{style.get('fontSize')}pt")
            if re.fullmatch(r"#[0-9A-Fa-f]{6}", style.get("fontColor") or ""):
                css.append(f"color:{style.get('fontColor')}")
        own = [oe.get("style")] + [t.get("style") for t in oe.findall(f"{ONE}T")[:1]]
        css += [s for s in own if s]
        css.append(f"margin-top:{oe.get('spaceBefore') or 0}pt")
        css.append(f"margin-bottom:{oe.get('spaceAfter') or 0}pt")
        if oe.get("alignment") in ("center", "right"):
            css.append(f"text-align:{oe.get('alignment')}")

        mark, kind, body, blocks = "", None, "", ""
        for part in oe:
            name = part.tag.removeprefix(ONE)
            if name == "T":
                body += part.text or ""
            elif name == "List":
                kind = "ol" if part.find(f"{ONE}Number") is not None else "ul"
            elif name == "Tag":
                definition = self.tags.get(part.get("index"))
                if definition is not None and definition.get("type") == "0":
                    state = ":completed" if part.get("completed") == "true" else ""
                    mark = f' data-tag="to-do{state}"'
            elif name == "Image":
                blocks += self.image(part)
            elif name == "Table":
                blocks += "<table>" + "".join(
                    "<tr>" + "".join(f"<td>{self.children(cell, 0)}</td>" for cell in row)
                    + "</tr>" for row in part.iter(f"{ONE}Row")) + "</table>"
            elif name in ("InsertedFile", "MediaFile"):
                body += self.attachment(part)
        html = ""
        if body or not blocks and oe.find(f".//{ONE}InkWord") is None:
            quoted = escape(";".join(css))
            if kind:
                html = f'<li style="{quoted}"{mark}>{body}</li>'
                for _ in range(depth + 1):
                    html = f"<{kind}>{html}</{kind}>"
            else:
                html = f'<{tag} style="{quoted}"{mark}>{body}</{tag}>'
        return html + blocks + self.children(oe, depth + 1)

    def image(self, node):
        data = node.findtext(f"{ONE}Data")
        if not data:
            self.page.warn("a picture could not be read and was left out")
            return ""
        self.images.append((node, base64.b64decode(data)))
        width, height = _numbers(node, "Size", "width", "height") or (0, 0)
        position = _numbers(node, "Position", "x", "y")
        style = "" if position is None else (
            f"position:absolute;left:{position[0]:.1f}px;top:{position[1]:.1f}px")
        return (f'<img src="bin:{len(self.images) - 1}" width="{width:.1f}" '
                f'height="{height:.1f}" style="{style}"/>')

    def attachment(self, node):
        name = node.get("preferredName") or "file"
        self.page.warn(f"attached file not converted: {name}")
        return escape(f"[attached file: {name}]")
