"""Results page (live paleomag view), offscreen and against the simulated run engine only."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import logging
from pathlib import Path
import tempfile
import unittest

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from long_core_gui.domain import QueueStep, SampleMetadata
from long_core_gui.domain.models import (
    DiscreteMeasurementParameters, MeasurementMode, MeasurementType, TreatmentOrder, TreatmentType,
)
from long_core_gui.infrastructure import ApplicationConfig
from long_core_gui.services import WorkspaceRepository
from long_core_gui.services.demag_series import GEOGRAPHIC, SPECIMEN, TILT_CORRECTED
from long_core_gui.ui.main_window import MainWindow
from long_core_gui.ui.results_page import ResultsPage
from test_run_engine import pump_until

APP = QApplication.instance() or QApplication([])

ORIENTED = SampleMetadata(sample_id="UC-1", azimuth_deg=30.0, plunge_deg=10.0, bedding_strike_deg=120.0, bedding_dip_deg=20.0)
PLAIN = SampleMetadata(sample_id="UC-2")


def step(sample, treatment=TreatmentType.NONE, value=None, positions=(0.0, 10.0, 20.0)):
    return QueueStep(
        sample=sample, measurement_type=MeasurementType.MAGNETIC_MOMENT, treatment_type=treatment,
        treatment_order=TreatmentOrder.BEFORE_MEASUREMENT, measurement_mode=MeasurementMode.DISCRETE,
        treatment_value=value, discrete=DiscreteMeasurementParameters(positions_mm=positions),
    )


class ResultsPageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.repo = WorkspaceRepository(Path(self.temp.name) / "data")
        settings = QSettings(str(Path(self.temp.name) / "ui.ini"), QSettings.Format.IniFormat)
        self.window = MainWindow(
            ApplicationConfig(simulation_speed=1000), self.repo, logging.getLogger("test_results"), settings=settings,
        )
        self.window.show()
        self.page: ResultsPage = self.window.pages["Plots"]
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

    def run_queue(self):
        self.window.queue_steps = [step(ORIENTED), step(ORIENTED, TreatmentType.DEGAUSS_XYZ, 10.0), step(PLAIN)]
        self.window.show_page("Plots")
        self.window.start_run()
        pump_until(lambda: not self.window.engine.active, timeout=30)
        APP.processEvents()

    def test_page_replaces_plots_and_shows_plain_empty_states(self):
        self.assertIsInstance(self.page, ResultsPage)
        self.assertEqual(self.window.nav_buttons["Plots"].text(), "Results")
        self.window.show_page("Plots")
        self.assertEqual(self.page.status_pill.text(), "No data")
        self.assertEqual(self.page.status_pill.property("state"), "none")
        self.assertFalse(self.page.sample_combo.isEnabled())
        for plot in (self.page.equal_area, self.page.zijderveld, self.page.decay, self.page.downcore):
            self.assertFalse(plot.has_data())
            self.assertEqual(plot.empty_text, "No sample readings yet. Run a queue to see results here.")
        self.assertEqual(self.page.table.rowCount(), 0)
        for size in ((1080, 700), (1440, 900)):
            self.window.resize(*size)
            APP.processEvents()
            self.assertFalse(self.window.grab().isNull())
        self.assertFalse(self.page.show_sample("NOPE"))
        self.assertEqual(self.window.current_page_name, "Plots")

    def test_simulated_run_updates_the_page_live_and_follows_the_sample(self):
        self.window.queue_steps = [step(ORIENTED), step(ORIENTED, TreatmentType.DEGAUSS_XYZ, 10.0), step(PLAIN)]
        self.window.show_page("Plots")
        self.window.start_run()
        self.page.refresh()
        self.assertTrue(self.page._timer.isActive() or not self.window.engine.active)  # throttled while running
        pump_until(lambda: self.page.status_pill.text().startswith("LIVE"), timeout=30)
        self.assertEqual(self.page.status_pill.property("state"), "live")
        self.assertIn(self.window.engine.run_id[:8], self.page.status_pill.text())
        self.assertEqual(self.page.sample_combo.currentData(), "UC-1")
        self.assertTrue(self.page.equal_area.has_data())
        self.assertTrue(self.page.follow.isVisible())
        pump_until(lambda: not self.window.engine.active, timeout=30)
        APP.processEvents()
        run_id = self.repo.list_runs()[0]["run_id"]
        self.assertEqual(self.page.status_pill.text(), f"DONE - run {run_id[:8]}")
        self.assertEqual(self.page.sample_combo.currentData(), "UC-2")  # followed to the last sample measured
        self.assertEqual([self.page.sample_combo.itemData(i) for i in range(self.page.sample_combo.count())], ["UC-2", "UC-1"])
        self.assertFalse(self.page.follow.isVisible())

        self.assertTrue(self.page.show_sample("UC-1"))
        series = self.page.series
        self.assertEqual([p.position_mm for p in series.positions], [0.0, 10.0, 20.0])
        self.assertEqual(self.page.table.rowCount(), 2)
        self.assertEqual(self.page.table.item(1, 1).text(), "AF 10 mT")
        self.assertEqual(self.page.table.item(0, 5).text(), "1.000")
        self.assertEqual(self.page.step_combo.count(), 3)  # Latest step, 1, 2
        self.assertEqual(self.page.position_combo.count(), 4)  # All positions + 3
        self.assertEqual(len(self.page.zijderveld.points), 2)
        self.assertEqual(self.page.decay.x_label, "AF field (mT)")
        self.assertEqual(len(self.page.downcore.values), 3)
        self.assertFalse(self.page.equal_area.connect)  # all positions: one point per position
        self.page.position_combo.setCurrentIndex(self.page.position_combo.findData(10.0))
        self.assertTrue(self.page.equal_area.connect)
        self.assertEqual(len(self.page.equal_area.points), 2)
        self.assertEqual(self.page.downcore.highlight, ("pos", 10.0))

        # Hovering a plot point selects the table row; choosing a row picks the downcore step.
        self.page.decay.hovered.emit(("step", 2))
        self.assertEqual(self.page.table.currentRow(), 1)
        self.assertEqual(self.page.zijderveld.highlight, ("step", 2))
        self.page.table.setCurrentCell(0, 0)
        self.assertEqual(self.page.step_combo.currentData(), 1)
        self.assertEqual(self.page.downcore.caption.split(",")[0], "Step 1")

    def test_frames_disable_without_orientation_and_keep_the_choice(self):
        self.run_queue()
        self.page.show_sample("UC-2")
        buttons = self.page.frame_switch.buttons
        self.assertTrue(buttons[SPECIMEN].isEnabled())
        self.assertFalse(buttons[GEOGRAPHIC].isEnabled())
        self.assertFalse(buttons[TILT_CORRECTED].isEnabled())
        self.assertIn("specimen orientation", buttons[GEOGRAPHIC].toolTip())

        self.page.show_sample("UC-1")
        self.assertTrue(all(control.isEnabled() for control in buttons.values()))
        specimen_dec = self.page.table.item(0, 2).text()
        buttons[GEOGRAPHIC].click()
        self.assertEqual(self.page.frame, GEOGRAPHIC)
        self.assertNotEqual(self.page.table.item(0, 2).text(), specimen_dec)
        self.assertEqual(self.page.zijderveld.axes[0], "N")

        self.page.show_sample("UC-2")
        self.assertEqual(self.page.frame, SPECIMEN)
        self.assertTrue(self.page.frame_chip.isVisibleTo(self.page))
        self.assertIn("orientation", self.page.frame_chip.text())
        self.page.show_sample("UC-1")
        self.assertEqual(self.page.frame, GEOGRAPHIC)  # the choice comes back with an oriented sample
        self.assertFalse(self.page.frame_chip.isVisibleTo(self.page))

    def test_past_runs_from_the_run_records(self):
        self.run_queue()
        run_id = self.repo.list_runs()[0]["run_id"]
        self.window.results = []  # e.g. a workspace restored without these readings
        self.page.update_view()
        self.assertEqual(self.page.status_pill.text(), "No data")
        self.page.run_combo.setCurrentIndex(self.page.run_combo.findData(run_id))
        self.assertEqual(self.page.sample_combo.count(), 2)
        self.assertTrue(self.page.show_sample("UC-1", navigate=False))
        self.assertEqual(len(self.page.series.step_choices()), 2)
        self.assertEqual(self.page.status_pill.text(), f"DONE - run {run_id[:8]}")

    def test_dark_theme_and_small_window_render(self):
        self.run_queue()
        self.page.show_sample("UC-1")
        self.window.set_theme("dark", persist=False)
        for size in ((1080, 700), (1440, 900)):
            self.window.resize(*size)
            APP.processEvents()
            self.assertFalse(self.window.grab().isNull())
        self.page.decay_switch.buttons["moment"].click()
        self.assertFalse(self.page.decay.normalized)


if __name__ == "__main__":
    unittest.main()
