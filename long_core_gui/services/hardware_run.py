"""Hardware run executor: the LabVIEW engine's action list on the real track and SQUID.

Safety model (operator decision 2026-12-10, "confirm once per run"):

1. ``prepare_hardware_run`` turns the action list into a ``HardwareRunPlan``
   without any I/O. Its ``motion`` (RunMotionPlan) lists every absolute track
   target with its speed, the home search and the calibrated travel limits.
   Unsupported actions (IRM, furnace, MS DAQ), a DG/ARM without a treatment
   driver, uncalibrated Set Up values and targets beyond a limit switch are
   refused here, before anything is sent.
2. The operator reads ``plan.motion.summary_lines()`` at the instrument and
   confirms once: ``plan.motion.confirm(operator=..., displayed_digest=...,
   at_instrument=True)``. ``RunAuthorization(track_transport, confirmation)``
   then binds that open TRACK session (infrastructure/serial_transport.py).
3. ``HardwareRunExecutor(...).run()`` performs the actions. Every move is
   checked against the authorization (target, speed, limits) before a frame is
   written, and the transport checks each frame again. The authorization is
   revoked when the run finishes, fails or is stopped.

DG/ARM treatments are not covered by the run confirmation. Before each one
the executor calls ``confirm_treatment(action)``; a falsy answer stops the
run. Coil steps run through the ``TreatmentDriver`` (another module owns the
coil frames and their own authorization); move steps (``kind == "move"``) are
performed here under the run authorization, at the stage stations that were
in the confirmed list.

``abort()`` works from any thread at any time (Abort Subsystens.vi): it
writes the SMC25 immediate abort ``.`` first (``Q`` if that write fails),
then calls the treatment driver's ``safe_state()`` (degausser ramp-down, ARM
off), then revokes the run authorization.

LabVIEW evidence: docs/LABVIEW_ACTION_SEQUENCE.md on feature/labview-action-sequence
(commit 3f761c2) for the sequence; SQUID_REVERSE_ENGINEERING.md for SQUID DAQ.vi
and the Bkgnd #1 feedback pulse; reconstructions/scan/Long_Core_Engine/diagram_page26.txt:43
for ``Delay after move (sec)``; reconstructions/scan/Abort_Subsystens/diagram_page1.txt:9
for ``DERD`` on abort; reconstructions/SAMPLE_HANDLER_REVERSE_ENGINEERING.md:29 for Q and ``.``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import logging
from math import isfinite, sqrt
from threading import Event, Lock
from time import monotonic
from types import MappingProxyType
from typing import Any, Callable, Mapping, Protocol, Sequence, runtime_checkable

from ..domain.actions import Action
from ..domain.measurement import SUBJECT_SAMPLE
from ..domain.models import ActionOpcode, DAQType, MoveTarget
from ..domain.track_setup import missing_setup, smc25_speed
from ..domain.twin import StationKind, TrackGeometry, cm_to_steps
from ..infrastructure.protocols import (
    Axis as SquidAxis, SquidCommands, SquidFeedback, SquidRange, encode_smc25_position,
)
from ..infrastructure.serial_transport import (
    RunAuthorization, RunMotionPlan, RunTarget, SerialTransport, TrackCommandDenied,
)
from ..infrastructure.squid import AxisVector, acquisition_plan, calculate_measurement, parse_analog_reply, parse_counter_reply
from .track import TrackController, TrackProfile, TrackStopped

_LOG = logging.getLogger(__name__)

#: SQUID_REVERSE_ENGINEERING.md: "Background #1 also pulses all feedback loops
#: and waits 4000 ms before DAQ" (SQUID DAQ.vi, Bkgnd #1 case).
METER_SETTLE_S = 4.0
#: ``ACLP``: Configure feedback, all axes, Pulse reset (SQUID_REVERSE_ENGINEERING.md, command table).
FEEDBACK_PULSE = SquidCommands.feedback(SquidAxis.ALL, SquidFeedback.PULSE_RESET)
#: Pause comment length (User's Pause.vi comment field, contract in domain/measurement.py).
PAUSE_COMMENT_LENGTH = 80
#: Tolerance between a point's reference_cm and the one the geometry gives for its position_cm.
_REFERENCE_TOLERANCE_CM = 0.01

_AXES = (SquidAxis.X, SquidAxis.Y, SquidAxis.Z)


class HardwareRunError(RuntimeError):
    """A hardware run could not continue."""


class RunPlanError(HardwareRunError):
    """The run was refused before anything was sent."""


class RunAborted(HardwareRunError):
    """The operator stopped the run, or declined a treatment."""


# -- settings -------------------------------------------------------------------


@dataclass(frozen=True)
class SquidRunCalibration:
    """SQUID Configuration per axis for a run. No defaults for the calibration: enter commissioned values.

    ``reading_sign`` is the sign applied to ``counter + analog`` before the
    meter offset and calibration. +1 reproduces infrastructure/squid.py
    (``raw = counter + analog``, SQUID DAQ.vi as recovered). AGENTS.md records
    the live value as ``-(data + count)``; set -1 to follow that note. The two
    sources disagree and the instrument has not settled it.
    """

    x: float
    y: float
    z: float
    ranges: Mapping[SquidAxis, SquidRange] = field(
        default_factory=lambda: {axis: SquidRange.X1 for axis in _AXES},
    )
    reading_sign: int = 1

    def __post_init__(self) -> None:
        for name in ("x", "y", "z"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value) or value == 0:
                raise ValueError(f"SQUID calibration {name} must be a finite, nonzero number")
        if self.reading_sign not in (1, -1) or isinstance(self.reading_sign, bool):
            raise ValueError("reading_sign must be +1 or -1")
        if set(self.ranges) != set(_AXES) or any(not isinstance(v, SquidRange) for v in self.ranges.values()):
            raise ValueError("ranges must give a SquidRange for X, Y and Z")
        object.__setattr__(self, "ranges", MappingProxyType(dict(self.ranges)))

    @property
    def vector(self) -> AxisVector:
        return AxisVector(self.x, self.y, self.z)


@dataclass(frozen=True)
class RunMotionSettings:
    """SMC25 ramp and base rate for run moves; M comes from each LabVIEW velocity x Scale.

    LabVIEW's engine ramps are not recovered; the defaults are the slow
    commissioning profile (docs/MOTOR_COMMISSIONING.md step 1: A50 D50 B100).
    """

    accel: int = 50
    decel: int = 50
    base: int = 100


# -- treatment hook -------------------------------------------------------------


@dataclass(frozen=True)
class TreatmentMove:
    """A move inside a treatment plan: the executor moves the tray, under the run authorization.

    LabVIEW AF passes move the tray between DEGAUSS_STAGE_1 and _2 at the
    Degauss Velocity with the field up (docs/LABVIEW_ACTION_SEQUENCE.md, Degauss).
    """

    station: StationKind
    velocity_cm_s: float
    field_up: bool = False
    kind: str = "move"


@runtime_checkable
class TreatmentDriver(Protocol):
    """What the executor needs from the AF/ARM treatment module.

    * ``plan(action)``: the ordered steps of one DG or ARM action. A step whose
      ``kind`` is ``"move"`` must carry ``station`` (StationKind) and
      ``velocity_cm_s``; the executor performs it. Every other step is a coil
      step, passed to ``run_coil_step``. ``plan`` must be deterministic and
      free of I/O: it is called once when the run is prepared, and the moves
      it returns are what the operator confirms.
    * ``run_coil_step(step, authorization)``: send one coil step.
      ``authorization`` is the truthy value ``confirm_treatment(action)``
      returned for this treatment.
    * ``safe_state()``: ramp the degausser down and switch ARM off (Abort
      Subsystens.vi). Called on abort and on any failure, possibly from
      another thread while ``run_coil_step`` is running; it must not raise
      for an idle driver.
    """

    def plan(self, action: Action) -> Sequence[Any]: ...

    def run_coil_step(self, step: Any, authorization: Any) -> None: ...

    def safe_state(self) -> None: ...


@dataclass(frozen=True)
class PauseResume:
    """The operator's RESUME from User's Pause.vi: the offline treatment done and a comment."""

    offline_treatment: str
    value: float | None = None
    comment: str = ""


# -- plan -----------------------------------------------------------------------


@dataclass(frozen=True)
class MoveSpec:
    """One move of the run: home, or an absolute target at one profile."""

    label: str
    home: bool = False
    steps: int | None = None
    position_cm: float | None = None
    velocity_cm_s: float | None = None
    profile: TrackProfile | None = None


@dataclass(frozen=True)
class HardwareRunPlan:
    run_id: str
    actions: tuple[Action, ...]
    geometry: TrackGeometry
    motion: RunMotionPlan
    #: Moves per action index (MOVE, background and point DAQs).
    moves: Mapping[int, tuple[MoveSpec, ...]]
    #: Treatment steps per DG/ARM action index, with move steps resolved to MoveSpec.
    treatments: Mapping[int, tuple[Any, ...]]


@dataclass(frozen=True)
class RunResult:
    state: str  # "finished", "aborted" or "failed"
    records: tuple[dict[str, Any], ...]
    pauses: tuple[dict[str, Any], ...]
    error: str = ""
    safe_state_errors: tuple[str, ...] = ()


def home_direction(geometry: TrackGeometry) -> str:
    """Direction toward the home switch: VP falls toward home for vp_sign "negative"."""
    return "-" if geometry.vp_sign == "negative" else "+"


class _PlanBuilder:
    def __init__(self, geometry: TrackGeometry, controller: TrackController, settings: RunMotionSettings):
        self.geometry = geometry
        self.controller = controller
        self.settings = settings
        self.stations: set[StationKind] = set()
        self.tray = False
        self.problems: list[str] = []
        self.targets: dict[tuple[int, tuple[str, ...]], RunTarget] = {}
        self.home = False

    def profile(self, velocity_cm_s: float, what: str) -> TrackProfile:
        if isinstance(velocity_cm_s, bool) or not isinstance(velocity_cm_s, (int, float)) or not isfinite(velocity_cm_s) \
                or velocity_cm_s <= 0:
            raise RunPlanError(f"{what}: the velocity must be a positive number of cm/s")
        limits = self.controller.limits
        speed, _capped = smc25_speed(velocity_cm_s, self.geometry, limits.max_speed)
        profile = TrackProfile(self.settings.accel, self.settings.decel, min(self.settings.base, speed), speed)
        try:
            self.controller.profile_commands(profile.accel, profile.decel, profile.base, profile.max_speed)
        except ValueError as exc:
            raise RunPlanError(f"{what}: {exc}") from exc
        return profile

    def target(self, label: str, position_cm: float, velocity_cm_s: float, station: StationKind | None) -> MoveSpec:
        if station is not None:
            self.stations.add(station)
        problem = self.geometry.travel_problem(position_cm, label)
        if problem:
            raise RunPlanError(problem)
        profile = self.profile(velocity_cm_s, label)
        steps = cm_to_steps(position_cm, self.geometry)
        try:
            encode_smc25_position(steps)
        except ValueError as exc:
            raise RunPlanError(f"{label}: {exc}") from exc
        key = (steps, profile.commands)
        self.targets.setdefault(key, RunTarget(label, steps, round(position_cm, 6), float(velocity_cm_s), profile.commands))
        return MoveSpec(label, steps=steps, position_cm=position_cm, velocity_cm_s=float(velocity_cm_s), profile=profile)

    def station(self, kind: StationKind, velocity_cm_s: float, label: str | None = None) -> MoveSpec:
        return self.target(label or kind.value, self.geometry.station(kind).position_cm, velocity_cm_s, kind)


def _number(value: Any, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
        raise RunPlanError(f"{what} must be a finite number")
    return float(value)


def _daq_count(action: Action) -> int:
    count = action.parameters.get("daqs_to_average")
    if type(count) is not int or not 1 <= count <= 100:
        raise RunPlanError(f"{action.purpose or action.opcode.value}: daqs_to_average must be 1 to 100")
    return count


def _background_index(action: Action) -> int:
    index = action.parameters.get("background_index")
    if index not in (1, 2) or isinstance(index, bool):
        raise RunPlanError(f"{action.purpose or 'background'}: background_index must be 1 or 2")
    return index


def _points(action: Action, geometry: TrackGeometry) -> list[dict[str, Any]]:
    points = action.parameters.get("points")
    if not isinstance(points, (list, tuple)) or not points:
        raise RunPlanError(f"{action.purpose or action.daq_type.value}: the action lists no points")
    squid = geometry.station(StationKind.SQUID).position_cm
    checked = []
    for point in points:
        if not isinstance(point, Mapping):
            raise RunPlanError("each point needs position_cm and reference_cm")
        position = _number(point.get("position_cm"), "position_cm")
        reference = _number(point.get("reference_cm"), "reference_cm")
        expected = squid - geometry.away_sign * position
        if abs(reference - expected) > _REFERENCE_TOLERANCE_CM:
            raise RunPlanError(
                f"point {position:g} cm: reference_cm {reference:g} does not put it under the SQUID "
                f"(the Translation Data give {expected:g} cm)"
            )
        holder = point.get("holder")
        if holder is not None and (type(holder) is not int or holder < 1):
            raise RunPlanError("holder must be a holder number or null")
        checked.append({"position_cm": position, "reference_cm": reference, "holder": holder})
    return checked


def _is_move_step(step: Any) -> bool:
    return getattr(step, "kind", None) == "move"


def prepare_hardware_run(
    actions: Sequence[Action], geometry: TrackGeometry, controller: TrackController, *, run_id: str,
    settings: RunMotionSettings | None = None, treatment_driver: TreatmentDriver | None = None,
) -> HardwareRunPlan:
    """Resolve every move of the run and refuse what cannot run, without any I/O."""
    actions = tuple(actions)
    if any(not isinstance(action, Action) for action in actions):
        raise RunPlanError("actions must be Action values")
    builder = _PlanBuilder(geometry, controller, settings or RunMotionSettings())
    moves: dict[int, tuple[MoveSpec, ...]] = {}
    treatments: dict[int, tuple[Any, ...]] = {}
    for index, action in enumerate(actions):
        opcode = action.opcode
        what = f"action {index + 1} ({action.purpose or opcode.value})"
        if opcode is ActionOpcode.MOVE:
            target = action.move_target
            if target is MoveTarget.HOME:
                builder.home = True
                moves[index] = (MoveSpec("Home", home=True),)
            elif target in (MoveTarget.LOAD, MoveTarget.UNLOAD):
                moves[index] = (builder.station(
                    StationKind.LOAD_UNLOAD, geometry.load_unload_velocity_cm_s, f"{target.value} station",
                ),)
            elif target is MoveTarget.MEASURE and "reference_cm" in action.parameters:
                holder = action.parameters.get("holder")
                builder.stations.add(StationKind.SQUID)
                builder.tray |= holder is not None
                label = f"Holder {holder} at the SQUID" if holder is not None else "Measure position"
                moves[index] = (builder.target(
                    label, _number(action.parameters["reference_cm"], f"{what} reference_cm"),
                    geometry.sensor_velocity_cm_s, None,
                ),)
            else:
                # MEASURE without a reference: the DAQ actions that follow carry the positions.
                moves[index] = ()
        elif opcode is ActionOpcode.SQUID_DAQ:
            _daq_count(action)
            if action.daq_type is DAQType.BACKGROUND:
                background = _background_index(action)
                kind = StationKind.BACKGROUND_1 if background == 1 else StationKind.BACKGROUND_2
                moves[index] = (builder.station(kind, geometry.background_velocity_cm_s),)
            else:
                builder.stations.add(StationKind.SQUID)
                specs = []
                for point in _points(action, geometry):
                    builder.tray |= point["holder"] is not None
                    holder = f" holder {point['holder']}" if point["holder"] is not None else ""
                    specs.append(builder.target(
                        f"{action.daq_type.value}{holder} {point['position_cm']:g} cm",
                        point["reference_cm"], geometry.sensor_velocity_cm_s, None,
                    ))
                moves[index] = tuple(specs)
        elif opcode in (ActionOpcode.DG, ActionOpcode.ARM):
            if treatment_driver is None:
                raise RunPlanError(f"{what}: AF/ARM treatments need the treatment driver, which is not connected")
            steps = []
            for step in tuple(treatment_driver.plan(action)):
                if _is_move_step(step):
                    station = getattr(step, "station", None)
                    if not isinstance(station, StationKind):
                        raise RunPlanError(f"{what}: a treatment move needs a StationKind station")
                    steps.append(builder.station(station, getattr(step, "velocity_cm_s", None), f"{station.value} ({opcode.value})"))
                else:
                    steps.append(step)
            treatments[index] = tuple(steps)
        elif opcode in (ActionOpcode.PAUSE, ActionOpcode.SAVE, ActionOpcode.DONE):
            pass
        else:
            raise RunPlanError(f"{what}: {opcode.value} is not supported on the instrument yet")
    missing = missing_setup(geometry, tray=builder.tray, stations=sorted(builder.stations, key=list(StationKind).index),
                            run=False)
    if missing:
        raise RunPlanError("Set Up values still placeholders: " + "; ".join(missing))
    low_cm, high_cm = geometry.travel_cm
    limit_steps = tuple(sorted((cm_to_steps(low_cm, geometry), cm_to_steps(high_cm, geometry))))
    home = controller.home_commands(1, direction=home_direction(geometry)) if builder.home else ()
    try:
        motion = RunMotionPlan(run_id, tuple(builder.targets.values()), home, limit_steps, (low_cm, high_cm))
    except ValueError as exc:
        raise RunPlanError(str(exc)) from exc
    return HardwareRunPlan(
        run_id, actions, geometry, motion, MappingProxyType(moves), MappingProxyType(treatments),
    )


# -- executor -------------------------------------------------------------------


def _mean_std(values: Sequence[float]) -> tuple[float, float]:
    n = len(values)
    mean = sum(values) / n
    if n < 2:
        return mean, 0.0
    # Sample standard deviation (N - 1), LabVIEW Std Deviation and Variance.vi default weighting.
    return mean, sqrt(sum((v - mean) ** 2 for v in values) / (n - 1))


class HardwareRunExecutor:
    """Run one prepared action list on the instrument. Qt-free; wrap it in a worker thread.

    Callbacks (all optional, called on the run thread):

    * ``on_reading(record)``: one READING_KEYS dict per background or point, ``source="hardware"``.
    * ``on_action(event)``: ``{"index", "action", "status", "detail"}`` with status
      ``start``, ``done``, ``skipped`` or ``resumed``.
    * ``on_state(state, detail)``: ``running``, ``paused``, ``finished``, ``aborted``, ``failed``.
    * ``on_save(action, records)``: SAVE checkpoint; an exception here fails the run.
    * ``on_pause(action) -> PauseResume | None``: blocks until the operator resumes; None stops the run.
    * ``confirm_treatment(action)``: the operator's confirmation of one DG/ARM treatment;
      a falsy value stops the run, a truthy one is handed to the driver's coil steps.

    ``clock`` (monotonic seconds), ``sleep`` and ``now`` (UTC datetime) are injectable for tests;
    the default sleep returns early when the run is aborted.
    """

    def __init__(
        self, plan: HardwareRunPlan, authorization: RunAuthorization, controller: TrackController,
        squid_transport: SerialTransport, calibration: SquidRunCalibration, *,
        treatment_driver: TreatmentDriver | None = None,
        confirm_treatment: Callable[[Action], Any] | None = None,
        on_pause: Callable[[Action], PauseResume | None] | None = None,
        on_save: Callable[[Action, tuple[dict[str, Any], ...]], None] | None = None,
        on_reading: Callable[[dict[str, Any]], None] | None = None,
        on_action: Callable[[dict[str, Any]], None] | None = None,
        on_state: Callable[[str, str], None] | None = None,
        clock: Callable[[], float] = monotonic,
        sleep: Callable[[float], None] | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ):
        self.plan = plan
        self.authorization = authorization
        self.controller = controller
        self.squid = squid_transport
        self.calibration = calibration
        self.treatment_driver = treatment_driver
        self.confirm_treatment = confirm_treatment
        self.on_pause = on_pause
        self.on_save = on_save
        self._on_reading = on_reading
        self._on_action = on_action
        self._on_state = on_state
        self._clock = clock
        self._sleep = sleep
        self._now = now
        self._abort = Event()
        self._abort_reason = ""
        self._safe_lock = Lock()
        self._safe_done = False
        self._started = False
        self._run_start = 0.0
        self._meter: AxisVector | None = None
        self.records: list[dict[str, Any]] = []
        self.pauses: list[dict[str, Any]] = []
        self.safe_state_errors: tuple[str, ...] = ()
        self._squid_commands = frozenset(
            {FEEDBACK_PULSE, *(step.command for step in acquisition_plan(calibration.ranges))}
        )
        self._validate()

    # -- refusal before anything is sent ---------------------------------------

    def _validate(self) -> None:
        plan, authorization = self.plan, self.authorization
        if not isinstance(plan, HardwareRunPlan):
            raise RunPlanError("prepare the run with prepare_hardware_run")
        if not isinstance(authorization, RunAuthorization):
            raise RunPlanError("a hardware run needs the operator's run authorization")
        if authorization.plan.digest != plan.motion.digest or authorization.run_id != plan.run_id:
            raise RunPlanError("the run authorization was confirmed for a different motion plan")
        if not authorization.active:
            raise RunPlanError("the run authorization has ended; confirm the run again")
        if authorization.transport is not self.controller.transport:
            raise RunPlanError("the run authorization belongs to another track session")
        if not isinstance(self.calibration, SquidRunCalibration):
            raise RunPlanError("a hardware run needs the SQUID calibration")
        squid = self.squid
        if not isinstance(squid, SerialTransport) or squid._targets_track() or squid is self.controller.transport:
            raise RunPlanError("the SQUID transport must not be the track port")
        if not squid.is_open:
            raise RunPlanError("open the SQUID port before the run")
        opcodes = {action.opcode for action in plan.actions}
        if opcodes & {ActionOpcode.DG, ActionOpcode.ARM}:
            if self.treatment_driver is None or self.confirm_treatment is None:
                raise RunPlanError("AF/ARM treatments need the treatment driver and a per-treatment confirmation")
        if ActionOpcode.PAUSE in opcodes and self.on_pause is None:
            raise RunPlanError("a PAUSE action needs the operator's resume dialog")
        first_move = next((
            step for index in range(len(plan.actions))
            for step in (*plan.moves.get(index, ()), *plan.treatments.get(index, ()))
            if isinstance(step, MoveSpec)
        ), None)
        if first_move is not None and not first_move.home and not self.controller.homed:
            raise RunPlanError("the run starts with a move but the track was not homed in this session")

    # -- public ------------------------------------------------------------------

    @property
    def aborted(self) -> bool:
        return self._abort.is_set()

    def abort(self, reason: str = "Stopped by the operator") -> None:
        """STOP from any thread: halt motion first, then the treatment safe state, then revoke."""
        self._abort_reason = self._abort_reason or reason
        self._abort.set()
        self._safe_state()

    def run(self) -> RunResult:
        if self._started:
            raise HardwareRunError("an executor runs once")
        self._started = True
        if self._abort.is_set():
            self.authorization.revoke()
            return self._result("aborted", self._abort_reason)
        self._run_start = self._clock()
        self._state("running")
        try:
            for index, action in enumerate(self.plan.actions):
                self._check_abort()
                self._action(index, action, "start")
                self._execute(index, action)
                self._action(index, action, "done")
        except Exception as exc:
            stopped = self._abort.is_set() or isinstance(exc, (RunAborted, TrackStopped))
            reason = (self._abort_reason or str(exc)) if stopped else f"{type(exc).__name__}: {exc}"
            if not stopped:
                _LOG.exception("Hardware run failed")
            self._safe_state()
            state = "aborted" if stopped else "failed"
            self._state(state, reason)
            return self._result(state, reason)
        finally:
            self.authorization.revoke()
        self._state("finished")
        return self._result("finished")

    # -- internals ---------------------------------------------------------------

    def _result(self, state: str, error: str = "") -> RunResult:
        return RunResult(state, tuple(self.records), tuple(self.pauses), error, self.safe_state_errors)

    def _safe_state(self) -> None:
        with self._safe_lock:
            if self._safe_done:
                return
            self._safe_done = True
        errors: list[str] = []
        try:
            self.controller.abort()  # "." immediate abort; motion stops before anything else
        except Exception as exc:
            errors.append(f"track abort (.) failed: {exc}")
            try:
                self.controller.stop()  # "Q" ramped stop as the fallback
            except Exception as stop_exc:
                errors.append(f"track stop (Q) failed: {stop_exc}")
        if self.treatment_driver is not None:
            try:
                self.treatment_driver.safe_state()
            except Exception as exc:
                errors.append(f"treatment safe state failed: {exc}")
        self.authorization.revoke()
        self.safe_state_errors = tuple(errors)
        for error in errors:
            _LOG.error("Hardware run safe state: %s", error)

    def _check_abort(self) -> None:
        if self._abort.is_set():
            raise RunAborted(self._abort_reason or "Stopped by the operator")

    def _wait(self, seconds: float) -> None:
        if seconds > 0:
            if self._sleep is None:
                self._abort.wait(seconds)
            else:
                self._sleep(seconds)
        self._check_abort()

    def _notify(self, callback, *args) -> None:
        if callback is None:
            return
        try:
            callback(*args)
        except Exception:
            _LOG.exception("Hardware run callback failed")

    def _state(self, state: str, detail: str = "") -> None:
        self._notify(self._on_state, state, detail)

    def _action(self, index: int, action: Action, status: str, detail: Any = None) -> None:
        self._notify(self._on_action, {"index": index, "action": action, "status": status, "detail": detail})

    def _execute(self, index: int, action: Action) -> None:
        opcode = action.opcode
        if opcode is ActionOpcode.MOVE:
            for spec in self.plan.moves.get(index, ()):
                self._move(spec)
        elif opcode is ActionOpcode.SQUID_DAQ:
            self._squid_daq(index, action)
        elif opcode in (ActionOpcode.DG, ActionOpcode.ARM):
            self._treatment(index, action)
        elif opcode is ActionOpcode.PAUSE:
            self._pause(index, action)
        elif opcode is ActionOpcode.SAVE:
            if self.on_save is not None:
                self.on_save(action, tuple(self.records))
        elif opcode is ActionOpcode.DONE:
            pass
        else:  # prepare_hardware_run refuses these; never reached with a prepared plan
            raise RunPlanError(f"{opcode.value} is not supported on the instrument")

    def _move(self, spec: MoveSpec) -> None:
        self._check_abort()
        if spec.home:
            self.controller.run_home(authorization=self.authorization)
        else:
            self.controller.move_absolute_in_run(spec.steps, spec.profile, authorization=self.authorization)
        self._check_abort()

    def _treatment(self, index: int, action: Action) -> None:
        driver = self.treatment_driver
        if driver is None or self.confirm_treatment is None:
            raise RunPlanError("AF/ARM treatments need the treatment driver and a per-treatment confirmation")
        consent = self.confirm_treatment(action)
        if not consent:
            raise RunAborted(f"{action.purpose or action.opcode.value}: the operator declined the treatment")
        self._check_abort()
        for step in self.plan.treatments.get(index, ()):
            self._check_abort()
            if isinstance(step, MoveSpec):
                self._move(step)
            else:
                driver.run_coil_step(step, consent)
        self._check_abort()

    def _pause(self, index: int, action: Action) -> None:
        self._state("paused", action.purpose or "operator pause")
        resume = self.on_pause(action)
        self._check_abort()
        if not isinstance(resume, PauseResume):
            raise RunAborted("the operator did not resume the run")
        record = {
            "run_id": self.plan.run_id, "action_index": index, "sample_id": action.sample_id,
            "offline": action.parameters.get("offline"), "offline_treatment": resume.offline_treatment,
            "value": resume.value, "comment": str(resume.comment)[:PAUSE_COMMENT_LENGTH],
            "timestamp": self._now().isoformat(),
        }
        self.pauses.append(record)
        self._action(index, action, "resumed", record)
        self._state("running")

    # -- SQUID --------------------------------------------------------------------

    def _squid_exchange(self, command: str, reply_bytes: int) -> str:
        if command not in self._squid_commands:
            raise TrackCommandDenied(f"{command!r} is not a SQUID run command")
        self._check_abort()
        self.squid.write(command)
        return self.squid.read_until() if reply_bytes else ""

    def _one_daq(self) -> tuple[AxisVector, AxisVector]:
        """SQUID DAQ.vi: latch, wait, read counters (1x range) and analog; returns signed counters, analog."""
        ranges = self.calibration.ranges
        counters = {axis: 0.0 for axis in _AXES}
        analog = {axis: 0.0 for axis in _AXES}
        for step in acquisition_plan(ranges):
            reply = self._squid_exchange(step.command, step.expected_reply_bytes)
            if step.expected_reply_bytes:
                axis = SquidAxis(step.command[0])
                if step.command.endswith("SC"):
                    counters[axis] = float(parse_counter_reply(reply))
                else:
                    analog[axis] = parse_analog_reply(reply, axis)
            self._wait(step.delay_after_s)
        sign = self.calibration.reading_sign
        return (
            AxisVector(*(sign * counters[axis] for axis in _AXES)),
            AxisVector(*(sign * analog[axis] for axis in _AXES)),
        )

    def _acquire(self, count: int) -> tuple[list[tuple[AxisVector, AxisVector]], float]:
        started = self._clock()
        samples = [self._one_daq() for _ in range(count)]
        middle = (started + self._clock()) / 2
        return samples, middle - self._run_start

    def _squid_daq(self, index: int, action: Action) -> None:
        params = action.parameters
        count = _daq_count(action)
        delay = params.get("delay_after_move_s", self.plan.geometry.delay_after_move_s)
        delay = _number(delay, "delay_after_move_s")
        specs = self.plan.moves.get(index, ())
        if action.daq_type is DAQType.BACKGROUND:
            background = _background_index(action)
            self._move(specs[0])
            self._wait(delay)
            extra: dict[str, Any] = {}
            if background == 1:
                # SQUID DAQ.vi Bkgnd #1: pulse-reset all feedback loops, wait 4000 ms, then the DAQs
                # become the meter offsets (subtraction bypassed for the capture).
                self._squid_exchange(FEEDBACK_PULSE, 0)
                self._wait(METER_SETTLE_S)
                samples, elapsed = self._acquire(count)
                ranges = self.calibration.ranges
                raws = [calculate_measurement(c, a, AxisVector(0, 0, 0), AxisVector(1, 1, 1), ranges,
                                              background_capture=True).raw for c, a in samples]
                self._meter = AxisVector(*(_mean_std([getattr(r, n) for r in raws])[0] for n in "xyz"))
                cal = self.calibration.vector
                extra = {
                    "meter_raw": [self._meter.x, self._meter.y, self._meter.z],
                    "x_meter": self._meter.x * cal.x, "y_meter": self._meter.y * cal.y,
                    "z_meter": self._meter.z * cal.z,
                }
            else:
                samples, elapsed = self._acquire(count)
            self._emit(action, samples, elapsed, background_index=background, position_cm=None,
                       holder=params.get("holder"), spec=specs[0], extra=extra)
            return
        for spec, point in zip(specs, _points(action, self.plan.geometry)):
            self._move(spec)
            self._wait(delay)
            samples, elapsed = self._acquire(count)
            self._emit(action, samples, elapsed, background_index=None, position_cm=point["position_cm"],
                       holder=point["holder"], spec=spec, extra={})

    def _emit(
        self, action: Action, samples, elapsed: float, *, background_index: int | None,
        position_cm: float | None, holder: int | None, spec: MoveSpec, extra: Mapping[str, Any],
    ) -> None:
        meter = self._meter or AxisVector(0, 0, 0)
        ranges = self.calibration.ranges
        moments = [
            calculate_measurement(c, a, meter, self.calibration.vector, ranges).moment for c, a in samples
        ]
        params = action.parameters
        record: dict[str, Any] = {
            "run_id": self.plan.run_id,
            "sample_id": action.sample_id,
            "subject": params.get("subject", SUBJECT_SAMPLE),
            "measurement_mode": params.get("measurement_mode", params.get("mode")),
            "daq_type": action.daq_type.value,
            # Groups the measurement's backgrounds and readings for the correction
            # chain (services/run_processing.py).
            "measurement_id": params.get("measurement_id"),
            "tray_name": params.get("tray_name"),
            "background_index": background_index,
            "position_cm": position_cm,
            "holder": holder,
            "n_averaged": len(moments),
        }
        for name in "xyz":
            mean, std = _mean_std([getattr(m, name) for m in moments])
            record[name] = mean
            record[f"{name}_std"] = std
        record["elapsed_s"] = elapsed
        record["timestamp"] = self._now().isoformat()
        record["source"] = "hardware"
        record["reference_cm"] = spec.position_cm
        record["track_steps"] = spec.steps
        record["meter_captured"] = self._meter is not None
        record["reading_sign"] = self.calibration.reading_sign
        record.update(extra)
        self.records.append(record)
        self._notify(self._on_reading, dict(record))
