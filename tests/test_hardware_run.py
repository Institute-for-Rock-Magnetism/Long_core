"""Hardware run executor tests. Every transport is an in-memory fake; no COM port is opened."""

from datetime import datetime, timezone
from itertools import count
from statistics import mean, stdev

import pytest

from long_core_gui.domain.actions import Action
from long_core_gui.domain.measurement import READING_KEYS
from long_core_gui.domain.models import ActionOpcode, Axis, DAQType, MoveTarget, TreatmentType
from long_core_gui.domain.track_setup import HARDWARE_FIELDS
from long_core_gui.domain.twin import Station, StationKind, TrackGeometry, cm_to_steps
from long_core_gui.infrastructure.config import InstrumentConfig, Subsystem
from long_core_gui.infrastructure.protocols import SampleHandlerCommands as Cmd, encode_smc25_position
from long_core_gui.infrastructure.serial_transport import (
    OperatorRunConfirmation, RunAuthorization, RunMotionPlan, RunTarget, SimulatedSerialTransport,
    TrackCommandDenied,
)
from long_core_gui.infrastructure.simulated_smc25 import SimulatedSmc25
from long_core_gui.services.hardware_run import (
    FEEDBACK_PULSE, METER_SETTLE_S, HardwareRunExecutor, PauseResume, RunPlanError, SquidRunCalibration,
    TreatmentConsent, TreatmentDriver, prepare_hardware_run,
)
from long_core_gui.services.track import TrackController, TrackProfile
from long_core_gui.services.treatments import SerialTreatmentDriver, TreatmentCalibration, TreatmentPlan
from treatment_fakes import COMMISSIONED, FakeArm, FakeClock, FakeDegausser

STATIONS = {
    StationKind.LOAD_UNLOAD: 5.0, StationKind.BACKGROUND_1: 20.0, StationKind.DEGAUSS_STAGE_1: 40.0,
    StationKind.AF_COIL: 50.0, StationKind.DEGAUSS_STAGE_2: 60.0, StationKind.SQUID: 100.0,
    StationKind.BACKGROUND_2: 140.0, StationKind.MS: 150.0, StationKind.IRM_STAGE: 160.0,
    StationKind.IRM_COIL: 165.0,
}
GEOMETRY = TrackGeometry(
    track_length_cm=170.0, steps_per_cm=100.0, home_offset_cm=2.0, tray_offset_cm=0.0,
    stations=tuple(Station(kind.value, kind, cm, True) for kind, cm in STATIONS.items()),
    sensor_velocity_cm_s=5.0, degauss_velocity_cm_s=5.0, background_velocity_cm_s=5.0,
    load_unload_velocity_cm_s=10.0, calibrated=frozenset(HARDWARE_FIELDS) | set(TrackGeometry.HOLDERS),
)
CAL = SquidRunCalibration(2.0, 3.0, 4.0)
SQUID_REF = STATIONS[StationKind.SQUID]


@pytest.fixture(autouse=True)
def fast_motor(monkeypatch):
    # The simulated SMC25 moves M steps per simulated second; each clock read is one second.
    ticks = count()
    monkeypatch.setattr("long_core_gui.infrastructure.simulated_smc25.monotonic", lambda: float(next(ticks)))


class LoggingSmc25(SimulatedSmc25):
    log: list
    hook = None  # called once with the motion target after a poll while moving

    def write(self, command, *, authorization=None):
        sent = super().write(command, authorization=authorization)
        self.log.append(("track", command))
        if command == "%" and self._motion_target is not None and self.hook is not None:
            hook, self.hook = self.hook, None
            hook(self._motion_target)
        return sent


class FakeSquid(SimulatedSerialTransport):
    """Answers SQUID DAQ.vi reads from a list of ((counter x, y, z), (analog x, y, z)) per DAQ."""

    def __init__(self, log, daqs=(((0, 0, 0), (0.0, 0.0, 0.0)),)):
        super().__init__(InstrumentConfig().profile(Subsystem.SQUID))
        self.log = log
        self.daqs = list(daqs)
        self.index = -1

    def write(self, command, *, authorization=None):
        sent = super().write(command, authorization=authorization)
        self.log.append(("squid", command))
        if command == "ALD":
            self.index += 1
        counters, analog = self.daqs[self.index % len(self.daqs)]
        if command in ("XSC", "YSC", "ZSC"):
            self.queue_response(f"{counters['XYZ'.index(command[0])]:+06d}")
        elif command in ("XSD", "YSD", "ZSD"):
            self.queue_response(f"{analog['XYZ'.index(command[0])]:+.4f}")
        return sent


