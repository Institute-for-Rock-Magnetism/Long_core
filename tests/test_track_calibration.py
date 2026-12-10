"""Track calibration, LabVIEW Set Up values, tray types and travel refusal (simulation only)."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from dataclasses import replace
import logging
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pytest
from PySide6.QtWidgets import QApplication

from long_core_gui.domain import Action, ActionBuilder, ActionOpcode, HomingPolicy, MoveTarget, QueuePlan
from long_core_gui.domain.models import DomainValidationError
from long_core_gui.domain.track_setup import (
    SITE_VALUES, LimitCalibration, ScaleRun, SiteValue, apply_site_values, average_scale, missing_setup,
    smc25_speed, switch_bits,
)
from long_core_gui.domain.travel import TravelError, check_run_travel, check_target
from long_core_gui.domain.tray_profiles import DEFAULT_TRAY_NAME, UCHANNEL_TRAY_NAME, TrayProfile
from long_core_gui.domain.twin import StationKind, TrackGeometry, cm_to_steps, steps_to_cm
from long_core_gui.infrastructure.config import ApplicationConfig
from long_core_gui.infrastructure.protocols import Smc25PollCode
from long_core_gui.infrastructure.simulated_smc25 import SimulatedSmc25
from long_core_gui.services import WorkspaceRepository
from long_core_gui.services.motor_test import MotorTestController
from long_core_gui.ui.main_window import MainWindow
from long_core_gui.ui.motor_test import MotorTestPage
from test_motor_test import authorize
from test_run_engine import pump_until
from test_tray import disc

APP = QApplication.instance() or QApplication([])
MOTION = (b"G\r", b"GF\r", b"H1\r", b"H0\r", b"S\r")


# ------------------------------------------------------------ calibration math


def test_limit_calibration_with_negative_vp_at_the_home_end_limit():
    # vp_sign "negative": VP falls toward home, so the home-end limit reads below 0.
    result = LimitCalibration(scale=1250.0, vp_near=-2500, vp_far=150_000)
    assert result.vp_sign == "negative" and result.vp_away_sign == 1
    assert result.track_length_cm == pytest.approx(122.0)
    assert result.home_offset_cm == pytest.approx(2.0)
    geometry = result.apply(TrackGeometry(), "Motor page calibration")
    assert geometry.track_length_cm == 122.0 and geometry.home_offset_cm == 2.0
    assert {"track_length_cm", "home_offset_cm", "steps_per_cm", "vp_sign"} <= geometry.calibrated
    # The home-end limit is Home Offset beyond home; the far-end limit Track Length further on.
    assert cm_to_steps(geometry.travel_cm[0], geometry) == -2500
    assert cm_to_steps(geometry.travel_cm[1], geometry) == 150_000
    # Placeholder stations keep their fraction of the shorter track.
    squid = geometry.station(StationKind.SQUID)
    assert squid.position_cm == pytest.approx(0.55 * 122.0) and not squid.calibrated


def test_limit_calibration_with_positive_vp_sign_and_bad_readings():
    result = LimitCalibration(scale=500.0, vp_near=1000, vp_far=-60_000)
    assert result.vp_sign == "positive"
    assert result.track_length_cm == pytest.approx(122.0)
    assert result.home_offset_cm == pytest.approx(2.0)
    geometry = result.apply(TrackGeometry(), "x")
    assert geometry.vp_sign == "positive"
    assert cm_to_steps(geometry.travel_cm[0], geometry) == 1000
    with pytest.raises(ValueError, match="between the two limit"):
        LimitCalibration(scale=500.0, vp_near=1000, vp_far=5000)  # home (0) outside the limits
    with pytest.raises(ValueError):
        LimitCalibration(scale=0.0, vp_near=-1, vp_far=1)
    taught = TrackGeometry().with_station("SQUID", 150.0)
    with pytest.raises(ValueError, match="teach it again"):
        result.apply(taught, "x")


def test_scale_runs_average_both_directions():
    runs = (ScaleRun(0, 10_000, 8.0), ScaleRun(10_000, 0, 8.2))
    scale, both = average_scale(runs)
    assert scale == pytest.approx((1250 + 10_000 / 8.2) / 2) and both
    assert average_scale(runs[:1]) == (1250.0, False)
    for bad in ((0, 0, 1.0), (0, 10, 0.0), (0, 10, float("nan"))):
        with pytest.raises(ValueError):
            ScaleRun(*bad)


def test_switch_bits_only_when_unambiguous():
    assert switch_bits(0xFF, 0xFB, 0xFE, 0xFD) == {"home_switch_bit": 2, "cw_limit_bit": 0, "ccw_limit_bit": 1}
    # Home on the limit switch: both change bit 0, so neither is mapped.
    assert switch_bits(0xFF, 0xFE, 0xFE, 0xFD) == {"ccw_limit_bit": 1}
    assert switch_bits(0xFF, 0xF3, None, None) == {}
    assert switch_bits(None, 0xFE, 0xFE, 0xFD) == {}


def test_smc25_speed_uses_scale_and_respects_max_speed():
    geometry = TrackGeometry(steps_per_cm=349.0)
    assert smc25_speed(15.0, geometry, 6000) == (5235, False)  # LabVIEW's last M, if Scale were 349
    assert smc25_speed(30.0, geometry, 6000) == (6000, True)
    with pytest.raises(ValueError):
        smc25_speed(0.0, geometry, 6000)


# ------------------------------------------------------------ setup values


def test_site_values_are_defaults_with_citations_and_the_operator_wins():
    config = ApplicationConfig()
    geometry = config.track_geometry
    assert (geometry.holder_offset_cm, geometry.holder_spacing_cm, geometry.holder_count) == (5.0, 20.0, 8)
    assert geometry.full_tray_length_cm == 150.0 and geometry.leader_length_cm == 15.0
    assert geometry.sample_interval_cm == 0.5 and geometry.delay_after_move_s == 2.0
    # Inferred holder values are defaults to verify, not measurements.
    assert not geometry.holders_calibrated
    assert "SITE_SETUP_VALUES.md" in geometry.source("holder_spacing_cm")
    assert {"leader_length_cm", "trailer_length_cm", "sample_interval_cm"} <= geometry.calibrated
    assert all(item.citation.startswith("reconstructions/sample_handler/SITE_SETUP_VALUES.md") for item in SITE_VALUES)
    mine = TrackGeometry(full_tray_length_cm=100.0).with_holders(6.0, 12.0, 8)
    kept = apply_site_values(mine)
    assert (kept.holder_offset_cm, kept.holder_spacing_cm) == (6.0, 12.0)
    # A site value that does not fit the operator's own tray is skipped, not an error.
    short = replace(TrackGeometry(full_tray_length_cm=90.0), calibrated=frozenset({"full_tray_length_cm"}))
    applied = apply_site_values(short)
    assert applied.full_tray_length_cm == 90.0 and applied.holder_spacing_cm == 10.0
    station = apply_site_values(TrackGeometry(), (SiteValue("station:SQUID", 120.0, "record", "confirmed", True),))
    assert station.station(StationKind.SQUID).position_cm == 120.0 and station.station(StationKind.SQUID).calibrated


def test_missing_setup_lists_labview_names_and_counts_simulated_values_as_missing():
    geometry = ApplicationConfig().track_geometry
    missing = missing_setup(geometry, tray=True)
    for label in ("Track Length (cm)", "Scale (steps/cm)", "Home Offset (cm)", "Tray Offset (cm)",
                  "Home Switch Type", "Home & Tray Ref", "Sensor Velocity (cm/s)", "Center Offset (cm)",
                  "SQUID position (cm)", "IRM Stage position (cm)"):
        assert label in missing
    assert "Leader length (cm)" not in missing
    simulated = LimitCalibration(1000.0, -100, 150_000).apply(geometry, "simulated SMC25 rehearsal")
    assert "Track Length (cm) (measured on the simulated motor)" in missing_setup(simulated)
    real = LimitCalibration(1000.0, -100, 150_000).apply(geometry, "Motor page calibration")
    assert "Track Length (cm)" not in missing_setup(real)
    far = replace(geometry, tray_reference="far")
    assert any("not modelled" in item for item in missing_setup(far))


def test_geometry_labview_views_and_round_trip():
    geometry = TrackGeometry(home_side="right", home_switch_kind="limit", tray_reference="far")
    assert geometry.home_switch_type == "Right-hand Limit Switch"
    assert geometry.home_tray_ref == "Right-Hand Home & Left-Hand Tray Reference"
    assert TrackGeometry.from_dict(geometry.to_dict()) == geometry
    # New keys stay out of the file at their defaults, so older builds can read it.
    assert "tray_kind" not in TrackGeometry().to_dict() and "sources" not in TrackGeometry().to_dict()
    with pytest.raises(ValueError):
        TrackGeometry(home_switch_kind="other")


# ------------------------------------------------------------ tray types


def test_tray_profiles_seed_migrate_and_switch():
    config = ApplicationConfig()
    assert [tray.name for tray in config.trays] == [DEFAULT_TRAY_NAME, UCHANNEL_TRAY_NAME]
    assert config.active_tray == DEFAULT_TRAY_NAME and config.tray.labview_tray_number == 1
    assert not any(tray.holders_calibrated for tray in config.trays)
    # A config saved before tray types: its own holder geometry becomes the discrete profile.
    legacy = config.to_dict()
    del legacy["trays"], legacy["active_tray"]
    legacy["track_geometry"]["holder_spacing_cm"] = 12.0
    legacy["track_geometry"]["calibrated"] = ["holder_offset_cm", "holder_spacing_cm", "holder_count"]
    migrated = ApplicationConfig.from_dict(legacy)
    assert migrated.tray.holder_spacing_cm == 12.0 and migrated.tray.holders_calibrated
    # Switching trays swaps the tray fields of the geometry; the track stays.
    uchannel = migrated.with_active_tray(UCHANNEL_TRAY_NAME)
    assert uchannel.track_geometry.tray_kind == "continuous"
    assert uchannel.track_geometry.track_length_cm == migrated.track_geometry.track_length_cm
    back = uchannel.with_active_tray(DEFAULT_TRAY_NAME)
    assert back.track_geometry == migrated.track_geometry
    assert ApplicationConfig.from_dict(back.to_dict()) == back
    custom = back.with_tray(TrayProfile("Short tray", full_tray_length_cm=60.0, holder_count=3,
                                        holder_spacing_cm=15.0, notes="borrowed"), select=True)
    assert custom.track_geometry.holder_count == 3 and len(custom.trays) == 3
    with pytest.raises(ValueError):
        TrayProfile("Bad", labview_tray_number=4)


def test_tray_run_refuses_gaps_and_a_continuous_tray():
    geometry = ApplicationConfig().track_geometry
    with pytest.raises(DomainValidationError, match="A GAP was found in the sample list for the tray"):
        ActionBuilder().build(QueuePlan((disc("A", 1), disc("B", 3)), HomingPolicy.NEVER), geometry)
    continuous = replace(geometry, tray_kind="continuous")
    with pytest.raises(DomainValidationError, match="u-channel"):
        ActionBuilder().build(QueuePlan((disc("A", 1),), HomingPolicy.NEVER), continuous)


# ------------------------------------------------------------ travel


def test_out_of_travel_targets_are_refused_with_a_plain_message():
    geometry = ApplicationConfig().track_geometry  # placeholder SQUID at 0.55 x 170 cm, holders every 20 cm
    plan = QueuePlan(tuple(disc(name, n) for n, name in enumerate("ABCDEFGH", start=1)), HomingPolicy.NEVER)
    actions = ActionBuilder().build(plan, geometry)
    with pytest.raises(DomainValidationError) as caught:
        check_run_travel(actions, geometry)
    text = str(caught.value)
    assert "Holder 8 at the SQUID needs the tray reference at -51.5 cm, beyond the home-end limit switch" in text
    assert "Holder 1" not in text
    check_run_travel(ActionBuilder().build(QueuePlan(plan.steps[:4], HomingPolicy.NEVER), geometry), geometry)
    with pytest.raises(TravelError, match="far-end"):
        check_target(geometry, 171.0, "Move")


def test_simulated_instrument_refuses_instead_of_clamping():
    from long_core_gui.services.simulated_instrument import SimulatedInstrument
    from long_core_gui.services.twin_feed import InstrumentStateStore

    store = InstrumentStateStore(TrackGeometry())
    instrument = SimulatedInstrument(store, lambda seconds: True, 1000.0)
    move = Action(ActionOpcode.MOVE, purpose="go", move_target=MoveTarget.MEASURE,
                  parameters={"reference_cm": 200.0, "holder": 1})
    with pytest.raises(TravelError, match="Holder 1 at the SQUID needs the tray reference at 200.0 cm"):
        instrument.execute(move)
    assert instrument.position_cm == TrackGeometry().reference_cm  # it did not move


# ------------------------------------------------------------ simulated SMC25


def sim(**kwargs):
    transport = SimulatedSmc25(**kwargs)
    transport.open()
    motor = MotorTestController(transport)
    motor.POLL_INTERVAL = 0.005
    return motor, transport


def test_simulated_smc25_switches_follow_the_geometry():
    geometry = LimitCalibration(1000.0, -2000, 150_000).apply(TrackGeometry(), "x")
    transport = SimulatedSmc25.from_geometry(geometry)
    assert (transport.near_limit, transport.home_position, transport.far_limit) == (-2000, 0, 150_000)
    positive = SimulatedSmc25.from_geometry(replace(geometry, vp_sign="positive"))
    assert (positive.near_limit, positive.far_limit, positive.position) == (2000, -150_000, -1000)
    limit_home = SimulatedSmc25.from_geometry(replace(geometry, home_switch_kind="limit"))
    assert limit_home.near_limit == 0


def test_simulated_smc25_home_limits_bits_and_register():
    motor, transport = sim(position=500, near_limit=-300, far_limit=3000, home=0)
    assert transport.input_word() == 0xFF
    motor.home(authorization=authorize(transport, *motor.home_commands()))
    assert transport.position == 0 and transport.input_word() == 0xFB  # home switch: bit 2 low
    for direction, end, word in (("-", -300, 0xFE), ("+", 3000, 0xFD)):
        result = motor.slew_to_limit(direction, authorization=authorize(transport, *motor.slew_commands(direction)))
        assert result.poll is Smc25PollCode.HARD_LIMIT and result.position == end
        assert motor.read_status().inputs == word
    # Z moves the counter, not the switches: home is found again at the same place and reads 0.
    motor.set_position_register(5000, authorization=authorize(transport, *motor.position_register_commands(5000)))
    assert (transport.near_limit, transport.home_position, transport.far_limit) == (1700, 2000, 5000)
    motor.home(authorization=authorize(transport, *motor.home_commands()))
    assert (transport.position, transport.near_limit, transport.far_limit) == (0, -300, 3000)
    # Homing from between the home-end limit and home in the "-" direction meets the limit instead.
    transport.position = -100
    with pytest.raises(Exception):
        motor.home(authorization=authorize(transport, *motor.home_commands()))
    assert transport.position == -300


# ------------------------------------------------------------ guided workflow (UI)


class CalibrationWorkflowTests(unittest.TestCase):
    """The Calibrate track tab against a simulated SMC25 whose switches are not where the config says."""

    TRUE_SWITCHES = dict(position=1000, near_limit=-250, far_limit=4000, home=0)

    def setUp(self):
        os.environ.pop("LONG_CORE_HARDWARE", None)
        self.temp = tempfile.TemporaryDirectory()
        self.repo = WorkspaceRepository(Path(self.temp.name) / "data")
        self.window = MainWindow(ApplicationConfig(), self.repo, logging.getLogger("test_track_cal"))
        self.page: MotorTestPage = self.window.pages["Motor test"]
        self.window.show_page("Motor test")
        truth = SimulatedSmc25(**self.TRUE_SWITCHES)
        with patch.object(SimulatedSmc25, "from_geometry", return_value=truth):
            self.page.connect_motor()
        pump_until(lambda: not self.page.busy and self.page._status is not None)
        self.page.motor.POLL_INTERVAL = 0.005
        self.page.ready.setChecked(True)
        self.asked = []

    def tearDown(self):
        pump_until(lambda: not self.page.busy, timeout=10)
        self.window.close()
        self.window.deleteLater()
        APP.processEvents()
        self.temp.cleanup()

    def step(self, action, answer=True):
        def ask(_page, title, text, details):
            self.asked.append(title)
            return answer
        with patch.object(MotorTestPage, "_ask", ask):
            action()
        pump_until(lambda: not self.page.busy, timeout=10)

    def transport(self) -> SimulatedSmc25:
        return self.page.motor.transport

    def run_workflow(self):
        page = self.page
        self.step(lambda: page._cal_action("baseline", page.refresh_status))
        page.cal_scale_steps.setValue(1000)
        self.step(lambda: page.cal_scale_move("+"))
        page.cal_ruler_cm.setValue(0.8)
        page.cal_record_ruler()
        self.step(lambda: page.cal_scale_move("-"))
        page.cal_ruler_cm.setValue(0.8)
        page.cal_record_ruler()
        self.step(lambda: page._cal_action("home", page.home))
        self.step(lambda: page._cal_action("near", lambda: page.slew("-")))
        self.step(lambda: page._cal_action("far", lambda: page.slew("+")))

    def test_guided_calibration_measures_and_saves_in_simulation(self):
        self.run_workflow()
        cal = self.page._cal
        self.assertEqual(cal.baseline_vi, 0xFF)
        self.assertEqual([(run.steps, run.measured_cm) for run in cal.scale_runs], [(1000, 0.8), (-1000, 0.8)])
        self.assertEqual(cal.home, (0, 0xFB))
        self.assertEqual(cal.near, (-250, 0xFE))
        self.assertEqual(cal.far, (4000, 0xFD))
        text = self.page.cal_result.text()
        self.assertIn("Track Length 3.40 cm", text)
        self.assertIn("Home Offset 0.20 cm", text)
        self.assertIn("Pos/Neg = negative", text)
        self.assertIn("home switch bit 2", text)
        self.assertTrue(self.page.cal_save.isEnabled())
        # One confirmation per motion step, and no other prompt.
        self.assertEqual(self.asked, ["Scale move away from home", "Scale move toward home", "Find home",
                                      "Run to the home-end limit", "Run to the far-end limit"])

        self.step(self.page.save_calibration)
        geometry = self.window.config.track_geometry
        self.assertAlmostEqual(geometry.steps_per_cm, 1250.0)
        self.assertAlmostEqual(geometry.track_length_cm, 3.4)
        self.assertAlmostEqual(geometry.home_offset_cm, 0.2)
        self.assertEqual((geometry.home_switch_bit, geometry.cw_limit_bit, geometry.ccw_limit_bit), (2, 0, 1))
        self.assertTrue({"track_length_cm", "home_offset_cm", "steps_per_cm", "vp_sign", "home_switch_bit"}
                        <= geometry.calibrated)
        self.assertTrue(geometry.source("track_length_cm").startswith("simulated SMC25 rehearsal"))
        # The twin shows it at once; the instrument still asks for real measurements.
        self.assertEqual(self.window.instrument_state.snapshot().geometry, geometry)
        self.assertIn("Track Length (cm) (measured on the simulated motor)", missing_setup(geometry))
        self.assertEqual(cm_to_steps(geometry.travel_cm[0], geometry), -250)
        self.assertEqual(cm_to_steps(geometry.travel_cm[1], geometry), 4000)

        # Teach the SQUID: home again, move, Set SQUID here records the VP as cm.
        self.step(lambda: self.page._cal_action("home", self.page.home))
        self.page._preset(10, 10, 100, 2000)
        self.step(self.page.apply_settings)
        self.page.rel_steps.setValue(2500)
        self.page.rel_direction.setCurrentText("+")
        self.step(self.page.move_relative)
        squid_row = next(i for i, s in enumerate(geometry.stations) if s.kind is StationKind.SQUID)
        self.page.stations.selectRow(squid_row)
        self.assertEqual(self.page.teach_button.text(), "Set SQUID here")
        self.step(self.page.teach_station)
        squid = self.window.config.track_geometry.station(StationKind.SQUID)
        self.assertTrue(squid.calibrated)
        self.assertAlmostEqual(squid.position_cm, steps_to_cm(2500, self.window.config.track_geometry), places=3)
        # Track coordinates start at the home-end limit: Home Offset 0.2 cm + 2500 steps / 1250 steps/cm.
        self.assertAlmostEqual(squid.position_cm, 2.2, places=3)
        self.assertEqual(self.page.stations.item(squid_row, 1).text(), f"{2.2 / 2.54:.2f}")  # IN, as Track Utilities

    def test_declining_every_step_moves_nothing_and_records_nothing(self):
        before = self.transport().writes
        page = self.page
        for action in (lambda: page.cal_scale_move("+"), lambda: page._cal_action("home", page.home),
                       lambda: page._cal_action("near", lambda: page.slew("-")),
                       lambda: page._cal_action("far", lambda: page.slew("+"))):
            self.step(action, answer=False)
        sent = self.transport().writes[len(before):]
        self.assertFalse(any(frame in MOTION for frame in sent))
        self.assertEqual(self.transport().position, 1000)
        self.assertEqual((page._cal.home, page._cal.near, page._cal.far, page._cal.scale_move), (None,) * 4)
        self.assertIsNone(page._cal_pending)
        self.assertFalse(page.cal_save.isEnabled())

    def test_motion_steps_are_locked_until_ready(self):
        self.page.ready.setChecked(False)
        before = self.transport().writes
        self.step(lambda: self.page._cal_action("far", lambda: self.page.slew("+")))
        self.assertEqual(self.asked, [])  # _confirm refuses before asking: the tab is locked
        self.assertEqual(self.transport().writes, before)

    def test_go_to_position_range_is_the_travel_and_out_of_travel_is_refused(self):
        geometry = self.window.config.track_geometry
        self.assertEqual((self.page.goto_cm.minimum(), self.page.goto_cm.maximum()), geometry.travel_cm)
        self.assertIn("beyond the far-end limit switch", self.page._target_problem(geometry.travel_cm[1] + 5, "Go"))
        # On the live motor, placeholders behind the target refuse it.
        with patch.object(MotorTestPage, "_is_live_session", return_value=True):
            problem = self.page._target_problem(10.0, "Go to 10.0 cm")
        self.assertIn("Scale", problem)
        self.assertIn("Track Length", problem)


# ------------------------------------------------------------ Track setup page and Home tray choice


class TrackSetupPageTests(unittest.TestCase):
    def setUp(self):
        os.environ.pop("LONG_CORE_HARDWARE", None)
        self.temp = tempfile.TemporaryDirectory()
        self.repo = WorkspaceRepository(Path(self.temp.name) / "data")
        self.window = MainWindow(ApplicationConfig(), self.repo, logging.getLogger("test_track_setup"))
        self.page = self.window.pages["Track setup"]
        self.window.show_page("Track setup")

    def tearDown(self):
        self.window.close()
        self.window.deleteLater()
        APP.processEvents()
        self.temp.cleanup()

    def test_placeholders_are_listed_and_saving_marks_entered_with_a_source(self):
        # Reached from the Motor page; the Motor sidebar button stays lit.
        self.assertIs(self.window.stack.currentWidget(), self.page)
        self.assertTrue(self.window.nav_buttons["Motor test"].isChecked())
        self.assertIn("- Scale (steps/cm)", self.page.missing.text())
        self.assertFalse(self.page._dirty())
        widget, entered, status = self.page._rows["steps_per_cm"]
        self.assertEqual(status.text(), "Placeholder")
        widget.setValue(349.0)
        self.assertTrue(entered.isChecked() and self.page._dirty())
        self.assertIn("= M 349 steps/s", self.page.speed_notes["sensor_velocity_cm_s"].text())
        self.assertTrue(self.page.save())
        geometry = self.window.config.track_geometry
        self.assertEqual(geometry.steps_per_cm, 349.0)
        self.assertIn("steps_per_cm", geometry.calibrated)
        self.assertTrue(geometry.source("steps_per_cm").startswith("entered on the Track setup page"))
        self.assertEqual(self.window.instrument_state.snapshot().geometry, geometry)
        self.assertNotIn("Scale (steps/cm)", self.page.missing.text())
        self.assertEqual(self.page._rows["steps_per_cm"][2].text(), "Entered")
        # Velocities convert with the Scale and stop at motor_test.max_speed.
        self.page._rows["sensor_velocity_cm_s"][0].setValue(30.0)
        self.assertIn("capped at motor_test.max_speed 6000", self.page.speed_notes["sensor_velocity_cm_s"].text())

    def test_site_record_holders_are_marked_to_verify(self):
        self.assertEqual(self.page._rows["holder_spacing_cm"][2].text(), "Site record: verify")
        self.assertEqual(self.page._rows["leader_length_cm"][2].text(), "Site record")

    def test_a_motor_page_change_reloads_the_page(self):
        geometry = LimitCalibration(1000.0, -100, 150_000).apply(self.window.config.track_geometry, "Motor page calibration")
        self.window.set_tray_geometry(geometry)
        self.window.show_page("Track setup")
        self.assertEqual(self.page._rows["track_length_cm"][0].value(), 150.1)
        self.assertEqual(self.page._rows["track_length_cm"][2].text(), "Measured")

    def test_tray_types_switch_on_both_pages_and_a_new_one_starts_unmeasured(self):
        home = self.window.pages["Overview"]
        self.window.show_page("Overview")
        self.assertEqual([home.tray_choice.itemText(i) for i in range(home.tray_choice.count())],
                         [DEFAULT_TRAY_NAME, UCHANNEL_TRAY_NAME])
        home.tray_choice.setCurrentIndex(1)
        self.assertEqual(self.window.config.active_tray, UCHANNEL_TRAY_NAME)
        self.assertEqual(self.window.instrument_state.snapshot().geometry.tray_kind, "continuous")
        self.assertIn("no holders", home.measured_note.text())
        self.window.show_page("Track setup")
        self.assertEqual(self.page.tray_choice.currentText(), UCHANNEL_TRAY_NAME)
        self.page.tray_choice.setCurrentIndex(0)
        self.assertEqual(self.window.config.active_tray, DEFAULT_TRAY_NAME)
        with patch("long_core_gui.ui.track_setup.QInputDialog.getText", return_value=("Short tray", True)):
            self.page.new_tray()
        self.assertEqual(self.window.config.active_tray, "Short tray")
        self.assertFalse(self.window.config.tray.holders_calibrated)
        saved = ApplicationConfig.from_dict(self.window.config.to_dict())
        self.assertEqual([tray.name for tray in saved.trays], [DEFAULT_TRAY_NAME, UCHANNEL_TRAY_NAME, "Short tray"])
