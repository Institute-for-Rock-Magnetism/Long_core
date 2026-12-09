"""Run flow: starting a run from any page shows it live on the Run page."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import logging
import tempfile
import unittest
from pathlib import Path

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from long_core_gui.domain import MeasurementMode
from long_core_gui.infrastructure import ApplicationConfig
from long_core_gui.services import WorkspaceRepository
from long_core_gui.ui.main_window import MainWindow
from test_run_engine import pump_until

APP = QApplication.instance() or QApplication([])


class RunFlowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        settings = QSettings(str(Path(self.temp.name) / "ui.ini"), QSettings.Format.IniFormat)
        self.window = MainWindow(
            ApplicationConfig(simulation_speed=1000), WorkspaceRepository(Path(self.temp.name) / "data"),
            logging.getLogger("test_run_flow"), settings=settings,
        )
        self.window.show()
        APP.processEvents()

    def tearDown(self):
        if self.window.engine.active:
            self.window.engine.abort()
            pump_until(lambda: not self.window.engine.active)
        self.window.close()
        self.window.deleteLater()
        APP.processEvents()
        self.temp.cleanup()

    def test_starting_from_the_queue_switches_to_the_run_page(self):
        queue = self.window.pages["Queue"]
        queue.sample_id.setText("CORE-01")
        queue.mode.setCurrentText(MeasurementMode.DISCRETE.value)
        queue.positions.setText("0, 10")
        queue.add_step()
        self.window.show_page("Queue")
        self.assertTrue(queue.start_run_button.isEnabled())
        queue.start_run_button.click()
        self.assertTrue(self.window.engine.active)
        self.assertIs(self.window.stack.currentWidget(), self.window.pages["Run"])
        APP.processEvents()
        self.assertFalse(queue.start_run_button.isEnabled())

    def test_nothing_to_run_stays_put(self):
        self.window.show_page("Queue")
        self.assertFalse(self.window.pages["Queue"].start_run_button.isEnabled())
        self.window.start_run()
        self.assertFalse(self.window.engine.active)
        self.assertIs(self.window.stack.currentWidget(), self.window.pages["Queue"])


if __name__ == "__main__":
    unittest.main()