class LoggingDegausser(FakeDegausser):
    def __init__(self, log, **kwargs):
        super().__init__(**kwargs)
        self.log = log

    def write(self, command, *, authorization=None):
        sent = super().write(command, authorization=authorization)
        self.log.append(("dg", command))
        return sent


class LoggingArm(FakeArm):
    def __init__(self, log, **kwargs):
        super().__init__(**kwargs)
        self.log = log

    def write(self, command, *, authorization=None):
        sent = super().write(command, authorization=authorization)
        self.log.append(("arm", command))
        return sent


def treatment_driver(log, calibration=COMMISSIONED, *, hardware=True, **degausser):
    """The real SerialTreatmentDriver on fake DG/ARM controllers (simulated transports only).

    ``hardware=True`` exercises the commissioning gate with simulated ports; no COM port is opened.
    """
    dg, arm_port = LoggingDegausser(log, **degausser), LoggingArm(log)
    dg.open()
    arm_port.open()
    clock = FakeClock()
    return SerialTreatmentDriver({Subsystem.DG: dg, Subsystem.ARM: arm_port}, calibration, hardware=hardware,
                                 clock=clock, sleep=clock.sleep)


def move(target):
    return Action(ActionOpcode.MOVE, sample_id="S1", purpose=target.value.lower(), move_target=target)


def daq_parameters(n, delay, **extra):
    return {"daqs_to_average": n, "delay_after_move_s": delay, "subject": "SAMPLE",
            "measurement_mode": "Continuous", "sample_metadata": None, **extra}


def background(index, n=1, delay=2.5):
    return Action(
        ActionOpcode.SQUID_DAQ, sample_id="S1", purpose=f"bkgnd {index}", axis=Axis.XYZ,
        daq_type=DAQType.BACKGROUND, parameters=daq_parameters(n, delay, background_index=index),
    )


def points(daq_type, positions, n=1, delay=2.5, reference=None):
    pts = [{"position_cm": p, "reference_cm": SQUID_REF - p if reference is None else reference, "holder": None}
           for p in positions]
    return Action(
        ActionOpcode.SQUID_DAQ, sample_id="S1", purpose=daq_type.value.lower(), axis=Axis.XYZ,
        daq_type=daq_type, parameters=daq_parameters(n, delay, points=pts),
    )


def degauss(kind=TreatmentType.DEGAUSS_Z, axis=Axis.Z, mt=20.0):
    return Action(ActionOpcode.DG, sample_id="S1", purpose=kind.value, axis=axis, value=mt,
                  parameters={"treatment_type": kind.value})


def arm(kind, axis, bias_g=1.0, mt=20.0):
    return Action(ActionOpcode.ARM, sample_id="S1", purpose=kind.value, axis=axis, value=mt,
                  parameters={"treatment_type": kind.value, "bias_field": bias_g})


def scan_actions(n=1):
    return (
        move(MoveTarget.HOME), move(MoveTarget.LOAD), background(1, n),
        points(DAQType.LEADER, [-2.0], n), points(DAQType.SAMPLE, [0.0, 2.0], n), points(DAQType.TRAILER, [4.0], n),
        background(2, n), Action(ActionOpcode.SAVE, sample_id="S1", parameters={"run_number": 1}),
        move(MoveTarget.UNLOAD), Action(ActionOpcode.DONE),
    )


class Rig:
    def __init__(self, actions, *, daqs=None, treatments=False, position=500, run_id="run-1", **driver):
        self.log = []
        self.track = LoggingSmc25.from_geometry(GEOMETRY, position=position)
        self.track.log = self.log
        self.track.open()
        self.controller = TrackController(self.track)
        self.controller.POLL_INTERVAL = 0.0005
        self.squid = FakeSquid(self.log, daqs) if daqs else FakeSquid(self.log)
        self.squid.open()
        self.driver = treatment_driver(self.log, **driver) if treatments else None
        self.plan = prepare_hardware_run(actions, GEOMETRY, self.controller, run_id=run_id,
                                         treatment_driver=self.driver)
        self.authorization = RunAuthorization(self.track, self.confirm(self.plan))
        self.records = []
        self.ticks = count()

    @staticmethod
    def confirm(plan):
        return plan.motion.confirm(operator="tester", displayed_digest=plan.motion.digest, at_instrument=True)

    def executor(self, plan=None, **kwargs):
        kwargs.setdefault("on_reading", self.records.append)
        return HardwareRunExecutor(
            plan or self.plan, self.authorization, self.controller, self.squid, kwargs.pop("calibration", CAL),
            treatment_driver=self.driver, clock=lambda: float(next(self.ticks)),
            sleep=lambda s: self.log.append(("sleep", s)),
            now=lambda: datetime(2026, 12, 10, tzinfo=timezone.utc), **kwargs,
        )

    def track_commands(self):
        return [entry[1] for entry in self.log if entry[0] == "track"]

    def squid_commands(self):
        return [entry[1] for entry in self.log if entry[0] == "squid"]

    def coil_commands(self, port="dg"):
        return [entry[1] for entry in self.log if entry[0] == port]


