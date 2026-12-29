"""The Sync tab: one switch, and whatever sync needs to ask."""

import sys
import time
from pathlib import Path

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFormLayout, QHBoxLayout, QLabel, QMessageBox, QPlainTextEdit,
    QProgressBar, QPushButton, QVBoxLayout, QWidget,
)

from . import graph, saber, sync

EVERY = 20_000  # milliseconds between looks at Saber's folder
ONENOTE_EVERY = 60  # seconds between looks at an open OneNote

QUESTIONS = {
    "gone_in_saber": ("“{}” was deleted in Saber.", "Delete in OneNote too", "Bring it back"),
    "gone_in_onenote": ("“{}” was deleted in OneNote.", "Delete in Saber too", "Bring it back"),
    "page_gone_in_saber": (
        "A page of “{}” was removed in Saber.", "Remove in OneNote too", "Bring it back"),
    "page_gone_in_onenote": (
        "A page of “{}” was deleted in OneNote.", "Delete in Saber too", "Bring it back"),
}


class SyncPage(QWidget):
    changed = Signal()  # sync started or stopped working

    def __init__(self, settings, connect, library, make_task):
        """connect(task) gives a DesktopOneNote; library() gives Saber's folder."""
        super().__init__()
        self.settings, self.connect_, self.library = settings, connect, library
        self.make_task = make_task
        self.task = None
        self.last_files, self.last_onenote = None, 0.0

        self.headline = QLabel()
        font = self.headline.font()
        font.setPointSizeF(font.pointSizeF() * 1.5)
        self.headline.setFont(font)
        self.headline.setWordWrap(True)
        self.detail = QLabel()
        self.detail.setWordWrap(True)
        self.notebook = QComboBox()
        self.notebook.setPlaceholderText("Connecting to OneNote…")
        self.notebook.currentIndexChanged.connect(self.refresh)
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.addRow("OneNote notebook", self.notebook)
        self.startup = QCheckBox("Start with Windows and keep syncing in the background")
        self.startup.setChecked(self.settings.value("startup", "true") == "true")
        self.startup.toggled.connect(self.startup_changed)
        self.switch = QPushButton()
        self.switch.clicked.connect(self.toggle)
        self.now = QPushButton("Sync now")
        self.now.clicked.connect(self.sync_now)
        buttons = QHBoxLayout()
        buttons.addWidget(self.switch)
        buttons.addWidget(self.now)
        buttons.addStretch(1)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.questions = QVBoxLayout()
        self.log = QPlainTextEdit(readOnly=True)
        self.log.setAccessibleName("What sync did")
        self.log.setPlaceholderText("What sync does will be listed here.")
        self.log.setMaximumBlockCount(500)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(12)
        layout.addWidget(self.headline)
        layout.addWidget(self.detail)
        layout.addLayout(form)
        layout.addWidget(self.startup)
        layout.addLayout(buttons)
        layout.addWidget(self.bar)
        layout.addLayout(self.questions)
        layout.addWidget(self.log, 1)

        self.timer = QTimer(self)
        self.timer.setInterval(EVERY)
        self.timer.timeout.connect(self.tick)
        if self.on:
            self.timer.start()
        self.outcome = ""
        self.refresh()

    # --- state ---

    @property
    def on(self):
        return self.settings.value("sync", "false") == "true"

    @property
    def name(self):
        return self.settings.value("sync_notebook", "") if self.on else self.notebook.currentText()

    def set_notebooks(self, names):
        self.notebook.clear()
        self.notebook.addItems(names)
        wanted = self.settings.value("sync_notebook", "")
        self.notebook.setCurrentIndex(names.index(wanted) if wanted in names else 0 if names else -1)
        self.refresh()
        if self.on:
            QTimer.singleShot(0, self.sync_now)

    def refresh(self, *_):
        busy = self.task is not None
        if self.on:
            self.headline.setText("Syncing…" if busy else "Sync is on")
            self.detail.setText(self.outcome or "Saber and OneNote are kept the same.")
        else:
            self.headline.setText("Keep Saber and OneNote the same")
            self.detail.setText(
                "New notes and changes go both ways by themselves. If you write on the same page in "
                "both, the writing from both is kept. What you erase in one is erased in the other, "
                "but a whole note or page is never deleted without asking you.")
        self.switch.setText("Turn off sync" if self.on else "Turn on sync")
        self.switch.setEnabled(self.on or (
            not busy and self.notebook.currentIndex() >= 0 and self.library() is not None))
        self.notebook.setEnabled(not self.on)
        self.startup.setVisible(sys.platform == "win32")
        self.now.setVisible(self.on)
        self.now.setEnabled(not busy)
        self.bar.setVisible(busy)

    # --- the switch ---

    def toggle(self):
        if self.on:
            self.settings.setValue("sync", "false")
            self.timer.stop()
            if self.task:
                self.task.cancel()
            self.outcome = ""
        else:
            count = len(saber.find_notes(self.library()))
            answer = QMessageBox.question(
                self, "Turn on sync?",
                f"All {count} notes in Saber will be added to “{self.notebook.currentText()}” in "
                "OneNote, in a section group called Saber. Anything you add there comes back to "
                "Saber.<p>From then on, both are kept the same. Before a Saber note is changed, "
                "the old version is kept for 30 days.</p>",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
            if answer != QMessageBox.StandardButton.Yes:
                return
            self.settings.setValue("sync_notebook", self.notebook.currentText())
            self.settings.setValue("sync", "true")
            self.timer.start()
            self.sync_now()
        set_startup(self.on and self.startup.isChecked())
        self.refresh()

    def startup_changed(self, wanted):
        self.settings.setValue("startup", "true" if wanted else "false")
        set_startup(self.on and wanted)

    # --- syncing ---

    def tick(self):
        """Sync if Saber's folder changed, or if OneNote is open and it's time to look."""
        library, name = self.library(), self.name
        if self.task or not self.on or library is None:
            return
        seen, look = self.last_files, time.monotonic() - self.last_onenote > ONENOTE_EVERY

        def work(task):
            files = _snapshot(library)
            client = self.connect_(task)
            if files == seen and not (look and client.is_running()):
                return None
            return files, sync.Sync(client, library, name, task).run()

        self.start(work, quiet=True)

    def sync_now(self):
        library, name = self.library(), self.name
        if self.task or not self.on or library is None:
            return

        def work(task):
            files = _snapshot(library)
            return files, sync.Sync(self.connect_(task), library, name, task).run()

        self.start(work)

    def answer(self, key, delete):
        library, name = self.library(), self.name
        if self.task or library is None:
            return

        def work(task):
            client = self.connect_(task)
            sync.Sync(client, library, name, task).answer(key, delete)
            files = _snapshot(library)
            return files, sync.Sync(client, library, name, task).run()

        self.start(work)

    def start(self, work, quiet=False):
        task = self.task = self.make_task(work)
        task.said.connect(self.say)
        task.progressed.connect(self.progress)
        task.ended.connect(self.finish)
        self.bar.setRange(0, 0)
        if not quiet:
            self.refresh()
        self.changed.emit()
        task.start()

    def say(self, message):
        self.log.appendPlainText(f"{time.strftime('%H:%M')}  {message}")

    def progress(self, done, total):
        if total and not self.bar.isVisible():
            self.refresh()
        self.bar.setRange(0, total)
        self.bar.setValue(done)

    def finish(self, result, error):
        self.task = None
        if error is not None:
            if type(error).__name__ != "Cancelled":
                self.outcome = f"{str(error).rstrip('.')}. Trying again soon."
                if not isinstance(error, (graph.GraphError, saber.SaberError, OSError)):
                    self.say(f"{type(error).__name__}: {error}")
        elif result is not None:
            files, report = result
            self.last_onenote = time.monotonic()
            self.last_files = None if report.waiting or report.failed else files
            self.outcome = f"Everything is up to date. Last checked at {time.strftime('%H:%M')}."
            if report.failed:
                self.outcome = f"{report.failed} couldn't be synced; see below. Trying again soon."
            elif report.waiting:
                self.outcome = "Waiting until you have finished writing in Saber."
            self.show_questions(report.questions)
        self.refresh()
        self.changed.emit()

    def show_questions(self, questions):
        while self.questions.count():
            self.questions.takeAt(0).widget().deleteLater()
        for question in questions[:4]:
            text, delete, restore = QUESTIONS[question["kind"]]
            row = QWidget()
            layout = QHBoxLayout(row)
            layout.setContentsMargins(0, 0, 0, 0)
            label = QLabel(text.format(question["name"]))
            label.setWordWrap(True)
            layout.addWidget(label, 1)
            for caption, choice in ((delete, True), (restore, False)):
                button = QPushButton(caption)
                button.clicked.connect(
                    lambda _=False, k=question["key"], c=choice: self.answer(k, c))
                layout.addWidget(button)
            self.questions.addWidget(row)
        if len(questions) > 4:
            self.questions.addWidget(QLabel(f"and {len(questions) - 4} more questions like this"))


def _snapshot(library):
    """What Saber's notes look like from outside: names, times and sizes."""
    return {
        str(p): (p.stat().st_mtime_ns, p.stat().st_size)
        for p in Path(library).rglob("*") if p.suffix.lower() in (".sbn2", ".sbn")}


def set_startup(wanted):
    """Start the app together with Windows, for this user only."""
    if sys.platform != "win32":
        return
    import winreg

    path = r"Software\Microsoft\Windows\CurrentVersion\Run"
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_SET_VALUE) as run:
        if wanted:
            if getattr(sys, "frozen", False):
                command = f'"{sys.executable}" --background'
            else:
                python = Path(sys.executable).with_name("pythonw.exe")
                command = f'"{python}" -m saber2onenote.app --background'
            winreg.SetValueEx(run, "Saber2OneNote", 0, winreg.REG_SZ, command)
        else:
            try:
                winreg.DeleteValue(run, "Saber2OneNote")
            except FileNotFoundError:
                pass
