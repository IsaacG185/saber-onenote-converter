import io
import json
import re
import struct
import xml.etree.ElementTree as ET
import zipfile
from email import message_from_bytes
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread

import pytest
from PIL import Image

from saber2onenote import (
    bson, cli, graph, ink, onenote, pages, preview, richtext, saber, to_saber)

INK = "{http://www.w3.org/2003/InkML}"


dumps = bson.dumps


def point(x, y, p=0.5):
    return struct.pack("<3f", x, y, p)


def stroke(points=None, **extra):
    points = points or [point(100 + i * 10, 200 + i * 5) for i in range(20)]
    return {"p": points, "ty": "fountainPen", "c": 0xFF112233, "s": 10.0, "sp": False, **extra}


def note_doc(*page_list, **extra):
    return {"v": 19, "p": "", "l": 40, "z": list(page_list), **extra}


def page(**content):
    return {"w": 1000.0, "h": 1400.0, **content}


def png(size=(40, 20), color="red"):
    out = io.BytesIO()
    Image.new("RGB", size, color).save(out, "PNG")
    return out.getvalue()


def read(tmp_path, doc, assets=(), name="My note.sbn2"):
    file = tmp_path / name
    file.write_bytes(dumps(doc))
    for i, data in enumerate(assets):
        (tmp_path / f"{name}.{i}").write_bytes(data)
    return saber.find_notes(file)[0].read()


def convert(note, **options):
    return [p for _, p in pages.convert_note(note, pages.Options(**options))]


def traces(payload):
    root = ET.fromstring(payload.inkml.encode())
    return [
        [tuple(map(int, c.split())) for c in t.text.split(",")]
        for t in root.iter(f"{INK}trace")
    ]


# --- reading ---


def test_bson_round_trip():
    doc = {"a": 1, "b": 2.5, "c": "é", "d": [True, None, 0xFF000000], "e": b"\x00\x01"}
    assert bson.loads(dumps(doc)) == doc


@pytest.mark.parametrize("cut", [0, 3, 10, 40, -1])
def test_truncated_note_gives_clean_error(tmp_path, cut):
    file = tmp_path / "bad.sbn2"
    file.write_bytes(dumps(note_doc(page(s=[stroke()])))[:cut])
    with pytest.raises(saber.SaberError):
        saber.find_notes(file)[0].read()


def test_reads_oldest_json_format(tmp_path):
    file = tmp_path / "old.sbn"
    file.write_text(json.dumps(
        [{"i": 1, "ty": "Pen", "p": [{"x": 1, "y": 2, "p": 0.5}, {"x": 9, "y": 9}]}]))
    note = saber.find_notes(file)[0].read()
    assert [len(p.strokes) for p in note.pages] == [0, 1]
    assert note.pages[1].strokes[0].tool == "fountainPen"


def test_sba_and_exported_zip(tmp_path):
    sba = io.BytesIO()
    with zipfile.ZipFile(sba, "w") as z:
        z.writestr("main.sbn2", dumps(note_doc(page(
            i=[{"e": ".png", "a": 0, "x": 0.0, "y": 0.0, "w": 100.0, "h": 50.0}]))))
        z.writestr("main.sbn2.0", png())
    outer = tmp_path / "export.zip"
    with zipfile.ZipFile(outer, "w") as z:
        z.writestr("Maths/Week 1.sba", sba.getvalue())
    (source,) = saber.find_notes(outer)
    assert (source.name, source.folder) == ("Week 1", "Maths")
    assert source.read().pages[0].images[0].data == png()


def test_folder_scan_prefers_new_format_and_keeps_folders(tmp_path):
    (tmp_path / "Physics/Lab").mkdir(parents=True)
    data = dumps(note_doc(page(s=[stroke()])))
    (tmp_path / "Physics/Lab/a.sbn2").write_bytes(data)
    (tmp_path / "Physics/Lab/a.sbn2.0").write_bytes(b"asset")
    (tmp_path / "Physics/Lab/a.sbn").write_text("[]")
    (source,) = saber.find_notes(tmp_path)
    assert source.key == "Physics/Lab/a.sbn2" and source.folder == "Physics/Lab"


