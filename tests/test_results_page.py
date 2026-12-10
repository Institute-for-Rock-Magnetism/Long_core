"""Results page (live paleomag view), offscreen and against the simulated run engine only."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import csv
import logging
from pathlib import Path
import tempfile
import unittest

from PySide6.QtCore import QPointF, QSettings, Qt
from PySide6.QtTest import QTest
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
THIRD = SampleMetadata(sample_id="UC-3")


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
        self.settings = QSettings(str(Path(self.temp.name) / "ui.ini"), QSettings.Format.IniFormat)
        self.window = MainWindow(
            ApplicationConfig(simulation_speed=1000), self.repo, logging.getLogger("test_results"), settings=self.settings,
        )
        self.window.resize(1440, 900)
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

    def start(self, steps=None):
        self.window.queue_steps = steps or [step(ORIENTED), step(ORIENTED, TreatmentType.DEGAUSS_XYZ, 10.0), step(PLAIN)]
        self.window.start_run()
        # Starting a run switches to the Run page (live twin); watch it on Results,
        # as an operator would.
        self.assertIs(self.window.stack.currentWidget(), self.window.pages["Run"])
        self.window.show_page("Plots")

    def run_queue(self, steps=None):
        self.start(steps)
        pump_until(lambda: not self.window.engine.active, timeout=30)
        APP.processEvents()

    def live_sample(self):
        latest = self.page.builder.latest
        return latest[0] if latest and self.window.engine.active else None

    def test_page_replaces_plots_and_shows_plain_empty_states(self):
        self.assertIsInstance(self.page, ResultsPage)
        self.assertEqual(self.window.nav_buttons["Plots"].text(), "Results")
        self.assertFalse(hasattr(self.page, "downcore"))
        self.window.show_page("Plots")
        self.assertEqual(self.page.status_pill.text(), "No data")
        self.assertEqual(self.page.status_pill.property("state"), "none")
        self.assertFalse(self.page.sample_combo.isEnabled())
        for plot in (self.page.equal_area, self.page.zijderveld, self.page.decay):
            self.assertFalse(plot.has_data())
            self.assertEqual(plot.empty_text, "No sample readings yet. Run a queue to see results here.")
        self.assertEqual(self.page.table.rowCount(), 0)
        for size in ((1080, 700), (1440, 900)):
            self.window.resize(*size)
            APP.processEvents()
            self.assertFalse(self.window.grab().isNull())
        self.assertFalse(self.page.show_sample("NOPE"))
        self.assertEqual(self.window.current_page_name, "Plots")

    def test_panels_dock_and_reset_layout(self):
        dock = self.page.dock
        self.assertEqual(set(dock.panels), set(ResultsPage.PANELS))
        self.assertEqual(dock.key, "results")
        labels = [action.text() for action in self.page.panels_button.menu().actions() if action.text()]
        self.assertEqual(labels, ["Equal area", "Orthogonal projection", "Decay", "Steps", "Reset layout"])
        self.window.show_page("Plots")
        dock.panels["decay"].hide()
        dock.tabify("equal_area", "orthogonal")
        APP.processEvents()
        self.assertTrue(dock.tabifiedDockWidgets(dock.panels["equal_area"]))
        dock.reset_layout()
        APP.processEvents()
        self.assertFalse(dock.panels["decay"].isHidden())
        self.assertFalse(dock.tabifiedDockWidgets(dock.panels["equal_area"]))

    def test_simulated_run_updates_live_and_follow_switches_samples(self):
        self.start()
        self.page.refresh()
        self.assertTrue(self.page._timer.isActive() or not self.window.engine.active)  # throttled while running
        shown = []

        def watch():
            sample = self.page.sample_combo.currentData()
            if sample and (not shown or shown[-1] != sample):
                shown.append(sample)
            return not self.window.engine.active

        pump_until(lambda: self.page.status_pill.text().startswith("LIVE"), timeout=30)
        self.assertEqual(self.page.status_pill.property("state"), "live")
        self.assertTrue(self.page.follow_live)
        self.assertTrue(self.page.follow_chip.text().startswith("Following UC-1, step "))
        self.assertIn(" of 2", self.page.follow_chip.text())
        pump_until(watch, timeout=30)
        APP.processEvents()
        self.assertEqual(shown, ["UC-1", "UC-2"])  # followed the run from sample to sample
        run_id = self.repo.list_runs()[0]["run_id"]
        self.assertEqual(self.page.status_pill.text(), f"DONE - run {run_id[:8]}")
        self.assertEqual([self.page.sample_combo.itemData(i) for i in range(self.page.sample_combo.count())], ["UC-2", "UC-1"])

        self.assertTrue(self.page.show_sample("UC-1"))
        self.assertFalse(self.page.follow_live)
        # LabVIEW discrete: each specimen is read once, at its holder centre (holder 1 at 50 mm).
        self.assertEqual([p.position_mm for p in self.page.series.positions], [50.0])
        self.assertEqual(self.page.table.rowCount(), 2)
        self.assertEqual(self.page.table.item(1, 1).text(), "AF 10 mT")
        self.assertEqual(self.page.table.item(0, 5).text(), "1.000")
        self.assertEqual(self.page.position_combo.count(), 2)  # All positions + the holder centre
        self.assertEqual(len(self.page.zijderveld.points), 2)
        self.assertEqual(self.page.decay.x_label, "AF field (mT)")
        self.assertTrue(self.page.equal_area.connect)  # one position: the demagnetization path
        self.assertEqual(len(self.page.equal_area.points), 2)
        self.page.position_combo.setCurrentIndex(self.page.position_combo.findData(50.0))
        self.assertTrue(self.page.equal_area.connect)
        self.assertEqual(len(self.page.equal_area.points), 2)

    def test_manual_pick_turns_follow_off_badges_new_data_and_follow_jumps_back(self):
        positions = tuple(float(p) for p in range(0, 60, 10))
        self.start([step(ORIENTED, positions=positions), step(ORIENTED, TreatmentType.DEGAUSS_XYZ, 10.0, positions=positions),
                    step(PLAIN, positions=positions), step(PLAIN, TreatmentType.DEGAUSS_XYZ, 10.0, positions=positions),
                    step(THIRD, positions=positions)])
        pump_until(lambda: self.live_sample() == "UC-1", timeout=30)
        self.page.update_view()
        self.page.pick_sample("UC-1")
        self.assertFalse(self.page.follow_live)
        self.assertEqual(self.page.follow_switch.value(), "off")
        self.assertEqual(self.page.follow_chip.text(), "Manual: UC-1 (follow turned off)")
        pump_until(lambda: self.live_sample() == "UC-2" and self.page.new_readings("UC-2") > 0, timeout=30)
        self.page.update_view()
        self.assertEqual(self.page.sample_combo.currentData(), "UC-1")  # stays where the operator put it
        index = self.page.sample_combo.findData("UC-2")
        self.assertRegex(self.page.sample_combo.itemText(index), r"^UC-2   \+\d+ new$")
        self.assertTrue(self.window.engine.active)
        self.page.set_follow(True)
        self.assertEqual(self.page.sample_combo.currentData(), self.page.builder.latest[0])
        self.assertEqual(self.page.new_readings(self.page.sample_combo.currentData()), 0)
        self.assertTrue(self.page.follow_chip.text().startswith("Following "))
        pump_until(lambda: not self.window.engine.active, timeout=30)

    def test_previous_and_next_sample_buttons_and_shortcuts(self):
        self.run_queue()
        self.page.update_view()
        self.assertEqual(self.page.sample_combo.currentData(), "UC-2")
        self.assertFalse(self.page.previous_button.isEnabled())
        self.page.next_button.click()
        self.assertEqual(self.page.sample_combo.currentData(), "UC-1")
        self.assertFalse(self.page.follow_live)
        self.assertFalse(self.page.next_button.isEnabled())
        self.page.table.setFocus()
        QTest.keyClick(self.page.table, Qt.Key.Key_Left, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(self.page.sample_combo.currentData(), "UC-2")

    def test_selection_is_shared_by_plots_and_table_with_keys(self):
        self.run_queue()
        self.page.show_sample("UC-1")
        self.page.decay.activated.emit(("step", 2))
        self.assertEqual(self.page.selected_step, 2)
        self.assertEqual(self.page.table.currentRow(), 1)
        self.assertEqual(self.page.zijderveld.highlight, ("step", 2))
        self.assertEqual(self.page.equal_area.caption.split(",")[0], "Demagnetization path")  # one position: the path
        self.page.table.setCurrentCell(0, 2)
        self.assertEqual(self.page.selected_step, 1)
        self.assertEqual(self.page.decay.highlight, ("step", 1))
        self.page.zijderveld.setFocus()
        QTest.keyClick(self.page.zijderveld, Qt.Key.Key_Right)
        self.assertEqual(self.page.selected_step, 2)
        QTest.keyClick(self.page.zijderveld, Qt.Key.Key_Right)
        self.assertEqual(self.page.selected_step, 2)  # stays on the last step
        QTest.keyClick(self.page.zijderveld, Qt.Key.Key_Escape)
        self.assertIsNone(self.page.selected_step)
        self.assertIsNone(self.page.decay.highlight)
        self.assertEqual(self.page.table.selectedItems(), [])
        self.page.table.setCurrentCell(1, 0)
        QTest.keyClick(self.page.table, Qt.Key.Key_Escape)
        self.assertIsNone(self.page.selected_step)

    def test_zoom_pan_and_reset_view(self):
        self.run_queue()
        self.page.show_sample("UC-1")
        APP.processEvents()
        for plot in (self.page.zijderveld, self.page.decay, self.page.equal_area):
            fitted = plot.current_view()
            self.assertFalse(plot.zoomed)
            plot.zoom_at(plot.plot_area().center(), 0.5)
            zoomed = plot.current_view()
            self.assertTrue(plot.zoomed)
            self.assertAlmostEqual(zoomed.width, fitted.width * 0.5, places=6)
            plot.pan_by(20, 0)
            self.assertLess(plot.current_view().x0, zoomed.x0)
            self.page.update_view()  # live data keeps the operator's zoom
            self.assertTrue(plot.zoomed)
            QTest.mouseDClick(plot, Qt.MouseButton.LeftButton, pos=plot.plot_area().center().toPoint())
            self.assertFalse(plot.zoomed)
            self.assertEqual(plot.current_view(), fitted)
        view = self.page.decay.current_view()
        self.page.decay.set_log_scale(True)
        self.assertNotEqual(self.page.decay.current_view(), view)
        self.assertTrue(self.page.decay.readout(5.0, 0.0).endswith("M/M0 1"))

    def test_context_menus_and_csv_and_image_export(self):
        self.run_queue()
        self.page.show_sample("UC-1")
        base = ["Reset view", "Show step labels", "Copy image", "Save image as PNG...", "Export data as CSV..."]
        for plot in (self.page.equal_area, self.page.zijderveld):
            texts = [a.text() for a in plot.context_menu().actions() if a.text()]
            self.assertEqual(texts, base)
        decay_texts = [a.text() for a in self.page.decay.context_menu().actions() if a.text()]
        self.assertEqual(decay_texts, base[:2] + ["M/M0", "Moment", "Log scale"] + base[2:])
        menu = self.page.decay.context_menu()
        next(a for a in menu.actions() if a.text() == "Moment").trigger()
        self.assertFalse(self.page.decay.normalized)
        self.assertEqual(self.page.decay_switch.value(), "moment")
        next(a for a in self.page.decay.context_menu().actions() if a.text() == "Log scale").trigger()
        self.assertTrue(self.page.decay.log_scale)
        labels = next(a for a in self.page.zijderveld.context_menu().actions() if a.text() == "Show step labels")
        labels.trigger()
        self.assertFalse(self.page.zijderveld.show_labels)

        target = Path(self.temp.name) / "zij.csv"
        self.assertEqual(self.page.zijderveld.export_csv(target), 2)
        with target.open(encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual(list(rows[0]), ["Step", "Treatment", "Frame", "Dec", "Inc", "M", "M/M0", "x", "y horizontal", "y vertical"])
        self.assertEqual((rows[0]["Step"], rows[1]["Treatment"], rows[0]["Frame"]), ("1", "AF 10 mT", "Specimen"))
        target = Path(self.temp.name) / "net.csv"
        self.page.equal_area.export_csv(target)
        header = target.read_text(encoding="utf-8").splitlines()[0]
        self.assertEqual(header, "Step,Treatment,Frame,Dec,Inc,M,M/M0,x,y,Hemisphere")  # one position: no column
        image = Path(self.temp.name) / "decay.png"
        self.assertTrue(self.page.decay.save_image(image))
        self.assertGreater(image.stat().st_size, 0)
        self.page.decay.copy_image()
        self.assertFalse(QApplication.clipboard().pixmap().isNull())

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
        self.page.zijderveld.zoom_at(QPointF(50, 50), 0.8)
        self.assertFalse(self.page.zijderveld.grab().isNull())


if __name__ == "__main__":
    unittest.main()
