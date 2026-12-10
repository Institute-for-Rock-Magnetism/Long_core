"""Operator-supervised SMC25 commissioning, independent of the run engine."""

from __future__ import annotations

from collections import deque
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, replace
from datetime import datetime, timezone
import logging
from threading import Condition, Event, Lock, Thread
from time import monotonic
from typing import Callable

from ..domain.twin import TRACK_POLL_INTERVAL, TrackSample
from ..infrastructure.config import Subsystem, TrackCommissioningLimits
from ..infrastructure.probe import ProbeCapture, ProbeStepResult
from ..infrastructure.protocols import (
    SampleHandlerCommands as Commands, Smc25PollCode, decode_smc25_position, encode_smc25_position,
    parse_smc25_poll,
)
from ..infrastructure.serial_transport import (
    MotionAuthorization, RunAuthorization, SerialTransport, TrackCommandDenied,
)

_LOG = logging.getLogger(__name__)


class TrackError(RuntimeError):
    """An SMC25 or legacy LabVIEW sample-handler error."""

    def __init__(self, code: int, message: str):
        self.code = code
        super().__init__(f"{code}: {message}")


class TrackStopped(RuntimeError):
    """The operator interrupted a track operation."""


@dataclass(frozen=True, slots=True)
class TrackIdentity:
    controller_id: int
    revision: int


@dataclass(frozen=True, slots=True)
class TrackProfile:
    accel: int
    decel: int
    base: int
    max_speed: int

    @property
    def commands(self) -> tuple[str, ...]:
        return (
            Commands.acceleration(self.accel), Commands.deceleration(self.decel),
            Commands.base_rate(self.base), Commands.maximum_speed(self.max_speed),
        )


@dataclass(frozen=True, slots=True)
class TrackMotion:
    poll: Smc25PollCode
    position: int
    remaining: int


@dataclass(frozen=True, slots=True)
class TrackStatus(TrackMotion):
    inputs: int
    profile: TrackProfile


@dataclass(frozen=True, slots=True)
class StagedTrackMove:
    steps: int
    direction: str

    @property
    def signed_steps(self) -> int:
        return self.steps if self.direction == "+" else -self.steps