def test_missing_asset_is_a_warning(tmp_path):
    note = read(tmp_path, note_doc(page(s=[stroke()], i=[{"e": ".png", "a": 0}])))
    assert "missing" in note.warnings[0] and note.pages[0].strokes


# --- ink ---


def test_ink_position_and_scale(tmp_path):
    line = stroke([point(0, 0), point(500, 700), point(1000, 1400)], sl=0.0, ty="ShapePen")
    (payload,) = convert(read(tmp_path, note_doc(page(s=[line]))))
    (trace,) = traces(payload)
    assert trace[0][:2] == (1270, 3175)
    assert trace[-1][:2] == (1270 + 21000, 3175 + 29400)
    assert payload.title == "My note"


@pytest.mark.parametrize("w,h", [(3000.0, 400.0), (300.0, 9000.0), (1000.0, 1400.0)])
def test_whole_page_fits_the_coordinate_range(tmp_path, w, h):
    s = stroke([point(0, 0), point(w / 2, h / 2), point(w, h)], sl=0.0)
    note = read(tmp_path, note_doc({"w": w, "h": h, "s": [s]}))
    (payload,) = convert(note)
    assert not payload.warnings
    assert all(0 <= c <= ink.MAX_COORD for t in traces(payload) for p in t for c in p)


def test_pressure_width_matches_saber():
    s = saber.Stroke("fountainPen", saber.BLACK, [(i, 0, 0.9) for i in range(5)],
                     size=10, thinning=0.5, simulate_pressure=False)
    force = ink.centerline(s)[2][2]
    assert ink.width_factor(force) == pytest.approx(1 - 2 * 0.5 * (0.5 - 0.9))
    assert ink.width_factor(ink.centerline(s, False)[2][2]) == pytest.approx(1)


def test_shapes_dots_and_nonfinite_points(tmp_path):
    nan = float("nan")
    note = read(tmp_path, note_doc(page(s=[
        {"shape": "circle", "cx": 500.0, "cy": 500.0, "r": 100.0},
        {"shape": "rect", "rl": 10.0, "rt": 10.0, "rw": 50.0, "rh": 20.0},
        stroke([point(5, 5)]),
        stroke([point(5, 5), point(nan, 7), point(50, 50)]),
        stroke([point(nan, nan)]),
    ])))
    (payload,) = convert(note)
    lengths = sorted(len(t) for t in traces(payload))
    assert payload.strokes == 4 and lengths == [2, 2, 5, 73]


def test_highlighter_goes_below_ink(tmp_path):
    marker = stroke(ty="Highlighter", c=0x64FFEB3B, s=50.0)
    (payload,) = convert(read(tmp_path, note_doc(page(s=[stroke(), marker]))))
    root = ET.fromstring(payload.inkml.encode())
    first = next(root.iter(f"{INK}trace")).get("brushRef")
    brush = next(b for b in root.iter(f"{INK}brush")
                 if "#" + b.get("{http://www.w3.org/XML/1998/namespace}id") == first)
    values = {p.get("name"): p.get("value") for p in brush}
    assert values["rasterOp"] == "maskPen" and values["color"] == "#FFF7B2"


def test_simplify_long_stroke_does_not_recurse():
    points = [(i, i % 2 * 100, 0) for i in range(5000)]
    assert len(ink._simplify(points, 1)) == 5000


# --- pages ---


def test_blank_pages_skipped_and_numbers_kept(tmp_path):
    note = read(tmp_path, note_doc(
        page(s=[stroke()]), page(q=[{"insert": "\n"}]), page(s=[stroke()]), page()))
    assert [p.title for p in convert(note)] == ["My note (1)", "My note (3)"]


def test_many_images_are_merged(tmp_path):
    items = [{"e": ".png", "a": i, "x": i * 100.0, "y": 0.0, "w": 80.0, "h": 40.0}
             for i in range(6)]
    note = read(tmp_path, note_doc(page(i=items)), [png()] * 6)
    (payload,) = convert(note)
    assert len(payload.parts) == 1 and "merged" in payload.warnings[0]


def test_corrupt_image_does_not_lose_the_page(tmp_path):
    item = {"e": ".png", "a": 0, "x": 0.0, "y": 0.0, "w": 80.0, "h": 40.0}
    note = read(tmp_path, note_doc(page(i=[item], s=[stroke()])), [b"nope"])
    (payload,) = convert(note)
    assert payload.strokes == 1 and not payload.parts and payload.warnings


