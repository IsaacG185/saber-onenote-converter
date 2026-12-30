"""Two-way sync between a folder of Saber notes and the pretend OneNote."""

import os
import shutil
import xml.etree.ElementTree as ET

import pytest

from saber2onenote import bson, desktop, ink, jobs, onenote, saber, sync
from test_desktop import client, helper  # noqa: F401
from test_saber2onenote import dumps, note_doc, page, png, point, stroke

ONE = desktop.ONE


def line(y, n=20, **extra):
    return stroke([point(100 + i * 10, y + i, 0.5) for i in range(n)], sl=0.0, **extra)


class World:
    def __init__(self, client, folder):  # noqa: F811
        self.client, self.folder = client, folder
        self.said = []

    def write(self, key, *pages, **extra):
        path = self.folder / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(dumps(note_doc(*pages, **extra)))
        self.age(path)

    def age(self, path):
        os.utime(path, (path.stat().st_atime, path.stat().st_mtime - 1000 + len(self.said) % 7))

    def doc(self, key):
        return bson.loads((self.folder / key).read_bytes())

    def edit(self, key, change):
        doc = self.doc(key)
        change(doc)
        (self.folder / key).write_bytes(bson.dumps(doc))

    def sync(self):
        reporter = jobs.Reporter()
        reporter.say = self.said.append
        self.last = sync.Sync(self.client, self.folder, "My Notebook", reporter, settle=0)
        report = self.last.run()
        assert not report.failed, self.said
        return report

    def quiet(self):
        """Nothing is left to do."""
        report = self.sync()
        assert report.changes == 0 and not report.questions, self.said[-3:]

    def ids(self):
        return {p["title"]: p["id"] for p in self.client.tree(self.last.group)[1]}

    def page(self, title):
        return self.client.read_page("", self.ids()[title])

    def ink(self, title):
        return sorted(round(s.points[0][1]) for s in self.page(title).strokes)

    def saber_ink(self, key, index=0):
        note = saber.find_notes(self.folder / key)[0].read()
        return sorted(round(ink.centerline(s)[0][1]) for s in note.pages[index].strokes)

    def draw(self, title, y, **extra):
        points = [(200 + i, y + i / 2, 0.6) for i in range(30)]
        self.client.change_page(
            self.ids()[title], add=[onenote.InkStroke(points, 3, (0, 0, 200), **extra)])


@pytest.fixture
def world(client, tmp_path):  # noqa: F811
    folder = tmp_path / "Saber"
    folder.mkdir()
    return World(client, folder)


def test_everything_goes_across_and_then_it_is_quiet(world):
    image = {"e": ".png", "a": 0, "x": 300.0, "y": 900.0, "w": 80.0, "h": 40.0}
    text = [{"insert": "Hi "}, {"insert": "you", "attributes": {"bold": True}}, {"insert": "\n"}]
    world.write("Physics/Lectures/One.sbn2", page(s=[line(200), line(400)], i=[image], q=text),
                page(s=[line(300)]), page())
    (world.folder / "Physics/Lectures/One.sbn2.0").write_bytes(png())
    world.write("Loose.sbn2", page(s=[line(100)]))
    assert world.sync().to_onenote == 2
    assert sorted(world.ids()) == ["Loose", "One (1)", "One (2)"]
    assert {n for n, _ in world.last.client.tree(world.last.group)[0].values()} == {
        ("Notes",), ("Physics", "Lectures")}
    world.quiet()
    world.quiet()


def test_both_sides_are_combined(world):
    world.write("A.sbn2", page(s=[line(200), line(400)]), p="grid")
    world.sync()
    world.draw("A", 700)
    world.edit("A.sbn2", lambda d: d["z"][0]["s"].append(line(900)))
    assert world.sync().merged == 1
    assert len(world.ink("A")) == len(world.saber_ink("A.sbn2")) == 4
    assert world.doc("A.sbn2")["p"] == "grid"  # everything else stays as it was
    assert (world.folder / "A.sbn2.p").read_bytes().startswith(b"\x89PNG")
    assert list((jobs.graph.CONFIG_DIR / "backups").rglob("A.sbn2"))
    world.quiet()


def test_erasing_works_in_both_directions(world):
    world.write("A.sbn2", page(s=[line(200), line(210), line(400), line(600)]))
    world.sync()
    before = world.ink("A")
    world.edit("A.sbn2", lambda d: d["z"][0]["s"].pop(1))  # shares a drawing with the first
    world.sync()
    assert world.ink("A") == [before[0], *before[2:]]
    world.quiet()
    last = world.page("A").strokes[-1]
    world.client.change_page(world.ids()["A"], delete=[last.source])
    world.sync()
    assert world.saber_ink("A.sbn2") == [200, 400]
    world.quiet()


