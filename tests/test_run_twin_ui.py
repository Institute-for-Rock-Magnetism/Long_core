"""The Run page embeds the display-only twin next to the action plan."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import logging
from pathlib import Path
import tempfile
import unittest

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication, QSplitter

from long_core_gui.app import APP_USER_MODEL_ID, ICON_PATH
from long_core_gui.domain import HomingPolicy, MeasurementMode
from long_core_gui.infrastructure import ApplicationConfig
from long_core_gui.services import WorkspaceRepository
from long_core_gui.ui.main_window import MainWindow
from long_core_gui.ui.twin.compact import RunTwinPanel
from test_run_engine import pump_until

APP = QApplication.instance() or QApplication([])


class RunPageTwinTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.repo = WorkspaceRepository(Path(self.temp.name) / "data")
        self.ui_settings = QSettings(str(Path(self.temp.name) / "ui.ini"), QSettings.Format.IniFormat)
        self.window = MainWindow(
            ApplicationConfig(simulation_speed=1000),
            self.repo,
            logging.getLogger("test_run_twin"),
            settings=self.ui_settings,
        )
        self.window.show()
        APP.processEvents()

    def tearDown(self):
        from long_core_gui.ui.theme import LIGHT_THEME, apply_theme

        if self.window.engine.active:
            self.window.engine.abort()
            pump_until(lambda: not self.window.engine.active)
        self.window.close()
        self.window.deleteLater()
        apply_theme(LIGHT_THEME)
        APP.processEvents()
        self.temp.cleanup()

    def add_recipe(self):
        queue = self.window.pages["Queue"]
        queue.sample_id.setText("CORE-01")
        queue.mode.setCurrentText(MeasurementMode.DISCRETE.value)
        queue.positions.setText("0, 10, 20")
        queue.add_step()

    def test_run_page_has_twin_above_resizable_plan(self):
        run = self.window.pages["Run"]
        self.assertIsInstance(run.twin, RunTwinPanel)
        self.assertIsInstance(run.split, QSplitter)
        self.assertIs(run.split.widget(0), run.twin)
        self.assertIs(run.split.widget(1), run.lower_split)
        self.assertFalse(run.split.childrenCollapsible())

    def test_twin_timer_runs_only_while_run_page_visible(self):
        run = self.window.pages["Run"]
        self.assertFalse(run.twin._timer.isActive())
        self.window.show_page("Run")
        APP.processEvents()
        self.assertTrue(run.twin._timer.isActive())
        self.window.show_page("Overview")
        APP.processEvents()
        self.assertFalse(run.twin._timer.isActive())

    def test_full_view_button_opens_twin_page(self):
        self.window.show_page("Run")
        self.window.pages["Run"].twin.full_view.click()
        self.assertIs(self.window.stack.currentWidget(), self.window.pages["Twin"])

    def test_run_highlights_actions_and_twin_summary_follows_queue(self):
        self.add_recipe()
        self.window.show_page("Run")
        run = self.window.pages["Run"]
        run.homing.setCurrentText(HomingPolicy.NEVER.value)
        self.window.start_run()
        pump_until(lambda: bool(run.actions.extraSelections()) or not self.window.engine.active)
        if self.window.engine.active:
            selections = run.actions.extraSelections()
            self.assertGreaterEqual(selections[0].cursor.blockNumber(), 0)
        # Homing Never still homes once before the run (start_run's pre-run homing),
        # so the summary names the sample once the run reaches it.
        pump_until(lambda: run.twin.refresh() or "CORE-01" in run.twin.summary.text() or not self.window.engine.active)
        if self.window.engine.active:
            self.assertIn("CORE-01", run.twin.summary.text())
        pump_until(lambda: not self.window.engine.active)
        self.assertEqual(run.actions.extraSelections(), [])
        for size in ((1440, 900), (1080, 700)):
            self.window.resize(*size)
            APP.processEvents()
            self.assertFalse(run.grab().isNull())

    def test_highlight_out_of_range_clears(self):
        run = self.window.pages["Run"]
        run.actions.setPlainText("001  A\n002  B")
        run.highlight_action(2)
        selections = run.actions.extraSelections()
        self.assertEqual(len(selections), 1)
        self.assertEqual(selections[0].cursor.blockNumber(), 1)
        run.highlight_action(99)
        self.assertEqual(run.actions.extraSelections(), [])

    def test_windows_taskbar_identity_and_icon(self):
        self.assertTrue(ICON_PATH.exists())
        self.assertTrue(APP_USER_MODEL_ID)

    def test_run_page_station_labels_not_clipped_at_1080x700(self):
        self.window.resize(1080, 700)
        self.window.show_page("Run")
        APP.processEvents()
        run = self.window.pages["Run"]
        self.assertFalse(run.grab().isNull())
        self.assertIsNotNone(run.twin.schematic.last_station_labels_bottom)
        self.assertLessEqual(
            run.twin.schematic.last_station_labels_bottom,
            run.twin.schematic.height(),
        )

    def test_run_page_current_state_shows_state_elapsed_and_action(self):
        clock = [100.0]
        run = self.window.pages["Run"]
        run.set_clock(lambda: clock[0])
        self.add_recipe()
        self.window.show_page("Run")
        run.homing.setCurrentText(HomingPolicy.NEVER.value)
        APP.processEvents()

        self.assertEqual(run.state.text(), "Idle")
        self.assertEqual(run.elapsed.text(), "Not started")
        self.assertEqual(run.current_action.text(), "No active action")
        self.assertEqual(run.mode_pill.text(), "Simulated")

        # Highlighting an action updates the current-action readout and keeps the amber band.
        run.highlight_action(1)
        selections = run.actions.extraSelections()
        self.assertEqual(len(selections), 1)
        self.assertEqual(selections[0].format.background().color().red(), 242)
        self.assertNotEqual(run.current_action.text(), "No active action")
        self.assertTrue(run.actions.document().findBlockByNumber(0).text().endswith(run.current_action.text()))
        self.assertEqual(run.step_count.text(), f"1 of {run.actions.document().blockCount()}")

        # Starting and completing a run updates elapsed time and status pill.
        self.window.start_run()
        clock[0] = 105.0
        pump_until(lambda: not self.window.engine.active)
        APP.processEvents()
        self.assertEqual(run.state.text(), "Completed")
        self.assertEqual(run.elapsed.text(), "00:05")
        self.assertEqual(run.current_action.text(), "All actions completed")
        self.assertEqual(run.twin.prov_pill.text(), "Simulated")
        self.assertEqual(run.twin.prov_pill.property("state"), "simulated")


if __name__ == "__main__":
    unittest.main()