def steps_at(cm):
    return cm_to_steps(cm, GEOMETRY)


def p_frame(cm):
    return Cmd.absolute_move(encode_smc25_position(steps_at(cm)))


# -- happy path ---------------------------------------------------------------------


def test_full_run_moves_only_to_confirmed_targets_and_emits_hardware_readings():
    rig = Rig(scan_actions())
    states = []
    saves = []
    result = rig.executor(on_state=lambda s, d: states.append(s), on_save=lambda a, r: saves.append(len(r))).run()

    assert result.state == "finished", result.error
    assert states == ["running", "finished"]
    assert saves == [6]
    assert [r["daq_type"] for r in result.records] == ["Background", "Leader", "Sample", "Sample", "Trailer", "Background"]
    assert [r["background_index"] for r in result.records] == [1, None, None, None, None, 2]
    assert [r["position_cm"] for r in result.records] == [None, -2.0, 0.0, 2.0, 4.0, None]
    for record in result.records:
        assert set(READING_KEYS) <= set(record)
        assert record["source"] == "hardware" and record["run_id"] == "run-1" and record["n_averaged"] == 1
    assert rig.records == list(result.records)

    commands = rig.track_commands()
    # Every motion frame was in the confirmed set; P targets in action order.
    frames = rig.authorization.frames
    for command in commands:
        if command not in {"?", "%", "Q", "."} and not command.startswith("V"):
            assert command.encode() + b"\r" in frames
    assert [c for c in commands if c.startswith("P")] == [
        p_frame(STATIONS[StationKind.LOAD_UNLOAD]), p_frame(STATIONS[StationKind.BACKGROUND_1]),
        p_frame(SQUID_REF + 2), p_frame(SQUID_REF), p_frame(SQUID_REF - 2), p_frame(SQUID_REF - 4),
        p_frame(STATIONS[StationKind.BACKGROUND_2]), p_frame(STATIONS[StationKind.LOAD_UNLOAD]),
    ]
    assert "H1" in commands and commands.index("H1") < commands.index(p_frame(5.0))
    assert "." not in commands and "Q" not in commands
    assert rig.track.position == steps_at(STATIONS[StationKind.LOAD_UNLOAD])
    assert not rig.authorization.active


def test_summary_lists_limits_home_and_every_target_with_speed():
    rig = Rig(scan_actions())
    lines = rig.plan.motion.summary_lines()
    assert "0.00 to 170.00 cm (-200 to 16800 steps)" in lines[1]
    assert lines[2].startswith("Home search: direction -")
    assert any(line.startswith("Bkgnd #1: 20.00 cm = 1800 steps at 5 cm/s (A50 D50 B100 M500)") for line in lines)
    assert any("Load station: 5.00 cm = 300 steps at 10 cm/s" in line for line in lines)
    # Load and Unload share one confirmed target.
    assert len(rig.plan.motion.targets) == 7


def test_authorization_is_dead_after_the_run():
    rig = Rig(scan_actions())
    assert rig.executor().run().state == "finished"
    before = len(rig.log)
    load = steps_at(STATIONS[StationKind.LOAD_UNLOAD])
    profile = TrackProfile(50, 50, 100, 1000)
    with pytest.raises(TrackCommandDenied, match="ended"):
        rig.controller.move_absolute_in_run(load, profile, authorization=rig.authorization)
    with pytest.raises(TrackCommandDenied):
        rig.track.write("G", authorization=rig.authorization)
    assert len(rig.log) == before
    with pytest.raises(RunPlanError, match="ended"):
        rig.executor()


# -- refusals before anything is sent ---------------------------------------------------


