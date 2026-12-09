"""Home page workflow and twin cups (offscreen, simulation only; backend calls are stubs)."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import logging
import tempfile
import time
from datetime import datetime
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock, patch

from PySide6.QtCore import QPointF, QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from long_core_gui.domain import MeasurementMode
from long_core_gui.domain.twin import Provenance, StationKind, TrackGeometry, TrackSample, cm_to_steps
from long_core_gui.infrastructure import ApplicationConfig
from long_core_gui.services import InstrumentStateStore, WorkspaceRepository
from long_core_gui.ui.main_window import MainWindow
from long_core_gui.domain.tray import TrayTarget, TrayTargetKind
from long_core_gui.ui.tray import TrayTargetChoice, backend_target
from long_core_gui.ui.twin.schematic import TrackSchematic
from test_run_engine import pump_until

APP = QApplication.instance() or QApplication([])


def publish_tray_at_home(store: InstrumentStateStore, t: float) -> None:
    """A simulated, homed tray 15 cm out, so the 150 cm tray and all its cups are on the drawn 170 cm rail."""
    steps = cm_to_steps(15.0, store.snapshot().geometry or TrackGeometry())
    store.publish_track_sample(TrackSample(t, steps, 0, "IDLE", homed=True), Provenance.SIMULATED, source="test")


class HomePageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.window = MainWindow(
            ApplicationConfig(simulation_speed=1000), WorkspaceRepository(Path(self.temp.name) / "data"),
            logging.getLogger("test_home_page"),
            settings=QSettings(str(Path(self.temp.name) / "ui.ini"), QSettings.Format.IniFormat),
        )
        self.home = self.window.pages["Overview"]
        self.store = self.window.instrument_state
        # Backend entry points the Home page calls; stubs here, nothing moves.
        self.window.move_tray_to = MagicMock(return_value=True)
        self.window.home_track = MagicMock(return_value=True)
        self.window.set_tray_geometry = MagicMock(
            side_effect=lambda geometry, message="": self.store.set_geometry(geometry) or True,
        )
        self.window.resize(1440, 900)
        self.window.show()
        self.window.show_page("Overview")
        APP.processEvents()

    def tearDown(self):
        self.window.close()
        self.window.deleteLater()
        APP.processEvents()
        self.temp.cleanup()

    def test_move_needs_a_target_and_passes_target_and_speed(self):
        self.assertFalse(self.home.move_button.isEnabled())
        self.assertFalse(self.home.move_to_target())
        self.window.move_tray_to.assert_not_called()

        self.home.select_target(TrayTargetChoice.cup(3))
        self.assertTrue(self.home.move_button.isEnabled())
        self.assertEqual(self.home.target_chip.text(), "Cup 3")
        self.assertIn("cup 3 to the SQUID", self.home.target_note.text())
        self.window.move_tray_to.assert_not_called()  # selecting never moves

        self.home.speed.set_value("Slow")
        self.home.move_button.click()
        self.window.move_tray_to.assert_called_once_with(backend_target(TrayTargetChoice.cup(3)), "Slow")

        self.home.select_target(TrayTargetChoice.home())
        self.home.speed.set_value("Fast")
        self.home.move_to_target()
        self.assertEqual(self.window.move_tray_to.call_args.args, (backend_target(TrayTargetChoice.home()), "Fast"))

    def test_choices_map_to_backend_tray_targets(self):
        self.assertEqual(backend_target(TrayTargetChoice.home()), TrayTarget.home())
        self.assertEqual(backend_target(TrayTargetChoice.cup(5)), TrayTarget.for_holder(5, at=StationKind.SQUID))
        self.assertEqual(
            backend_target(TrayTargetChoice.at_station(StationKind.AF_COIL)), TrayTarget.for_station(StationKind.AF_COIL),
        )
        for speed in self.window.TRAY_SPEEDS:
            self.home.speed.set_value(speed)
            self.assertEqual(self.home.speed.value(), speed)

    def test_home_track_calls_the_window(self):
        self.home.home_button.click()
        self.window.home_track.assert_called_once_with()

    def test_move_and_home_are_blocked_during_a_run(self):
        self.home.select_target(TrayTargetChoice.cup(1))
        with patch.object(type(self.window.engine), "active", new=property(lambda _self: True)):
            self.home.refresh()
            self.assertFalse(self.home.move_button.isEnabled())
            self.assertFalse(self.home.home_button.isEnabled())
            self.assertFalse(self.home.move_to_target())
            self.assertFalse(self.home.home_track())
        self.window.move_tray_to.assert_not_called()
        self.window.home_track.assert_not_called()

    def test_hardware_mode_says_the_motor_page_confirms(self):
        with patch.object(type(self.window.config), "hardware_enabled", new=property(lambda _self: True), create=True):
            self.home.refresh()
            self.assertEqual(self.home.move_button.text(), "Move...")
            self.assertIn("Motor page", self.home.move_button.toolTip())
            self.assertIn("Motor page", self.home.setup_status.text())
        self.home.refresh()
        self.assertEqual(self.home.move_button.text(), "Move")

    def test_holder_editor_starts_unmeasured_validates_and_saves(self):
        geometry = self.store.snapshot().geometry
        self.assertIn("verify with a ruler", self.home.measured_note.text())
        self.assertIn("IRM database records", self.home.measured_note.text())
        self.assertEqual(self.home.cups_stack.currentIndex(), 1)  # Calibrate view first
        self.assertEqual(self.home.holder_count.maximum(), 8)

        # Eight cups 30 cm apart do not fit on the tray: error, no save.
        self.home.holder_spacing.setValue(30.0)
        self.assertIn("ERROR", self.home.cups_status.text())
        self.assertIn("beyond", self.home.cups_status.text())
        self.assertFalse(self.home.save_cups_button.isEnabled())
        self.assertFalse(self.home.save_tray_geometry())
        self.window.set_tray_geometry.assert_not_called()

        # Valid values preview on the twin, then save as measured.
        self.home.holder_offset.setValue(6.5)
        self.home.holder_spacing.setValue(11.0)
        self.home.holder_count.setValue(6)
        self.assertIn("UNSAVED", self.home.cups_status.text())
        self.assertEqual(self.home.cups_table.rowCount(), 6)
        self.assertEqual(self.home.cups_table.item(1, 1).text().strip(), "17.50")
        self.assertTrue(self.home.save_cups_button.isEnabled())
        self.home.save_cups_button.click()
        saved = self.window.set_tray_geometry.call_args.args[0]
        self.assertIn("separation 11 cm", self.window.set_tray_geometry.call_args.kwargs["message"])
        self.assertEqual((saved.holder_offset_cm, saved.holder_spacing_cm, saved.holder_count), (6.5, 11.0, 6))
        self.assertTrue(set(saved.HOLDERS) <= set(saved.calibrated))
        self.assertEqual(saved.track_length_cm, geometry.track_length_cm)
        self.assertIn("Measured values saved", self.home.measured_note.text())
        self.assertFalse(self.home.save_cups_button.isEnabled())

        self.home.holder_count.setValue(4)
        self.assertTrue(self.home.revert_button.isEnabled())
        self.home.revert_button.click()
        self.assertEqual(self.home.holder_count.value(), 6)

    def test_placeholder_values_can_be_confirmed_as_measured(self):
        self.assertTrue(self.home.save_cups_button.isEnabled())
        self.assertTrue(self.home.save_tray_geometry())
        saved = self.window.set_tray_geometry.call_args.args[0]
        self.assertTrue(set(saved.HOLDERS) <= set(saved.calibrated))

    def test_workflow_rows_reflect_the_queue_and_open_pages(self):
        queue = self.window.pages["Queue"]
        queue.mode.setCurrentText(MeasurementMode.DISCRETE.value)
        for sample_id in ("A", "B"):
            queue.sample_id.setText(sample_id)
            queue.add_step()
        self.home.refresh()
        self.assertEqual(self.home.queue_row.chip.text(), "Tray 2 of 8")
        self.assertIn("Ready: 2 cups", self.home.run_row.status.text())
        self.assertEqual(self.home.cups_table.item(0, 3).text(), "A")
        self.assertEqual(self.home.twin._planned_contents, {1: "A", 2: "B"})
        self.assertIn("Sign in", self.home.database_row.action.text())
        self.home.run_row.action.click()
        self.assertIs(self.window.stack.currentWidget(), self.window.pages["Run"])

    def test_clicking_a_cup_on_the_home_twin_selects_it(self):
        publish_tray_at_home(self.store, time.monotonic())
        self.home.twin.grab()
        rects = self.home.twin.last_cup_rects
        self.assertEqual(sorted(rects), list(range(1, 9)))
        QTest.mouseClick(self.home.twin, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
                         rects[5].center().toPoint())
        self.assertEqual(self.home.selected_target, TrayTargetChoice.cup(5))
        self.assertEqual(self.home.target_chip.text(), "Cup 5")
        self.window.move_tray_to.assert_not_called()

    def test_step_rows_sit_in_one_row_at_both_window_sizes(self):
        for size in ((1440, 900), (1080, 700)):
            self.window.resize(*size)
            APP.processEvents()
            self.assertEqual(self.home._steps_columns, 4, size)
        self.home._arrange_steps(2)
        self.assertEqual(self.home._steps_grid.getItemPosition(self.home._steps_grid.indexOf(self.home.results_row))[:2], (1, 1))


class HomeWithBackendTests(unittest.TestCase):
    """Home against the real simulated backend (window.motion engine); no serial port."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.window = MainWindow(
            ApplicationConfig(simulation_speed=1), WorkspaceRepository(Path(self.temp.name) / "data"),
            logging.getLogger("test_home_backend"),
            settings=QSettings(str(Path(self.temp.name) / "ui.ini"), QSettings.Format.IniFormat),
        )
        self.home = self.window.pages["Overview"]
        self.window.show_page("Overview")

    def tearDown(self):
        if self.window.motion.active:
            self.window.stop_tray_motion()
            pump_until(lambda: not self.window.motion.active)
        self.window.close()
        self.window.deleteLater()
        APP.processEvents()
        self.temp.cleanup()

    def test_move_starts_simulated_motion_and_stop_stops_it(self):
        self.assertFalse(self.home.stop_button.isEnabled())
        self.home.select_target(TrayTargetChoice.cup(4))
        self.assertTrue(self.home.move_to_target())
        self.assertTrue(self.window.motion.active)
        self.assertTrue(self.home.stop_button.isEnabled())
        self.assertFalse(self.home.move_button.isEnabled())
        self.assertFalse(self.home.home_button.isEnabled())
        self.assertIn("track is moving", self.window.pages["Queue"].start_block_reason())
        self.home.stop_button.click()
        pump_until(lambda: not self.window.motion.active)
        self.home.refresh()
        self.assertFalse(self.home.stop_button.isEnabled())
        self.assertTrue(self.home.move_button.isEnabled())

    def test_homed_time_shows_only_while_the_track_reports_homed(self):
        store = self.window.instrument_state
        when = datetime(2026, 12, 9, 14, 5).astimezone()
        with patch.object(self.window, "tray_homed_at", return_value=when):
            store.publish_track_sample(TrackSample(time.monotonic(), 0, 0, "IDLE", homed=True),
                                       Provenance.SIMULATED, source="test")
            self.home.refresh()
            self.assertEqual(self.home.homed_chip.text(), "Homed at 14:05")
            self.assertIn("Calibrated from home at 14:05", self.home.calibrated_note.text())
            store.publish_track_sample(TrackSample(time.monotonic() + 1, 0, 0, "IDLE", homed=False),
                                       Provenance.SIMULATED, source="test")
            self.home.refresh()
            self.assertEqual(self.home.homed_chip.text(), "Not homed now")
            self.assertIn("Last homed at 14:05", self.home.calibrated_note.text())

    def test_saved_holders_reach_the_config_and_mark_them_calibrated(self):
        self.home.holder_offset.setValue(6.0)
        self.assertTrue(self.home.save_tray_geometry())
        self.assertTrue(self.window.config.track_geometry.holders_calibrated)
        self.assertEqual(self.window.config.track_geometry.holder_offset_cm, 6.0)
        self.assertIn("Measured values saved", self.home.measured_note.text())
        positions = self.window.holder_track_positions_cm()
        self.assertEqual(self.home.cups_table.item(0, 2).text().strip(), f"{positions[0]:.2f}")


