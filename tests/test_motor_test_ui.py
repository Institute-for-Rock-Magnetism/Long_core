"""Motor test page, offscreen and against the simulated SMC25 only."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import logging
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PySide6.QtWidgets import QApplication, QMessageBox

from long_core_gui.domain.twin import Provenance, cm_to_steps
from long_core_gui.infrastructure import ApplicationConfig
from long_core_gui.infrastructure.simulated_smc25 import SimulatedSmc25
from long_core_gui.services import WorkspaceRepository
from long_core_gui.ui.main_window import MainWindow
from test_run_engine import pump_until

APP = QApplication.instance() or QApplication([])
YES = QMessageBox.StandardButton.Yes
NO = QMessageBox.StandardButton.No


class MotorTestPageTests(unittest.TestCase):
    def setUp(self):
        os.environ.pop("LONG_CORE_HARDWARE", None)
        self.temp = tempfile.TemporaryDirectory()
        self.repo = WorkspaceRepository(Path(self.temp.name) / "data")
        self.window = MainWindow(ApplicationConfig(), self.repo, logging.getLogger("test_motor_ui"))
        self.page = self.window.pages["Motor test"]
        self.window.show_page("Motor test")

    def tearDown(self):
        pump_until(lambda: not self.page.busy)
        self.window.close()
        self.window.deleteLater()
        APP.processEvents()
        self.temp.cleanup()

    def connect(self):
        self.page.connect_motor()
        pump_until(lambda: not self.page.busy and self.page._status is not None)
        self.page.motor.POLL_INTERVAL = 0.005
        self.page.ready.setChecked(True)

    def confirm(self, action, answer=YES):
        with patch.object(QMessageBox, "question", return_value=answer) as asked:
            action()
        pump_until(lambda: not self.page.busy)
        return asked

    def transport(self) -> SimulatedSmc25:
        return self.page.motor.transport

    def test_nav_entry_and_simulator_connection(self):
        self.assertIn("Motor test", self.window.nav_buttons)
        self.assertFalse(self.page.tabs.isEnabled())
        self.connect()
        self.assertIsInstance(self.page.motor.transport, SimulatedSmc25)
        self.assertEqual(self.page.readouts["vp"].text(), "+1000 steps")
        self.assertTrue(self.page.tabs.isEnabled())
        self.assertEqual(self.window.instrument_state.snapshot().track.provenance, Provenance.SIMULATED)

    def test_motion_controls_need_ready_checkbox(self):
        self.connect()
        self.page.ready.setChecked(False)
        self.assertFalse(self.page.tabs.isEnabled())
        self.assertTrue(self.page.stop_button.isEnabled() and self.page.abort_button.isEnabled())

    def test_declined_confirmation_sends_nothing(self):
        self.connect()
        before = self.transport().writes
        self.confirm(self.page.move_relative, NO)
        self.assertEqual(self.transport().writes, before)

    def test_confirmation_lists_exact_frames_then_moves(self):
        self.connect()
        self.page.rel_steps.setValue(200)
        self.page.rel_direction.setCurrentText("+")
        asked = self.confirm(self.page.move_relative)
        self.assertIn("+\\r  N200\\r  G\\r", asked.call_args.args[2])
        self.assertEqual(self.transport().position, 1200)
        self.assertEqual(self.page.readouts["vp"].text(), "+1200 steps")
        self.assertIn("TX G\\r", self.page.log.toPlainText())

    def test_settings_preset_and_write(self):
        self.connect()
        self.page._preset(50, 50, 100, 500)
        self.page.send_jog.setChecked(True); self.page.jog.setValue(30)
        self.confirm(self.page.apply_settings)
        self.assertEqual(self.page.readouts["profile"].text(), "50 / 50 / 100 / 500")
        self.assertEqual(self.transport().parameters["J"], 30)

    def test_station_go_and_teach(self):
        self.connect()
        geometry = self.window.config.track_geometry
        self.page.stations.selectRow(0)
        target = cm_to_steps(geometry.stations[0].position_cm, geometry)
        self.page._preset(10, 10, 100, 6000)
        self.confirm(self.page.apply_settings)
        if abs(target - 1000) <= self.window.config.motor_test.max_relative_steps and 0 <= target <= SimulatedSmc25.FAR_LIMIT:
            self.confirm(self.page.go_to_station)
            self.assertEqual(self.transport().position, target)
        self.page.stations.selectRow(1)
        self.confirm(self.page.teach_station)
        station = self.window.config.track_geometry.stations[1]
        self.assertTrue(station.calibrated)
        self.assertEqual(cm_to_steps(station.position_cm, self.window.config.track_geometry), self.transport().position)

    def test_home_slew_and_refresh(self):
        self.connect()
        self.page.home_direction.setCurrentText("-")
        self.confirm(self.page.home)
        self.assertEqual(self.transport().position, 0)
        self.assertEqual(self.page.readouts["homed"].text(), "homed this session")
        self.page._preset(10, 10, 100, 2000)
        self.confirm(self.page.apply_settings)
        self.page.motor.transport.position = 300
        self.confirm(lambda: self.page.slew("-"))
        self.assertEqual(self.transport().position, 0)
        self.assertIn("limit", self.page.result_label.text())

    def test_expert_frames_refuse_motion_and_send_setters(self):
        self.connect()
        before = self.transport().writes
        self.page.raw_frames.setText("G")
        self.confirm(self.page.send_frames)
        self.assertEqual(self.transport().writes, before)
        self.page.raw_frames.setText("@0 CX W")
        self.confirm(self.page.send_frames)
        self.assertIn("W → poll 0", self.page.result_label.text())

    def test_set_register(self):
        self.connect()
        self.page.register_value.setValue(5000)
        self.confirm(self.page.set_register)
        self.assertEqual(self.page.readouts["vp"].text(), "+5000 steps")

    def test_stop_always_available_and_one_session_at_a_time(self):
        self.connect()
        self.page.stop("ABORT")
        pump_until(lambda: not self.page.busy)
        self.assertEqual(self.transport().writes[-1], b".\r")
        commissioning = self.window.pages["Commissioning"]
        commissioning._refresh_track_status()
        self.assertIsNone(commissioning._track)
        self.assertIn("Motor test", commissioning.track_result.text())
        self.assertTrue(self.page.disconnect_motor())
        self.assertIsNone(self.page.motor)
