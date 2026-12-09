"""Start-up: building the main window shows no stray windows."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import logging
import tempfile
import unittest
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QSettings
from PySide6.QtWidgets import QApplication, QWidget

from long_core_gui.infrastructure import ApplicationConfig
from long_core_gui.services import WorkspaceRepository
from long_core_gui.ui.main_window import MainWindow

APP = QApplication.instance() or QApplication([])


class _ShownWindows(QObject):
    def __init__(self) -> None:
        super().__init__()
        self.shown: list[str] = []

    def eventFilter(self, obj, event):  # noqa: N802 (Qt name)
        if event.type() == QEvent.Type.Show and isinstance(obj, QWidget) and obj.isWindow():
            self.shown.append(f"{type(obj).__name__} {obj.objectName()!r}")
        return False


class StartupTests(unittest.TestCase):
    def test_building_the_window_flashes_no_other_windows(self):
        spy = _ShownWindows()
        APP.installEventFilter(spy)
        temp = tempfile.TemporaryDirectory()
        try:
            window = MainWindow(
                ApplicationConfig(), WorkspaceRepository(Path(temp.name) / "data"),
                logging.getLogger("test_startup"),
                settings=QSettings(str(Path(temp.name) / "ui.ini"), QSettings.Format.IniFormat),
            )
            self.assertEqual(spy.shown, [], "widgets shown as their own windows before the main window")
            window.show()
            APP.processEvents()
            self.assertEqual(spy.shown, ["MainWindow ''"])
            window.close()
            window.deleteLater()
            APP.processEvents()
        finally:
            APP.removeEventFilter(spy)
            temp.cleanup()


if __name__ == "__main__":
    unittest.main()