class TwinCupDrawingTests(unittest.TestCase):
    def setUp(self):
        self.store = InstrumentStateStore()
        publish_tray_at_home(self.store, 1000.0)
        self.twin = TrackSchematic(self.store, now_provider=lambda: 1000.0)
        self.twin.resize(1000, 260)

    def tearDown(self):
        self.twin.deleteLater()
        APP.processEvents()

    def test_eight_numbered_cups_follow_the_holder_geometry(self):
        self.twin.grab()
        rects = self.twin.last_cup_rects
        self.assertEqual(sorted(rects), list(range(1, 9)))
        xs = [rects[n].center().x() for n in range(1, 9)]
        self.assertEqual(xs, sorted(xs) if self.store.snapshot().geometry.away_sign > 0 else sorted(xs, reverse=True))
        gaps = {round(b - a, 1) for a, b in zip(xs, xs[1:])}
        self.assertLessEqual(max(gaps) - min(gaps), 0.2)

        geometry = self.store.snapshot().geometry
        self.store.set_geometry(geometry.with_holders(geometry.holder_offset_cm, geometry.holder_spacing_cm, 5))
        self.twin.grab()
        self.assertEqual(sorted(self.twin.last_cup_rects), [1, 2, 3, 4, 5])

    def test_preview_geometry_redraws_without_saving(self):
        geometry = self.store.snapshot().geometry
        self.twin.set_preview_geometry(geometry.with_holders(geometry.holder_offset_cm, geometry.holder_spacing_cm, 3))
        self.twin.grab()
        self.assertEqual(sorted(self.twin.last_cup_rects), [1, 2, 3])
        self.assertEqual(self.store.snapshot().geometry.holder_count, geometry.holder_count)

    def test_click_selects_only_when_interactive(self):
        seen = []
        self.twin.target_selected.connect(seen.append)
        self.twin.grab()
        self.assertEqual(self.twin.hit_regions, [])
        center = self.twin.last_cup_rects[2].center().toPoint()
        QTest.mouseClick(self.twin, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, center)
        self.assertEqual(seen, [])

        self.twin.set_interactive(True)
        self.twin.grab()
        self.assertTrue(any(target.kind == "home" for _r, target, _t in self.twin.hit_regions))
        self.assertTrue(any(target.kind == "station" for _r, target, _t in self.twin.hit_regions))
        center = self.twin.last_cup_rects[2].center()
        self.assertEqual(self.twin.target_at(center), TrayTargetChoice.cup(2))
        QTest.mouseClick(self.twin, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, center.toPoint())
        self.assertEqual(seen, [TrayTargetChoice.cup(2)])
        self.assertEqual(self.twin.selected_target, TrayTargetChoice.cup(2))
        self.assertIsNone(self.twin.target_at(QPointF(2, 2)))

    def test_contents_and_active_holder_are_drawn(self):
        self.store._update(lambda s: replace(s, tray_contents=((1, "AX10-3r"), (3, "AX14-8a")), active_holder=3))
        self.twin.set_interactive(True)
        self.twin.grab()
        tips = {target.holder: tip for _r, target, tip in self.twin.hit_regions if target.kind == "holder"}
        self.assertIn("AX10-3r", tips[1])
        self.assertIn("empty", tips[2])
        self.assertIn("AX14-8a", tips[3])
        image = self.twin.grab().toImage()
        active = self.twin.last_cup_rects[3].center().toPoint()
        empty = self.twin.last_cup_rects[2].center().toPoint()
        # The active cup is filled with a strong colour; an empty cup is pale.
        self.assertNotEqual(image.pixelColor(active).name(), image.pixelColor(empty).name())

    def test_planned_contents_show_until_a_run_reports_contents(self):
        self.twin.set_interactive(True)
        self.twin.set_planned_contents({2: "PLAN-2"})
        self.twin.grab()
        tips = {target.holder: tip for _r, target, tip in self.twin.hit_regions if target.kind == "holder"}
        self.assertIn("PLAN-2", tips[2])
        self.store._update(lambda s: replace(s, tray_contents=((4, "RUN-4"),)))
        self.twin.grab()
        tips = {target.holder: tip for _r, target, tip in self.twin.hit_regions if target.kind == "holder"}
        self.assertIn("RUN-4", tips[4])
        self.assertIn("empty", tips[2])


if __name__ == "__main__":
    unittest.main()
