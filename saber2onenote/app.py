"""The desktop app."""

import os
import subprocess
import sys
import tempfile
import threading
import traceback
import webbrowser
from pathlib import Path

from PySide6.QtCore import QLockFile, QObject, QSettings, QStandardPaths, Qt, QTimer, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMessageBox, QPlainTextEdit,
    QMenu, QProgressBar, QPushButton, QRadioButton, QStyleFactory, QSystemTrayIcon,
    QTabWidget, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout, QWidget,
)

from . import __version__, config, desktop, graph, jobs, locate, saber
from .pages import Options
from .setup import SetupDialog, explain
from .syncpage import SyncPage

TITLE = "Saber2OneNote"
NOTE_FILES = (".sba", ".sbn2", ".sbn", ".zip")
ROLE = Qt.ItemDataRole.UserRole
CHECKED, UNCHECKED = Qt.CheckState.Checked, Qt.CheckState.Unchecked


def find_saber_folder():
    return locate.find_saber_folder(
        QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation))


def open_path(path):
    """Open a file or folder with whatever the system uses for it."""
    if sys.platform == "win32":
        os.startfile(path)
        return
    environment = dict(os.environ)
    if getattr(sys, "frozen", False):
        # The packaged app's own libraries would confuse other programs.
        original = environment.pop("LD_LIBRARY_PATH_ORIG", None)
        environment.pop("LD_LIBRARY_PATH", None)
        if original:
            environment["LD_LIBRARY_PATH"] = original
    command = "open" if sys.platform == "darwin" else "xdg-open"
    try:
        subprocess.Popen([command, str(path)], env=environment)
    except OSError:
        webbrowser.open(Path(path).as_uri())


# --- background work ----------------------------------------------------------------


class Task(QObject, jobs.Reporter):
    """Runs one function on another thread and reports back through signals."""

    said = Signal(str)
    progressed = Signal(int, int)
    ended = Signal(object, object)  # result, error

    def __init__(self, function):
        QObject.__init__(self)
        jobs.Reporter.__init__(self)
        self.function = function
        self.connection = None

    def say(self, message):
        self.said.emit(message)

    def progress(self, done, total):
        self.progressed.emit(done, total)

    def start(self):
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        result = error = None
        try:
            result = self.function(self)
        except Exception as e:  # shown to the user by Window.finish
            error = e
        if self.connection:
            self.connection.close()  # so that OneNote can be closed
        try:
            self.ended.emit(result, error)
        except RuntimeError:
            pass  # the window was closed in the meantime


# --- window ---------------------------------------------------------------------------


class NoteTree(QTreeWidget):
    """Saber's notes with a tick box each. Other files can be dropped on it."""

    changed = Signal()
    dropped = Signal(list)

    HINT = ("No Saber notes found on this computer.\n\n"
            "Is Saber on a phone or tablet? Export notes there as .sba files\n"
            "and drop them here, or use Add notes below.")

    def __init__(self):
        super().__init__()
        self.setHeaderHidden(True)
        self.setAcceptDrops(True)
        self.setAccessibleName("Notes to send")
        self.itemChanged.connect(lambda *_: self.changed.emit())
        self.hint = QLabel("", self)
        self.hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.hint.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.hint.setGeometry(self.viewport().geometry())

    def leaves(self):
        stack = [self.invisibleRootItem()]
        while stack:
            item = stack.pop()
            stack += [item.child(i) for i in reversed(range(item.childCount()))]
            if item.data(0, ROLE) is not None:
                yield item

    def sources(self):
        """The ticked notes, from top to bottom."""
        return [i.data(0, ROLE) for i in self.leaves() if i.checkState(0) == CHECKED]

    def fill(self, sources):
        """Show these notes in their folders, all ticked."""
        self.blockSignals(True)
        self.clear()
        self.add(sources)
        self.blockSignals(False)
        self.changed.emit()

    def add(self, sources):
        known = {i.data(0, ROLE).key: i for i in self.leaves()}
        for source in sorted(sources, key=lambda s: (saber.natural(s.folder), saber.natural(s.name))):
            if source.key in known:
                known[source.key].setCheckState(0, CHECKED)
                continue
            item = QTreeWidgetItem(self.folder(source.folder), [source.name])
            item.setData(0, ROLE, source)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(0, CHECKED)

    def folder(self, path):
        parent = self.invisibleRootItem()
        for name in filter(None, path.split("/")):
            children = (parent.child(i) for i in range(parent.childCount()))
            found = next((c for c in children
                          if c.data(0, ROLE) is None and c.text(0) == name), None)
            if found is None:
                found = QTreeWidgetItem(parent, [name])
                found.setFlags(found.flags() | Qt.ItemFlag.ItemIsUserCheckable
                               | Qt.ItemFlag.ItemIsAutoTristate)
                found.setExpanded(True)
            parent = found
        return parent

    def untick(self, keys):
        for item in self.leaves():
            if item.data(0, ROLE).key in keys:
                item.setCheckState(0, UNCHECKED)
                item.setToolTip(0, "This note came from OneNote")

    def tick_all(self, state):
        self.blockSignals(True)
        for item in self.leaves():
            item.setCheckState(0, state)
        self.blockSignals(False)
        self.viewport().update()
        self.changed.emit()

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    dragMoveEvent = dragEnterEvent

    def dropEvent(self, event):
        self.dropped.emit(
            [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()])
        event.acceptProposedAction()


