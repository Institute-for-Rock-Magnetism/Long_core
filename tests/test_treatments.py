"""Inline AF/ARM treatment driver: plans, consent, fake controllers only (no real port)."""

from __future__ import annotations

from collections import deque
from dataclasses import replace
import unittest

from long_core_gui.domain.actions import Action
from long_core_gui.domain.models import ActionOpcode, Axis, TreatmentType
from long_core_gui.domain.twin import StationKind
from long_core_gui.infrastructure.config import SerialProfile, Subsystem
from long_core_gui.infrastructure.serial_transport import SimulatedSerialTransport
from long_core_gui.services.treatments import (
    ArmCalibration,
    CoilCalibration,
    CoilStep,
    DegausserSettings,
    MoveStep,
    SerialTreatmentDriver,
    TreatmentAborted,
    TreatmentAuthorization,
    TreatmentCalibration,
    TreatmentDenied,
    TreatmentDriver,
    TreatmentError,
    TreatmentPlanRefused,
    parse_degausser_status,
    treatment_actions_at,
)

S1, S2 = StationKind.DEGAUSS_STAGE_1, StationKind.DEGAUSS_STAGE_2


class FakeDegausser(SimulatedSerialTransport):
    """Test-only 2G degausser speaking the inferred DSS layout ``C<n> A<nnnn> <T|Z|R>``."""

    def __init__(self, port: str = "COM5", *, polls_to_settle: int = 2, never_track: bool = False,
                 ignore_amplitude: bool = False, silent: bool = False):
        super().__init__(SerialProfile(port=port, subsystem=Subsystem.DG))
        self.coil = 0
        self.amplitude = 0
        self.state = "Z"
        self._polls = 0
        self.polls_to_settle = polls_to_settle
        self.never_track = never_track
        self.ignore_amplitude = ignore_amplitude
        self.silent = silent
        self._pending: deque[str] = deque()
        self.commands: list[str] = []

    def write(self, command, *, authorization=None):
        count = super().write(command, authorization=authorization)
        self.commands.append(command)
        reply = ""
        if command.startswith("DCC"):
            self.coil = int(command[3:])
        elif command.startswith("DCA") and not self.ignore_amplitude:
            self.amplitude = int(command[3:])
        elif command == "DERU":
            self.state, self._polls = "U", 0
        elif command == "DERD":
            self.state, self._polls = "D", 0
        elif command == "DSS":
            self._polls += 1
            if self.state == "U" and not self.never_track and self._polls >= self.polls_to_settle:
                self.state = "T"
            elif self.state == "D" and self._polls >= self.polls_to_settle:
                self.state = "Z"
            shown = {"U": "R", "D": "R"}.get(self.state, self.state)
            reply = f"C{self.coil} A{self.amplitude:04d} {shown}"
        if not self.silent:
            self._pending.append(reply)
        return count

    def read_until(self):
        return self._pending.popleft() if self._pending else ""


class FakeArm(SimulatedSerialTransport):
    """Test-only ARM 615: replies to ARMSS with ON/OFF, or ``Man`` in manual mode."""

    def __init__(self, port: str = "COM6", *, manual: bool = False):
        super().__init__(SerialProfile(port=port, subsystem=Subsystem.ARM))
        self.manual = manual
        self.field = 0
        self.axis = ""
        self.commands: list[str] = []
        self._pending: deque[str] = deque()

    def write(self, command, *, authorization=None):
        count = super().write(command, authorization=authorization)
        self.commands.append(command)
        reply = ""
        if command in ("ARMCAA", "ARMCAT"):
            self.axis = command[-1]
        elif command.startswith("ARMCF"):
            self.field = int(command[5:])
        elif command == "ARMSS":
            reply = "Man" if self.manual else ("ON" if self.field else "OFF")
        self._pending.append(reply)
        return count

    def read_until(self):
        return self._pending.popleft() if self._pending else ""


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def dg_action(treatment: TreatmentType, axis: Axis, mt: float = 40.0, **parameters) -> Action:
    return Action(ActionOpcode.DG, sample_id="S1", purpose=treatment.value, axis=axis, value=mt,
                  parameters={"treatment_type": treatment.value, **parameters})