def test_pdf_background(tmp_path):
    out = io.BytesIO()
    Image.new("RGB", (300, 420), "blue").save(out, "PDF")
    item = {"e": ".pdf", "a": 0, "pdfi": 0, "nw": 300.0, "nh": 420.0}
    note = read(tmp_path, note_doc(page(b=item, s=[stroke()])), [out.getvalue()])
    (payload,) = convert(note)
    assert "left:48px;top:120px;width:794px;height:1111px" in payload.html


def test_coloured_paper(tmp_path):
    note = read(tmp_path, note_doc(page(s=[stroke()]), b=0xFF202020, p="grid"))
    assert len(convert(note)[0].parts) == 1
    assert "coloured paper" in convert(note, paper="never")[0].warnings[0]


def test_huge_page_is_simplified_or_refused(tmp_path):
    import random

    rng = random.Random(1)
    wobble = [stroke([point(rng.random() * 1000, rng.random() * 1400) for _ in range(3000)])
              for _ in range(120)]
    results = convert(read(tmp_path, note_doc(page(s=wobble))))
    assert isinstance(results[0], pages.PageTooLarge)
    smooth = [stroke([point(x / 5, 100 + i + x / 9000) for x in range(4500)]) for i in range(80)]
    (payload,) = convert(read(tmp_path, note_doc(page(s=smooth))))
    assert payload.size < pages.MAX_REQUEST and "simplified" in payload.warnings[0]


@pytest.mark.parametrize("pattern", ["", "college", "college-rtl", "lined", "grid", "dots",
                                     "staffs", "tablature", "cornell"])
def test_paper_patterns_draw(tmp_path, pattern):
    note = read(tmp_path, note_doc(page(s=[stroke()]), p=pattern))
    assert len(convert(note, paper="always")[0].parts) == (1 if pattern else 0)


# --- text ---


def test_text_is_escaped_and_well_formed():
    html = richtext.delta_to_html([
        {"insert": "<script>&", "attributes": {"bold": True}},
        {"insert": "x", "attributes": {"link": "javascript:alert(1)"}},
        {"insert": "\n", "attributes": {"header": 1}},
        {"insert": "one"}, {"insert": "\n", "attributes": {"list": "bullet"}},
        {"insert": "two"}, {"insert": "\n", "attributes": {"list": "bullet", "indent": 2}},
        {"insert": "three"}, {"insert": "\n", "attributes": {"list": "ordered"}},
        {"insert": "end\n"},
    ], 32)
    ET.fromstring(f"<div>{html}</div>")
    assert "<script" not in html and "javascript" not in html
    assert html.count("<li") == 4 and html.count("<ol") == 1


# --- upload, against a pretend OneNote ---


class FakeOneNote(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, body, headers=()):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        for k, v in headers:
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        state, path = self.server.state, self.path.split("?")[0]
        if state["expire_downloads"] and path.endswith("/content"):
            return self.reply(401, {"error": {"code": "InvalidAuthenticationToken"}})
        if path.endswith("/content"):
            number = int(re.search(r"/page(\d+)/", path).group(1))
            parts = state["pages"][number - 1]["parts"]
            base = f"http://127.0.0.1:{self.server.server_port}/onenote/resources/{number}/"
            html = parts["Presentation"].replace(b"name:", base.encode())
            body = b"--XX\r\nContent-Type: text/html; charset=utf-8\r\n\r\n" + html
            if "presentation-onenote-inkml" in parts:
                body += (b"\r\n--XX\r\nContent-Type: application/inkml+xml\r\n\r\n"
                         + parts["presentation-onenote-inkml"])
            return self.reply(200, body + b"\r\n--XX--\r\n",
                              [("Content-Type", 'multipart/mixed; boundary="XX"')])
        resource = re.search(r"/resources/(\d+)/(\w+)$", path)
        if resource:
            return self.reply(
                200, state["pages"][int(resource.group(1)) - 1]["parts"][resource.group(2)])
        if path.endswith("/pages"):
            section = path.split("/")[-2]
            return self.reply(200, {"value": [
                {"id": f"page{i}", "lastModifiedDateTime": state["modified"],
                 "title": re.search(rb"<title>(.*?)</title>", p["parts"]["Presentation"])
                 .group(1).decode()}
                for i, p in enumerate(state["pages"], 1) if f"/{section}/" in p["path"]]})
        kind = path.rsplit("/", 1)[1]
        self.reply(200, {"value": state.get(kind, [])})

    def do_POST(self):
        state = self.server.state
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if state["throttle"]:
            state["throttle"] -= 1
            return self.reply(429, {}, [("Retry-After", "7")])
        if state["expire_after"] == len(state["pages"]):
            return self.reply(401, {"error": {"code": "InvalidAuthenticationToken"}})
        if self.path.endswith("/pages"):
            message = message_from_bytes(
                f"Content-Type: {self.headers['Content-Type']}\r\n\r\n".encode() + body)
            parts = {p.get_param("name", header="content-disposition"): p.get_payload(decode=True)
                     for p in message.get_payload()}
            state["pages"].append({"path": self.path, "parts": parts})
            return self.reply(201, {"id": f"page{len(state['pages'])}"})
        kind = self.path.rsplit("/", 1)[1]
        item = {"id": f"{kind}{len(state[kind])}", **json.loads(body)}
        state[kind].append(item)
        self.reply(201, item)