def test_unauthorized_target_is_refused_before_any_frame():
    rig = Rig(scan_actions())
    other = scan_actions()[:4] + (points(DAQType.SAMPLE, [0.0, 2.0, 7.5]),) + scan_actions()[5:]
    other_plan = prepare_hardware_run(other, GEOMETRY, rig.controller, run_id="run-1")
    with pytest.raises(RunPlanError, match="different motion plan"):
        rig.executor(plan=other_plan)
    assert rig.log == []

    rig.controller._homed = True  # past the home check, so only the authorization can refuse
    profile = TrackProfile(50, 50, 100, 500)
    with pytest.raises(TrackCommandDenied, match="not in the confirmed run"):
        rig.controller.move_absolute_in_run(steps_at(SQUID_REF - 7.5), profile, authorization=rig.authorization)
    with pytest.raises(TrackCommandDenied, match="profile"):
        rig.controller.move_absolute_in_run(
            steps_at(SQUID_REF), TrackProfile(50, 50, 100, 1000), authorization=rig.authorization,
        )
    with pytest.raises(TrackCommandDenied):
        rig.track.write(p_frame(SQUID_REF - 7.5), authorization=rig.authorization)
    with pytest.raises(TrackCommandDenied):
        rig.track.write("S", authorization=rig.authorization)
    assert rig.log == [] and rig.squid.writes == () and rig.track.writes == ()
    assert rig.authorization.active


def test_target_beyond_the_limit_switches_is_refused_without_io():
    log = []
    track = LoggingSmc25.from_geometry(GEOMETRY)
    track.log = log
    track.open()
    controller = TrackController(track)
    actions = (move(MoveTarget.HOME), points(DAQType.SAMPLE, [-75.0]))  # reference 175 cm, past 170
    with pytest.raises(RunPlanError, match="beyond the far-end limit switch"):
        prepare_hardware_run(actions, GEOMETRY, controller, run_id="r")
    profile = ("A50", "D50", "B100", "M500")
    with pytest.raises(ValueError, match="outside the calibrated travel"):
        RunMotionPlan("r", (RunTarget("far", 16801, 170.01, 5.0, profile),), (), (-200, 16800), (0.0, 170.0))
    assert log == [] and track.writes == ()


def test_run_authorization_needs_the_operator_confirmation():
    rig = Rig(scan_actions())
    motion = rig.plan.motion
    with pytest.raises(TrackCommandDenied, match="confirmation"):
        RunAuthorization(rig.track, motion)
    with pytest.raises(TypeError):
        OperatorRunConfirmation(motion, "tester", "now", None, object())
    with pytest.raises(TrackCommandDenied, match="differs"):
        motion.confirm(operator="tester", displayed_digest="0" * 64, at_instrument=True)
    with pytest.raises(TrackCommandDenied, match="at the instrument"):
        motion.confirm(operator="tester", displayed_digest=motion.digest, at_instrument=False)
    confirmation = Rig.confirm(rig.plan)
    RunAuthorization(rig.track, confirmation)
    with pytest.raises(TrackCommandDenied, match="already authorized"):
        RunAuthorization(rig.track, confirmation)
    rig.track.close()
    assert not rig.authorization.active
    assert rig.log == []


def test_unsupported_actions_and_missing_hooks_are_refused():
    track = SimulatedSmc25.from_geometry(GEOMETRY)
    track.open()
    controller = TrackController(track)
    with pytest.raises(RunPlanError, match="treatment driver"):
        prepare_hardware_run((move(MoveTarget.HOME), degauss()), GEOMETRY, controller, run_id="r")
    with pytest.raises(RunPlanError, match="IRM is not supported"):
        prepare_hardware_run((Action(ActionOpcode.IRM, value=1.0),), GEOMETRY, controller, run_id="r")

    rig = Rig((move(MoveTarget.HOME), degauss()), treatments=True)
    with pytest.raises(RunPlanError, match="per-treatment confirmation"):
        rig.executor()
    pause = Action(ActionOpcode.PAUSE, parameters={"offline": "IRM", "value": None})
    rig = Rig((move(MoveTarget.HOME), pause))
    with pytest.raises(RunPlanError, match="resume"):
        rig.executor()
    assert track.writes == ()


def test_run_without_home_needs_a_homed_session():
    rig = Rig((move(MoveTarget.LOAD),))
    with pytest.raises(RunPlanError, match="not homed"):
        rig.executor()
    assert rig.log == []