def arm_action(treatment: TreatmentType, axis: Axis, bias_g: float | None = 1.0, mt: float = 40.0) -> Action:
    parameters = {"treatment_type": treatment.value}
    if bias_g is not None:
        parameters["bias_field"] = bias_g
    return Action(ActionOpcode.ARM, sample_id="S1", purpose=treatment.value, axis=axis, value=mt,
                  parameters=parameters)


COMMISSIONED = TreatmentCalibration(
    CoilCalibration(commissioned=True),
    DegausserSettings(status_format_commissioned=True, character_pacing_commissioned=True),
    ArmCalibration(commissioned=True),
)


def labels(plan):
    return [step.label for step in plan.steps]


class Harness:
    def __init__(self, calibration=None, *, dg=None, arm=None, hardware=None):
        self.dg = dg if dg is not None else FakeDegausser()
        self.arm = arm if arm is not None else FakeArm()
        self.dg.open()
        self.arm.open()
        self.clock = FakeClock()
        self.driver = SerialTreatmentDriver(
            {Subsystem.DG: self.dg, Subsystem.ARM: self.arm}, calibration, hardware=hardware,
            clock=self.clock, sleep=self.clock.sleep,
        )
        self.moves: list[MoveStep] = []

    def move(self, step: MoveStep) -> None:
        self.moves.append(step)
        self.clock.now += 5.0

    def confirm(self, plan):
        return TreatmentAuthorization.from_operator_confirmation(
            plan, self.driver.transports, confirmed_digest=plan.digest, operator="operator",
            clock=self.clock,
        )


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.driver = Harness().driver

    def test_xyz_plan_alternates_stages_with_field_up_moves(self):
        plan = self.driver.plan(dg_action(TreatmentType.DEGAUSS_XYZ, Axis.XYZ, 40.0))
        self.assertEqual(plan.axis_order, ("X", "Y", "Z"))
        self.assertEqual(plan.amplitudes, (("X", 1797), ("Y", 1886), ("Z", 632)))
        self.assertEqual(plan.start_station, S1)
        per_pass = ["DG RAMP UP", "DG TRACKING?", "MOVE TO STAGE {}", "DG RAMP DOWN", "DG ZERO?"]
        expected = ["MOVE TO STAGE 1"]
        for axis, stage in (("X", 2), ("Y", 1), ("Z", 2)):
            expected += [f"DG SET AXIS {axis}"] + [s.format(stage) for s in per_pass]
        self.assertEqual(labels(plan), expected)
        moves = plan.moves
        self.assertEqual([m.station for m in moves], [S1, S2, S1, S2])
        self.assertEqual([m.field_up for m in moves], [False, True, True, True])
        self.assertEqual({m.velocity_field for m in moves}, {"degauss_velocity_cm_s"})
        self.assertEqual(moves[1].field_up_limit_s, 30.0)
        self.assertEqual(
            [f.command for f in plan.frames],
            ["DCC1", "DCA1797", "DERU", "DERD", "DCC2", "DCA1886", "DERU", "DERD",
             "DCC3", "DCA0632", "DERU", "DERD"],
        )
        self.assertEqual({f.subsystem for f in plan.frames}, {Subsystem.DG})
        self.assertEqual([f.command for f in plan.query_frames], ["DSS"])
        self.assertEqual([f.command for f in plan.safe_frames], ["DERD", "DSS"])
        text = plan.describe()
        for needle in ("DG DCA1797", "DG DERU", "FIELD ON during move", "40 mT", "UNCOMMISSIONED",
                       "INFERRED formula", plan.digest[:12]):
            self.assertIn(needle, text)

    def test_xy_starts_at_stage_two_and_z_is_one_pass(self):
        xy = self.driver.plan(dg_action(TreatmentType.DEGAUSS_XY, Axis.XY, 30.0))
        self.assertEqual(xy.start_station, S2)
        self.assertEqual([m.station for m in xy.moves], [S2, S1, S2])
        self.assertEqual(xy.axis_order, ("X", "Y"))
        z = self.driver.plan(dg_action(TreatmentType.DEGAUSS_Z, Axis.Z, 100.0))
        self.assertEqual([m.station for m in z.moves], [S1, S2])
        self.assertEqual(z.amplitudes, (("Z", 1579),))
        self.assertEqual(labels(z), ["MOVE TO STAGE 1", "DG SET AXIS Z", "DG RAMP UP", "DG TRACKING?",
                                     "MOVE TO STAGE 2", "DG RAMP DOWN", "DG ZERO?"])

    def test_field_above_the_thumbwheel_maximum_is_refused(self):
        with self.assertRaisesRegex(TreatmentPlanRefused, "thumbwheel maximum"):
            self.driver.plan(dg_action(TreatmentType.DEGAUSS_XYZ, Axis.XYZ, 50.0))
        for bad in (0.0, -5.0):
            with self.assertRaises(TreatmentPlanRefused):
                self.driver.plan(dg_action(TreatmentType.DEGAUSS_Z, Axis.Z, bad))

    def test_degauss_with_arm_axial_biases_only_the_last_pass(self):
        actions = [dg_action(TreatmentType.DEGAUSS_ARM_AXIAL, Axis.XYZ, 40.0),
                   arm_action(TreatmentType.DEGAUSS_ARM_AXIAL, Axis.AXIAL, 1.0)]
        group = treatment_actions_at(actions, 0)
        self.assertEqual(len(group), 2)
        plan = self.driver.plan(*group)
        names = labels(plan)
        last_up = len(names) - 1 - names[::-1].index("DG RAMP UP")
        self.assertEqual(names[last_up - 2:last_up], ["ARM SET AXIS", "ARM ON"])
        self.assertEqual(names.count("ARM ON"), 1)
        self.assertEqual(names[-2:], ["DG ZERO?", "ARM OFF"])
        arm_frames = [f.command for f in plan.frames if f.subsystem is Subsystem.ARM]
        self.assertEqual(arm_frames, ["ARMCAA", "ARMCF0100", "ARMCF0000"])
        self.assertFalse(next(f for f in plan.frames if f.command == "ARMCF0100").confirmed)
        self.assertEqual([f.command for f in plan.query_frames], ["DSS", "ARMSS"])
        self.assertNotIn("ARMCF0000", [f.command for f in plan.safe_frames])
        self.assertIn("ARM Manual Off", plan.describe())
        self.assertEqual(plan.bias_axis, "Axial")
        commissioned = Harness(COMMISSIONED).driver.plan(*group)
        self.assertIn("ARMCF0000", [f.command for f in commissioned.safe_frames])

    def test_combined_treatment_needs_the_arm_action_and_its_bias(self):
        dg = dg_action(TreatmentType.DEGAUSS_ARM_TRANSVERSE, Axis.XYZ)
        with self.assertRaisesRegex(TreatmentPlanRefused, "needs its ARM action"):
            self.driver.plan(dg)
        with self.assertRaisesRegex(TreatmentPlanRefused, "bias_field"):
            self.driver.plan(dg, arm_action(TreatmentType.DEGAUSS_ARM_TRANSVERSE, Axis.TRANSVERSE, None))
        with self.assertRaisesRegex(TreatmentPlanRefused, "from its DG action"):
            self.driver.plan(arm_action(TreatmentType.DEGAUSS_ARM_TRANSVERSE, Axis.TRANSVERSE))

    def test_stand_alone_arm_transverse(self):
        plan = self.driver.plan(arm_action(TreatmentType.ARM_TRANSVERSE, Axis.TRANSVERSE, 0.5))
        self.assertEqual(labels(plan), ["MOVE TO STAGE 1", "ARM SET AXIS", "ARM ON", "MOVE TO STAGE 2", "ARM OFF"])
        self.assertEqual([f.command for f in plan.frames], ["ARMCAT", "ARMCF0050", "ARMCF0000"])
        self.assertEqual([(m.station, m.field_up) for m in plan.moves], [(S1, False), (S2, True)])
        self.assertEqual(plan.subsystems, frozenset({Subsystem.ARM}))

    def test_randomized_axis_order_is_fixed_in_the_plan(self):
        action = dg_action(TreatmentType.DEGAUSS_XYZ, Axis.XYZ, 40.0, randomize_dg_axis=True, axis_seed=7)
        first, second = self.driver.plan(action), self.driver.plan(action)
        self.assertEqual(first.axis_order, second.axis_order)
        self.assertEqual(sorted(first.axis_order), ["X", "Y", "Z"])
        self.assertEqual(first.digest, second.digest)
        orders = {self.driver.plan(replace(action, parameters={**action.parameters, "axis_seed": s})).axis_order
                  for s in range(20)}
        self.assertGreater(len(orders), 1)

    def test_non_treatment_actions_are_refused(self):
        with self.assertRaises(TreatmentPlanRefused):
            self.driver.plan(Action(ActionOpcode.IRM, value=10.0, parameters={"treatment_type": "IRM"}))

    def test_hardware_refuses_uncommissioned_values(self):
        h = Harness(hardware=True)
        with self.assertRaises(TreatmentPlanRefused) as caught:
            h.driver.plan(dg_action(TreatmentType.DEGAUSS_Z, Axis.Z, 40.0))
        for needle in ("coil constant", "DSS reply layout", "character delay"):
            self.assertIn(needle, str(caught.exception))
        partly = replace(COMMISSIONED, arm=ArmCalibration())
        h2 = Harness(partly, hardware=True)
        self.assertTrue(h2.driver.plan(dg_action(TreatmentType.DEGAUSS_Z, Axis.Z, 40.0)).hardware)
        with self.assertRaisesRegex(TreatmentPlanRefused, "ARM field frame"):
            h2.driver.plan(arm_action(TreatmentType.ARM_AXIAL, Axis.AXIAL))

    def test_status_parser(self):
        status = parse_degausser_status("C2 A0123 T\r")
        self.assertEqual((status.coil, status.amplitude, status.state), (2, 123, "tracking"))
        self.assertEqual(parse_degausser_status("C1 A0000 Z").state, "zero")
        self.assertEqual(parse_degausser_status("").state, "unknown")