@pytest.fixture
def server(monkeypatch, tmp_path):
    http = HTTPServer(("127.0.0.1", 0), FakeOneNote)
    http.state = {"notebooks": [], "sections": [], "pages": [], "throttle": 0,
                    "modified": "2026-01-01", "expire_downloads": False,
                    "expire_after": -1}
    Thread(target=http.serve_forever, daemon=True).start()
    waits = []
    original = graph.OneNote.__init__
    monkeypatch.setattr(graph.OneNote, "__init__",
                        lambda self, token, **_: original(self, token, sleep=waits.append))
    monkeypatch.setattr(graph, "API", f"http://127.0.0.1:{http.server_port}/onenote")
    monkeypatch.setattr(graph, "CONFIG_DIR", tmp_path / "config")
    monkeypatch.setattr("getpass.getpass", lambda prompt: "Bearer secret")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    http.state["waits"] = waits
    yield http.state
    http.shutdown()


def library(tmp_path):
    root = tmp_path / "Saber"
    (root / "Maths").mkdir(parents=True)
    image = {"e": ".png", "a": 0, "x": 0.0, "y": 0.0, "w": 80.0, "h": 40.0}
    (root / "Maths/Algebra.sbn2").write_bytes(
        dumps(note_doc(page(s=[stroke()], i=[image]), page(s=[stroke()]))))
    (root / "Maths/Algebra.sbn2.0").write_bytes(png())
    (root / "Loose.sbn2").write_bytes(dumps(note_doc(page(s=[stroke()]))))
    return str(root)


def test_upload_resume_and_change(tmp_path, server, capsys):
    root = library(tmp_path)
    server["throttle"] = 1
    args = ["upload", root, "--paste-token"]
    assert cli.main([*args, "--verify"]) == 0
    assert server["waits"][0] == 7
    assert [s["displayName"] for s in server["sections"]] == ["Notes", "Maths"]
    assert len(server["pages"]) == 3
    parts = server["pages"][1]["parts"]
    assert set(parts) == {"Presentation", "presentation-onenote-inkml", "image0"}
    assert re.search(rb'src="name:image0"', parts["Presentation"])
    out = capsys.readouterr().out
    assert "reports 1 of 1 strokes" in out and "secret" not in out

    assert cli.main(args) == 0
    assert len(server["pages"]) == 3 and len(server["notebooks"]) == 1

    (tmp_path / "Saber/Loose.sbn2").write_bytes(dumps(note_doc(page(s=[stroke(), stroke()]))))
    assert cli.main(args) == 0
    assert len(server["pages"]) == 4


def test_expired_sign_in_can_be_resumed(tmp_path, server, capsys):
    root = library(tmp_path)
    server["expire_after"] = 1
    assert cli.main(["upload", root, "--paste-token"]) == 1
    assert "finished work is skipped" in capsys.readouterr().err
    server["expire_after"] = -1
    assert cli.main(["upload", root, "--paste-token"]) == 0
    assert len(server["pages"]) == 3