def test_uncalibrated_station_is_refused():
    geometry = GEOMETRY.with_station(StationKind.BACKGROUND_2.value, 140.0, calibrated=False)
    track = SimulatedSmc25.from_geometry(geometry)
    track.open()
    with pytest.raises(RunPlanError, match="Bkgnd #2"):
        prepare_hardware_run((move(MoveTarget.HOME), background(2)), geometry, TrackController(track), run_id="r")


# -- SQUID math ---------------------------------------------------------------------------


DAQS = (
    ((10, -4, 0), (0.25, 0.5, -1.0)),
    ((11, -5, 1), (0.75, 0.0, -1.5)),
    ((9, -3, 2), (0.5, 1.0, -0.5)),
)
METER_DAQ = (((100, 200, 300), (0.5, 0.25, -0.5)),)


def test_points_average_n_daqs_after_the_meter_offset_and_calibration():
    actions = (move(MoveTarget.HOME), background(1, n=1), points(DAQType.SAMPLE, [0.0], n=3))
    rig = Rig(actions, daqs=METER_DAQ + DAQS)
    result = rig.executor().run()
    assert result.state == "finished", result.error
    meter = (100.5, 200.25, 299.5)
    raw = [[c + a for c, a in zip(counters, analog)] for counters, analog in DAQS]
    sample = result.records[1]
    for axis, (name, cal) in enumerate(zip("xyz", (2.0, 3.0, 4.0))):
        values = [(r[axis] - meter[axis]) * cal for r in raw]
        assert sample[name] == pytest.approx(mean(values))
        assert sample[f"{name}_std"] == pytest.approx(stdev(values))
    assert sample["n_averaged"] == 3
    assert result.records[0]["x_std"] == 0


def test_reading_sign_is_a_calibration_setting():
    actions = (move(MoveTarget.HOME), background(1), points(DAQType.SAMPLE, [0.0]))
    plus = Rig(actions, daqs=(((0, 0, 0), (0.0, 0.0, 0.0)), ((3, 0, 0), (0.5, 0.0, 0.0))))
    minus = Rig(actions, daqs=(((0, 0, 0), (0.0, 0.0, 0.0)), ((3, 0, 0), (0.5, 0.0, 0.0))))
    assert plus.executor().run().records[1]["x"] == pytest.approx(7.0)
    flipped = SquidRunCalibration(2.0, 3.0, 4.0, reading_sign=-1)
    record = minus.executor(calibration=flipped).run().records[1]
    assert record["x"] == pytest.approx(-7.0) and record["reading_sign"] == -1


def test_bkgnd_1_pulses_feedback_waits_and_captures_meter_offsets():
    actions = (move(MoveTarget.HOME), background(1, n=2, delay=1.5), points(DAQType.SAMPLE, [0.0]))
    daqs = (((100, 0, 0), (0.0, 0.0, 0.0)), ((102, 0, 0), (0.0, 0.0, 0.0)), ((105, 0, 0), (0.0, 0.0, 0.0)))
    rig = Rig(actions, daqs=daqs)
    result = rig.executor().run()
    assert result.state == "finished", result.error
    bkgnd = result.records[0]
    assert bkgnd["meter_raw"][0] == 101 and bkgnd["x_meter"] == 202
    assert bkgnd["x"] == pytest.approx(0) and bkgnd["x_std"] == pytest.approx(stdev([-2.0, 2.0]))
    assert result.records[1]["x"] == pytest.approx((105 - 101) * 2.0)
    # Move to Bkgnd #1, delay after move, ACLP, 4000 ms, then the DAQs.
    log = rig.log
    p_bkgnd = log.index(("track", p_frame(STATIONS[StationKind.BACKGROUND_1])))
    pulse = log.index(("squid", FEEDBACK_PULSE))
    assert log[pulse - 1] == ("sleep", 1.5) and log[pulse + 1] == ("sleep", METER_SETTLE_S)
    assert log[pulse + 2] == ("squid", "ALD") and p_bkgnd < pulse
    assert rig.squid_commands().count(FEEDBACK_PULSE) == 1


def test_delay_after_move_precedes_each_daq_and_squid_timing_follows_squid_daq_vi():
    rig = Rig((move(MoveTarget.HOME), points(DAQType.SAMPLE, [0.0, 2.0], delay=2.5)))
    assert rig.executor().run().state == "finished"
    log = rig.log
    for cm in (SQUID_REF, SQUID_REF - 2):
        start = log.index(("track", p_frame(cm)))
        daq = next(i for i in range(start, len(log)) if log[i] == ("squid", "ALD"))
        between = log[start:daq]
        assert between[-1] == ("sleep", 2.5)
        assert all(entry[0] == "track" for entry in between[:-1])
    first = log.index(("squid", "ALD"))
    assert log[first:first + 4] == [("squid", "ALD"), ("squid", "ALC"), ("sleep", 0.3), ("squid", "XSC")]
    assert rig.squid_commands()[:8] == ["ALD", "ALC", "XSC", "YSC", "ZSC", "ZSD", "YSD", "XSD"]


