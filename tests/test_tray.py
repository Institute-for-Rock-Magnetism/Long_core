"""Discrete tray runs, homing, click-to-move and tray geometry (all simulated, offscreen)."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from dataclasses import replace
import json
import logging
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import pytest
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from long_core_gui.domain import (
    ActionBuilder, ActionOpcode, ContinuousMeasurementParameters, DAQType, DiscreteMeasurementParameters,
    DomainValidationError, HomingPolicy, MeasurementMode, MeasurementType, MoveTarget, QueuePlan, QueueStep,
    SampleMetadata, TreatmentOrder, TreatmentType,
)
from long_core_gui.domain.tray import TrayTarget, TrayTargetKind, tray_steps, validate_tray
from long_core_gui.domain.twin import Provenance, StationKind, TrackGeometry, cm_to_steps
from long_core_gui.infrastructure import ApplicationConfig
from long_core_gui.infrastructure.persistence import load_application_config
from long_core_gui.services import WorkspaceRepository
from long_core_gui.services.run_engine import RunEngine
from long_core_gui.services.twin_feed import InstrumentStateStore
from long_core_gui.ui.main_window import MainWindow
from test_run_engine import pump_until

APP = QApplication.instance() or QApplication([])


def disc(sample, holder=None, treatment=TreatmentType.NONE, value=None,
         order=TreatmentOrder.BEFORE_MEASUREMENT, measurement=MeasurementType.MAGNETIC_MOMENT):
    return QueueStep(
        SampleMetadata(sample), measurement, treatment, order, treatment_value=value,
        measurement_mode=MeasurementMode.DISCRETE,
        discrete=DiscreteMeasurementParameters((0.0, 10.0), readings_per_position=1), holder=holder,
    )


def uchannel(sample):
    return QueueStep(
        SampleMetadata(sample), MeasurementType.MAGNETIC_MOMENT, TreatmentType.NONE,
        TreatmentOrder.BEFORE_MEASUREMENT, measurement_mode=MeasurementMode.CONTINUOUS,
        continuous=ContinuousMeasurementParameters(sample_samples=1),
    )


def shape(actions):
    out = []
    for a in actions:
        if a.opcode is ActionOpcode.MOVE:
            out.append(("MOVE", a.move_target.value, a.parameters.get("holder")))
        elif a.daq_type is not None:
            out.append((a.opcode.value, a.daq_type.value, a.parameters.get("holder")))
        else:
            out.append((a.opcode.value, a.sample_id, a.parameters.get("holder")))
    return out


GEOMETRY = TrackGeometry()


# ------------------------------------------------------------------ domain

def test_tray_steps_keeps_holder_steps_in_holder_order():
    steps = (disc("C", 3), disc("X"), disc("A", 1), uchannel("U"), disc("B", 2))
    assert [s.sample.sample_id for s in tray_steps(steps)] == ["A", "B", "C"]


def test_tray_run_action_order_with_treatment_before():
    plan = QueuePlan((disc("B", 2, TreatmentType.DEGAUSS_Z, 10.0), disc("A", 1, TreatmentType.DEGAUSS_Z, 10.0)),
                     HomingPolicy.EVERY_QUEUE)
    actions = ActionBuilder().build(plan, GEOMETRY)
    # One LabVIEW queue line: Bkgnd #1 once, every holder, Bkgnd #2 once.
    assert shape(actions) == [
        ("MOVE", "Home", None), ("MOVE", "Load", None), ("DG", None, None),
        ("SQUID DAQ", "Background", None),
        ("MOVE", "Measure", 1), ("SQUID DAQ", "Sample", 1), ("SAVE", "A", 1),
        ("MOVE", "Measure", 2), ("SQUID DAQ", "Sample", 2), ("SAVE", "B", 2),
        ("SQUID DAQ", "Background", None),
        ("MOVE", "Unload", None), ("DONE", None, None),
    ]
    load = actions[1]
    assert [tuple(item) for item in load.parameters["tray"]] == [(1, "A"), (2, "B")]
    for holder, move in ((1, actions[4]), (2, actions[7])):
        assert move.parameters["reference_cm"] == pytest.approx(GEOMETRY.reference_for_holder(holder, StationKind.SQUID))
    sample = actions[5]
    [point] = sample.parameters["points"]
    assert point["position_cm"] == pytest.approx(GEOMETRY.holder_center_cm(1))
    assert point["reference_cm"] == pytest.approx(GEOMETRY.reference_for_holder(1, StationKind.SQUID))
    assert point["holder"] == 1
    assert [actions[3].parameters["background_index"], actions[10].parameters["background_index"]] == [1, 2]
    assert "points" not in actions[3].parameters
    assert [a.sample_id for a in actions if a.opcode is ActionOpcode.SAVE] == ["A", "B"]


def test_tray_treatment_after_runs_once_after_last_holder_and_homing_policies():
    steps = (disc("A", 1, TreatmentType.DEGAUSS_ARM_AXIAL, 20.0, TreatmentOrder.AFTER_MEASUREMENT),
             disc("B", 2, TreatmentType.DEGAUSS_ARM_AXIAL, 20.0, TreatmentOrder.AFTER_MEASUREMENT))
    actions = ActionBuilder().build(QueuePlan(steps, HomingPolicy.EVERY_RUN), GEOMETRY)
    ops = shape(actions)
    assert ops[0] == ("MOVE", "Home", None) and ops[1] == ("MOVE", "Load", None)
    assert [op for op in ops if op[0] == "MOVE" and op[1] == "Home"] == [("MOVE", "Home", None)]
    assert ops[-4:] == [("DG", None, None), ("ARM", None, None), ("MOVE", "Unload", None), ("DONE", None, None)]
    never = ActionBuilder().build(QueuePlan(steps, HomingPolicy.NEVER), GEOMETRY)
    assert not any(a.move_target is MoveTarget.HOME for a in never)


@pytest.mark.parametrize("steps, geometry, words", [
    ((disc("A", 1), disc("B", 1)), GEOMETRY, "holder 1 has both A and B"),
    ((disc("A", 1), disc("B")), GEOMETRY, "B has no holder"),
    ((disc("A", 1), uchannel("U")), GEOMETRY, "U is a u-channel"),
    (tuple(disc(f"S{n}", n) for n in range(1, 5)), GEOMETRY.with_holders(5.0, 10.0, 3), "the tray holds 3 specimens"),
    ((disc("A", 5),), GEOMETRY.with_holders(5.0, 10.0, 4), "holders 1 to 4"),
    ((disc("A", 1, TreatmentType.DEGAUSS_Z, 10.0), disc("B", 2, TreatmentType.DEGAUSS_Z, 20.0)), GEOMETRY,
     "same treatment"),
])
def test_tray_run_validation(steps, geometry, words):
    with pytest.raises(DomainValidationError) as raised:
        ActionBuilder().build(QueuePlan(steps, HomingPolicy.NEVER), geometry)
    assert words in str(raised.value)


def test_more_than_eight_specimens_and_ms_are_refused():
    with pytest.raises(DomainValidationError, match="holds 8 specimens"):
        validate_tray(tuple(disc(f"S{n}", (n - 1) % 8 + 1) for n in range(1, 10)), GEOMETRY)
    with pytest.raises(DomainValidationError, match="no magnetic susceptibility meter"):
        ActionBuilder().build(QueuePlan((disc("A", 1, measurement=MeasurementType.MAGNETIC_SUSCEPTIBILITY),),
                                        HomingPolicy.NEVER))


def test_plans_without_holders_measure_each_line_between_two_backgrounds():
    actions = ActionBuilder().build(QueuePlan((disc("A"), uchannel("U")), HomingPolicy.NEVER))
    # A discrete sample off the tray sits in holder 1; discrete skips leader and trailer.
    daq = [a.daq_type for a in actions if a.sample_id == "A" and a.daq_type]
    assert daq == [DAQType.BACKGROUND, DAQType.SAMPLE, DAQType.BACKGROUND]
    daq = [a.daq_type for a in actions if a.sample_id == "U" and a.daq_type]
    assert daq == [DAQType.BACKGROUND, DAQType.LEADER, DAQType.SAMPLE, DAQType.TRAILER, DAQType.BACKGROUND]
    assert sum(a.move_target is MoveTarget.LOAD for a in actions) == 2


def test_placeholder_holders_stay_uncalibrated_and_say_so():
    from long_core_gui.domain.twin import InstrumentState, derive_alarms

    assert not GEOMETRY.holders_calibrated
    codes = {a.code for a in derive_alarms(InstrumentState(geometry=GEOMETRY), 0.0)}
    assert "HOLDERS_UNCALIBRATED" in codes
    measured = GEOMETRY.with_holders(4.0, 12.0, 6)
    assert measured.holders_calibrated
    assert "HOLDERS_UNCALIBRATED" not in {a.code for a in derive_alarms(InstrumentState(geometry=measured), 0.0)}


def test_tray_target_positions():
    assert TrayTarget.home().reference_cm(GEOMETRY) == GEOMETRY.reference_cm
    assert TrayTarget.for_holder(3).reference_cm(GEOMETRY) == GEOMETRY.reference_for_holder(3, StationKind.SQUID)
    target = TrayTarget.for_station(StationKind.LOAD_UNLOAD)
    assert target.kind is TrayTargetKind.STATION
    assert target.reference_cm(GEOMETRY) == GEOMETRY.station(StationKind.LOAD_UNLOAD).position_cm
    for bad in (lambda: TrayTarget(TrayTargetKind.HOLDER, 0, StationKind.SQUID),
                lambda: TrayTarget(TrayTargetKind.HOME, holder=1)):
        with pytest.raises(ValueError):
            bad()


# ------------------------------------------------------------ simulation

class TrayRunEngineTests(unittest.TestCase):
    def setUp(self):
        self.store = InstrumentStateStore()
        self.snapshots = []
        self.store.subscribe(self.snapshots.append)
        self.engine = RunEngine(state_store=self.store, simulation_speed=1000)
        self.records = []
        self.engine.measurement_ready.connect(self.records.append)

    def tearDown(self):
        if self.engine.active:
            self.engine.abort()
            pump_until(lambda: not self.engine.active)

    def test_each_holder_goes_to_the_squid_and_readings_carry_holder_and_position(self):
        geometry = self.store.snapshot().geometry
        steps = (disc("A", 1), disc("B", 2))
        self.engine.start(ActionBuilder().build(QueuePlan(steps, HomingPolicy.EVERY_QUEUE), geometry))
        pump_until(lambda: not self.engine.active, timeout=10)
        self.assertEqual(self.engine.state, "Completed")

        samples = [r for r in self.records if r["daq_type"] == "Sample"]
        self.assertEqual([(r["sample_id"], r["holder"]) for r in samples], [("A", 1), ("B", 2)])
        for record in samples:
            self.assertAlmostEqual(record["position_mm"], geometry.holder_center_cm(record["holder"]) * 10)
            self.assertAlmostEqual(record["position_cm"], geometry.holder_center_cm(record["holder"]))
        backgrounds = [r for r in self.records if r["daq_type"] == "Background"]
        self.assertEqual([(r["background_index"], r["holder"], r["position_cm"]) for r in backgrounds],
                         [(1, None, None), (2, None, None)])

        # The tray reference stops where each holder's centre is under the SQUID, with that holder active.
        for holder in (1, 2):
            steps_at = cm_to_steps(geometry.reference_for_holder(holder, StationKind.SQUID), geometry)
            self.assertTrue(any(
                s.simulated_track.last and s.simulated_track.last.position_steps == steps_at
                and not s.simulated_track.last.moving and s.active_holder == holder
                for s in self.snapshots
            ), holder)
        loaded = [s.tray_contents for s in self.snapshots if s.tray_contents]
        self.assertTrue(loaded and set(loaded) == {((1, "A"), (2, "B"))})
        self.assertEqual([h for h in dict.fromkeys(s.active_holder for s in self.snapshots) if h], [1, 2])
        # Cleared after the run; the homing at the start is recorded.
        final = self.store.snapshot()
        self.assertEqual((final.tray_contents, final.active_holder), ((), None))
        self.assertIsNotNone(final.homed_at)
        self.assertIs(final.homed_provenance, Provenance.SIMULATED)
        lines = [s.queue.queue_line_total for s in self.snapshots if s.queue.queue_line_total]
        self.assertEqual(set(lines), {2})


def test_store_records_live_homing_time_and_tray_contents():
    from long_core_gui.domain.twin import TrackSample

    store = InstrumentStateStore()
    session = object()
    store.open_track_source("motor test", Provenance.LIVE, session)
    store.publish_track_sample(TrackSample(1.0, position_steps=-50, moving=True, event="home"),
                               Provenance.LIVE, source="motor test", session=session)
    assert store.snapshot().homed_at is None  # still travelling
    store.publish_track_sample(TrackSample(2.0, position_steps=0, homed=True, event="home"),
                               Provenance.LIVE, source="motor test", session=session)
    state = store.snapshot()
    assert state.homed_at is not None and state.homed_provenance is Provenance.LIVE
    store.publish_tray([(2, "A"), (5, "B")], 2)
    assert (store.snapshot().tray_contents, store.snapshot().active_holder) == (((2, "A"), (5, "B")), 2)
    store.publish_tray(active_holder=None)
    assert store.snapshot().tray_contents == ((2, "A"), (5, "B"))
    store.clear("TRAY")
    assert (store.snapshot().tray_contents, store.snapshot().active_holder) == ((), None)


# ------------------------------------------------------------- main window

class TrayWindowTests(unittest.TestCase):
    def make_window(self, **config):
        self.temp = tempfile.TemporaryDirectory()
        self.repo = WorkspaceRepository(Path(self.temp.name) / "data")
        settings = QSettings(str(Path(self.temp.name) / "ui.ini"), QSettings.Format.IniFormat)
        self.window = MainWindow(ApplicationConfig(simulation_speed=1000, **config), self.repo,
                                 logging.getLogger("test_tray"), settings=settings)
        self.window.config_path = Path(self.temp.name) / "config" / "application.json"
        return self.window

    def tearDown(self):
        for engine in (self.window.engine, self.window.motion):
            if engine.active:
                engine.abort()
                pump_until(lambda: not engine.active)
        self.window.close()
        self.window.deleteLater()
        APP.processEvents()
        self.temp.cleanup()

    def test_tray_run_takes_only_steps_on_the_tray(self):
        window = self.make_window()
        window.queue_steps = [disc("LATER"), disc("B", 2), disc("A", 1)]
        window.refresh_all()
        self.assertEqual([s.sample.sample_id for s in window.run_steps()], ["A", "B"])
        window.start_run()
        pump_until(lambda: not window.engine.active, timeout=15)
        self.assertEqual(window.engine.state, "Completed")
        self.assertEqual({r["sample_id"] for r in window.results if r["daq_type"] == "Sample"}, {"A", "B"})
        self.assertEqual({r.get("holder") for r in window.results if r["daq_type"] == "Sample"}, {1, 2})
        self.assertEqual([r["background_index"] for r in window.results if r["daq_type"] == "Background"], [1, 2])
        run = window.repository.list_runs()[0]
        self.assertEqual([s["sample"]["sample_id"] for s in run["plan"]["steps"]], ["A", "B"])
        self.assertEqual(len(window.queue_steps), 3)  # LATER stays queued

    def test_run_homes_first_unless_the_plan_already_does(self):
        window = self.make_window()
        window.queue_steps = [disc("A", 1)]
        window.homing = HomingPolicy.NEVER
        first = window.build_run_actions()[0]
        self.assertEqual((first.move_target, first.purpose), (MoveTarget.HOME, "pre-run home"))
        window.homing = HomingPolicy.EVERY_QUEUE
        homes = [a for a in window.build_run_actions() if a.move_target is MoveTarget.HOME]
        self.assertEqual(len(homes), 1)

    def test_preview_shows_a_refused_plan_instead_of_raising(self):
        window = self.make_window()
        window.queue_steps = [disc("A", 1), disc("B", 1)]
        window.show_page("Run")
        text = window.pages["Run"].actions.toPlainText()
        self.assertIn("Cannot build this run", text)
        self.assertIn("holder 1 has both a and b", text.lower())
        with mock.patch("long_core_gui.ui.main_window.QMessageBox.warning") as warning:
            window.start_run()
        warning.assert_called_once()
        self.assertFalse(window.engine.active)

    def test_home_track_in_simulation(self):
        window = self.make_window()
        self.assertIsNone(window.tray_homed_at())
        plan_text = window.pages["Run"].actions.toPlainText()
        self.assertTrue(window.home_track())
        self.assertFalse(window.home_track())  # busy
        pump_until(lambda: not window.motion.active, timeout=10)
        self.assertEqual(window.motion.state, "Completed")
        self.assertFalse(window.engine.active)
        self.assertIsNotNone(window.tray_homed_at())
        state = window.instrument_state.snapshot()
        self.assertTrue(state.simulated_track.last.homed)
        self.assertEqual(state.simulated_track.last.position_steps, 0)
        self.assertTrue(any("Homing done (simulated)" in line for line in window.events))
        self.assertEqual(window.pages["Run"].actions.toPlainText(), plan_text)
        self.assertEqual(window.results, [])

    def test_home_track_and_move_refuse_to_move_with_hardware_enabled(self):
        window = self.make_window(hardware_enabled=True)
        with mock.patch.object(window.motion, "start") as start:
            self.assertFalse(window.home_track())
            self.assertIs(window.stack.currentWidget(), window.pages["Motor test"])
            page = window.pages["Motor test"]
            self.assertEqual(page.tabs.tabText(page.tabs.currentIndex()), "Home and limits")
            self.assertIn("Find home", page.result_label.text())
            self.assertFalse(window.move_tray_to(TrayTarget.for_holder(2), "Slow"))
            start.assert_not_called()
        self.assertEqual(page.tabs.tabText(page.tabs.currentIndex()), "Move")
        self.assertEqual(page.speed_choice.value(), "slow")
        expected = window.config.track_geometry.reference_for_holder(2, StationKind.SQUID)
        self.assertAlmostEqual(page.goto_cm.value(), round(expected, 1))
        self.assertIn("Go to position", page.result_label.text())
        self.assertIsNone(window.instrument_state.snapshot().simulated_track.last)

    def test_move_tray_to_in_simulation(self):
        window = self.make_window()
        geometry = window.config.track_geometry
        self.assertEqual(window.TRAY_SPEEDS, ("Slow", "Normal", "Fast"))
        with self.assertRaises(ValueError):
            window.move_tray_to(TrayTarget.for_holder(3), "Warp")
        self.assertTrue(window.move_tray_to(TrayTarget.for_holder(3), "Fast"))
        pump_until(lambda: not window.motion.active, timeout=10)
        last = window.instrument_state.snapshot().simulated_track.last
        self.assertEqual(last.position_steps, cm_to_steps(window.holder_track_positions_cm()[2], geometry))
        self.assertEqual(last.max_speed_steps_s, 6000)  # Fast: 6000 steps/s, as the Motor page
        # The next move starts where the last one ended.
        self.assertTrue(window.move_tray_to(TrayTarget.for_station(StationKind.LOAD_UNLOAD), "Normal"))
        pump_until(lambda: window.instrument_state.snapshot().simulated_track.last.moving or not window.motion.active)
        pump_until(lambda: not window.motion.active, timeout=10)
        target = cm_to_steps(geometry.station(StationKind.LOAD_UNLOAD).position_cm, geometry)
        self.assertEqual(window.instrument_state.snapshot().simulated_track.last.position_steps, target)
        self.assertTrue(window.move_tray_to(TrayTarget.home(), "Slow"))
        pump_until(lambda: not window.motion.active, timeout=10)
        self.assertEqual(window.instrument_state.snapshot().simulated_track.last.position_steps, 0)

    def test_holder_track_positions_follow_geometry(self):
        window = self.make_window()
        geometry = window.config.track_geometry
        positions = window.holder_track_positions_cm()
        self.assertEqual(len(positions), geometry.holder_count)
        spacing = {round(abs(b - a), 6) for a, b in zip(positions, positions[1:])}
        self.assertEqual(spacing, {geometry.holder_spacing_cm})

    def test_set_tray_geometry_persists_and_updates_the_twin(self):
        window = self.make_window()
        updated = window.config.track_geometry.with_holders(6.5, 9.5, 6)
        self.assertTrue(window.set_tray_geometry(updated))
        self.assertEqual(window.config.track_geometry, updated)
        self.assertEqual(window.instrument_state.snapshot().geometry, updated)
        saved = load_application_config(window.config_path)
        self.assertEqual(saved.track_geometry.holder_offset_cm, 6.5)
        self.assertEqual(saved.track_geometry.holder_count, 6)
        self.assertEqual(json.loads(window.config_path.read_text())["track_geometry"]["holder_spacing_cm"], 9.5)
        self.assertEqual(len(window.holder_track_positions_cm()), 6)
        window.home_track()
        self.assertFalse(window.set_tray_geometry(updated.with_holders(5.0, 10.0, 8)))
        self.assertEqual(window.config.track_geometry, updated)


if __name__ == "__main__":
    unittest.main()