class TrackController:
    """Synchronous operations for a commissioning worker, with independent stops.

    The caller owns the transport session and supplies UI-issued authorizations.
    Create a controller per port session. STOP and ABORT can run on another
    thread while the active operation waits for a controller reply.
    """

    POLL_INTERVAL = TRACK_POLL_INTERVAL
    OBSERVER_IDLE_TIMEOUT = 2.0
    HOME_SEARCH_STEPS = 170_000  # Approximate full track travel for the timeout.
    HOME_TOLERANCE = 1  # Live VP capture includes a one-step negative reading.
    HOME_AWAY_LIMIT = 200

    def __init__(
        self, transport: SerialTransport, limits: TrackCommissioningLimits | None = None,
        observer: Callable[[TrackSample], None] | None = None,
    ):
        if not transport._targets_track():
            raise ValueError("TrackController requires a TRACK transport")
        self.transport = transport
        self._session_key = transport.session_key
        self.limits = limits or TrackCommissioningLimits()
        self._staged_move: StagedTrackMove | None = None
        self._homed = False
        self._refresh_required = False
        self.last_position: int | None = None
        self.stop_failed = False
        self.last_motion: TrackMotion | None = None
        self._operation_lock = Lock()
        self._state_lock = Lock()
        self._stop_lock = Lock()
        self._stopped = Event()
        self._stops_pending = 0
        self._capture_lock = Lock()
        self._capture_started: datetime | None = None
        self._capture_steps: list[ProbeStepResult | None] = []
        self._observer = observer
        self._observations: deque[TrackSample] = deque()
        self._observation_ready = Condition(self._state_lock)
        self._dispatching = False
        self._observed = TrackSample(0.0)

    @contextmanager
    def _operation(self):
        with self._operation_lock:
            try:
                yield
            except TrackError as exc:
                self._observe("fault", message=str(exc))
                raise

    def _observe(self, event: str, **changes) -> None:
        with self._observation_ready:
            observer = self._observer
            if observer is None or (event in {"monitor", "home"} and self._stopped.is_set()):
                return
            sample = replace(
                self._observed, t=monotonic(), event=event, homed=self.homed,
                refresh_required=self._refresh_required, stop_failed=self.stop_failed, **changes,
            )
            self._observed = sample
            self._observations.append(sample)
            if self._dispatching:
                self._observation_ready.notify()
                return
            self._dispatching = True
        # Dispatch separately so a slow observer cannot delay controller polling.
        try:
            Thread(target=self._dispatch_observations, args=(observer,), daemon=True).start()
        except Exception:
            with self._state_lock:
                self._dispatching = False
                self._observations.clear()
            _LOG.exception("Could not dispatch track observations")

    def _dispatch_observations(self, observer: Callable[[TrackSample], None]) -> None:
        while True:
            with self._observation_ready:
                self._observation_ready.wait_for(
                    lambda: self._observations or self._observer is None, self.OBSERVER_IDLE_TIMEOUT,
                )
                if not self._observations:
                    self._dispatching = False
                    return
                sample = self._observations.popleft()
            try:
                observer(sample)
            except Exception:
                _LOG.exception("Track observer failed")

    def close_observer(self) -> None:
        """Discard queued observations and wake the dispatcher for teardown."""
        with self._observation_ready:
            self._observer = None
            self._observations.clear()
            self._observation_ready.notify()

    @property
    def staged_move(self) -> StagedTrackMove | None:
        return self._staged_move if self._session_key is self.transport.session_key else None

    @property
    def homed(self) -> bool:
        return self._homed and self._session_key is self.transport.session_key

    @property
    def refresh_required(self) -> bool:
        return self._refresh_required

    def _exchange(
        self, command: str, *, lines: int = 0,
        authorization: MotionAuthorization | None = None,
    ) -> str:
        started = monotonic()
        with self._capture_lock:
            if self._capture_started is None:
                self._capture_started = datetime.now(timezone.utc)
            index = len(self._capture_steps)
            self._capture_steps.append(None)
        tx = b""
        reply = ""
        note = ""
        try:
            with self._state_lock if authorization is not None else nullcontext():
                if authorization is not None and self._stopped.is_set():
                    raise TrackStopped("Track stopped by the operator")
                frame = self.transport._frame(command, authorization=authorization)
                sent = self.transport.write(command, authorization=authorization)
            tx = frame[:sent]
            if sent != len(frame):
                raise TrackError(9001, f"incomplete serial write for {command}")
            for _ in range(lines):
                part = self.transport.read_raw_until()
                reply += part
                if not part.endswith("\r\n"):
                    raise TrackError(9001, f"serial timeout waiting for {command}")
            return reply
        except Exception as exc:
            note = str(exc)
            raise
        finally:
            raw = reply.encode("ascii", errors="surrogateescape")
            result = ProbeStepResult(
                "track commissioning", command, tx.hex(" "), len(raw), raw.hex(" "),
                reply, round((monotonic() - started) * 1000), not note, note,
            )
            with self._capture_lock:
                self._capture_steps[index] = result

    def drain_capture(self, *, ok: bool = True) -> ProbeCapture | None:
        """Collect completed exchanges when both commissioning workers are idle."""
        with self._capture_lock:
            if self._capture_started is None or None in self._capture_steps:
                return None
            steps = tuple(self._capture_steps)
            capture = ProbeCapture(
                Subsystem.TRACK.value, self.transport.profile.to_dict(),
                self._capture_started.isoformat(), steps, ok=ok and all(step.ok for step in steps),
            )
            self._capture_started = None
            self._capture_steps.clear()
            return capture

    @staticmethod
    def _decimal(reply: str) -> int:
        value = reply.strip()
        if not value.isascii() or not value.isdecimal() or len(value) > 8:
            raise TrackError(9001, f"invalid numeric reply {reply!r}")
        return int(value)

    def _verify(self, code: str) -> int:
        return self._decimal(self._exchange(Commands.verify(code), lines=1))

    def _poll(self) -> Smc25PollCode:
        poll = parse_smc25_poll(self._exchange(Commands.poll(), lines=1))
        if self._observer is not None:
            with self._state_lock:
                self._observed = replace(self._observed, poll_code=poll.name)
        return poll

    def _position(self) -> int:
        # 2G Sample Handler Position.vi and the live SMC25 VP capture.
        return decode_smc25_position(self._verify("P"))

    def _profile(self) -> TrackProfile:
        return TrackProfile(*(self._verify(code) for code in "ADBM"))

    def _identity(self) -> TrackIdentity:
        # 2G Sample Handler Driver.vi checks the first ID line against 25/35/36.
        model, revision = self._exchange(Commands.identify(), lines=2).splitlines()
        if model.strip() not in {"25", "35", "36"}:
            raise TrackError(6511, f"unexpected SMC25 ID {model!r}")
        return TrackIdentity(int(model), self._decimal(revision))

    def verify_identity(self) -> TrackIdentity:
        with self._operation():
            return self._identity()

    def read_status(self) -> TrackStatus:
        with self._operation():
            with self._state_lock:
                self.last_position = None
            poll = self._poll()
            if poll is Smc25PollCode.HARD_LIMIT:
                self._invalidate_reference()
            status = TrackStatus(
                poll, self._position(), self._verify("G"),
                self._verify("I"), self._profile(),
            )
            with self._state_lock:
                if (
                    not self._stops_pending and not self.stop_failed and not status.remaining
                    and poll in (Smc25PollCode.NORMAL, Smc25PollCode.MOVE_COMPLETE)
                ):
                    self.last_position = status.position
                    self._refresh_required = False
            hard_limit = poll is Smc25PollCode.HARD_LIMIT
            fault = hard_limit or poll.value in "1234"
            self._observe(
                "fault" if fault else "status", position_steps=status.position,
                remaining_steps=status.remaining, inputs=status.inputs, max_speed_steps_s=status.profile.max_speed,
                moving=not hard_limit and (bool(status.remaining) or poll is Smc25PollCode.INDEXING),
                target_steps=None, direction=0, message=poll.name.lower().replace("_", " ") if fault else "",
                motion_verified=True,
            )
        return status

    def profile_commands(self, accel: int, decel: int, base: int, max_speed: int) -> tuple[str, ...]:
        return self._check_profile(TrackProfile(accel, decel, base, max_speed))

    def _check_profile(self, profile: TrackProfile) -> tuple[str, ...]:
        # Validate readback against both controller and commissioning limits.
        commands = profile.commands
        if min(profile.accel, profile.decel) < self.limits.min_accel_decel:
            raise ValueError(f"A and D must be at least {self.limits.min_accel_decel}")
        if not profile.base <= profile.max_speed <= self.limits.max_speed:
            raise ValueError(f"B must be at most M, and M at most {self.limits.max_speed}")
        return commands

    def _begin(self, commands: tuple[str, ...], authorization: MotionAuthorization) -> None:
        with self._state_lock:
            if self._stops_pending:
                raise TrackStopped("Track stop in progress")
            if self.stop_failed:
                raise TrackError(9001, "retry ABORT after the failed stop write")
            if self._refresh_required:
                raise TrackError(6509, "Refresh track status before more motion")
            self.transport.check_motion_frames(commands, authorization)
            if self._session_key is not self.transport.session_key:
                self._homed = False
                self._staged_move = None
                self._session_key = self.transport.session_key
            self._stopped.clear()
        self._identity()
        self._require_idle()

    def _require_idle(self) -> None:
        # The live capture shows that % consumes its pending message. Clear old
        # completion before issuing motion and surface any pending fault.
        poll = self._poll()
        self._check_poll(poll)
        if poll is Smc25PollCode.INDEXING or self._verify("G"):
            raise TrackError(6503, "track is already moving")

    def _set_profile(self, profile: TrackProfile, authorization: MotionAuthorization) -> TrackProfile:
        accel, decel, base, maximum = profile.commands
        # Keep B <= M through the transition when raising B above the old M.
        rates = (maximum, base) if profile.base > self._verify("M") else (base, maximum)
        for command in (accel, decel, *rates):
            self._exchange(command, authorization=authorization)
        self._check_poll(self._poll())
        actual = self._profile()
        if actual != profile:
            raise TrackError(6502, f"profile readback {actual} differs from {profile}")
        return actual

    def set_profile(
        self, accel: int, decel: int, base: int, max_speed: int, *,
        authorization: MotionAuthorization,
    ) -> TrackProfile:
        commands = self.profile_commands(accel, decel, base, max_speed)
        with self._operation():
            self._begin(commands, authorization)
            return self._set_profile(TrackProfile(accel, decel, base, max_speed), authorization)

    def stage_commands(self, steps: int, direction: int | str) -> tuple[str, str]:
        command = Commands.relative_move(steps)
        if not self.limits.min_relative_steps <= steps <= self.limits.max_relative_steps or steps % 10:
            raise ValueError(
                f"move must be {self.limits.min_relative_steps}–{self.limits.max_relative_steps} "
                "steps and a multiple of 10"
            )
        return Commands.direction(direction), command

    def _stage_relative(self, steps: int, direction: int | str, authorization: MotionAuthorization) -> StagedTrackMove:
        with self._state_lock:
            self._staged_move = None
        commands = self.stage_commands(steps, direction)
        self._begin(commands, authorization)
        for command in commands:
            self._exchange(command, authorization=authorization)
        self._check_poll(self._poll())
        programmed = self._verify("N")
        if programmed != steps:
            raise TrackError(6502, f"VN reported {programmed} steps, expected {steps}")
        with self._state_lock:
            if self._stopped.is_set():
                raise TrackStopped("Track stopped by the operator")
            self._staged_move = StagedTrackMove(steps, commands[0])
            return self._staged_move

    def stage_relative_move(
        self, steps: int, direction: int | str, *, authorization: MotionAuthorization,
    ) -> StagedTrackMove:
        with self._operation():
            return self._stage_relative(steps, direction, authorization)

    def stage_absolute_move(self, position: int, *, authorization: MotionAuthorization) -> StagedTrackMove:
        """Stage a home-referenced target as a bounded, VN-verifiable move."""
        with self._operation():
            if not self.homed:
                raise TrackError(6509, "establish home in this session before staging an absolute target")
            encode_smc25_position(position)
            delta = position - self._position()
            return self._stage_relative(abs(delta), "+" if delta > 0 else "-", authorization)

    def go(self, *, authorization: MotionAuthorization) -> TrackMotion:
        with self._operation():
            with self._state_lock:
                staged = self.staged_move
                self._staged_move = None
            if staged is None:
                raise TrackError(6509, "stage and verify a relative move before GO")
            self._begin((Commands.go(),), authorization)
            profile = self._profile()
            self._check_profile(profile)
            if self._verify("N") != staged.steps:
                raise TrackError(6502, "VN changed after staging")
            start_position = self._position()
            target = start_position + staged.signed_steps
            return self._move(
                Commands.go(), staged.steps / profile.base, authorization, target=target,
                start_position=start_position, direction=staged.direction, max_speed=profile.max_speed,
            )

    def _home_profile(self) -> TrackProfile:
        # Find Home Switch.vi uses A10/D10 and velocity 1000. Commissioning
        # retains the velocity ceiling and uses slower ramps per its limits.
        ramp = self.limits.min_accel_decel
        return TrackProfile(ramp, ramp, 50, min(1000, self.limits.max_speed))

    def home_commands(self, mode: int = 1, *, direction: int | str = "-") -> tuple[str, ...]:
        return (*self._home_profile().commands, Commands.direction(direction), Commands.home(mode))

    def home(
        self, mode: int = 1, *, direction: int | str = "-", allow_positive: bool = False,
        authorization: MotionAuthorization,
    ) -> TrackMotion:
        with self._operation():
            commands = self.home_commands(mode, direction=direction)
            home_direction = commands[-2]
            if home_direction == "+" and allow_positive is not True:
                raise TrackError(6507, "positive homing requires explicit confirmation")
            with self._state_lock:
                self._homed = False
                self._staged_move = None
            self._begin(commands, authorization)
            profile = self._set_profile(self._home_profile(), authorization)
            self._exchange(home_direction, authorization=authorization)
            self._check_poll(self._poll())
            start_position = self._position()
            result = self._move(
                commands[-1], self.HOME_SEARCH_STEPS / profile.max_speed, authorization,
                start_position=start_position, direction=home_direction, max_speed=profile.max_speed,
            )
            with self._state_lock:
                if self._stopped.is_set():
                    raise TrackStopped("Track stopped by the operator")
                self._homed = mode == 1
            self._observe("home", moving=False, remaining_steps=result.remaining, direction=0, message="")
            return result

    # -- run-scoped motion (RunAuthorization, "confirm once per run") ----------

    def run_home(self, *, authorization: RunAuthorization) -> TrackMotion:
        """The home search the operator confirmed for this run (profile, direction, H1)."""
        if not isinstance(authorization, RunAuthorization):
            raise TrackCommandDenied("a run home needs the run authorization")
        confirmed = authorization.plan.home_commands
        if not confirmed:
            raise TrackCommandDenied("the confirmed run does not include a home search")
        direction = confirmed[4]
        if self.home_commands(1, direction=direction) != confirmed:
            raise TrackCommandDenied("the home search differs from the confirmed run")
        if not authorization.active:
            raise TrackCommandDenied("the run authorization has ended")
        # The operator saw the direction in the run confirmation.
        return self.home(1, direction=direction, allow_positive=direction == "+", authorization=authorization)

    def move_absolute_in_run(
        self, target: int, profile: TrackProfile, *, authorization: RunAuthorization,
    ) -> TrackMotion:
        """Move to one confirmed absolute target (P<target>, G) at one confirmed profile.

        The target, its profile and the calibrated limits are checked against
        the run authorization before any frame is written; the transport then
        checks every frame again. Requires home in this transport session.
        """
        if not isinstance(authorization, RunAuthorization):
            raise TrackCommandDenied("a run move needs the run authorization")
        profile_commands = self._check_profile(profile)
        authorization.check_target(target, profile_commands)
        move = Commands.absolute_move(encode_smc25_position(target))
        go = Commands.go()
        with self._operation():
            if not self.homed:
                raise TrackError(6509, "establish home in this session before a run move")
            with self._state_lock:
                self._staged_move = None
            self._begin((move, go, *profile_commands), authorization)
            if self._profile() != profile:
                self._set_profile(profile, authorization)
            start = self._position()
            if start == target:
                with self._state_lock:
                    self.last_position = start
                return TrackMotion(Smc25PollCode.NORMAL, start, 0)
            self._exchange(move, authorization=authorization)
            self._check_poll(self._poll())
            result = self._move(
                go, abs(target - start) / profile.base, authorization, target=target,
                start_position=start, direction="+" if target > start else "-", max_speed=profile.max_speed,
            )
            if result.position != target:
                self._invalidate_reference()
                raise TrackError(6509, f"move ended at VP {result.position}, expected {target}")
            return result

    def _check_poll(self, poll: Smc25PollCode) -> None:
        # Poll.vi maps controller faults to 6501–6504 and reports hard limits.
        if poll.value in "1234":
            raise TrackError(6500 + int(poll.value), poll.name.lower().replace("_", " "))
        if poll is Smc25PollCode.HARD_LIMIT:
            self._invalidate_reference()
            raise TrackError(6512, "hard limit encountered before end of move")

    def _invalidate_reference(self) -> None:
        with self._state_lock:
            self._homed = False
            self._staged_move = None
            self.last_position = None
            self._refresh_required = True

    def _move(
        self, command: str, estimated_seconds: float, authorization: MotionAuthorization,
        *, start_position: int, direction: str, max_speed: int, target: int | None = None,
    ) -> TrackMotion:
        self.last_motion = None
        try:
            self._exchange(command, authorization=authorization)
            deadline = monotonic() + estimated_seconds * 3 + 5
            self._observe(
                "home" if target is None else "monitor", position_steps=start_position, target_steps=target,
                remaining_steps=None, inputs=None, direction=1 if direction == "+" else -1,
                max_speed_steps_s=max_speed, moving=True, motion_verified=False,
                message="Seeking home switch" if target is None else "",
            )
            result = self._monitor(
                deadline, target,
                start_position if target is None else None, direction,
            )
            with self._state_lock:
                if self._stopped.is_set():
                    raise TrackStopped("Track stopped by the operator")
                self.last_position = result.position
            return result
        except TrackStopped:
            raise
        except Exception as exc:
            limit_fault = isinstance(exc, TrackError) and exc.code in (6507, 6512)
            if limit_fault or not self._stopped.is_set():
                try:
                    self.abort()
                except Exception as stop_error:
                    raise TrackError(9001, f"{exc}. ABORT write failed: {stop_error}") from exc
            raise

    def _monitor(
        self, deadline: float, target: int | None, home_start: int | None, home_direction: str,
    ) -> TrackMotion:
        start_poll = monotonic()
        completion_seen = False
        while True:
            if self._stopped.is_set():
                raise TrackStopped("Track stopped by the operator")
            if monotonic() >= deadline:
                raise TrackError(6509, "motion did not complete before the deadline")
            poll = self._poll()
            self._check_poll(poll)
            if self._stopped.is_set():
                raise TrackStopped("Track stopped by the operator")
            position = self._position()
            if home_start is not None:
                # Measure travel opposite the commanded direction from the starting VP.
                displacement = position - home_start
                away_steps = -displacement if home_direction == "+" else displacement
                if away_steps > self.HOME_AWAY_LIMIT:
                    self._invalidate_reference()
                    if self._observer is not None:
                        with self._state_lock:
                            self._observed = replace(self._observed, position_steps=position)
                    raise TrackError(6507, f"moving away from home (VP {home_start} to {position})")
            motion = TrackMotion(poll, position, self._verify("G"))
            self.last_motion = motion
            if self._stopped.is_set():
                raise TrackStopped("Track stopped by the operator")
            completion_seen |= poll is Smc25PollCode.MOVE_COMPLETE
            self._observe(
                "home" if home_start is not None else "monitor", position_steps=motion.position,
                remaining_steps=motion.remaining if home_start is None else None,
                moving=bool(motion.remaining) or poll is Smc25PollCode.INDEXING, motion_verified=True,
            )
            if motion.remaining == 0 and poll is not Smc25PollCode.INDEXING:
                if target is not None and (completion_seen or motion.position == target):
                    return motion
                if target is None and completion_seen:
                    if abs(motion.position) > self.HOME_TOLERANCE:
                        raise TrackError(6509, f"home completed with VP = {motion.position}, expected zero")
                    return TrackMotion(Smc25PollCode.MOVE_COMPLETE, motion.position, motion.remaining)
            start_poll = max(start_poll + self.POLL_INTERVAL, monotonic())
            self._stopped.wait(max(0, min(start_poll, deadline) - monotonic()))

    def _stop(self, command: str) -> None:
        with self._state_lock:
            self._stops_pending += 1
            self._stopped.set()
            self._staged_move = None
            self._homed = False
            self.last_position = None
        error = None
        try:
            with self._stop_lock:
                try:
                    self._exchange(command)
                except Exception as exc:
                    self.stop_failed = True
                    error = exc
                    raise
                else:
                    self.stop_failed = False
        finally:
            with self._state_lock:
                self._stops_pending -= 1
            if error is not None:
                self._observe("fault", message=f"Track stop write failed: {error}", motion_verified=False)
            else:
                self._observe(
                    "stopped", moving=False, target_steps=None, remaining_steps=None, inputs=None, direction=0,
                    motion_verified=False, message="Stop sent. Position is the last observed VP.",
                )

    def stop(self) -> None:
        self._stop(Commands.stop())

    def abort(self) -> None:
        # LabVIEW's homing/search routines use immediate Abort on user stop.
        self._stop(Commands.abort())