def test_moving_a_stroke(world):
    world.write("A.sbn2", page(s=[line(200), line(400)]))
    world.sync()
    world.edit("A.sbn2", lambda d: d["z"][0]["s"].__setitem__(0, line(700)))
    world.sync()
    assert len(world.ink("A")) == 2 and world.saber_ink("A.sbn2") == [400, 700]
    world.quiet()


def test_note_that_was_open_in_saber_is_not_taken_for_erased(world):
    world.write("A.sbn2", page(s=[line(200)]))
    world.sync()
    opened = world.doc("A.sbn2")
    world.draw("A", 700)
    world.draw("A", 800)
    world.sync()
    assert len(world.saber_ink("A.sbn2")) == 3
    # Saber still has the old version open, and saves it with one more stroke.
    opened["z"][0]["s"].append(line(1000))
    (world.folder / "A.sbn2").write_bytes(bson.dumps(opened))
    world.sync()
    assert len(world.saber_ink("A.sbn2")) == len(world.ink("A")) == 4
    world.quiet()
    # Erasing them for real works.
    world.edit("A.sbn2", lambda d: d["z"][0].update(s=d["z"][0]["s"][:2]))
    world.sync()
    assert len(world.ink("A")) == 2
    world.quiet()


def test_page_made_in_onenote_becomes_a_note(world):
    world.write("Physics/A.sbn2", page(s=[line(200)]))
    world.sync()
    section = next(iter(world.client.tree(world.last.group)[0]))
    page_id = world.client.bridge.call("newpage", section)
    ink_ = [onenote.InkStroke([(60, 100 + y, 0.5), (900, 100 + y, 0.5)], 3, (0, 0, 0))
            for y in (0, 500, 3000)]
    lines = [onenote.TextLine([("Typed", {"bold": True})], {}, 48, 300, 18, 0)]
    world.client.change_page(page_id, add=ink_, lines=lines, title="From OneNote")
    assert world.sync().to_saber == 1
    note = saber.find_notes(world.folder / "Physics/From OneNote.sbn2")[0].read()
    assert len(note.pages) == 1 and note.pages[0].height > 3000 and note.pages[0].width > 1000
    assert "Typed" in "".join(op["insert"] for op in note.pages[0].text)
    world.quiet()
    world.edit("Physics/From OneNote.sbn2", lambda d: d["z"][0]["s"].append(line(600)))
    world.sync()
    assert len(world.ink("From OneNote")) == 4
    world.quiet()


def test_typed_text(world):
    world.write("A.sbn2", page(s=[line(900)], q=[{"insert": "one\ntwo\n"}]))
    world.sync()
    world.edit("A.sbn2", lambda d: d["z"][0].update(q=[{"insert": "one\ntwo\nthree\n"}]))
    world.sync()
    def typed():
        return ["".join(t for t, _ in x.ops) for x in world.page("A").lines if x.ops]
    assert typed() == ["one", "two", "three"]
    world.quiet()
    world.client.change_page(world.ids()["A"], lines=[
        onenote.TextLine([("from onenote", {})], {}, 48, 900, 40, 0)])
    world.edit("A.sbn2", lambda d: d["z"][0].update(q=[{"insert": "one\ntwo\nthree\nfour\n"}]))
    world.sync()
    text = "".join(op["insert"] for op in world.doc("A.sbn2")["z"][0]["q"])
    assert text.split() == ["one", "two", "three", "four", "from", "onenote"]
    assert [t for t in typed()] == ["one", "two", "three", "four", "from onenote"]
    world.quiet()


def test_pictures(world):
    world.write("A.sbn2", page(s=[line(200)]))
    world.sync()
    world.client.change_page(world.ids()["A"], pictures=[
        onenote.Picture("", 300, 500, 100, 50, png())])
    world.sync()
    (item,) = world.doc("A.sbn2")["z"][0]["i"]
    assert (world.folder / f"A.sbn2.{item['a']}").read_bytes() == png()
    world.quiet()
    world.edit("A.sbn2", lambda d: d["z"][0]["i"].append({**item, "x": 10.0, "y": 1000.0}))
    world.sync()
    assert len(world.page("A").pictures) == 2
    world.quiet()
    world.edit("A.sbn2", lambda d: d["z"][0]["i"].pop(0))
    world.sync()
    assert len(world.page("A").pictures) == 1
    world.quiet()
    world.client.change_page(world.ids()["A"], delete=[world.page("A").pictures[0].source])
    world.sync()
    assert not world.doc("A.sbn2")["z"][0]["i"]
    world.quiet()