class Window(QMainWindow):
    def __init__(self, login_factory=graph.BrowserLogin, direct=None):
        """direct makes a DesktopOneNote; without it, the app signs in online."""
        super().__init__()
        self.direct = direct
        self.login_factory = login_factory
        self.library = None  # Saber's own folder
        self.stale = False  # whether notes were added to it since the last look
        self.setup_problem = ""
        self.added = []  # notes the user picked by hand
        self.quiet = set()  # background work that doesn't lock the window
        self.settings = QSettings(str(graph.CONFIG_DIR / "app.ini"), QSettings.Format.IniFormat)
        self.login = self.task = None  # login is True when no sign-in is needed
        self.last_folder = None
        self.setWindowTitle(TITLE)
        self.resize(720, 680)

        self.account = QLabel("Not signed in")
        self.sign_button = QPushButton("Sign in with Microsoft")
        self.sign_button.clicked.connect(self.toggle_sign_in)
        about = QPushButton("About")
        about.setFlat(True)
        about.clicked.connect(self.show_about)
        top = QHBoxLayout()
        top.addWidget(self.account, 1)
        top.addWidget(about)
        top.addWidget(self.sign_button)

        self.tabs = QTabWidget()
        self.tabs.addTab(self.build_upload(), "Saber to OneNote")
        self.tabs.addTab(self.build_download(), "OneNote to Saber")
        self.sync = self.tray = None
        if direct:
            self.sync = SyncPage(self.settings, self.client, lambda: self.library, Task)
            self.sync.changed.connect(self.refresh)
            self.tabs.insertTab(0, self.sync, "Sync")
            self.tabs.setCurrentIndex(0)
            self.build_tray()
        self.send_tab = 1 if direct else 0
        self.tabs.currentChanged.connect(
            lambda tab: tab == self.send_tab and self.stale and self.scan())

        self.status = QLabel("")
        self.status.setWordWrap(True)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.stop = QPushButton("Stop")
        self.stop.clicked.connect(self.cancel)
        self.show_folder = QPushButton("Open folder")
        self.show_folder.clicked.connect(lambda: open_path(self.last_folder))
        self.show_folder.hide()
        row = QHBoxLayout()
        row.addWidget(self.bar, 1)
        row.addWidget(self.stop)
        self.log = QPlainTextEdit(readOnly=True)
        self.log.setAccessibleName("Details")
        self.log.setMaximumBlockCount(5000)
        self.log.setPlaceholderText("Details appear here while notes are being converted.")
        self.log.setMinimumHeight(110)
        self.log.hide()
        self.details = QPushButton("Details")
        self.details.setCheckable(True)
        self.details.toggled.connect(self.log.setVisible)
        self.details.hide()
        result = QHBoxLayout()
        result.addWidget(self.status, 1)
        result.addWidget(self.show_folder)
        result.addWidget(self.details)

        layout = QVBoxLayout()
        layout.setContentsMargins(16, 14, 16, 16)
        layout.setSpacing(12)
        layout.addLayout(top)
        layout.addWidget(self.tabs, 3)
        layout.addLayout(result)
        layout.addLayout(row)
        layout.addWidget(self.log, 1)
        body = QWidget()
        body.setLayout(layout)
        self.setCentralWidget(body)
        if direct:
            self.sign_button.hide()
        self.scan()
        if direct:
            self.connect_directly()
        elif self.client_id:
            self.restore_login()

    # --- building ---

    def build_upload(self):
        self.found = QLabel("")
        self.found.setWordWrap(True)
        self.tick_all = QPushButton("Select all")
        self.tick_none = QPushButton("Select none")
        self.tick_all.clicked.connect(lambda: self.notes.tick_all(CHECKED))
        self.tick_none.clicked.connect(lambda: self.notes.tick_all(UNCHECKED))
        head = QHBoxLayout()
        head.addWidget(self.found, 1)
        head.addWidget(self.tick_all)
        head.addWidget(self.tick_none)

        self.notes = NoteTree()
        self.notes.changed.connect(self.refresh)
        self.notes.dropped.connect(self.add_paths)

        self.target_notebook = QComboBox()
        self.target_notebook.setPlaceholderText("Connecting to OneNote…")
        self.target_notebook.currentIndexChanged.connect(self.refresh)
        destination = self.form()
        destination.addRow("Send to notebook", self.target_notebook)
        destination.setRowVisible(0, bool(self.direct))
        self.notebook = QLineEdit(self.settings.value("notebook", "Saber"))
        self.section = QLineEdit()
        self.section.setPlaceholderText("Leave empty for one section per Saber folder")
        self.paper = QCheckBox("Include ruled and squared paper as a background picture")
        self.pressure = QCheckBox("Vary line width with pen pressure")
        self.pressure.setChecked(True)
        self.choose_library = QPushButton("Choose Saber's folder…")
        self.choose_library.clicked.connect(self.pick_library)
        self.rescan = QPushButton("Look again")
        self.rescan.clicked.connect(self.look_again)
        folder = QHBoxLayout()
        folder.addWidget(self.choose_library)
        folder.addWidget(self.rescan)
        folder.addStretch(1)
        form = self.form()
        form.addRow("Notebook", self.notebook)
        form.setRowVisible(0, not self.direct)
        form.addRow("Section", self.section)
        form.addRow("", self.paper)
        form.addRow("", self.pressure)
        form.addRow("Notes", folder)
        more, panel = self.more_options(form)

        self.add_files = QPushButton("Add notes…")
        self.add_files.clicked.connect(self.choose_files)
        self.preview_button = QPushButton("Preview")
        self.preview_button.setToolTip("See the result in your browser. Nothing is uploaded.")
        self.preview_button.clicked.connect(self.start_preview)
        self.upload_button = QPushButton()
        self.upload_button.setDefault(True)
        self.upload_button.clicked.connect(self.start_upload)
        actions = QHBoxLayout()
        actions.addWidget(more)
        actions.addWidget(self.add_files)
        actions.addStretch(1)
        actions.addWidget(self.preview_button)
        actions.addWidget(self.upload_button)
        return self.page(head, self.notes, destination, panel, actions)

    def build_download(self):
        self.source_notebook = QComboBox()
        self.source_notebook.currentIndexChanged.connect(self.load_sections)
        self.source_section = QComboBox()
        self.source_section.currentIndexChanged.connect(self.load_pages)
        self.pages = QListWidget()
        self.pages.setAccessibleName("Pages to bring to Saber")
        self.pages.itemChanged.connect(self.refresh)
        self.pages_label = QLabel("Pages")
        form = self.form()
        form.addRow("Notebook", self.source_notebook)
        form.addRow("Section", self.source_section)
        form.addRow(self.pages_label, self.pages)
        self.destination = QLabel("")
        self.destination.setWordWrap(True)

        self.as_loose = QRadioButton("Straight into Saber")
        self.as_archives = QRadioButton("As .sba files, to import into Saber yourself")
        self.as_archives.setChecked(True)
        self.as_loose.toggled.connect(self.refresh)
        self.join = QCheckBox('Join pages named "Name (1)", "Name (2)" … into one note')
        self.join.setChecked(True)
        self.target = QLineEdit(self.settings.value("output", self.default_output()))
        self.target.textChanged.connect(self.refresh)
        self.browse = QPushButton("Choose…")
        self.browse.clicked.connect(self.choose_target)
        where = QHBoxLayout()
        where.addWidget(self.target, 1)
        where.addWidget(self.browse)
        options = self.form()
        options.addRow("Save", self.as_loose)
        options.addRow("", self.as_archives)
        options.addRow("Folder", where)
        options.addRow("", self.join)
        more, panel = self.more_options(options)

        self.download_button = QPushButton("Bring to Saber")
        self.download_button.clicked.connect(self.start_download)
        actions = QHBoxLayout()
        actions.addWidget(more)
        actions.addStretch(1)
        actions.addWidget(self.download_button)
        spacer = QWidget()
        page = self.page(form, spacer, self.destination, panel, actions)
        self.spacer = spacer
        return page

    @staticmethod
    def form():
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        return form

    @staticmethod
    def more_options(form):
        """A button that shows and hides the settings most people never need."""
        form.setContentsMargins(0, 0, 0, 0)
        panel = QWidget()
        panel.setLayout(form)
        panel.hide()
        button = QPushButton("More options")
        button.setCheckable(True)
        button.toggled.connect(panel.setVisible)
        return button, panel

    @staticmethod
    def page(*parts):
        layout = QVBoxLayout()
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(12)
        for part in parts:
            if isinstance(part, QWidget):
                stretch = 1 if isinstance(part, NoteTree) or type(part) is QWidget and not (
                    part.layout()) else 0
                layout.addWidget(part, stretch)
            else:
                layout.addLayout(part)
        widget = QWidget()
        widget.setLayout(layout)
        return widget

    @staticmethod
    def default_output():
        documents = QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.DocumentsLocation)
        return str(Path(documents) / "From OneNote")

    # --- state ---

    def refresh(self, *_):
        busy, signed_in = self.task is not None, self.login is not None
        syncing = self.sync is not None and self.sync.task is not None
        self.tabs.setEnabled(not busy)
        self.sign_button.setEnabled(not busy)
        self.sign_button.setText("Sign out" if signed_in else "Sign in with Microsoft")
        self.stop.setVisible(busy)
        self.bar.setVisible(busy)

        count = len(self.notes.sources())
        self.notes.hint.setVisible(self.notes.topLevelItemCount() == 0)
        self.tick_all.setVisible(self.notes.topLevelItemCount() > 0)
        self.tick_none.setVisible(self.notes.topLevelItemCount() > 0)
        self.preview_button.setEnabled(count > 0)
        self.upload_button.setEnabled(
            count > 0 and not syncing
            and (not self.direct or self.target_notebook.currentIndex() >= 0))
        self.upload_button.setText(
            f"Send {count} {'note' if count == 1 else 'notes'} to OneNote" if count
            else "Send to OneNote")

        one_section = self.source_section.currentIndex() > 0
        self.pages.setVisible(one_section)
        self.pages_label.setVisible(one_section)
        self.spacer.setVisible(not one_section)
        for box in (self.source_notebook, self.source_section):
            box.setEnabled(signed_in)
        self.source_notebook.setPlaceholderText(
            "Choose a notebook" if signed_in else
            "Connecting to OneNote…" if self.direct else "Sign in to see your notebooks")
        loose = self.as_loose.isChecked()
        self.as_loose.setEnabled(self.library is not None)
        self.target.setEnabled(not loose)
        self.browse.setEnabled(not loose)
        self.destination.setText(
            "The notes will appear in Saber by themselves." if loose else
            f"The notes will be saved as .sba files in {self.target.text().strip()}. "
            "Open them in Saber with Import note.")
        self.download_button.setText(
            "Bring to Saber" if signed_in or self.direct else "Sign in with Microsoft")
        self.download_button.setEnabled(not (signed_in or self.direct) or not syncing and (
            self.source_notebook.currentIndex() >= 0
            and (loose or bool(self.target.text().strip()))
            and (not one_section or bool(self.checked_pages()))))

    def in_background(self, function, done, failed=None):
        """Work that must not get in the user's way, and may fail silently."""
        task = Task(function)
        self.quiet.add(task)

        def ended(result, error):
            self.quiet.discard(task)
            if error is None:
                done(result)
            elif failed:
                failed(error)
            self.refresh()

        task.ended.connect(ended)
        task.start()

    # --- finding Saber's notes ---

    def scan(self, *_):
        chosen = self.settings.value("saber_folder", "")

        def work(task):
            folder = Path(chosen) if chosen and Path(chosen).is_dir() else find_saber_folder()
            if not folder:
                return None, [], set()
            return folder, saber.find_notes(folder), jobs.downloaded_into(folder)

        def done(result):
            first = self.library is None
            self.library, sources, from_onenote = result
            self.stale = False
            self.notes.fill(sources)
            # Sending these back would only make duplicates in OneNote.
            self.notes.untick(from_onenote)
            if self.added:
                self.notes.tick_all(UNCHECKED)
                self.notes.add(self.added)
            self.notes.hint.setText(NoteTree.HINT)
            count = len(sources)
            if count:
                self.found.setText(f"Found {count} {'note' if count == 1 else 'notes'} in Saber")
                self.found.setToolTip(str(self.library))
            else:
                self.found.setText("Saber has no notes yet" if self.library else "")
            if self.library and first:
                self.as_loose.setChecked(True)
            elif not self.library:
                self.as_archives.setChecked(True)
            if self.sync:
                self.sync.refresh()

        self.run("Looking for your Saber notes…", work, done)

    def look_again(self):
        self.scan()
        if self.direct:
            self.connect_directly()

    def pick_library(self):
        folder = QFileDialog.getExistingDirectory(
            self, "Choose the folder where Saber keeps its notes", str(self.library or ""))
        if folder:
            self.settings.setValue("saber_folder", folder)
            self.scan()

    def add_paths(self, paths):
        """Add notes the user picked, and leave only picked notes ticked."""
        paths = [p for p in map(Path, paths) if p.is_dir() or p.suffix.lower() in NOTE_FILES]
        if not paths:
            self.status.setText("Those aren't Saber notes. Look for .sba, .sbn2 or .sbn files.")
            return

        def done(sources):
            if not self.added:
                self.notes.tick_all(UNCHECKED)
            self.added += sources
            self.notes.add(sources)

        self.run("Adding notes…", lambda task: jobs.find_all(paths, keep_names=True), done)

    def run(self, message, function, done, failed=None):
        """Start background work. done gets its result, on this thread."""
        if self.task:
            return
        task = self.task = Task(function)
        self.show_folder.hide()
        self.log.clear()
        self.details.setChecked(False)
        self.details.hide()
        self.status.setText(message)
        self.message = message
        self.bar.setRange(0, 0)
        task.said.connect(self.log.appendPlainText)
        task.progressed.connect(self.show_progress)
        task.ended.connect(lambda result, error: self.finish(task, result, error, done, failed))
        self.refresh()
        task.start()

    def show_progress(self, done, total):
        self.bar.setRange(0, total)
        self.bar.setValue(done)

    def finish(self, task, result, error, done, failed):
        if task is not self.task:
            return  # it was abandoned
        self.task = None
        if self.status.text() in (self.message, "Stopping…"):  # else it says something newer
            self.status.setText("")
        if error is None:
            done(result)
        elif isinstance(error, jobs.Cancelled):
            self.status.setText("Stopped. Start again to carry on; finished work is skipped.")
        elif isinstance(error, graph.SignInExpired):
            self.signed_out()
            self.status.setText("Your sign-in has expired. Sign in and start again; "
                                "finished work is skipped.")
        elif failed:
            failed(error)
        else:
            if not isinstance(error, (graph.GraphError, saber.SaberError, OSError)):
                self.log.appendPlainText("".join(traceback.format_exception(error)))
            self.status.setText(f"That didn't work: {error}")
        self.details.setVisible(bool(self.log.toPlainText()))
        self.refresh()

    def cancel(self):
        if not self.task:
            return
        self.task.cancel()
        if getattr(self.task, "abandon", False):
            # Waiting for the browser can't be interrupted, so just stop listening.
            self.task = None
            if not config.CLIENT_ID:
                self.settings.remove("client_id")
                self.setup_problem = (
                    "<b>Did Microsoft show an error in the browser?</b> Check that every step "
                    "matches, above all the account types and the redirect address.")
            self.status.setText("Sign-in cancelled.")
            self.refresh()
        else:
            self.status.setText("Stopping…")

    # --- staying in the background ---

    def build_tray(self):
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self.tray = QSystemTrayIcon(self.windowIcon() or QIcon(), self)
        self.tray.setIcon(QIcon(str(Path(__file__).with_name("icon.png"))))
        self.tray.setToolTip(TITLE)
        menu = QMenu(self)
        menu.addAction("Open", self.bring_up)
        menu.addAction("Sync now", self.sync.sync_now)
        menu.addAction("Quit", self.quit)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(
            lambda why: why != QSystemTrayIcon.ActivationReason.Context and self.bring_up())
        self.tray.show()

    def bring_up(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def quit(self):
        self.tray.hide()
        self.tray = None
        self.close()
        QApplication.quit()

    def closeEvent(self, event):
        if self.tray and self.sync.on:
            event.ignore()
            self.hide()
            if self.settings.value("told_about_tray", "false") != "true":
                self.settings.setValue("told_about_tray", "true")
                self.tray.showMessage(TITLE, "Sync keeps running here. Right-click the icon to quit.")
            return
        if self.task:
            self.task.cancel()
        self.settings.setValue("notebook", self.notebook.text())
        self.settings.setValue("output", self.target.text())
        super().closeEvent(event)
        if self.tray:  # sync is off, so there is nothing left to do
            self.tray.hide()
            QApplication.quit()

    # --- signing in ---

    @property
    def client_id(self):
        return config.CLIENT_ID or self.settings.value("client_id", "")

    def restore_login(self):
        client_id = self.client_id

        def work(task):
            login = self.login_factory(client_id)
            return login if login.silent() else None

        self.in_background(work, lambda login: login and self.signed_in(login))

    def toggle_sign_in(self):
        if self.login:
            graph.sign_out()
            self.signed_out()
            self.refresh()
        else:
            self.sign_in()

    def sign_in(self, then=None):
        """Ask the user to sign in, then carry on with what they wanted to do."""
        if not self.client_id and sys.platform == "win32":
            QMessageBox.information(
                self, "OneNote is needed",
                "The app works with the OneNote program, which isn't installed on this "
                'computer.<p>Get it for free from <a href="https://www.onenote.com/download">'
                "onenote.com/download</a>, open it once, and start this app again.</p><p>The "
                "older “OneNote for Windows 10” app doesn't work.</p>")
            return
        if not self.client_id:
            dialog = SetupDialog(self, self.setup_problem)
            self.setup_problem = ""
            if not dialog.exec():
                return
            self.settings.setValue("client_id", dialog.client_id)
        client_id = self.client_id

        def work(task):
            login = self.login_factory(client_id)
            login.sign_in()
            return login

        def failed(error):
            message = explain(error)
            if not config.CLIENT_ID:
                self.settings.remove("client_id")  # show the setup again next time
                self.setup_problem = f"<b>Last time it didn't work.</b> {message}"
            self.status.setText(message)

        def done(login):
            self.signed_in(login)
            if then:
                then()

        self.run("Finish signing in in your browser…", work, done, failed)
        if self.task:
            self.task.abandon = True

    def signed_in(self, login):
        self.login = login
        self.account.setText(f"Signed in as {login.account}")
        self.load_notebooks()

    def signed_out(self):
        self.login = None
        self.account.setText("Not signed in")
        self.fill(self.source_notebook, [])
        self.fill(self.source_section, [])
        self.pages.clear()

    def client(self, task):
        if self.direct:
            task.connection = self.direct()  # closed when the task ends
            return task.connection
        return jobs.connect(self.login, task)

    # --- OneNote on this computer ---

    def connect_directly(self, *_):
        self.account.setText("Connecting to OneNote…")

        def done(notebooks):
            self.login = True
            self.account.setText("Using OneNote on this computer")
            self.sign_button.hide()
            items = [(n["displayName"], n) for n in notebooks]
            self.fill(self.source_notebook, items)
            self.fill(self.target_notebook, items)
            self.sync.set_notebooks([n["displayName"] for n in notebooks])
            names = [n["displayName"] for n in notebooks]
            last = self.settings.value("direct_notebook", "")
            if names:
                choice = next((n for n in (last, "Saber") if n in names), names[0])
                self.target_notebook.setCurrentIndex(names.index(choice))
            else:
                self.status.setText("No notebook is open in OneNote. Open one there, then click "
                                    "More options and Look again.")

        def failed(error):
            self.account.setText("Not connected to OneNote")
            self.target_notebook.setPlaceholderText("Not connected")
            self.log.appendPlainText(str(error))
            self.details.show()
            self.status.setText(f"{error} Then click More options and Look again.")

        self.in_background(lambda task: self.client(task).notebooks(), done, failed)

    # --- Saber to OneNote ---

    def choose_files(self):
        files, _ = QFileDialog.getOpenFileNames(
            self, "Add Saber notes", self.settings.value("input", ""),
            "Saber notes (*.sba *.sbn2 *.sbn *.zip)")
        if files:
            self.settings.setValue("input", str(Path(files[0]).parent))
            self.add_paths(files)

    def options(self):
        return Options(pressure=self.pressure.isChecked(),
                       paper="always" if self.paper.isChecked() else "auto")

    def start_preview(self):
        sources, options = self.notes.sources(), self.options()
        output = Path(tempfile.mkdtemp(prefix="saber2onenote-"))

        def done(result):
            self.status.setText(self.summary(result, "preview", "previews", "ready"))
            if result.files:
                self.last_folder = output
                self.show_folder.show()
                open_path(result.files[0] if len(result.files) == 1 else output)

        self.run("Making previews…", lambda task: jobs.make_previews(
            sources, output, options, task), done)

    def start_upload(self):
        if not self.login and not self.direct:
            self.sign_in(then=self.start_upload)
            return
        sources, options = self.notes.sources(), self.options()
        notebook = (self.target_notebook.currentText() if self.direct else
                    self.notebook.text().strip() or "Saber")
        if self.direct:
            self.settings.setValue("direct_notebook", notebook)
        section = self.section.text().strip() or None
        self.run(
            "Sending to OneNote…",
            lambda task: jobs.upload(
                self.client(task), sources, notebook, section, options, reporter=task),
            lambda result: self.status.setText(self.summary(
                result, "page", "pages", f"added to the notebook “{notebook}”")))

    # --- OneNote to Saber ---

    @staticmethod
    def fill(box, items):
        box.blockSignals(True)
        box.clear()
        for text, data in items:
            box.addItem(text, data)
        box.setCurrentIndex(-1)
        box.blockSignals(False)

    def load_notebooks(self):
        def done(notebooks):
            if self.login:
                self.fill(self.source_notebook, [(n["displayName"], n) for n in notebooks])

        self.in_background(lambda task: self.client(task).notebooks(), done)

    def load_sections(self, *_):
        notebook = self.source_notebook.currentData()
        self.fill(self.source_section, [])
        self.pages.clear()
        if not notebook:
            return

        def done(sections):
            self.fill(self.source_section, [("All sections", None)] + [
                (" / ".join(path), (path, i)) for path, i in sections])
            self.source_section.blockSignals(True)
            self.source_section.setCurrentIndex(0)
            self.source_section.blockSignals(False)

        self.run("Loading sections…",
                 lambda task: list(self.client(task).sections(notebook["id"])), done)

    def load_pages(self, *_):
        self.pages.clear()
        section = self.source_section.currentData()
        self.refresh()
        if not section:
            return

        def done(found):
            self.pages.blockSignals(True)
            for page in found:
                item = QListWidgetItem((page.get("title") or "").strip() or "Untitled")
                item.setData(ROLE, page["id"])
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(CHECKED)
                self.pages.addItem(item)
            self.pages.blockSignals(False)

        self.run("Loading pages…", lambda task: self.client(task).pages(section[1]), done)

    def checked_pages(self):
        items = (self.pages.item(i) for i in range(self.pages.count()))
        return {i.data(ROLE) for i in items
                if i.checkState() == CHECKED}

    def choose_target(self):
        folder = QFileDialog.getExistingDirectory(self, "Save notes in", self.target.text())
        if folder:
            self.target.setText(folder)

    def start_download(self):
        if not self.login and not self.direct:
            self.sign_in()
            return
        notebook = self.source_notebook.currentData()
        section = self.source_section.currentData()
        page_ids = self.checked_pages() if section else None
        join, loose = self.join.isChecked(), self.as_loose.isChecked()
        output = self.library if loose else Path(self.target.text().strip()).expanduser()

        def done(result):
            self.status.setText(self.summary(
                result, "note", "notes", "added to Saber" if loose else "saved"))
            self.stale = loose
            if not loose and output.is_dir():
                self.last_folder = output
                self.show_folder.show()

        self.run(
            "Bringing your notes over…",
            lambda task: jobs.download(
                self.client(task), notebook, output, [section] if section else None,
                page_ids=page_ids, join_numbered=join, loose=loose, reporter=task),
            done)

    # --- the rest ---

    @staticmethod
    def summary(result, one, many, verb):
        text = f"{result.done} {one if result.done == 1 else many} {verb}."
        if result.skipped:
            text += f" {result.skipped} already done earlier."
        if result.failed:
            text += f" {result.failed} failed; see Details."
        return text

    def show_about(self):
        QMessageBox.about(
            self, f"About {TITLE}",
            f"<b>{TITLE} {__version__}</b><p>Converts handwritten notes between Saber and "
            "OneNote, keeping the ink editable.</p><p>An independent project, not made or "
            "endorsed by Microsoft or the makers of Saber. Notes go directly between Saber and "
            "your own OneNote.</p>")


def main():
    if sys.platform == "win32":
        import ctypes

        # Gives the app its own taskbar icon when it runs from source.
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("saber2onenote")
    application = QApplication(sys.argv[:1])
    application.setApplicationName(TITLE)
    application.setWindowIcon(QIcon(str(Path(__file__).with_name("icon.png"))))
    lock = QLockFile(str(graph.CONFIG_DIR / "app.lock"))
    if "--self-test" not in sys.argv:
        graph.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        if not lock.tryLock(100):  # it's running already: ask that one to show itself
            (graph.CONFIG_DIR / "show").touch()
            return 0
    if sys.platform.startswith("linux"):
        application.setStyle(QStyleFactory.create("Fusion"))
    window = Window(direct=desktop.DesktopOneNote if desktop.available() else None)
    if not ("--background" in sys.argv and window.tray and window.sync.on):
        window.show()
    application.setQuitOnLastWindowClosed(window.tray is None)

    def asked_to_show():
        signal = graph.CONFIG_DIR / "show"
        if signal.exists():
            signal.unlink(missing_ok=True)
            window.bring_up()

    watcher = QTimer(window)
    watcher.timeout.connect(asked_to_show)
    watcher.start(1000)
    if "--self-test" in sys.argv:  # used by the build to check that the package starts
        return self_test()
    return application.exec()


def self_test():
    """Exercise the bundled libraries once. Exits with 0 when they all work."""
    import io

    import msal
    from PIL import Image

    from . import images

    if sys.platform == "win32":  # the helper and Microsoft's ink format
        bridge = desktop.Bridge()
        try:
            data = bridge.call("ink", "3 1 2 3 255 0 0 10 10 0.5 20 30 0.7").split()[4]
            if len(bridge.call("readink", data).splitlines()) != 2:
                return 1
        finally:
            bridge.close()
    out = io.BytesIO()
    Image.new("RGB", (30, 40), "red").save(out, "PDF")
    svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="9" height="9"/>'
    for kind, data in ((".pdf", out.getvalue()), (".svg", svg)):
        images.render(saber.Image(kind, data, 0, 0, 0, 0), 20, 20)
    return 0 if msal.__version__ else 1


if __name__ == "__main__":
    raise SystemExit(main())