class AuthorizationTests(unittest.TestCase):
    def setUp(self):
        self.h = Harness()
        self.plan = self.h.driver.plan(dg_action(TreatmentType.DEGAUSS_Z, Axis.Z, 40.0))

    def test_driver_satisfies_protocol(self):
        self.assertIsInstance(self.h.driver, TreatmentDriver)

    def test_run_without_authorization_sends_nothing(self):
        for bad in (None, object()):
            with self.assertRaises(TreatmentDenied):
                self.h.driver.run(self.plan, bad, move_tray=self.h.move)
        self.assertEqual(self.h.dg.writes, ())
        self.assertEqual(self.h.moves, [])

    def test_authorization_only_from_a_matching_confirmation(self):
        with self.assertRaises(TreatmentDenied):
            TreatmentAuthorization(object(), self.plan, "op", {}, 0.0)
        with self.assertRaises(TreatmentDenied):
            TreatmentAuthorization.from_operator_confirmation(
                self.plan, self.h.driver.transports, confirmed_digest="0" * 64, operator="op")
        with self.assertRaises(TreatmentDenied):
            TreatmentAuthorization.from_operator_confirmation(
                self.plan, self.h.driver.transports, confirmed_digest=self.plan.digest, operator=" ")

    def test_single_use(self):
        auth = self.h.confirm(self.plan)
        self.h.driver.run(self.plan, auth, move_tray=self.h.move)
        sent = len(self.h.dg.writes)
        with self.assertRaisesRegex(TreatmentDenied, "already used"):
            self.h.driver.run(self.plan, auth, move_tray=self.h.move)
        self.assertEqual(len(self.h.dg.writes), sent)

    def test_consent_for_one_plan_does_not_cover_another(self):
        auth = self.h.confirm(self.plan)
        other = self.h.driver.plan(dg_action(TreatmentType.DEGAUSS_Z, Axis.Z, 60.0))
        with self.assertRaisesRegex(TreatmentDenied, "different plan"):
            self.h.driver.run(other, auth, move_tray=self.h.move)
        self.assertEqual(self.h.dg.writes, ())

    def test_reopened_port_or_expired_consent_is_refused(self):
        auth = self.h.confirm(self.plan)
        self.h.dg.close()
        self.h.dg.open()
        with self.assertRaisesRegex(TreatmentDenied, "port changed"):
            self.h.driver.run(self.plan, auth, move_tray=self.h.move)
        auth = self.h.confirm(self.plan)
        self.h.clock.now += 301
        with self.assertRaisesRegex(TreatmentDenied, "expired"):
            self.h.driver.run(self.plan, auth, move_tray=self.h.move)
        self.assertEqual(self.h.dg.writes, ())

    def test_track_port_and_missing_arm_port_are_refused(self):
        h = Harness(dg=FakeDegausser(port="COM4"))
        plan = h.driver.plan(dg_action(TreatmentType.DEGAUSS_Z, Axis.Z, 40.0))
        with self.assertRaisesRegex(TreatmentDenied, "TRACK"):
            h.confirm(plan)
        dg = FakeDegausser()
        dg.open()
        driver = SerialTreatmentDriver({Subsystem.DG: dg})
        arm_plan = driver.plan(arm_action(TreatmentType.ARM_AXIAL, Axis.AXIAL))
        with self.assertRaisesRegex(TreatmentDenied, "no ARM transport"):
            TreatmentAuthorization.from_operator_confirmation(
                arm_plan, driver.transports, confirmed_digest=arm_plan.digest, operator="op")

    def test_simulation_plan_cannot_run_on_hardware(self):
        auth = self.h.confirm(self.plan)
        hardware = SerialTreatmentDriver(self.h.driver.transports, COMMISSIONED, hardware=True)
        with self.assertRaisesRegex(TreatmentDenied, "different mode"):
            hardware.run(self.plan, auth, move_tray=self.h.move)
        self.assertEqual(self.h.dg.writes, ())