def test_one_bad_note_does_not_stop_the_rest(tmp_path, capsys):
    root = library(tmp_path)
    (tmp_path / "Saber/Broken.sbn2").write_bytes(b"garbage")
    out = tmp_path / "out"
    assert cli.main(["preview", root, "-o", str(out)]) == 1
    assert (out / "Maths/Algebra.sbn2.html").exists() and (out / "Loose.sbn2.html").exists()
    assert "Broken.sbn2\n  FAILED" in capsys.readouterr().out


def test_names_are_cleaned_for_onenote():
    assert graph.clean_name('a/b:c?"d"') == "a-b-c--d-"
    assert graph.clean_name("  ") == "Untitled" and len(graph.clean_name("x" * 90)) == 50


def test_preview_draws_the_payload(tmp_path):
    (payload,) = convert(read(tmp_path, note_doc(page(s=[stroke()], q=[{"insert": "Hi\n"}]))))
    html = preview.render_html("n", [payload])
    assert "<path" in html and "Hi" in html


# --- OneNote to Saber ---


def reply(html="<html><body></body></html>", *inks):
    body = f"--b\r\nContent-Type: text/html\r\n\r\n{html}\r\n"
    if inks:
        body += f"--b\r\nContent-Type: application/inkml+xml\r\n\r\n{''.join(inks)}\r\n"
    return (body + "--b--").encode(), "multipart/mixed; boundary=b"


def inkml(trace, brush="", channels='<channel name="X"/><channel name="Y"/>'
          '<channel name="F" max="32767"/>'):
    return (
        '<?xml version="1.0"?><ink xmlns="http://www.w3.org/2003/InkML"><definitions>'
        f'<context xml:id="c"><inkSource><traceFormat>{channels}</traceFormat></inkSource>'
        f'</context><brush xml:id="b">{brush}</brush></definitions>'
        f'<traceGroup><traceGroup><trace contextRef="#c" brushRef="#b">{trace}</trace>'
        "</traceGroup></traceGroup></ink>"
    )


def back(page):
    """Write a page the way the tool does, then read it with the Saber reader."""
    note = to_saber.build_note([page])
    raw = bson.dumps(note.document)
    return note, saber.parse_note(raw, True, lambda i: note.assets[i])


def test_ink_survives_the_trip_there_and_back(tmp_path):
    marker = stroke([point(100, 300), point(400, 320)], ty="Highlighter", c=0x64FFEB3B,
                    s=50.0, pe=False)
    pen = stroke([point(100 + i * 9, 200 + i * 4, 0.3 + i / 50) for i in range(20)], sl=0.0)
    original = read(tmp_path, note_doc(page(s=[marker, pen])))
    (payload,) = convert(original)
    _, result = back(onenote.parse_page("t", *reply(payload.html, payload.inkml)))
    a, b = original.pages[0].strokes, result.pages[0].strokes
    assert [s.tool for s in b] == ["Highlighter", "fountainPen"]
    for channel in (16, 8, 0):
        assert abs((a[0].color >> channel & 255) - (b[0].color >> channel & 255)) <= 2
    assert b[0].color >> 24 == 100 and b[1].color == a[1].color
    assert b[1].size == pytest.approx(10, abs=0.05)
    for before, after in zip(a[1].points, b[1].points):
        assert after == pytest.approx(before, abs=0.05)


def test_ink_units_resolution_order_and_deltas():
    channels = ('<channel name="F" max="1000"/><channel name="X" units="cm"/>'
                '<channel name="Y" units="cm"/>')
    (s,) = onenote.parse_ink(inkml("500 2.54 5.08, 1000 5.08 5.08", channels=channels))
    assert s.points[0] == pytest.approx((96, 192, 0.5))
    channels = ('<channel name="X" units="cm"/><channel name="Y" units="cm"/>'
                '<channelProperty channel="X" name="resolution" value="1000" units="1/cm"/>'
                '<channelProperty channel="Y" name="resolution" value="1000" units="1/cm"/>')
    (s,) = onenote.parse_ink(inkml("2540 2540, '2540 '0, 2540 0", channels=channels))
    assert [round(p[0]) for p in s.points] == [96, 192, 288] and s.points[0][2] is None


