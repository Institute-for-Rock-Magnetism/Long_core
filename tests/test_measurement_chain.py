"""LabVIEW measurement chain: contract, action order, tray scan, averaged readings (simulation only)."""

from __future__ import annotations

import pytest

from long_core_gui.domain import (
    ActionOpcode, ContinuousMeasurementParameters, DAQType, DomainValidationError, HomingPolicy,
    MeasurementMode, MeasurementType, MoveTarget, QueuePlan, QueueStep, SampleMetadata,
    TreatmentOrder, TreatmentType,
)
from long_core_gui.domain.actions import ActionBuilder
from long_core_gui.domain.measurement import (
    SUBJECT_TRAY, MeasurementSettings, TrayScan, TrayScanLibrary, scan_positions,
)
from long_core_gui.domain.travel import action_targets, background_target_cm
from long_core_gui.domain.twin import StationKind, TrackGeometry
from long_core_gui.services.run_engine import RunEngine
from test_run_engine import pump_until
from test_tray import disc

GEOMETRY = TrackGeometry()


def core(sample_id="U1", length_cm=27.3, treatment=TreatmentType.NONE, value=None):
    return QueueStep(
        SampleMetadata(sample_id, length_cm=length_cm), MeasurementType.MAGNETIC_MOMENT, treatment,
        TreatmentOrder.BEFORE_MEASUREMENT, treatment_value=value, measurement_mode=MeasurementMode.CONTINUOUS,
        continuous=ContinuousMeasurementParameters(),
    )


# ------------------------------------------------------------- positions

@pytest.mark.parametrize("length, leader, trailer, interval, first, last, count", [
    # Ranges recorded in the IRM database (SITE_SETUP_VALUES.md, "Continuous runs").
    (27.3, 15, 15, 0.5, -15.0, 42.0, 115),
    (149.8, 20, 20, 0.1, -20.0, 169.8, 1899),  # the 2017 empty-tray scan: 1,899 points
    (150.0, 10, 10, 1.0, -10.0, 160.0, 171),
])
def test_scan_positions_match_the_recorded_labview_ranges(length, leader, trailer, interval, first, last, count):
    points = scan_positions(length, leader, trailer, interval)
    assert (points[0].position_cm, points[-1].position_cm, len(points)) == (first, last, count)
    assert all(p.role is DAQType.LEADER for p in points if p.position_cm < 0)
    assert all(p.role is DAQType.TRAILER for p in points if p.position_cm > length)
    assert all(p.role is DAQType.SAMPLE for p in points if 0 <= p.position_cm <= length)


@pytest.mark.parametrize("args", [(-1, 10, 10, 1), (10, 10, 10, 0), (float("nan"), 1, 1, 1), (100, 10, 10, 0.001)])
def test_scan_positions_refuses_bad_values(args):
    with pytest.raises(DomainValidationError):
        scan_positions(*args)


def test_settings_validate_and_round_trip():
    settings = MeasurementSettings(daqs_to_average=5, drift_corrected=True, tray_corrected=True)
    assert MeasurementSettings.from_dict(settings.to_dict()) == settings
    for bad in ({"daqs_to_average": 0}, {"daqs_to_average": 2.0}, {"drift_corrected": 1}):
        with pytest.raises(DomainValidationError):
            MeasurementSettings(**bad)


# --------------------------------------------------------------- actions

def test_every_queue_homes_before_each_line_and_every_run_once():
    # Operator decision 2026-12-08: LabVIEW placement of the two homing cases.
    steps = (core("U1"), core("U2"))
    every_queue = ActionBuilder().build(QueuePlan(steps, HomingPolicy.EVERY_QUEUE), GEOMETRY)
    every_run = ActionBuilder().build(QueuePlan(steps, HomingPolicy.EVERY_RUN), GEOMETRY)
    homes = lambda actions: [i for i, a in enumerate(actions) if a.move_target is MoveTarget.HOME]
    loads = [i for i, a in enumerate(every_queue) if a.move_target is MoveTarget.LOAD]
    assert len(homes(every_queue)) == 2 and all(h + 1 == l for h, l in zip(homes(every_queue), loads))
    assert homes(every_run) == [0]


