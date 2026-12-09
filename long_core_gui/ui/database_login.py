"""Sign-in dialog for the IRM database: each person uses their own login.

The password is handed to the connection once and never saved or kept.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from PySide6.QtWidgets import (
    QCheckBox, QDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QVBoxLayout, QWidget,
)

from .widgets import button


@dataclass(frozen=True)
class Credentials:
    login: str
    password: str
    remember_login: bool

    def __repr__(self) -> str:  # never show the password in logs or tracebacks
        return f"Credentials(login={self.login!r}, password='***', remember_login={self.remember_login})"


# (suggested login, where the database is) -> credentials, or None when cancelled
CredentialsPrompt = Callable[[str, str], "Credentials | None"]


class SignInDialog(QDialog):
    def __init__(self, login: str, target: str, parent: QWidget | None = None, *, remember: bool = True) -> None:
        super().__init__(parent)
        self.setWindowTitle("Sign in to the IRM database")
        self.setMinimumWidth(440)
        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        intro = QLabel(
            "Use the user name and password you were given for the IRM lab database, "
            "where your specimens are recorded."
        )
        intro.setWordWrap(True)
        # The ODBC detail is for whoever maintains the setup, not for everyday users.
        intro.setToolTip(f"Connection: {target}. Change it on the Database page, under Connection settings.")
        self.target = target
        layout.addWidget(intro)

        form = QFormLayout()
        self.login = QLineEdit(login)
        self.login.setPlaceholderText("User name")
        self.login.setAccessibleName("User name")
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.password.setPlaceholderText("Password")
        self.password.setAccessibleName("Password")
        form.addRow("User name", self.login)
        form.addRow("Password", self.password)
        layout.addLayout(form)

        self.show_password = QCheckBox("Show password")
        self.show_password.toggled.connect(
            lambda shown: self.password.setEchoMode(
                QLineEdit.EchoMode.Normal if shown else QLineEdit.EchoMode.Password
            )
        )
        self.remember = QCheckBox("Remember my user name on this computer")
        self.remember.setChecked(remember)
        layout.addWidget(self.show_password)
        layout.addWidget(self.remember)
        note = QLabel("Your password is used only to sign in. It is never saved.")
        note.setObjectName("mutedNote")
        note.setWordWrap(True)
        layout.addWidget(note)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.cancel_button = button("Cancel", "secondary")
        self.cancel_button.clicked.connect(self.reject)
        self.sign_in_button = button("Sign in", "primary")
        self.sign_in_button.setDefault(True)
        self.sign_in_button.clicked.connect(self.accept)
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.sign_in_button)
        layout.addLayout(buttons)

        self.login.textChanged.connect(self._update)
        self.password.textChanged.connect(self._update)
        self._update()
        (self.password if login else self.login).setFocus()

    def _update(self) -> None:
        self.sign_in_button.setEnabled(bool(self.login.text().strip() and self.password.text()))

    def accept(self) -> None:
        if self.sign_in_button.isEnabled():
            super().accept()

    def credentials(self) -> Credentials:
        return Credentials(self.login.text().strip(), self.password.text(), self.remember.isChecked())


def ask_credentials(parent: QWidget, remember: bool = True) -> CredentialsPrompt:
    """A prompt for ``DatabaseSession.connect`` that shows the sign-in dialog."""

    def prompt(login: str, target: str) -> Credentials | None:
        dialog = SignInDialog(login, target, parent, remember=remember)
        try:
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return None
            return dialog.credentials()
        finally:
            dialog.password.clear()
            dialog.deleteLater()

    return prompt