class RunTests(unittest.TestCase):
    def test_xyz_run_interleaves_frames_and_moves(self):
        h = Harness()
        plan = h.driver.plan(dg_action(TreatmentType.DEGAUSS_XYZ, Axis.XYZ, 40.0))
        result = h.driver.run(plan, h.confirm(plan), move_tray=h.move)
        self.assertEqual(result.completed_steps, len(plan.steps))
        self.assertEqual([m.station for m in h.moves], [S1, S2, S1, S2])
        no_polls = [c for c in h.dg.commands if c != "DSS"]
        self.assertEqual(no_polls, [f.command for f in plan.frames])
        self.assertEqual(h.dg.writes[0], b"DCC1\r")
        self.assertEqual(h.dg.state, "Z")
        self.assertEqual(result.operator, "operator")

    def test_degauss_with_arm_runs_bias_through_the_last_pass(self):
        h = Harness()
        actions = [dg_action(TreatmentType.DEGAUSS_ARM_AXIAL, Axis.XYZ, 40.0),
                   arm_action(TreatmentType.DEGAUSS_ARM_AXIAL, Axis.AXIAL, 2.0)]
        plan = h.driver.plan(*treatment_actions_at(actions, 0))
        h.driver.run(plan, h.confirm(plan), move_tray=h.move)
        self.assertEqual(h.arm.commands, ["ARMCAA", "ARMCF0200", "ARMSS", "ARMCF0000", "ARMSS"])
        self.assertEqual(h.arm.field, 0)

    def test_tracking_timeout_raises_6406_and_ramps_down(self):
        h = Harness(dg=FakeDegausser(never_track=True))
        plan = h.driver.plan(dg_action(TreatmentType.DEGAUSS_Z, Axis.Z, 40.0))
        with self.assertRaises(TreatmentError) as caught:
            h.driver.run(plan, h.confirm(plan), move_tray=h.move)
        self.assertEqual(caught.exception.code, 6406)
        self.assertEqual(h.dg.commands[-2:], ["DERD", "DSS"])
        self.assertEqual([f.command for f in caught.exception.safe_state.sent], ["DERD", "DSS"])
        self.assertEqual([m.field_up for m in h.moves], [False])  # never moved with the field up

    def test_operator_continue_on_timeout_carries_on(self):
        h = Harness(dg=FakeDegausser(never_track=True))
        plan = h.driver.plan(dg_action(TreatmentType.DEGAUSS_Z, Axis.Z, 40.0))
        seen = []
        h.driver.run(plan, h.confirm(plan), move_tray=h.move,
                     on_wait_timeout=lambda w: seen.append(w) or True)
        self.assertEqual(seen[0].target, "tracking")
        self.assertIn("TRACK indicator", seen[0].message)
        self.assertEqual(len(h.moves), 2)

    def test_failed_field_up_move_ramps_down(self):
        h = Harness()
        plan = h.driver.plan(dg_action(TreatmentType.DEGAUSS_XY, Axis.XY, 30.0))

        def move(step):
            h.move(step)
            if step.field_up:
                raise RuntimeError("operator STOP")

        with self.assertRaises(TreatmentAborted) as caught:
            h.driver.run(plan, h.confirm(plan), move_tray=move)
        self.assertEqual(h.dg.commands[-2:], ["DERD", "DSS"])
        self.assertTrue(caught.exception.safe_state.degausser_responded)

    def test_should_abort_stops_and_ramps_down(self):
        h = Harness()
        plan = h.driver.plan(dg_action(TreatmentType.DEGAUSS_Z, Axis.Z, 40.0))
        calls = iter([False, False, False, True])
        with self.assertRaises(TreatmentAborted):
            h.driver.run(plan, h.confirm(plan), move_tray=h.move, should_abort=lambda: next(calls, True))
        self.assertIn("DERD", h.dg.commands)

    def test_field_up_too_long_is_6411(self):
        h = Harness()
        plan = h.driver.plan(dg_action(TreatmentType.DEGAUSS_Z, Axis.Z, 40.0))

        def slow(step):
            h.moves.append(step)
            self.assertEqual(h.driver.field_up_since is not None, step.field_up)
            h.clock.now += 31.0 if step.field_up else 1.0

        with self.assertRaises(TreatmentError) as caught:
            h.driver.run(plan, h.confirm(plan), move_tray=slow)
        self.assertEqual(caught.exception.code, 6411)
        self.assertEqual(h.dg.commands[-2:], ["DERD", "DSS"])

    def test_axis_amplitude_verify_retries_once_then_6404(self):
        h = Harness(dg=FakeDegausser(ignore_amplitude=True))
        plan = h.driver.plan(dg_action(TreatmentType.DEGAUSS_Z, Axis.Z, 40.0))
        with self.assertRaises(TreatmentError) as caught:
            h.driver.run(plan, h.confirm(plan), move_tray=h.move)
        self.assertEqual(caught.exception.code, 6404)
        self.assertEqual(h.dg.commands.count("DCA0632"), 2)
        self.assertNotIn("DERU", h.dg.commands)

    def test_arm_manual_mode_is_6302(self):
        h = Harness(arm=FakeArm(manual=True))
        plan = h.driver.plan(arm_action(TreatmentType.ARM_AXIAL, Axis.AXIAL))
        with self.assertRaises(TreatmentError) as caught:
            h.driver.run(plan, h.confirm(plan), move_tray=h.move)
        self.assertEqual(caught.exception.code, 6302)