def test_several_ink_documents_and_broken_ones():
    good = inkml("2000 5000 100, 3000 5000 100")
    page_ = onenote.parse_page("t", *reply("<html><body/></html>", good, good))
    assert len(page_.strokes) == 2
    page_ = onenote.parse_page("t", *reply("<html><body/></html>", good, "<ink><a></ink>"))
    assert len(page_.strokes) == 1 and "could not be read" in page_.warnings[0]


def test_ink_that_onenote_withholds_is_reported():
    html = "<html><body><!-- InkNode is not supported --></body></html>"
    page_ = onenote.parse_page("t", *reply(html))
    assert page_.is_empty and "ink as drawing" in page_.warnings[0]
    assert not onenote.parse_page("t", *reply(html, inkml("1 1 1, 2 2 2"))).warnings


def test_long_page_is_cut_between_lines_without_losing_ink():
    lines = [inkml(f"2000 {4000 + i * 1500} 9000, 9000 {4000 + i * 1500} 9000")
             for i in range(60)]
    margin = inkml("1500 4000 9000, 1500 92500 9000")
    note, result = back(onenote.parse_page("t", *reply("<html><body/></html>", *lines, margin)))
    assert len(result.pages) == 4
    strokes = [s for p in result.pages for s in p.strokes]
    assert len(strokes) == 60 + 4
    for p in result.pages:
        assert all(-0.1 <= y <= p.height * 1.02 for s in p.strokes for _, y, _ in s.points)
    down = [s.points for s in strokes if s.points[0][0] == s.points[-1][0]]
    assert sum(p[-1][1] - p[0][1] for p in down) == pytest.approx(88500 / 21, abs=1)


def test_wide_and_empty_stretches():
    page_ = onenote.parse_page("t", *reply(
        "<html><body/></html>", inkml("2000 4000 1, 60000 4000 1"),
        inkml("2000 900000 1, 3000 900000 1")))
    _, result = back(page_)
    assert len(result.pages) == 2 and result.pages[0].width > 2700


def test_square_corners_are_kept():
    (s,) = onenote.parse_ink(inkml("2000 4000 1, 9000 4000 1, 9000 9000 1, 2000 9000 1"))
    page_ = onenote.OneNotePage("t", strokes=[s])
    _, result = back(page_)
    assert len(result.pages[0].strokes[0].points) == 8


def test_typed_text():
    html = """<html><head><title>no</title></head><body style="font-size:11pt">
      <div style="position:absolute;left:48px;top:120px;width:624px">
        <h1 style="font-size:16pt">Moon</h1>
        <p>Plain <span style="font-weight:bold">bold &amp; <i>both</i></span></p>
        <br />
        <ol><li>One<ul><li>Inner</li></ul></li></ol>
        <p data-tag="to-do:completed">Done</p><p data-tag="to-do">Open</p>
        <table><tr><td><p>a</p></td><td>b</td></tr><tr><td>c</td><td></td></tr></table>
        <object data-attachment="x.pdf" data="u"></object>
        <p><a href="https://example.com">link</a> <a href="javascript:x">bad</a></p>
      </div></body></html>"""
    note, _ = back(onenote.parse_page("t", *reply(html)))
    delta = note.document["z"][0]["q"]
    text = "".join(op["insert"] for op in delta)
    assert text.strip() == ("Moon\nPlain bold & both\n\nOne\nInner\nDone\nOpen\na | b\nc |\n"
                            "[attached file: x.pdf]\nlink bad")
    assert text.endswith("\n") and all(op["insert"] for op in delta)
    attributes = [op.get("attributes", {}) for op in delta]
    assert {"header": 1} in attributes and {"bold": True, "italic": True} in attributes
    assert {"list": "bullet", "indent": 1} in attributes
    assert {"list": "checked"} in attributes and {"list": "unchecked"} in attributes
    assert [a["link"] for a in attributes if "link" in a] == ["https://example.com"]
    assert len(note.warnings) == 2


def test_tall_picture_is_cut_and_unusual_formats_are_converted():
    out = io.BytesIO()
    Image.new("RGB", (100, 500), "green").save(out, "TIFF")
    picture = onenote.Picture("u", 48, 120, 700, 3500, out.getvalue())
    bad = onenote.Picture("u", 48, 120, 10, 10, b"junk")
    note, result = back(onenote.OneNotePage("t", pictures=[picture, bad]))
    heights = [i.height for p in result.pages for i in p.images]
    assert len(heights) == 4 and sum(heights) == pytest.approx(3500 * to_saber.UNITS)
    assert all(Image.open(io.BytesIO(a)).format in ("PNG", "JPEG") for a in note.assets)
    assert "left out" in note.warnings[0]