def test_page_inserted_before_others(world):
    world.write("A.sbn2", page(s=[line(200), line(300)]), page(s=[line(500), line(700)]))
    world.sync()
    ids = world.ids()
    world.edit("A.sbn2", lambda d: d["z"].insert(0, page(s=[line(1100)])))
    world.sync()
    after = world.ids()
    assert after["A (2)"] == ids["A (1)"] and after["A (3)"] == ids["A (2)"] and len(after) == 3
    assert len(world.client.read_page("", ids["A (1)"]).strokes) == 2
    world.quiet()


def test_renamed_note_keeps_its_page(world):
    world.write("A.sbn2", page(s=[line(200)]))
    world.sync()
    page_id = world.ids()["A"]
    (world.folder / "B.sbn2").write_bytes((world.folder / "A.sbn2").read_bytes())
    (world.folder / "A.sbn2").unlink()
    world.sync()
    assert world.ids() == {"B": page_id}
    world.quiet()


@pytest.mark.parametrize("delete", [True, False])
def test_note_deleted_in_saber_asks(world, delete):
    world.write("A.sbn2", page(s=[line(200)]))
    world.write("B.sbn2", page(s=[line(200)]))
    world.sync()
    (world.folder / "A.sbn2").unlink()
    (question,) = world.sync().questions
    assert question["kind"] == "gone_in_saber" and "A" in world.ids()
    assert len(world.sync().questions) == 1
    world.last.answer("A.sbn2", delete)
    world.sync()
    assert ("A" in world.ids()) is not delete
    assert (world.folder / "A.sbn2").exists() is not delete
    world.quiet()


@pytest.mark.parametrize("delete", [True, False])
def test_page_deleted_in_onenote_asks(world, delete):
    world.write("A.sbn2", page(s=[line(200)]), page(s=[line(500)]))
    world.write("B.sbn2", page(s=[line(200)]))
    world.sync()
    world.client.delete(world.ids()["A (1)"])
    world.client.delete(world.ids()["B"])
    kinds = {q["key"]: q["kind"] for q in world.sync().questions}
    assert kinds == {"A.sbn2": "page_gone_in_onenote", "B.sbn2": "gone_in_onenote"}
    for key in kinds:
        world.last.answer(key, delete)
    world.sync()
    assert (world.folder / "B.sbn2").exists() is not delete
    assert len(world.doc("A.sbn2")["z"]) == (1 if delete else 2)
    assert len(world.ids()) == (1 if delete else 3)
    world.quiet()


def test_what_was_sent_by_hand_is_taken_over(world, tmp_path):
    world.write("Physics/A.sbn2", page(s=[line(200), {"shape": "circle", "cx": 500.0, "cy": 500.0,
                                                      "r": 90.0}]))
    world.write("Physics/B.sbn2", page(s=[line(200)]))
    jobs.upload(world.client, saber.find_notes(world.folder)[:1], "My Notebook")
    world.last = sync.Sync(world.client, world.folder, "My Notebook", jobs.Reporter())
    world.draw("A", 700)
    jobs.download(world.client, world.client.notebooks()[0], world.folder, loose=True)
    assert len(saber.find_notes(world.folder)) == 3
    world.sync()
    assert len(world.saber_ink("Physics/A.sbn2")) == 3  # the drawing reached the original
    assert sorted(world.ids()) == ["A", "B"]
    world.quiet()


def test_blank_page_in_onenote_does_not_erase_saber(world):
    world.write("A.sbn2", page(s=[line(100 + i * 80) for i in range(12)]))
    world.sync()
    world.client.change_page(
        world.ids()["A"], delete=list({s.source for s in world.page("A").strokes}))
    world.sync()
    assert len(world.saber_ink("A.sbn2")) == 12
    assert any("nothing was erased" in s for s in world.said)


def test_unloaded_notebook_raises_no_questions(world):
    for i in range(6):
        world.write(f"{i}.sbn2", page(s=[line(200)]))
    world.sync()
    tree = ET.parse(world.client.store)
    for section in tree.iter(f"{ONE}Section"):
        for child in list(section):
            section.remove(child)
    tree.write(world.client.store)
    with pytest.raises(jobs.graph.GraphError, match="hasn't loaded"):
        world.sync()
    shutil.rmtree(world.folder)
    world.folder.mkdir()