# -- abort ---------------------------------------------------------------------------------


def test_abort_mid_move_stops_motion_first_and_revokes_the_authorization():
    rig = Rig(scan_actions())
    executor = rig.executor()
    bkgnd_steps = steps_at(STATIONS[StationKind.BACKGROUND_1])
    rig.track.hook = None

    def arm_hook_after_load():
        def hook(target):
            assert target == bkgnd_steps
            executor.abort()
        return hook

    original = rig.track.write

    def write(command, *, authorization=None):
        if command == p_frame(STATIONS[StationKind.BACKGROUND_1]):
            rig.track.hook = arm_hook_after_load()
        return original(command, authorization=authorization)

    rig.track.write = write
    result = executor.run()
    assert result.state == "aborted"
    commands = rig.track_commands()
    assert "." in commands
    abort_at = commands.index(".")
    assert commands[abort_at - 1] == "%" and "G" in commands[:abort_at]
    assert all(c in {"?", "%", "."} or c.startswith("V") for c in commands[abort_at:])
    assert rig.squid_commands() == []
    assert not rig.authorization.active
    assert rig.track._motion_target is None


def test_abort_mid_scan_stops_and_sends_nothing_more():
    rig = Rig(scan_actions())
    holder = {}

    def on_reading(record):
        if record["daq_type"] == "Leader":
            holder["executor"].abort("operator STOP")

    executor = holder["executor"] = rig.executor(on_reading=on_reading)
    result = executor.run()
    assert result.state == "aborted" and result.error == "operator STOP"
    assert [r["daq_type"] for r in result.records] == ["Background", "Leader"]
    squid_after = len(rig.squid_commands())
    assert rig.track_commands()[-1] == "."
    assert len([c for c in rig.track_commands() if c.startswith("P")]) == 3  # Load, Bkgnd #1, leader
    assert squid_after == len(rig.squid_commands())
    assert not rig.authorization.active


# -- AF/ARM treatments (real SerialTreatmentDriver, fake DG/ARM controllers) ---------------


def test_dg_xyz_interleaves_stage_moves_and_coil_frames_in_labview_order():
    actions = (move(MoveTarget.HOME), degauss(TreatmentType.DEGAUSS_XYZ, Axis.XYZ, 40.0), move(MoveTarget.UNLOAD))
    rig = Rig(actions, treatments=True)
    asked = []

    def confirm(plan):
        asked.append(plan)
        return TreatmentConsent("tester", plan.digest)

    result = rig.executor(confirm_treatment=confirm).run()
    assert result.state == "finished", result.error
    assert result.safe_state_errors == ()
    (plan,) = asked
    assert isinstance(plan, TreatmentPlan) and plan.hardware and plan.treatment_type == "Degauss XYZ"
    assert plan.digest[:12] in plan.describe()

    s1, s2 = p_frame(STATIONS[StationKind.DEGAUSS_STAGE_1]), p_frame(STATIONS[StationKind.DEGAUSS_STAGE_2])
    stage_moves = {("track", s1), ("track", s2)}
    sequence = [entry[1] for entry in rig.log if entry in stage_moves or (entry[0] == "dg" and entry[1] != "DSS")]
    # Treatment Array.vi: stage 1, then per axis set axis/amp, ramp up, field-up move to the
    # other stage, ramp down.
    assert sequence == [
        s1, "DCC1", "DCA1797", "DERU", s2, "DERD",
        "DCC2", "DCA1886", "DERU", s1, "DERD",
        "DCC3", "DCA0632", "DERU", s2, "DERD",
    ]
    # Each field-up move follows the DSS poll that reported TRACKING.
    for at in [i for i, entry in enumerate(rig.log) if entry in stage_moves][1:]:
        assert [e for e in rig.log[:at] if e[0] == "dg"][-1] == ("dg", "DSS")
    # The stage moves were in the run the operator confirmed once.
    frames = rig.authorization.frames
    assert s1.encode() + b"\r" in frames and s2.encode() + b"\r" in frames
    assert any(line.startswith("Degauss stage #2 (DG): 60.00 cm") for line in rig.plan.motion.summary_lines())
    assert "." not in rig.track_commands() and rig.coil_commands("arm") == []
    assert rig.driver.transports[Subsystem.DG].state == "Z"