def test_field_types_are_what_saber_expects():
    """Saber's loader crashes on an int where it wants a double, and vice versa."""
    out = io.BytesIO()
    Image.new("RGB", (10, 10)).save(out, "PNG")
    page_ = onenote.parse_page("t", *reply("<body><p>x</p></body>", inkml("2000 4000 1, 9000 4000 1")))
    page_.pictures = [onenote.Picture("u", 48, 120, 100, 100, out.getvalue())]
    note = to_saber.build_note([page_])
    doc = bson.loads(note_bytes := bson.dumps(note.document))
    assert bson.loads(note_bytes) == doc
    assert [type(doc[k]) for k in ("v", "ni", "l", "lt", "c", "p")] == [int] * 5 + [str]
    first = doc["z"][0]
    assert all(type(first[k]) is float for k in "wh")
    assert all(type(first["i"][0][k]) is float for k in "x y w h sw sh nw nh".split())
    assert all(type(first["i"][0][k]) is int for k in "id a i f".split())
    s = first["s"][0]
    assert type(s["s"]) is type(s["sl"]) is float and type(s["c"]) is int
    assert type(s["pe"]) is type(s["sp"]) is bool
    assert {len(p) for p in s["p"]} == {12}


def test_download_round_trip_and_resume(tmp_path, server, capsys):
    assert cli.main(["upload", library(tmp_path), "--paste-token"]) == 0
    out = tmp_path / "out"
    args = ["download", "--paste-token", "--notebook", "saber", "-o", str(out)]
    assert cli.main([*args, "--join-numbered"]) == 0
    assert sorted(p.relative_to(out).as_posix() for p in out.rglob("*.sba")) == [
        "Saber/Maths/Algebra.sba", "Saber/Notes/Loose.sba"]
    note = saber.find_notes(out / "Saber/Maths/Algebra.sba")[0].read()
    assert [len(p.strokes) for p in note.pages] == [1, 1] and len(note.pages[0].images) == 1

    capsys.readouterr()
    assert cli.main([*args, "--join-numbered"]) == 0
    assert "0 note(s) saved" in capsys.readouterr().out
    server["modified"] = "2026-02-02"
    assert cli.main([*args, "--join-numbered"]) == 0
    assert (out / "Saber/Maths/Algebra (2).sba").exists()


def test_download_loose_files_with_assets(tmp_path, server):
    assert cli.main(["upload", library(tmp_path), "--paste-token"]) == 0
    out = tmp_path / "out"
    assert cli.main(["download", "--paste-token", "--notebook", "Saber", "--section", "Maths",
                     "--page", "Algebra (1)", "--loose", "-o", str(out)]) == 0
    (source,) = saber.find_notes(out)
    assert source.name == "Algebra (1)" and source.read().pages[0].images
    assert not list(out.rglob("*.sba"))


def test_download_errors(tmp_path, server, capsys):
    assert cli.main(["upload", library(tmp_path), "--paste-token"]) == 0
    base = ["download", "--paste-token", "-o", str(tmp_path / "out")]
    assert cli.main(base) == 0
    assert "  Saber" in capsys.readouterr().out
    assert cli.main([*base, "--notebook", "Nope"]) == 1
    assert cli.main([*base, "--notebook", "Saber", "--section", "Nope"]) == 1
    server["expire_downloads"] = True
    assert cli.main([*base, "--notebook", "Saber"]) == 1
    assert "finished work is skipped" in capsys.readouterr().err


def test_sign_in_is_never_sent_elsewhere():
    client = graph.OneNote(lambda: pytest.fail("token was used"))
    for url in ("https://evil.example/onenote/x", "http://graph.microsoft.com/v1.0/x", "file:///x"):
        with pytest.raises(graph.GraphError):
            client.resource(url)


def test_safe_filenames():
    assert to_saber.safe_filename('a/b: "c"?') == "a-b- -c--"
    assert to_saber.safe_filename("..") == "Untitled" and to_saber.safe_filename("CON") == "_CON"