def test_continuous_line_uses_the_specimen_length_and_labview_positions():
    actions = ActionBuilder().build(QueuePlan((core(length_cm=27.3),), HomingPolicy.NEVER), GEOMETRY)
    daqs = [a for a in actions if a.opcode is ActionOpcode.SQUID_DAQ]
    assert [a.daq_type for a in daqs] == [
        DAQType.BACKGROUND, DAQType.LEADER, DAQType.SAMPLE, DAQType.TRAILER, DAQType.BACKGROUND]
    expected = scan_positions(27.3, GEOMETRY.leader_length_cm, GEOMETRY.trailer_length_cm, GEOMETRY.sample_interval_cm)
    got = [p["position_cm"] for a in daqs[1:4] for p in a.parameters["points"]]
    assert got == [p.position_cm for p in expected]
    squid = GEOMETRY.station(StationKind.SQUID).position_cm
    for action in daqs[1:4]:
        assert action.parameters["core_length_cm"] == 27.3
        assert action.parameters["core_length_from"] == "specimen"
        assert action.parameters["delay_after_move_s"] == GEOMETRY.delay_after_move_s
        for point in action.parameters["points"]:
            assert point["reference_cm"] == pytest.approx(squid - GEOMETRY.away_sign * point["position_cm"])
    assert [a.parameters["background_index"] for a in (daqs[0], daqs[-1])] == [1, 2]


def test_core_without_a_length_is_flagged_as_track_default():
    actions = ActionBuilder().build(QueuePlan((core(length_cm=None),), HomingPolicy.NEVER), GEOMETRY)
    sample = next(a for a in actions if a.daq_type is DAQType.SAMPLE)
    assert sample.parameters["core_length_from"] == "track default"
    assert sample.parameters["core_length_cm"] == GEOMETRY.sample_length_cm


def test_settings_reach_every_daq():
    settings = MeasurementSettings(daqs_to_average=5)
    actions = ActionBuilder().build(QueuePlan((core(),), HomingPolicy.NEVER), GEOMETRY, settings)
    assert {a.parameters["daqs_to_average"] for a in actions if a.opcode is ActionOpcode.SQUID_DAQ} == {5}


def test_irm_is_an_offline_pause():
    actions = ActionBuilder().build(QueuePlan((core(treatment=TreatmentType.IRM, value=300.0),), HomingPolicy.NEVER),
                                    GEOMETRY)
    assert not any(a.opcode is ActionOpcode.IRM for a in actions)
    [pause] = [a for a in actions if a.opcode is ActionOpcode.PAUSE]
    assert pause.parameters["offline"] == "IRM" and pause.parameters["treatment_value"] == 300.0


def test_background_two_goes_to_its_own_station():
    actions = ActionBuilder().build(QueuePlan((core(),), HomingPolicy.NEVER), GEOMETRY)
    targets = [position for position, label in action_targets(actions, GEOMETRY) if label.endswith("background")]
    assert targets == [GEOMETRY.station(StationKind.BACKGROUND_1).position_cm,
                       GEOMETRY.station(StationKind.BACKGROUND_2).position_cm]
    assert background_target_cm(GEOMETRY, 2) == targets[1]


# -------------------------------------------------------------- tray scan

def test_discrete_tray_scan_reads_every_holder_between_backgrounds():
    actions = ActionBuilder().build_tray_scan(GEOMETRY, MeasurementSettings(), "Discrete tray (8 holders)")
    daqs = [a for a in actions if a.opcode is ActionOpcode.SQUID_DAQ]
    assert [a.daq_type for a in daqs] == [DAQType.BACKGROUND, DAQType.SAMPLE, DAQType.BACKGROUND]
    points = daqs[1].parameters["points"]
    assert [p["holder"] for p in points] == list(range(1, GEOMETRY.holder_count + 1))
    assert [p["position_cm"] for p in points] == [pytest.approx(c) for c in GEOMETRY.holder_centers_cm]
    assert all(a.parameters["subject"] == SUBJECT_TRAY and a.sample_id is None for a in daqs)
    save = next(a for a in actions if a.opcode is ActionOpcode.SAVE)
    assert save.parameters["tray_name"] == "Discrete tray (8 holders)"


