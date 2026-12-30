"""The app's window, driven without a screen against the pretend OneNote."""

import os
import time

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from saber2onenote import app, graph, locate, saber  # noqa: E402
from test_saber2onenote import library, server  # noqa: E402, F401


class Login:
    account = "me@example.com"

    def __init__(self, client_id):
        assert client_id == "test-id"

    def silent(self):
        return None

    def sign_in(self):
        return "token"

    def __call__(self):
        return "token"


def saber_home(tmp_path):
    folder = tmp_path / "Saber"
    return folder if folder.is_dir() else None


@pytest.fixture
def window(server, monkeypatch, tmp_path):  # noqa: F811
    application = QApplication.instance() or QApplication([])
    monkeypatch.setattr(app.config, "CLIENT_ID", "test-id")
    monkeypatch.setattr(app, "find_saber_folder", lambda: saber_home(tmp_path))
    opened = []
    monkeypatch.setattr(app, "open_path", opened.append)
    w = app.Window(Login)
    w.opened, w.application = opened, application
    w.show()
    wait(w)
    yield w
    wait(w)
    w.close()


def wait(w):
    end = time.monotonic() + 30
    while (w.task or w.quiet) and time.monotonic() < end:
        w.application.processEvents()
        time.sleep(0.005)
    w.application.processEvents()
    assert not w.task and not w.quiet


def test_everything_in_both_directions(window, server, tmp_path):  # noqa: F811
    assert "No Saber notes found" in window.notes.hint.text() and window.notes.hint.isVisible()
    assert not window.upload_button.isEnabled() and window.as_archives.isChecked()
    library(tmp_path)
    window.scan()
    wait(window)
    assert window.found.text() == "Found 2 notes in Saber" and window.as_loose.isChecked()
    assert window.upload_button.text() == "Send 2 notes to OneNote"
    assert not window.notes.hint.isVisible()

    window.start_preview()
    wait(window)
    assert window.status.text() == "2 previews ready." and len(window.opened) == 1

    window.start_upload()  # signs in first, then carries on by itself
    wait(window)
    assert "me@example.com" in window.account.text()
    assert "3 pages added" in window.status.text() and len(server["pages"]) == 3
    window.start_upload()
    wait(window)
    assert "0 pages" in window.status.text() and "3 already done" in window.status.text()

    window.load_notebooks()
    wait(window)
    window.tabs.setCurrentIndex(1)
    assert not window.download_button.isEnabled()
    window.source_notebook.setCurrentIndex(0)
    wait(window)
    sections = [window.source_section.itemText(i) for i in range(window.source_section.count())]
    assert sections == ["All sections", "Notes", "Maths"]
    window.source_section.setCurrentIndex(2)
    wait(window)
    assert window.pages.count() == 2 and window.pages.isVisible()
    window.pages.item(1).setCheckState(app.UNCHECKED)
    window.start_download()
    wait(window)
    assert window.status.text() == "1 note added to Saber."
    assert (tmp_path / "Saber/Saber/Maths/Algebra.sbn2").exists()

    window.tabs.setCurrentIndex(0)  # looks again, but doesn't offer to send that one back
    wait(window)
    assert window.found.text() == "Found 3 notes in Saber"
    assert len(window.notes.sources()) == 2

    window.as_archives.setChecked(True)
    window.target.setText(str(tmp_path / "out"))
    window.start_download()
    wait(window)
    assert window.status.text() == "1 note saved." and window.show_folder.isVisible()
    (source,) = saber.find_notes(tmp_path / "out")
    assert source.read().pages[0].strokes


def test_ticking_and_adding_notes(window, tmp_path):
    root = library(tmp_path)
    window.scan()
    wait(window)
    maths = next(window.notes.topLevelItem(i) for i in range(2)
                 if window.notes.topLevelItem(i).text(0) == "Maths")
    maths.setCheckState(0, app.UNCHECKED)
    assert [s.name for s in window.notes.sources()] == ["Loose"]
    assert window.upload_button.text() == "Send 1 note to OneNote"

    other = tmp_path / "Exported.sbn2"
    other.write_bytes((tmp_path / "Saber/Loose.sbn2").read_bytes())
    window.add_paths([other])
    wait(window)
    assert [s.name for s in window.notes.sources()] == ["Exported"]  # only what was picked
    window.scan()
    wait(window)
    assert [s.name for s in window.notes.sources()] == ["Exported"]
    window.add_paths([tmp_path / "picture.png"])
    assert "aren't Saber notes" in window.status.text()
    assert root


def test_problems_are_shown(window, server, tmp_path):  # noqa: F811
    window.toggle_sign_in()
    wait(window)
    (tmp_path / "bad.sbn2").write_bytes(b"junk")
    window.add_paths([tmp_path / "bad.sbn2"])
    wait(window)
    window.start_upload()
    wait(window)
    assert "1 failed" in window.status.text() and "FAILED" in window.log.toPlainText()

    window.add_paths([library(tmp_path)])
    wait(window)
    server["expire_after"] = 0
    window.start_upload()
    wait(window)
    assert "expired" in window.status.text() and window.login is None

    window.run("", lambda task: 1 / 0, None)
    wait(window)
    assert "division" in window.status.text() and "Traceback" in window.log.toPlainText()


