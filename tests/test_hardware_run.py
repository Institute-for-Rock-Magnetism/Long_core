"""Hardware run executor tests. Every transport is an in-memory fake; no COM port is opened."""

from datetime import datetime, timezone
from itertools import count
from statistics import mean, stdev

import pytest

from long_core_gui.domain.actions import Action
from long_core_gui.domain.measurement import READING_KEYS
from long_core_gui.domain.models import ActionOpcode, Axis, DAQType, MoveTarget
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
    TreatmentMove, prepare_hardware_run,
)
from long_core_gui.services.track import TrackController, TrackProfile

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


class FakeDriver:
    def __init__(self, log):
        self.log = log

    def plan(self, action):
        return (
            TreatmentMove(StationKind.DEGAUSS_STAGE_1, GEOMETRY.degauss_velocity_cm_s),
            "set axis", "ramp up",
            TreatmentMove(StationKind.DEGAUSS_STAGE_2, GEOMETRY.degauss_velocity_cm_s, field_up=True),
            "ramp down",
        )

    def run_coil_step(self, step, authorization):
        self.log.append(("coil", step, authorization))

    def safe_state(self):
        self.log.append(("safe_state",))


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


def degauss():
    return Action(ActionOpcode.DG, sample_id="S1", purpose="Degauss Z", axis=Axis.Z, value=20.0,
                  parameters={"treatment_type": "Degauss Z"})


def scan_actions(n=1):
    return (
        move(MoveTarget.HOME), move(MoveTarget.LOAD), background(1, n),
        points(DAQType.LEADER, [-2.0], n), points(DAQType.SAMPLE, [0.0, 2.0], n), points(DAQType.TRAILER, [4.0], n),
        background(2, n), Action(ActionOpcode.SAVE, sample_id="S1", parameters={"run_number": 1}),
        move(MoveTarget.UNLOAD), Action(ActionOpcode.DONE),
    )


class Rig:
    def __init__(self, actions, *, daqs=None, driver=None, position=500, run_id="run-1"):
        self.log = []
        self.track = LoggingSmc25.from_geometry(GEOMETRY, position=position)
        self.track.log = self.log
        self.track.open()
        self.controller = TrackController(self.track)
        self.controller.POLL_INTERVAL = 0.0005
        self.squid = FakeSquid(self.log, daqs) if daqs else FakeSquid(self.log)
        self.squid.open()
        self.driver = driver
        self.plan = prepare_hardware_run(actions, GEOMETRY, self.controller, run_id=run_id, treatment_driver=driver)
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

    rig = Rig((move(MoveTarget.HOME), degauss()), driver=FakeDriver([]))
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


def test_abort_during_field_up_treatment_move_stops_track_then_ramps_down():
    log = []
    actions = (move(MoveTarget.HOME), degauss(), move(MoveTarget.UNLOAD))
    rig = Rig(actions, driver=FakeDriver(log))
    rig.log = log
    rig.track.log = log
    rig.squid.log = log
    stage_2 = steps_at(STATIONS[StationKind.DEGAUSS_STAGE_2])
    executor = rig.executor(confirm_treatment=lambda action: "AF consent")

    original = rig.track.write

    def write(command, *, authorization=None):
        if command == Cmd.absolute_move(encode_smc25_position(stage_2)):
            rig.track.hook = lambda target: executor.abort()
        return original(command, authorization=authorization)

    rig.track.write = write
    result = executor.run()
    assert result.state == "aborted"
    abort_at = log.index(("track", "."))
    assert log.index(("safe_state",)) == abort_at + 1
    assert ("coil", "ramp up", "AF consent") in log[:abort_at]
    assert ("coil", "ramp down", "AF consent") not in log
    assert p_frame(STATIONS[StationKind.LOAD_UNLOAD]) not in rig.track_commands()


def test_treatment_runs_coil_steps_and_stage_moves_under_the_run_authorization():
    log = []
    actions = (move(MoveTarget.HOME), degauss(), move(MoveTarget.UNLOAD))
    rig = Rig(actions, driver=FakeDriver(log))
    rig.track.log = log
    asked = []
    result = rig.executor(confirm_treatment=lambda action: asked.append(action.purpose) or "AF consent").run()
    assert result.state == "finished", result.error
    assert asked == ["Degauss Z"]
    stage_1 = log.index(("track", p_frame(STATIONS[StationKind.DEGAUSS_STAGE_1])))
    ramp_up = log.index(("coil", "ramp up", "AF consent"))
    stage_2 = log.index(("track", p_frame(STATIONS[StationKind.DEGAUSS_STAGE_2])))
    ramp_down = log.index(("coil", "ramp down", "AF consent"))
    assert stage_1 < ramp_up < stage_2 < ramp_down
    assert ("safe_state",) not in log
    labels = rig.plan.motion.summary_lines()
    assert any(line.startswith("Degauss stage #2 (DG): 60.00 cm") for line in labels)


def test_declined_treatment_stops_the_run_safely():
    log = []
    rig = Rig((move(MoveTarget.HOME), degauss()), driver=FakeDriver(log))
    rig.track.log = log
    result = rig.executor(confirm_treatment=lambda action: False).run()
    assert result.state == "aborted" and "declined" in result.error
    assert not [entry for entry in log if entry[0] == "coil"]
    assert ("safe_state",) in log and ("track", ".") in log
    assert p_frame(STATIONS[StationKind.DEGAUSS_STAGE_1]) not in [e[1] for e in log if e[0] == "track"]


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
