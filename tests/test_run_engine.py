"""Lifecycle regressions for worker teardown, pause recipes, and DAQ positions."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import time
import unittest
from PySide6.QtWidgets import QApplication
from long_core_gui.domain import Action, ActionOpcode, Axis, DAQType, MoveTarget
from long_core_gui.domain.twin import Provenance, StationKind, cm_to_steps
from long_core_gui.services.run_engine import RunEngine
from long_core_gui.services.twin_feed import InstrumentStateStore

APP = QApplication.instance() or QApplication([])


def pump_until(predicate, timeout=4):
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        APP.processEvents()
        time.sleep(.005)
    APP.processEvents()
    if not predicate():
        raise AssertionError("Qt worker timed out")


class RunEngineTests(unittest.TestCase):
    def setUp(self):
        self.engine = RunEngine()
        self.records = []
        self.actions = []
        self.finishes = []
        self.engine.measurement_ready.connect(self.records.append)
        self.engine.action_started.connect(lambda i, n, a: self.actions.append(a))
        self.engine.finished.connect(self.finishes.append)

    def tearDown(self):
        if self.engine.active:
            self.engine.abort()
            pump_until(lambda: not self.engine.active)

    def test_discrete_positions_and_repeated_readings(self):
        daq = Action(ActionOpcode.SQUID_DAQ, sample_id="core1", daq_type=DAQType.SAMPLE,
                     parameters={"mode": "Discrete", "positions_mm": [0, 10], "readings_per_position": 2})
        self.engine.start((daq, Action(ActionOpcode.DONE)))
        pump_until(lambda: not self.engine.active)
        self.assertEqual(self.finishes, ["Completed"])
        self.assertEqual([r["position_mm"] for r in self.records], [0, 0, 10, 10])
        self.assertEqual([r["reading"] for r in self.records], [1, 2, 1, 2])
        self.assertTrue(all(r["run_id"] == self.engine.run_id for r in self.records))

    def test_continuous_counts(self):
        daq = Action(ActionOpcode.MS_DAQ, daq_type=DAQType.SAMPLE,
                     parameters={"mode": "Continuous", "sample_samples": 3})
        self.engine.start((daq,))
        pump_until(lambda: not self.engine.active)
        self.assertEqual(len(self.records), 3)

    def test_abort_while_paused_never_executes_next_action(self):
        pause = Action(ActionOpcode.PAUSE, value=5)
        self.engine.start((pause, Action(ActionOpcode.DONE)))
        pump_until(lambda: len(self.actions) == 1)
        self.engine.pause()
        self.engine.abort()
        self.assertTrue(self.engine.active)
        with self.assertRaises(RuntimeError): self.engine.start((Action(ActionOpcode.DONE),))
        pump_until(lambda: not self.engine.active)
        self.assertEqual(self.finishes, ["Aborted"])
        self.assertEqual(len(self.actions), 1)

    def test_pause_recipe_observes_duration(self):
        start = time.monotonic()
        self.engine.start((Action(ActionOpcode.PAUSE, value=.2),))
        pump_until(lambda: not self.engine.active)
        self.assertGreaterEqual(time.monotonic()-start, .19)

    def test_can_restart_after_thread_cleanup(self):
        for _ in range(3):
            self.engine.start((Action(ActionOpcode.DONE),))
            pump_until(lambda: not self.engine.active)
        self.assertEqual(self.finishes, ["Completed"]*3)


class TwinRunTests(unittest.TestCase):
    def setUp(self):
        self.store = InstrumentStateStore()
        self.snapshots = []
        self.store.subscribe(self.snapshots.append)
        self.engine = RunEngine(state_store=self.store, simulation_speed=1000)

    def tearDown(self):
        if self.engine.active:
            self.engine.abort()
            pump_until(lambda: not self.engine.active)

    def test_load_and_xy_degauss_phases(self):
        self.engine.start((
            Action(ActionOpcode.MOVE, sample_id="core", move_target=MoveTarget.LOAD),
            Action(ActionOpcode.DG, sample_id="core", axis=Axis.XY, value=20),
            Action(ActionOpcode.DONE),
        ))
        pump_until(lambda: not self.engine.active)
        self.assertEqual(self.engine.state, "Completed")
        geometry = self.store.snapshot().geometry
        target = cm_to_steps(geometry.station(StationKind.LOAD_UNLOAD).position_cm, geometry)
        load_samples = [s.track.last for s in self.snapshots if s.queue.action_index == 1 and s.track.last]
        self.assertTrue(any(sample.moving and sample.target_steps == target for sample in load_samples))
        self.assertTrue(all(sample.time_scale == 1000 for sample in load_samples))
        self.assertTrue(any(sample.position_steps == target and not sample.moving for sample in load_samples))
        phases = []
        for snapshot in self.snapshots:
            coil = snapshot.coils.get("AF")
            if coil and coil.axis and coil.status in ("Ramp Up", "Tracking", "Ramp Down", "Zero"):
                self.assertEqual(coil.provenance, Provenance.SIMULATED)
                self.assertFalse(coil.unit_verified)
                phase = (coil.axis, coil.status)
                if not phases or phase != phases[-1]:
                    phases.append(phase)
        self.assertEqual(phases, [
            (axis, status) for axis in ("X", "Y") for status in ("Ramp Up", "Tracking", "Ramp Down", "Zero")
        ])
        moves = [s.queue.action_name for s in self.snapshots if s.queue.action_name.startswith("MOVE TO STAGE")]
        self.assertEqual(moves[0], "MOVE TO STAGE 2")

    def test_combined_arm_bias_overlaps_only_final_af_pass(self):
        arm = Action(ActionOpcode.ARM, sample_id="core", axis=Axis.TRANSVERSE, value=12)
        actions = (Action(ActionOpcode.DG, sample_id="core", axis=Axis.XYZ, value=20), arm)
        started = []
        self.engine.action_started.connect(lambda _index, _total, action: started.append(action))
        self.engine.start(actions)
        pump_until(lambda: not self.engine.active)
        self.assertEqual(self.engine.state, "Completed")
        self.assertEqual(started, list(actions))
        self.assert_arm_overlap("Trans. ON", "Z", 12)
        self.assertTrue(any(s.coils.get("AF") and s.coils.get("ARM")
                            and s.coils["AF"].status == "Ramp Up" and s.coils["AF"].axis == "X"
                            and s.coils["ARM"].status == "Stand By" for s in self.snapshots))

    def test_standalone_arm_bias_also_overlaps_af_pass(self):
        self.engine.start((Action(ActionOpcode.ARM, axis=Axis.AXIAL, value=8),))
        pump_until(lambda: not self.engine.active)
        self.assertEqual(self.engine.state, "Completed")
        self.assert_arm_overlap("Axial ON", "Z", 8)
        self.assertTrue(any(s.coils.get("AF") and s.coils["AF"].status == "Ramp Up"
                            and s.coils["AF"].amplitude is None for s in self.snapshots))

    def assert_arm_overlap(self, status, af_axis, amplitude):
        energized = [s for s in self.snapshots if s.coils.get("ARM") and s.coils["ARM"].status == status]
        self.assertTrue(energized)
        self.assertTrue(all(s.coils["ARM"].amplitude == amplitude for s in energized))
        phases = list(dict.fromkeys(s.coils["AF"].status for s in energized))
        self.assertEqual(phases, ["Stand By", "Ramp Up", "Tracking", "Ramp Down", "Zero"])
        self.assertEqual({s.coils["AF"].axis for s in energized}, {af_axis})
        self.assertEqual(self.store.snapshot().coils["ARM"].status, "Stand By")
        self.assertEqual(self.store.snapshot().coils["AF"].status, "Zero")

    def test_discrete_daq_reports_cm_and_keeps_measurement_records(self):
        records = []
        self.engine.measurement_ready.connect(records.append)
        self.engine.start((Action(
            ActionOpcode.SQUID_DAQ, sample_id="core", daq_type=DAQType.SAMPLE,
            parameters={"mode": "Discrete", "positions_mm": [0, 20], "readings_per_position": 2},
        ),))
        pump_until(lambda: not self.engine.active)
        self.assertEqual([row["position_mm"] for row in records], [0, 0, 20, 20])
        points = [s for s in self.snapshots if s.squid.status == "DAQ On" and s.squid.x.value is not None]
        self.assertEqual({s.squid.position_cm for s in points}, {0, 2})
        self.assertEqual(max(s.queue.daq_index for s in points), 4)
        self.assertEqual(self.store.snapshot().squid.status, "Stand By")

    def test_abort_interrupts_a_paused_simulated_move(self):
        self.engine = RunEngine(state_store=self.store, simulation_speed=1)
        self.engine.start((Action(ActionOpcode.MOVE, move_target=MoveTarget.MEASURE),))
        pump_until(lambda: self.store.snapshot().track.last is not None
                   and self.store.snapshot().track.last.moving)
        self.engine.pause()
        pump_until(lambda: not self.store.snapshot().track.last.moving, timeout=1)
        self.assertEqual(self.store.snapshot().queue.run_state, "Paused")
        self.engine.abort()
        pump_until(lambda: not self.engine.active, timeout=1)
        state = self.store.snapshot()
        self.assertEqual(state.queue.run_state, "Aborted")
        self.assertEqual(state.track.last.event, "stopped")
        self.assertFalse(state.track.last.moving)
        self.assertIsNone(state.track.last.target_steps)

    def test_abort_interrupts_a_simulated_move_in_progress(self):
        self.engine = RunEngine(state_store=self.store, simulation_speed=1)
        self.engine.start((Action(ActionOpcode.MOVE, move_target=MoveTarget.MEASURE),))
        pump_until(lambda: self.store.snapshot().track.last is not None
                   and self.store.snapshot().track.last.moving)
        target = self.store.snapshot().track.last.target_steps
        self.engine.abort()
        pump_until(lambda: not self.engine.active, timeout=1)
        track = self.store.snapshot().track.last
        self.assertEqual(self.engine.state, "Aborted")
        self.assertEqual(track.event, "stopped")
        self.assertFalse(track.moving)
        self.assertLess(track.position_steps, target)