def test_degauss_with_arm_is_one_plan_and_the_arm_action_is_skipped():
    kind = TreatmentType.DEGAUSS_ARM_AXIAL
    actions = (move(MoveTarget.HOME), degauss(kind, Axis.XYZ, 40.0), arm(kind, Axis.AXIAL, 2.0),
               move(MoveTarget.UNLOAD))
    rig = Rig(actions, treatments=True)
    assert set(rig.plan.treatments) == {1} and dict(rig.plan.covered) == {2: 1}
    asked, events = [], []
    result = rig.executor(
        confirm_treatment=lambda plan: asked.append(plan) or TreatmentConsent("tester", plan.digest), on_action=events.append,
    ).run()
    assert result.state == "finished", result.error
    (plan,) = asked
    assert plan.actions == actions[1:3]
    assert [e["status"] for e in events if e["index"] == 2] == ["skipped"]
    assert rig.coil_commands("arm") == ["ARMCAA", "ARMCF0200", "ARMSS", "ARMCF0000", "ARMSS"]
    # The ARM bias is on only through the last AF pass.
    log = rig.log
    z_amp = log.index(("dg", "DCA0632"))
    assert z_amp < log.index(("arm", "ARMCF0200")) < log.index(("dg", "DERU"), z_amp)
    last_derd = max(i for i, e in enumerate(log) if e == ("dg", "DERD"))
    assert last_derd < log.index(("arm", "ARMCF0000"))


def test_stand_alone_arm_runs_its_plan():
    actions = (move(MoveTarget.HOME), arm(TreatmentType.ARM_TRANSVERSE, Axis.TRANSVERSE, 0.5))
    rig = Rig(actions, treatments=True)
    result = rig.executor(confirm_treatment=lambda plan: TreatmentConsent("tester", plan.digest)).run()
    assert result.state == "finished", result.error
    assert rig.coil_commands("arm") == ["ARMCAT", "ARMCF0050", "ARMSS", "ARMCF0000", "ARMSS"]
    assert rig.coil_commands("dg") == []


@pytest.mark.parametrize("answer", [None, "", "tester", TreatmentConsent(" ", "")])
def test_declined_treatment_stops_the_run_before_any_coil_frame(answer):
    rig = Rig((move(MoveTarget.HOME), degauss(), move(MoveTarget.UNLOAD)), treatments=True)
    result = rig.executor(confirm_treatment=lambda plan: answer).run()
    assert result.state == "aborted" and "declined" in result.error
    # Only the Abort Subsystens safe-state frames (DERD, DSS, ARM 0 G) reach the coils.
    assert rig.coil_commands("dg") == ["DERD", "DSS"]
    assert rig.coil_commands("arm") == ["ARMCF0000"]
    commands = rig.track_commands()
    assert "." in commands
    assert p_frame(STATIONS[StationKind.DEGAUSS_STAGE_1]) not in commands
    assert p_frame(STATIONS[StationKind.LOAD_UNLOAD]) not in commands
    assert rig.log.index(("track", ".")) < rig.log.index(("dg", "DERD"))
    assert not rig.authorization.active


def test_abort_during_field_up_move_stops_the_track_before_the_ramp_down():
    rig = Rig((move(MoveTarget.HOME), degauss(), move(MoveTarget.UNLOAD)), treatments=True)
    executor = rig.executor(confirm_treatment=lambda plan: TreatmentConsent("tester", plan.digest))
    stage_2 = p_frame(STATIONS[StationKind.DEGAUSS_STAGE_2])
    original = rig.track.write
    field_up = []

    def write(command, *, authorization=None):
        if command == stage_2:
            field_up.append(rig.driver.field_up_since is not None)
            rig.track.hook = lambda target: executor.abort("operator STOP")
        return original(command, authorization=authorization)

    rig.track.write = write
    result = executor.run()
    assert result.state == "aborted" and result.error == "operator STOP"
    assert field_up == [True]  # the AF field was up during this move
    log = rig.log
    move_at = log.index(("track", stage_2))
    abort_at = log.index(("track", "."))
    derd = log.index(("dg", "DERD"))
    assert log.index(("dg", "DERU")) < move_at < abort_at < derd
    assert log[derd + 1] == ("dg", "DSS")
    assert not [e for e in log[move_at:abort_at] if e[0] == "dg"]
    assert "DCC" not in "".join(rig.coil_commands("dg")[rig.coil_commands("dg").index("DERD"):])
    assert p_frame(STATIONS[StationKind.LOAD_UNLOAD]) not in rig.track_commands()
    assert not rig.authorization.active


