"""The direct connection to OneNote, tested with stand-ins for OneNote and WPF."""

import io
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from PIL import Image

from saber2onenote import desktop, jobs, onenote, saber
from test_saber2onenote import dumps, library, note_doc, page, point, stroke

ROOT = Path(__file__).parent.parent
ONE = desktop.ONE


@pytest.fixture(scope="session")
def helper(tmp_path_factory):
    if not shutil.which("mcs"):
        pytest.skip("needs the Mono C# compiler")
    target = tmp_path_factory.mktemp("helper") / "bridge.exe"
    subprocess.run(["mcs", "-langversion:5", "-define:FAKE", "-r:System.Xml.Linq.dll",
                    f"-out:{target}", str(ROOT / "saber2onenote/bridge.cs"),
                    str(ROOT / "tests/fake_onenote.cs")], check=True)
    return ["mono", str(target)]


@pytest.fixture
def client(helper, tmp_path, monkeypatch):
    store = tmp_path / "onenote.xml"
    store.write_text(
        f'<one:Notebooks xmlns:one="{desktop.NS}">'
        '<one:Notebook ID="n1" name="Folder" nickname="My Notebook">'
        '<one:Section ID="s1" name="Old"/><one:Section ID="s2" name="Secret" locked="true"/>'
        '<one:SectionGroup ID="g0" name="OneNote_RecycleBin" isRecycleBin="true">'
        '<one:Section ID="s3" name="Deleted"/></one:SectionGroup></one:Notebook></one:Notebooks>')
    monkeypatch.setenv("FAKE_ONENOTE", str(store))
    monkeypatch.setattr(jobs.graph, "CONFIG_DIR", tmp_path / "config")
    client = desktop.DesktopOneNote(desktop.Bridge(helper))
    client.store = store
    yield client
    client.close()


def test_there_and_back_through_onenote(client, tmp_path):
    root = library(tmp_path)
    marker = stroke([point(100, 300), point(400, 320)], ty="Highlighter", c=0x64FFEB3B,
                    s=50.0, pe=False)
    pen = stroke([point(100 + i * 9, 200 + i * 4, 0.3 + i / 50) for i in range(20)], sl=0.0)
    text = [{"insert": "Hello "}, {"insert": "bold", "attributes": {"bold": True}},
            {"insert": "\n"}, {"insert": "item"}, {"insert": "\n", "attributes": {"list": "bullet"}}]
    Path(root, "Maths/Mixed.sbn2").write_bytes(dumps(note_doc(page(s=[marker, pen], q=text))))
    sources = jobs.find_all([root])
    result = jobs.upload(client, sources, "my notebook")
    assert (result.done, result.failed) == (4, 0)
    assert [p for p, _ in client.sections("n1")] == [
        ("Old",), ("Saber", "Notes"), ("Saber", "Maths")]
    assert jobs.upload(client, sources, "My Notebook").skipped == 4

    notebook = client.notebooks()[0]
    out = tmp_path / "out"
    assert jobs.download(client, notebook, out, join_numbered=True).done == 3
    mixed = saber.find_notes(out / "My Notebook/Saber/Maths/Mixed.sba")[0].read()
    before, after = saber.find_notes(Path(root, "Maths/Mixed.sbn2"))[0].read().pages[0], mixed.pages[0]
    assert [s.tool for s in after.strokes] == ["Highlighter", "fountainPen"]
    for a, b in zip(before.strokes[1].points, after.strokes[1].points):
        assert b == pytest.approx(a, abs=0.06)
    assert after.strokes[1].size == pytest.approx(10, abs=0.1)
    plain = "".join(op["insert"] for op in after.text)
    assert plain.strip() == "Hello bold\nitem" and mixed.line_height == 40
    assert {"bold": True} in [op.get("attributes") for op in after.text]
    assert {"list": "bullet"} in [op.get("attributes") for op in after.text]
    algebra = saber.find_notes(out / "My Notebook/Saber/Maths/Algebra.sba")[0].read()
    assert [len(p.strokes) for p in algebra.pages] == [1, 1] and algebra.pages[0].images


def test_page_deleted_in_onenote_is_made_again(client, tmp_path):
    sources = jobs.find_all([library(tmp_path)])[:1]
    jobs.upload(client, sources, "My Notebook")
    section = dict(client.sections("n1"))[("Saber", "Notes")]
    client.bridge.call("delete", client.pages(section)[0]["id"])
    assert jobs.upload(client, sources, "My Notebook").done == 1


