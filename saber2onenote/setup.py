"""The guided one-time setup for a copy of the app without a built-in client ID."""

import re

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QVBoxLayout,
)

REGISTER_PAGE = ("https://entra.microsoft.com/#view/Microsoft_AAD_RegisteredApps/"
                 "CreateApplicationBlade/quickStartType~/null/isMSAApp~/false")
CLIENT_ID = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", re.I)


class SetupDialog(QDialog):
    def __init__(self, parent=None, problem=""):
        super().__init__(parent)
        self.setWindowTitle("Connect the app to Microsoft")
        self.setMinimumWidth(600)
        self.clipboard = QGuiApplication.clipboard()
        self.ignored = self.clipboard.text().strip()  # whatever was copied earlier

        intro = self.text(
            "Microsoft wants to know every app that opens OneNote, so this one has to be "
            "registered once. It's one short form. After the ID is built into the app, the "
            "people you share it with never see this.")
        warning = self.text(problem)
        warning.setVisible(bool(problem))

        steps = QGridLayout()
        steps.setColumnStretch(1, 1)
        steps.setHorizontalSpacing(12)
        steps.setVerticalSpacing(14)
        open_page = QPushButton("Open Microsoft's page")
        open_page.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(REGISTER_PAGE)))
        self.step(steps, "Open the page and sign in. If you land somewhere else, press the "
                         "button again after signing in.", open_page)
        self.step(steps, "Under <b>Name</b>, enter <b>Saber OneNote Converter</b>",
                  self.copy_button("Saber OneNote Converter"))
        self.step(steps, "Under <b>account types</b>, choose the option that includes "
                         "<b>any tenant</b> and <b>personal Microsoft accounts</b>")
        self.step(steps, "Under <b>Redirect URI</b>, choose <b>Public client/native</b> in the "
                         "list and enter <b>http://localhost</b> next to it",
                  self.copy_button("http://localhost"))
        self.step(steps, "Click <b>Register</b>. On the next page, copy the <b>Application "
                         "(client) ID</b>. The app notices it by itself.")

        self.field = QLineEdit()
        self.field.setPlaceholderText("Application (client) ID")
        self.field.setAccessibleName("Application (client) ID")
        self.field.textChanged.connect(self.check)
        self.hint = self.text("")
        help_text = self.text(
            "<b>Stuck?</b> If Microsoft says you need an Azure account, create one there "
            "first. If a school or work account isn't allowed to do this, use a personal one.")

        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.go = self.buttons.addButton(
            "Continue to sign-in", QDialogButtonBox.ButtonRole.AcceptRole)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(14)
        for widget in (warning, intro):
            layout.addWidget(widget)
        layout.addLayout(steps)
        for widget in (self.field, self.hint, help_text, self.buttons):
            layout.addWidget(widget)
        self.clipboard.dataChanged.connect(self.look_at_clipboard)
        self.check()

    @staticmethod
    def text(content):
        label = QLabel(content)
        label.setWordWrap(True)
        return label

    def step(self, grid, content, button=None):
        row = grid.rowCount()
        grid.addWidget(QLabel(f"<b>{row}</b>"), row, 0)
        grid.addWidget(self.text(content), row, 1)
        if button:
            box = QHBoxLayout()
            box.addWidget(button)
            grid.addLayout(box, row, 2)

    def copy_button(self, value):
        button = QPushButton("Copy")
        button.setAccessibleName(f"Copy {value}")

        def copy():
            self.clipboard.setText(value)
            button.setText("Copied")

        button.clicked.connect(copy)
        return button

    def changeEvent(self, event):
        # Some systems only show the clipboard to the window in front.
        super().changeEvent(event)
        if self.isActiveWindow():
            self.look_at_clipboard()

    def look_at_clipboard(self):
        copied = self.clipboard.text().strip()
        if copied != self.ignored and CLIENT_ID.fullmatch(copied):
            self.ignored = copied
            self.field.setText(copied)

    @property
    def client_id(self):
        found = CLIENT_ID.search(self.field.text())
        return found.group(0).lower() if found else ""

    def check(self):
        self.go.setEnabled(bool(self.client_id))
        if self.client_id:
            self.hint.setText("Got it. Check that this is the <b>Application (client) ID</b>, "
                              "not the object or directory ID next to it.")
        elif self.field.text().strip():
            self.hint.setText("That isn't an ID. It should look like "
                              "1a2b3c4d-1a2b-1a2b-1a2b-1a2b3c4d5e6f.")
        else:
            self.hint.setText("Waiting for you to copy the ID…")

    def done(self, result):
        self.clipboard.dataChanged.disconnect(self.look_at_clipboard)
        super().done(result)


def explain(error):
    """Turn Microsoft's sign-in errors about the setup into something usable."""
    text = str(error)
    if "AADSTS700016" in text or "unauthorized_client" in text or "AADSTS90013" in text:
        return ("Microsoft doesn't know this ID, or it doesn't allow this kind of account. Copy "
                "the Application (client) ID again, and check the account types in step 3.")
    if "AADSTS50011" in text or "redirect_uri" in text:
        return "The redirect address is missing. Check step 4: Public client/native, http://localhost."
    if "AADSTS7000218" in text:
        return "In step 4, the list must say Public client/native, not Web."
    if "AADSTS65001" in text or "AADSTS90094" in text or "access_denied" in text:
        return ("Permission wasn't given. If this is a school or work account, its administrator "
                "may have to approve the app; a personal account doesn't need that.")
    return text[:400]