def test_continuous_tray_scan_covers_the_full_tray():
    geometry = TrackGeometry(tray_kind="continuous", full_tray_length_cm=150.0, sample_interval_cm=1.0,
                             leader_length_cm=10.0, trailer_length_cm=10.0)
    actions = ActionBuilder().build_tray_scan(geometry, MeasurementSettings(), "U-channel tray (continuous)")
    positions = [p["position_cm"] for a in actions if a.daq_type in (DAQType.LEADER, DAQType.SAMPLE, DAQType.TRAILER)
                 for p in a.parameters["points"]]
    assert positions[0] == -10.0 and positions[-1] == 160.0 and len(positions) == 171


def test_tray_scan_needs_a_name():
    with pytest.raises(DomainValidationError):
        ActionBuilder().build_tray_scan(GEOMETRY, MeasurementSettings(), " ")


def test_tray_scan_library_keeps_the_latest_per_tray():
    def scan(name, when):
        return TrayScan(name, when, MeasurementMode.CONTINUOUS, 1.0, 10.0, 10.0, 1, False,
                        ((0.0, 1e-9, 0.0, 0.0), (1.0, 2e-9, 0.0, 0.0)), source="simulated")
    library = TrayScanLibrary().with_scan(scan("A", "2026-12-10T10:00:00Z")).with_scan(scan("B", "2026-12-10T11:00:00Z"))
    library = library.with_scan(scan("A", "2026-12-10T12:00:00Z"))
    assert library.latest("A").taken_at == "2026-12-10T12:00:00Z"
    assert TrayScanLibrary.from_dict(library.to_dict()) == library
    with pytest.raises(DomainValidationError):
        TrayScan("A", "t", MeasurementMode.CONTINUOUS, 1.0, 1.0, 1.0, 1, False, ((1.0, 0, 0, 0), (0.5, 0, 0, 0)))


# ------------------------------------------------------------ simulation

def test_simulated_run_emits_one_averaged_record_per_position():
    settings = MeasurementSettings(daqs_to_average=3)
    actions = ActionBuilder().build(QueuePlan((core(length_cm=4.0),), HomingPolicy.NEVER), GEOMETRY, settings)
    engine = RunEngine()
    records = []
    engine.measurement_ready.connect(records.append)
    engine.start(actions)
    pump_until(lambda: not engine.active, timeout=20)
    assert engine.state == "Completed"
    expected = scan_positions(4.0, GEOMETRY.leader_length_cm, GEOMETRY.trailer_length_cm, GEOMETRY.sample_interval_cm)
    readings = [r for r in records if r["daq_type"] != "Background"]
    assert [r["position_cm"] for r in readings] == [p.position_cm for p in expected]
    assert [r["background_index"] for r in records if r["daq_type"] == "Background"] == [1, 2]
    assert all(r["n_averaged"] == 3 and r["x_std"] >= 0 and r["source"] == "simulated" for r in records)
    assert all(r["measurement_id"] == "line 1" for r in records)
    # The simulated core is strongest mid-core and fades in the leader.
    middle = min(readings, key=lambda r: abs(r["position_cm"] - 2.0))
    leader = readings[0]
    assert abs(middle["z"]) > 10 * abs(leader["z"])
    elapsed = [r["elapsed_s"] for r in records]
    assert elapsed == sorted(elapsed)


# ------------------------------------------------------------ main window

import logging
import tempfile
import unittest
from pathlib import Path

from PySide6.QtCore import QSettings

from long_core_gui.infrastructure.config import ApplicationConfig
from long_core_gui.services.storage import WorkspaceRepository
from long_core_gui.ui.main_window import MainWindow