def test_stop(window, tmp_path):
    def work(task):
        task.sleep(60)

    window.run("Waiting", work, None)
    assert window.stop.isVisible() and not window.tabs.isEnabled()
    window.cancel()
    wait(window)
    assert "Stopped" in window.status.text() and window.tabs.isEnabled()


def test_failed_sign_in(window):
    class Refused(Login):
        def sign_in(self):
            raise graph.GraphError("sign-in failed: no")

    window.login_factory = Refused
    window.toggle_sign_in()
    wait(window)
    assert "sign-in failed" in window.status.text() and window.login is None


def test_chosen_folders_become_sections(tmp_path):
    root = library(tmp_path)
    folders = [s.folder for s in app.jobs.find_all([f"{root}/Maths", root], keep_names=True)]
    assert folders == ["Maths", "", "Maths"]


def make(folder, note=True):
    folder.mkdir(parents=True)
    if note:
        (folder / "a.sbn2").write_bytes(b"x")
    return folder


def test_finds_saber_when_onedrive_moved_documents(tmp_path):
    def find(**kwargs):
        return locate.find_saber_folder(home=tmp_path, platform="win32", **kwargs)

    assert find(environment={}) is None
    empty = make(tmp_path / "Documents/Saber", note=False)
    assert find(environment={}) == empty
    moved = make(tmp_path / "OneDrive/Documents/Saber")
    assert find(environment={}, documents=tmp_path / "OneDrive/Documents") == moved
    assert find(environment={"OneDrive": str(tmp_path / "OneDrive")}) == moved


@pytest.mark.parametrize("key", ["flutter.customDataDir", "customDataDir"])
def test_folder_chosen_in_saber_wins(tmp_path, key):
    import json
    import plistlib

    make(tmp_path / "Documents/Saber")
    chosen = make(tmp_path / "My notes")
    windows = tmp_path / "Roaming/com.adilhanney/Saber/shared_preferences.json"
    windows.parent.mkdir(parents=True)
    windows.write_text(json.dumps({key: str(chosen)}))
    environment = {"APPDATA": str(tmp_path / "Roaming")}
    assert locate.find_saber_folder(None, tmp_path, environment, "win32") == chosen
    windows.write_text("broken")
    assert locate.find_saber_folder(None, tmp_path, environment, "win32").name == "Saber"

    mac = tmp_path / "Library/Containers/com.adilhanney.saber/Data/Library/Preferences"
    mac.mkdir(parents=True)
    (mac / "com.adilhanney.saber.plist").write_bytes(plistlib.dumps({key: str(chosen)}))
    assert locate.find_saber_folder(None, tmp_path, {}, "darwin") == chosen


def test_guided_setup(window, monkeypatch):
    from saber2onenote import setup

    good = "1A2B3C4D-1a2b-1a2b-1a2b-1a2b3c4d5e6f"
    clipboard = window.application.clipboard()
    clipboard.setText("something else")
    seen = []

    def use(dialog):
        seen.append(dialog)
        assert not dialog.go.isEnabled()
        dialog.field.setText("nonsense")
        assert not dialog.go.isEnabled() and "isn't an ID" in dialog.hint.text()
        clipboard.setText(good)
        dialog.look_at_clipboard()
        assert dialog.go.isEnabled() and dialog.client_id == good.lower()
        dialog.accept()
        clipboard.setText("")
        return True

    class Fussy(Login):
        def __init__(self, client_id):
            assert client_id == good.lower()

        def sign_in(self):
            if len(seen) == 1:
                raise graph.GraphError("sign-in failed: AADSTS700016: not found")

    monkeypatch.setattr(app.config, "CLIENT_ID", "")
    monkeypatch.setattr(app.sys, "platform", "linux")
    monkeypatch.setattr(setup.SetupDialog, "exec", use)
    window.login_factory = Fussy
    window.sign_in()
    wait(window)
    assert "doesn't know this ID" in window.status.text() and window.login is None
    window.sign_in()  # the setup comes back, and this time it works
    wait(window)
    assert len(seen) == 2 and window.login
    window.toggle_sign_in()
    window.sign_in()  # the ID was remembered
    wait(window)
    assert len(seen) == 2 and window.login


def test_natural_order():
    names = ["Lecture 10", "lecture 2", "Exam", "Lecture 1 - 8.24.26", "7"]
    assert sorted(names, key=saber.natural) == [
        "7", "Exam", "Lecture 1 - 8.24.26", "lecture 2", "Lecture 10"]