def test_safe_state_manual_steps_reach_the_operator():
    # Simulation driver with the inferred (uncommissioned) ARM encoding and a silent
    # degausser: the safe state cannot zero either, so it asks for the manual steps.
    rig = Rig((move(MoveTarget.HOME), degauss(), move(MoveTarget.UNLOAD)), treatments=True,
              calibration=TreatmentCalibration(), hardware=False, silent=True)
    result = rig.executor(confirm_treatment=lambda plan: None).run()
    assert result.state == "aborted"
    assert any("ARM Manual Off" in error for error in result.safe_state_errors)
    assert any("CREST AUDIO" in error for error in result.safe_state_errors)
    assert len(result.safe_state_errors) == len(set(result.safe_state_errors))


def test_wait_timeout_goes_to_the_operator_and_defaults_to_stop():
    actions = (move(MoveTarget.HOME), degauss(), move(MoveTarget.UNLOAD))
    rig = Rig(actions, treatments=True, never_track=True)
    result = rig.executor(confirm_treatment=lambda plan: TreatmentConsent("tester", plan.digest)).run()
    assert result.state == "failed" and "6406" in result.error
    assert p_frame(STATIONS[StationKind.DEGAUSS_STAGE_2]) not in rig.track_commands()  # never moved field-up

    rig = Rig(actions, treatments=True, never_track=True)
    seen = []
    result = rig.executor(confirm_treatment=lambda plan: TreatmentConsent("tester", plan.digest),
                          on_wait_timeout=lambda timeout: seen.append(timeout) or True).run()
    assert result.state == "finished", result.error
    assert seen[0].target == "tracking" and "TRACK indicator" in seen[0].message


def test_uncommissioned_driver_on_hardware_refuses_the_run_up_front():
    log = []
    track = LoggingSmc25.from_geometry(GEOMETRY)
    track.log = log
    track.open()
    controller = TrackController(track)
    driver = treatment_driver(log, TreatmentCalibration(), hardware=True)
    assert isinstance(driver, TreatmentDriver)
    with pytest.raises(RunPlanError, match=r"action 2 .*refused on hardware until commissioned"):
        prepare_hardware_run((move(MoveTarget.HOME), degauss()), GEOMETRY, controller, run_id="r",
                             treatment_driver=driver)
    assert log == [] and track.writes == ()


def test_simulation_plans_cannot_run_on_a_hardware_driver():
    rig = Rig((move(MoveTarget.HOME), degauss()), treatments=True, hardware=False)
    rig.driver = treatment_driver(rig.log, hardware=True)
    with pytest.raises(RunPlanError, match="different mode"):
        rig.executor(confirm_treatment=lambda plan: TreatmentConsent("tester", plan.digest))
    assert rig.log == []


def test_pause_waits_for_resume_and_records_the_offline_treatment():
    pause = Action(ActionOpcode.PAUSE, sample_id="S1", parameters={"offline": "IRM", "value": 100.0})
    rig = Rig((move(MoveTarget.HOME), pause, points(DAQType.SAMPLE, [0.0])))
    states = []
    result = rig.executor(
        on_pause=lambda action: PauseResume("IRM 100 mT", 100.0, "x" * 100),
        on_state=lambda s, d: states.append(s),
    ).run()
    assert result.state == "finished"
    assert states == ["running", "paused", "running", "finished"]
    (record,) = result.pauses
    assert record["offline"] == "IRM" and record["offline_treatment"] == "IRM 100 mT"
    assert len(record["comment"]) == 80

    rig = Rig((move(MoveTarget.HOME), pause, points(DAQType.SAMPLE, [0.0])))
    result = rig.executor(on_pause=lambda action: None).run()
    assert result.state == "aborted" and not result.records


def test_treatment_consent_must_quote_the_displayed_plan_digest():
    rig = Rig((move(MoveTarget.HOME), degauss(), move(MoveTarget.UNLOAD)), treatments=True)
    result = rig.executor(confirm_treatment=lambda plan: TreatmentConsent("tester", "0" * 64)).run()
    assert result.state in ("failed", "aborted")
    assert not any(cmd.startswith(("DCC", "DCA", "DERU")) for cmd in rig.coil_commands("dg"))