def test_rejected_page_leaves_nothing_behind(client, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_REJECT", "all")
    result = jobs.upload(client, jobs.find_all([library(tmp_path)]), "My Notebook")
    assert result.failed == 3 and not list(ET.parse(client.store).iter(f"{ONE}Page"))


def test_paper_becomes_the_background(client, tmp_path, monkeypatch):
    file = tmp_path / "Dark.sbn2"
    file.write_bytes(dumps(note_doc(page(s=[stroke()]), b=0xFF202020)))
    jobs.upload(client, jobs.find_all([file]), "My Notebook")
    (image,) = ET.parse(client.store).iter(f"{ONE}Image")
    assert image.get("backgroundImage") == "true"
    client.close()
    monkeypatch.setenv("FAKE_REJECT", "background")
    assert jobs.upload(client, jobs.find_all([file]), "My Notebook", force=True).done == 1


def test_unknown_notebook_and_broken_helper(client):
    with pytest.raises(desktop.DesktopError, match="My Notebook"):
        client.notebook("Nope")
    with pytest.raises(desktop.DesktopError, match="broke off"):
        desktop.Bridge([sys.executable, "-c", "pass"]).call("hierarchy", "", 2)


def test_reading_a_page_made_in_onenote():
    picture = io.BytesIO()
    Image.new("RGB", (4, 4)).save(picture, "PNG")
    data = desktop.base64.b64encode(picture.getvalue()).decode()
    root = ET.fromstring(f"""<one:Page xmlns:one="{desktop.NS}" ID="p">
      <one:TagDef index="0" type="0" symbol="3"/>
      <one:QuickStyleDef index="1" name="h1" fontColor="#1E4E79" fontSize="16.0"/>
      <one:Title><one:OE><one:T>T</one:T></one:OE></one:Title>
      <one:Outline><one:Position x="36.0" y="86.4" z="0"/><one:Size width="300" height="90"/>
        <one:OEChildren>
          <one:OE quickStyleIndex="1"><one:T><![CDATA[Head &amp; more]]></one:T></one:OE>
          <one:OE><one:Tag index="0" completed="true"/><one:T><![CDATA[done]]></one:T></one:OE>
          <one:OE><one:List><one:Bullet bullet="2"/></one:List><one:T><![CDATA[a]]></one:T>
            <one:OEChildren><one:OE><one:List><one:Number/></one:List>
              <one:T><![CDATA[<span style='font-weight:bold'>b</span>]]></one:T></one:OE>
            </one:OEChildren></one:OE>
          <one:OE><one:Image><one:Size width="75" height="75"/><one:Data>{data}</one:Data></one:Image></one:OE>
          <one:OE><one:InkWord><one:Data>word1</one:Data></one:InkWord></one:OE>
          <one:OE><one:InkWord><one:Data>word2</one:Data></one:InkWord></one:OE>
        </one:OEChildren></one:Outline>
      <one:InkDrawing><one:Position x="75" y="150"/><one:Size width="150" height="150"/>
        <one:Data>big</one:Data></one:InkDrawing></one:Page>""")
    ink = {"big": "10 20 100 100\n2 255 0 0 255 0 1 11 21 0.5 109 119 0.5\n",
           "word1": "0 0 10 10\n2 0 0 0 255 0 0 1 1 0.2 9 9 0.8\n",
           "word2": "30 40 10 10\n2 0 0 0 255 1 0 31 41 0.2 39 49 0.8\n"}
    result = desktop.parse_page_xml("T", root, lambda datas: [ink[d] for d in datas])
    lines = [("".join(t for t, _ in line.ops), line.block) for line in result.lines if line.ops]
    assert lines == [("Head & more", {"header": 1}), ("done", {"list": "checked"}),
                     ("a", {"list": "bullet"}), ("b", {"list": "ordered", "indent": 1})]
    assert result.pictures[0].width == pytest.approx(100) and result.pictures[0].data == picture.getvalue()
    big, one, two = result.strokes
    assert big.points[0][:2] == pytest.approx((102, 202)) and big.width == pytest.approx(4)  # it was enlarged twofold
    assert big.points[0][2] is None and big.color == (255, 0, 0)
    assert two.points[0][0] - one.points[0][0] == pytest.approx(30) and two.highlighter
    assert one.points[0][1] == pytest.approx(86.4 / 0.75 + 1)


def test_nearby_strokes_share_a_drawing():
    def at(x):
        return onenote.InkStroke([(x, 0, 0.5), (x + 5, 5, 0.5)], 2, (0, 0, 0))

    text = desktop._ink_text([at(0), at(50), at(300), at(306)])
    assert [line == "-" for line in text.splitlines()] == [False, False, True, False, False]


@pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")
def test_real_ink_format(tmp_path):
    """The real compiler and Microsoft's real ink classes, without OneNote."""
    helper = tmp_path / "bridge.exe"
    desktop.compile_helper(helper)
    bridge = desktop.Bridge([str(helper)])
    try:
        points = [(100 + i * 5, 200 + i * 3, 0.2 + i / 40) for i in range(20)]
        strokes = [onenote.InkStroke(points, 3, (10, 20, 30)),
                   onenote.InkStroke([(120, 210, None), (150, 230, None)], 20, (255, 247, 178),
                                     highlighter=True)]
        (line,) = bridge.call("ink", desktop._ink_text(strokes)).splitlines()
        x, y, width, height, data = line.split(" ")
        result = onenote.OneNotePage("t")
        node = ET.fromstring(f'<one:D xmlns:one="{desktop.NS}"><one:Data>{data}</one:Data></one:D>')
        desktop._read_drawings(result, [node], (float(x), float(y)), (float(width), float(height)),
                               {id(node): bridge.call("readink", data)[1:]})
        pen, marker = result.strokes
        for a, b in zip(points, pen.points):
            assert b == pytest.approx(a, abs=0.05)
        assert pen.color == (10, 20, 30) and pen.width == pytest.approx(3, abs=0.05)
        assert marker.highlighter and marker.points[0][2] is None
    finally:
        bridge.close()