def test_with_onenote_on_this_computer(window, tmp_path):
    from test_desktop import desktop

    class Fake:
        limits, closed, broken = {}, 0, True
        made = []

        def close(self):
            Fake.closed += 1

        def notebooks(self):
            if Fake.broken:
                raise desktop.DesktopError("OneNote didn't start.")
            return [{"id": "1", "displayName": "Work"}, {"id": "2", "displayName": "Uni"}]

        def notebook(self, name):
            return name

        def section(self, parent, name):
            return f"{parent}/{name}"

        def create_page(self, section, payload):
            Fake.made.append((section, payload.title))
            return {"id": str(len(Fake.made))}

        def page_exists(self, page_id):
            return True

    library(tmp_path)
    w = app.Window(direct=Fake)
    w.application = window.application
    w.show()
    wait(w)
    w.tabs.setCurrentIndex(1)
    assert "didn't start" in w.status.text() and not w.upload_button.isEnabled()
    assert not w.sign_button.isVisible()
    Fake.broken = False
    w.look_again()
    wait(w)
    assert w.account.text() == "Using OneNote on this computer"
    assert w.target_notebook.isVisible() and w.target_notebook.currentText() == "Work"
    w.target_notebook.setCurrentIndex(1)
    w.start_upload()
    wait(w)
    assert Fake.made == [("Uni/Notes", "Loose"), ("Uni/Maths", "Algebra (1)"),
                         ("Uni/Maths", "Algebra (2)")]
    assert Fake.closed == 3 and "3 pages added" in w.status.text()
    w.close()


def test_sync_tab(window, tmp_path, monkeypatch):
    from saber2onenote import syncpage

    calls, reports = [], []

    class Fake:
        def close(self):
            pass

        def notebooks(self):
            return [{"id": "1", "displayName": "Uni"}]

        def is_running(self):
            return False

    class Engine:
        def __init__(self, client, library, notebook, reporter):
            self.reporter = reporter
            assert (library.name, notebook) == ("Saber", "Uni")

        def run(self):
            calls.append("run")
            self.reporter.say("A: updated in OneNote")
            return reports.pop(0)

        def answer(self, key, delete):
            calls.append((key, delete))

    monkeypatch.setattr(syncpage.sync, "Sync", Engine)
    monkeypatch.setattr(app.QMessageBox, "question",
                        lambda *a: app.QMessageBox.StandardButton.Yes)
    library(tmp_path)
    w = app.Window(direct=Fake)
    w.application = window.application
    page = w.sync

    def settle():
        end = time.monotonic() + 20
        while (page.task or w.task or w.quiet) and time.monotonic() < end:
            w.application.processEvents()
            time.sleep(0.005)
        w.application.processEvents()

    w.show()
    settle()
    assert w.tabs.currentIndex() == 0 and page.switch.text() == "Turn on sync"
    Report = sync_report = syncpage.sync.Report
    reports[:] = [Report(questions=[{"key": "A.sbn2", "name": "A", "kind": "gone_in_saber"}])]
    page.toggle()
    settle()
    assert page.on and "up to date" in page.detail.text()
    assert page.questions.count() == 1 and "updated in OneNote" in page.log.toPlainText()
    page.tick()  # nothing changed, and OneNote isn't open
    settle()
    assert calls == ["run"]
    (tmp_path / "Saber/New.sbn2").write_bytes(b"x")
    reports[:] = [sync_report(waiting=1), sync_report(), sync_report()]
    page.tick()
    settle()
    assert "finished writing" in page.detail.text()
    page.tick()
    settle()
    assert len(calls) == 3
    page.answer("A.sbn2", False)
    settle()
    assert calls[-2:] == [("A.sbn2", False), "run"] and page.questions.count() == 0
    page.toggle()
    assert not page.on
    w.close()


def test_closing_waits_for_the_current_step(window, tmp_path, monkeypatch):
    import threading

    from saber2onenote import syncpage

    release, ended, quits = threading.Event(), [], []

    class Fake:
        def close(self):
            ended.append(True)

        def notebooks(self):
            return [{"id": "1", "displayName": "Uni"}]

    class Engine:
        def __init__(self, client, library, notebook, reporter):
            self.reporter = reporter

        def run(self):
            release.wait(20)
            self.reporter.check()  # stops here when cancelled

    monkeypatch.setattr(syncpage.sync, "Sync", Engine)
    library(tmp_path)
    w = app.Window(direct=Fake)
    w.settings.setValue("sync", "true")
    w.settings.setValue("sync_notebook", "Uni")

    def until(condition):
        end = time.monotonic() + 20
        while not condition() and time.monotonic() < end:
            window.application.processEvents()
            time.sleep(0.005)
        assert condition()

    w.show()
    until(lambda: w.sync.task)
    ended.clear()
    monkeypatch.setattr(app.QApplication, "quit", lambda: quits.append(bool(ended)))
    w.close()
    assert not w.isVisible() and not quits and not w.sync.timer.isActive()
    w.bring_up()  # opening it again keeps it running
    assert w.isVisible() and not w.closing and w.sync.timer.isActive()
    w.close()
    release.set()
    until(lambda: quits)
    assert quits[0] is True and w.sync.task is None