class ChainWindowTests(unittest.TestCase):
    def setUp(self):
        from unittest import mock
        self.temp = tempfile.TemporaryDirectory()
        self.repo = WorkspaceRepository(Path(self.temp.name) / "data")
        self.dialogs = []
        for name in ("warning", "critical", "information", "question"):
            patcher = mock.patch(f"long_core_gui.ui.main_window.QMessageBox.{name}",
                                 side_effect=lambda *a, **k: self.dialogs.append(a[1:3]))
            patcher.start()
            self.addCleanup(patcher.stop)

    def make_window(self, **config):
        settings = QSettings(str(Path(self.temp.name) / "ui.ini"), QSettings.Format.IniFormat)
        window = MainWindow(ApplicationConfig(simulation_speed=1000, **config), self.repo,
                            logging.getLogger("test_chain"), settings=settings)
        window.config_path = Path(self.temp.name) / "config" / "application.json"
        self.window = window
        geometry = window.config.track_geometry.with_holders(5.0, 10.0, 3)
        window.set_tray_geometry(geometry)
        return window

    def tearDown(self):
        for engine in (self.window.engine, self.window.motion):
            if engine.active:
                engine.abort()
                pump_until(lambda: not engine.active)
        self.window.close()
        self.temp.cleanup()

    def test_tray_scan_is_stored_and_tray_corrected_runs_subtract_it(self):
        window = self.make_window(measurement=MeasurementSettings(drift_corrected=True))
        self.assertTrue(window.start_tray_scan(), self.dialogs)
        pump_until(lambda: not window.engine.active, timeout=30)
        self.assertEqual(window.engine.state, "Completed")
        scan = window.tray_scan()
        self.assertIsNotNone(scan)
        self.assertEqual([p[0] for p in scan.points], [5.0, 15.0, 25.0])
        self.assertTrue(scan.drift_corrected and scan.source == "simulated")

        from dataclasses import replace
        window.config = replace(window.config, measurement=MeasurementSettings(drift_corrected=True, tray_corrected=True))
        window.queue_steps = [disc("A", 1), disc("B", 2)]
        window.refresh_all()
        window.start_run()
        pump_until(lambda: not window.engine.active, timeout=30)
        self.assertEqual(window.engine.state, "Completed", self.dialogs)
        samples = [r for r in window.results if r["daq_type"] == "Sample" and r["run_id"] == window.engine.run_id]
        self.assertEqual([r["holder"] for r in samples], [1, 2])
        self.assertEqual(self.dialogs, [])
        for record in samples:
            tray_x = dict((p[0], p[1]) for p in scan.points)[record["position_cm"]]
            self.assertTrue(record["tray_corrected"] and record["drift_corrected"])
            self.assertAlmostEqual(record["x_tray"], tray_x)
            self.assertAlmostEqual(record["x_corr"], record["x"] - record["x_drift"] - record["x_tray"])
            self.assertEqual(record["tray_taken_at"], scan.taken_at)
        dat = list((Path(self.temp.name) / "data" / "dat").glob("*.DAT"))
        self.assertEqual(len(dat), 1)
        lines = dat[0].read_bytes().split(b"\r\n")
        self.assertTrue(lines[0].startswith(b"Sample ID\t"))
        self.assertEqual(sum(1 for line in lines[1:] if line), 2)

    def test_tray_corrected_run_needs_a_scan(self):
        window = self.make_window(measurement=MeasurementSettings(tray_corrected=True))
        window.queue_steps = [disc("A", 1)]
        with self.assertRaises(DomainValidationError) as raised:
            window.build_run_actions()
        self.assertIn("no empty-tray scan", str(raised.exception))


class HomeMeasurementPanelTests(ChainWindowTests):
    def test_settings_are_saved_and_the_scan_button_stores_a_scan(self):
        from unittest import mock
        from PySide6.QtWidgets import QMessageBox
        window = self.make_window()
        home = window.pages["Overview"]
        home.daqs.setValue(5)
        home.drift_corrected.setChecked(True)
        self.assertEqual(window.config.measurement, MeasurementSettings(daqs_to_average=5, drift_corrected=True))
        self.assertIn("No empty-tray scan", home.tray_scan_note.text())
        with mock.patch("long_core_gui.ui.home_page.QMessageBox.question",
                        return_value=QMessageBox.StandardButton.Yes):
            self.assertTrue(home.scan_empty_tray())
        self.assertFalse(home.tray_scan_button.isEnabled())
        pump_until(lambda: not window.engine.active, timeout=30)
        window.refresh_all()
        self.assertIn("simulated", home.tray_scan_note.text())
        self.assertTrue(home.tray_scan_button.isEnabled())
        self.assertEqual(window.tray_scan().daqs_to_average, 5)
