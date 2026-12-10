"""Long Core's update identity and instrument install guard."""

from collections.abc import Callable
from pathlib import Path
import sys

from PySide6.QtCore import Qt, Slot
from PySide6.QtWidgets import QMessageBox, QProgressDialog, QWidget

from long_core_gui.labupdate.config import UpdateConfig
from long_core_gui.labupdate.qt import Updater


REPO = "Institute-for-Rock-Magnetism/Long_core"
# Release signing key (tools/release_signing.py, made 2026-12-10). The private
# key stays outside the repository, on the release machine; see docs/releases.md.
PUBLIC_KEY = "RWSk43y1Ud1sW+Mp8XMFLkuJVYEamteSzWDTaEWwY8VZ+/4jNcgZ6qyn"


def update_config() -> UpdateConfig:
    return UpdateConfig(
        "Long Core Control", REPO, PUBLIC_KEY,
        settings_org="Institute for Rock Magnetism",
        settings_app="Long Core Control",
    )


def long_core_busy_reason(window) -> str | None:
    if window.engine.active:
        return "A run is active"
    commissioning_page = window.pages.get("Commissioning")
    if getattr(commissioning_page, "track_busy", False):
        return "A sample-handler motor command is running"
    if getattr(commissioning_page, "busy", False):
        return "A serial probe is running"
    return None


def _is_onefile() -> bool:
    if not getattr(sys, "frozen", False):
        return False
    runtime = getattr(sys, "_MEIPASS", None)
    if runtime is None:
        return True
    executable = Path(sys.executable).resolve()
    bundle_root = executable.parent
    if sys.platform == "darwin":
        bundle_root = next((p for p in executable.parents if p.suffix == ".app"), bundle_root)
    return not Path(runtime).resolve().is_relative_to(bundle_root)


class _InstallProgressDialog(QProgressDialog):
    def reject(self):
        pass

    def closeEvent(self, event):
        event.ignore()


class InstrumentUpdater(Updater):
    """Require operator confirmation and an idle instrument before staging."""

    def __init__(
        self, config, version, parent=None, *,
        busy_reason: Callable[[], str | None], confirm=None, notify=None,
        allow_install: bool = True, show_install_progress: bool = True, **kwargs,
    ):
        install_disabled = not allow_install or _is_onefile()
        if install_disabled:
            kwargs["root"] = None
        super().__init__(config, version, parent, **kwargs)
        if install_disabled:
            # The shared updater treats root=None as a request for auto-detection.
            self.root = None
        if not self.prefs.contains("updates/auto_download"):
            self.prefs.setValue("updates/auto_download", False)

        self._busy_reason = busy_reason
        self._confirm = confirm if confirm is not None else self._confirm_install
        self._notify = notify if notify is not None else self._notify_postponed
        self._dialog_parent = parent if isinstance(parent, QWidget) else None
        self._install_progress = None
        if show_install_progress:
            self.stateChanged.connect(self._show_install_progress)
            self._show_install_progress(self.state)

    @Slot()
    def install(self):
        if self.state.status != "ready":
            return super().install()
        reason = self._busy_reason()
        if reason:
            self._notify(reason)
            return
        if not self._confirm(self.state.info.version):
            return
        reason = self._busy_reason()
        if reason:
            self._notify(reason)
            return
        super().install()

    @Slot(object)
    def _result(self, event):
        if event[0] == "installed" and self._install_progress is not None:
            # The dialog rejects close events, so hide it before Qt tries to quit.
            self._install_progress.hide()
            self._install_progress.setWindowModality(Qt.WindowModality.NonModal)
        super()._result(event)

    def _confirm_install(self, version):
        answer = QMessageBox.question(
            self._dialog_parent,
            "Install update",
            f"Install v{version.removeprefix('v')}? {self.config.app_name} will close and restart.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        return answer == QMessageBox.StandardButton.Yes

    def _notify_postponed(self, reason):
        QMessageBox.information(self._dialog_parent, "Update postponed", reason)

    @Slot(object)
    def _show_install_progress(self, state):
        if state.status != "installing":
            if self._install_progress is not None:
                self._install_progress.hide()
            return
        if self._install_progress is None:
            dialog = _InstallProgressDialog(self._dialog_parent)
            dialog.setLabelText("Installing update\u2026")
            dialog.setCancelButton(None)
            dialog.setRange(0, 0)
            dialog.setWindowModality(Qt.WindowModality.ApplicationModal)
            dialog.setWindowFlag(Qt.WindowType.WindowCloseButtonHint, False)
            self._install_progress = dialog
        self._install_progress.show()