class SafeStateTests(unittest.TestCase):
    def test_safe_state_ramps_down_and_asks_for_manual_arm_off(self):
        h = Harness()
        report = h.driver.safe_state()
        self.assertEqual(h.dg.commands, ["DERD", "DSS"])
        self.assertEqual(h.arm.commands, [])
        self.assertTrue(report.degausser_responded)
        self.assertEqual(len(report.manual_actions), 1)
        self.assertIn("0 Gauss", report.manual_actions[0])

    def test_safe_state_with_commissioned_arm_turns_the_bias_off(self):
        h = Harness(COMMISSIONED)
        report = h.driver.safe_state()
        self.assertEqual(h.arm.commands, ["ARMCF0000"])
        self.assertEqual(report.manual_actions, ())

    def test_silent_degausser_gets_the_labview_manual_instructions(self):
        h = Harness(dg=FakeDegausser(silent=True))
        report = h.driver.safe_state()
        self.assertFalse(report.degausser_responded)
        self.assertIn("CREST AUDIO", report.manual_actions[0])

    def test_safe_state_never_writes_to_the_track_port(self):
        h = Harness(dg=FakeDegausser(port="COM4"))
        report = h.driver.safe_state()
        self.assertEqual(h.dg.writes, ())
        self.assertTrue(report.errors)


if __name__ == "__main__":
    unittest.main()