def test_a_note_saved_meanwhile_is_left_alone(world, monkeypatch):
    world.write("A.sbn2", page(s=[line(200)]))
    world.sync()
    world.draw("A", 700)
    read = world.client.read_page

    def read_and_save(*args):
        world.edit("A.sbn2", lambda d: d["z"][0]["s"].append(line(900)))
        return read(*args)

    monkeypatch.setattr(world.client, "read_page", read_and_save)
    report = sync.Sync(world.client, world.folder, "My Notebook", jobs.Reporter(), 0).run()
    assert report.failed == 1
    monkeypatch.undo()


def test_real_notes_from_saber_survive_many_rounds(world):
    samples = "/home/claude/ref/saber/test/sbn_examples"
    if not os.path.isdir(samples):
        pytest.skip("needs Saber's sample notes")
    for name in os.listdir(samples):
        if name.endswith((".sbn2", ".sbn2.0")):
            shutil.copy(os.path.join(samples, name), world.folder / name)
            os.utime(world.folder / name, (1e9, 1e9))
    before = {p.name: p.read_bytes() for p in world.folder.glob("*.sbn2")}
    world.sync()
    world.quiet()
    assert before == {p.name: p.read_bytes() for p in world.folder.glob("*.sbn2")}
    for title in world.ids():
        world.draw(title, 1000)
    world.sync()
    world.quiet()
    for name, raw in before.items():
        old, new = bson.loads(raw), world.doc(name)
        strokes = new["z"][0].get("s", [])
        assert strokes[:-1] == old["z"][0].get("s", []) or name.startswith("v17_laser")


def test_pages_are_in_natural_order(world):
    for n in (1, 2, 10, 11):
        world.write(f"L/Lecture {n}.sbn2", page(s=[line(200)]))
    world.sync()
    def order():
        return [p["title"].split()[-1] for p in world.client.tree(world.last.group)[1]]
    assert order() == ["1", "2", "10", "11"]
    section = world.client.tree(world.last.group)[1][0]["section"]
    # the order that the first version of sync made is repaired
    world.client.arrange(section, lambda ids: [ids[0], ids[2], ids[3], ids[1]])
    assert order() == ["1", "10", "11", "2"]
    state = world.last.file
    state.write_text(state.read_text().replace('"ordered": true', '"ordered": false'))
    world.sync()
    assert order() == ["1", "2", "10", "11"]
    world.write("L/Lecture 3.sbn2", page(s=[line(200)]))
    world.sync()
    assert order() == ["1", "2", "3", "10", "11"]
    # an order that was chosen by hand stays
    world.client.arrange(section, lambda ids: ids[::-1])
    world.write("L/Lecture 4.sbn2", page(s=[line(200)]))
    world.sync()
    assert order() == ["11", "10", "3", "2", "1", "4"]


def test_stopping_anywhere_loses_and_doubles_nothing(world):
    """Closing the app stops sync at one of its checks. The next sync carries on."""
    class Stopping(jobs.Reporter):
        left = 0

        def check(self):
            self.left -= 1
            if self.left < 0:
                raise jobs.Cancelled

    def stopped_after(checks):
        reporter = Stopping()
        reporter.left = checks
        try:
            sync.Sync(world.client, world.folder, "My Notebook", reporter, settle=0).run()
        except jobs.Cancelled:
            return True
        return False

    world.write("A.sbn2", page(s=[line(200)]), page(s=[line(300)]))
    world.write("B.sbn2", page(s=[line(400)]))
    stops = 0
    while stopped_after(1 + stops):
        stops += 1
        assert stops < 60
    assert stops > 1
    world.sync()
    assert [p["title"] for p in world.client.tree(world.last.group)[1]] == ["A (1)", "A (2)", "B"]
    world.quiet()

    for checks in range(12):
        y = 500 + 20 * checks
        world.draw("A (1)", y)
        world.draw("A (2)", y)
        world.edit("A.sbn2", lambda d, y=y: d["z"][1]["s"].append(line(y + 700)))
        stopped_after(checks)
        world.sync()
        world.quiet()
        assert len(world.ink("A (1)")) == len(world.saber_ink("A.sbn2")) == 2 + checks
        assert len(world.ink("A (2)")) == len(world.saber_ink("A.sbn2", 1)) == 3 + 2 * checks
