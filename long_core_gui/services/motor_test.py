"""Operator-run SMC25 motor test that covers the LabVIEW manual commands.

The command set follows the 2G Sample Handler Driver.vi enum and the
Track Utilities.vi manual panel (reconstructions/sample_handler/ and
reconstructions/SAMPLE_HANDLER_REVERSE_ENGINEERING.md). Every non-read frame
needs a MotionAuthorization for its exact bytes; STOP (Q) and ABORT (.) are
always available from the base controller.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from time import monotonic

from ..infrastructure.config import MotorTestLimits
from ..infrastructure.probe import ProbeStepResult
from ..infrastructure.protocols import (
    SampleHandlerCommands as Commands, Smc25PollCode, encode_smc25_position, parse_smc25_poll,
)
from ..infrastructure.serial_transport import MotionAuthorization, SerialTransport, _supported_track_write
from .track import TrackController, TrackError, TrackIdentity, TrackMotion, TrackProfile, TrackStatus, TrackStopped

# Frames that start motion need a supervised monitor, so the expert frame
# sender refuses them. Use the move, home and slew operations instead.
MOTION_START_COMMANDS = frozenset({"G", "GF", "H0", "H1", "S"})
# Slew runs at M until a hard limit. Cap M so a wrong direction is survivable.
SLEW_MAX_SPEED = 2000


@dataclass(frozen=True, slots=True)
class MotorTestStatus:
    identity: TrackIdentity
    status: TrackStatus
    outputs: int
    programmed_steps: int


@dataclass(frozen=True, slots=True)
class MotorSettings:
    accel: int
    decel: int
    base: int
    max_speed: int
    jog: int | None = None
    hold: int | None = None

    @property
    def profile(self) -> TrackProfile:
        return TrackProfile(self.accel, self.decel, self.base, self.max_speed)


@dataclass(frozen=True, slots=True)
class FrameResult:
    command: str
    poll: Smc25PollCode


class MotorTestController(TrackController):
    """Superset of the commissioning controller for the Motor test page."""

    def __init__(self, transport: SerialTransport, limits: MotorTestLimits | None = None, observer=None):
        super().__init__(transport, limits or MotorTestLimits(), observer)

    # -- status ---------------------------------------------------------

    def read_full_status(self) -> MotorTestStatus:
        identity = self.verify_identity()
        status = self.read_status()
        with self._operation():
            outputs = self._verify("O")
            programmed = self._verify("N")
        return MotorTestStatus(identity, status, outputs, programmed)

    # -- settings (Set ADV.vi and the Driver.vi setters) -----------------

    def settings_commands(self, settings: MotorSettings) -> tuple[str, ...]:
        self._check_profile(settings.profile)
        extra = []
        if settings.jog is not None:
            extra.append(Commands.slow_jog_speed(settings.jog))
        if settings.hold is not None:
            extra.append(Commands.hold_time(settings.hold))
        return (*settings.profile.commands, *extra)

    def apply_settings(self, settings: MotorSettings, *, authorization: MotionAuthorization) -> TrackProfile:
        commands = self.settings_commands(settings)
        with self._operation():
            self._begin(commands, authorization)
            profile = self._set_profile(settings.profile, authorization)
            for command in commands[4:]:
                self._exchange(command, authorization=authorization)
            self._check_poll(self._poll())
            return profile

    # -- relative and absolute moves (Driver.vi N/P + G/GF) ---------------

    def _check_steps(self, steps: int) -> None:
        low, high = self.limits.min_relative_steps, self.limits.max_relative_steps
        if type(steps) is not int or not low <= steps <= high or steps % 10:
            raise ValueError(f"move must be {low}–{high} steps and a multiple of 10")

    def relative_commands(self, steps: int, direction: int | str, *, wait: bool = False) -> tuple[str, ...]:
        self._check_steps(steps)
        go = Commands.go_and_wait() if wait else Commands.go()
        return Commands.direction(direction), Commands.relative_move(steps), go

    def move_relative(
        self, steps: int, direction: int | str, *, wait: bool = False, authorization: MotionAuthorization,
    ) -> TrackMotion:
        commands = self.relative_commands(steps, direction, wait=wait)
        sign, distance, go = commands
        with self._operation():
            with self._state_lock:
                self._staged_move = None
            self._begin(commands, authorization)
            self._exchange(sign, authorization=authorization)
            self._exchange(distance, authorization=authorization)
            self._check_poll(self._poll())
            if self._verify("N") != steps:
                raise TrackError(6502, f"VN does not match {steps} steps")
            profile = self._profile()
            self._check_profile(profile)
            start = self._position()
            target = start + (steps if sign == "+" else -steps)
            return self._run_move(go, steps, profile, authorization, start=start, target=target, direction=sign)

    def absolute_commands(self, target: int, *, wait: bool = False) -> tuple[str, str]:
        encoded = encode_smc25_position(target)
        go = Commands.go_and_wait() if wait else Commands.go()
        return Commands.absolute_move(encoded), go

    def move_absolute(self, target: int, *, wait: bool = False, authorization: MotionAuthorization) -> TrackMotion:
        """Track Utilities.vi 'Absolute move - P' followed by 'Go - G'."""
        commands = self.absolute_commands(target, wait=wait)
        with self._operation():
            with self._state_lock:
                self._staged_move = None
            self._begin(commands, authorization)
            profile = self._profile()
            self._check_profile(profile)
            start = self._position()
            distance = abs(target - start)
            if distance > self.limits.max_relative_steps:
                raise ValueError(
                    f"target is {distance} steps away; the limit is {self.limits.max_relative_steps}"
                )
            if distance == 0:
                return TrackMotion(Smc25PollCode.NORMAL, start, 0)
            self._exchange(commands[0], authorization=authorization)
            self._check_poll(self._poll())
            return self._run_move(
                commands[1], distance, profile, authorization, start=start, target=target,
                direction="+" if target > start else "-",
            )

    def _run_move(
        self, go: str, steps: int, profile: TrackProfile, authorization: MotionAuthorization,
        *, start: int, target: int, direction: str,
    ) -> TrackMotion:
        estimated = steps / profile.base
        if go == Commands.go():
            return self._move(
                go, estimated, authorization, target=target, start_position=start,
                direction=direction, max_speed=profile.max_speed,
            )
        return self._move_inhibited(
            go, steps / profile.max_speed, estimated, authorization,
            start=start, target=target, direction=direction, max_speed=profile.max_speed,
        )

    def _poll_optional(self) -> Smc25PollCode | None:
        """Send % and accept silence: GF inhibits status until motion stops."""
        started = monotonic()
        self.transport.write(Commands.poll())
        reply = self.transport.read_raw_until()
        self._record("%", reply, started, "" if reply.endswith("\r\n") else "no reply (status inhibited)")
        if not reply.endswith("\r\n"):
            return None
        return parse_smc25_poll(reply)

    def _record(self, command: str, reply: str, started: float, note: str) -> None:
        frame = self.transport._frame(command) if command == Commands.poll() else b""
        raw = reply.encode("ascii", errors="surrogateescape")
        with self._capture_lock:
            if self._capture_started is None:
                self._capture_started = datetime.now(timezone.utc)
            self._capture_steps.append(ProbeStepResult(
                "motor test", command, frame.hex(" "), len(raw), raw.hex(" "), reply,
                round((monotonic() - started) * 1000), True, note,
            ))

    def _move_inhibited(
        self, go: str, travel_seconds: float, estimated_seconds: float, authorization: MotionAuthorization,
        *, start: int, target: int, direction: str, max_speed: int,
    ) -> TrackMotion:
        """Go & wait (GF): send nothing but polls until the controller answers."""
        self.last_motion = None
        try:
            self._exchange(go, authorization=authorization)
            deadline = monotonic() + estimated_seconds * 3 + 5
            self._observe(
                "monitor", position_steps=start, target_steps=target, remaining_steps=None, inputs=None,
                direction=1 if direction == "+" else -1, max_speed_steps_s=max_speed, moving=True,
                motion_verified=False, message="GF: status inhibited until motion stops",
            )
            if self._stopped.wait(travel_seconds):
                raise TrackStopped("Track stopped by the operator")
            silent = 0
            while True:
                if monotonic() >= deadline:
                    raise TrackError(6509, "GF move did not report completion before the deadline")
                poll = self._poll_optional()
                if self._stopped.is_set():
                    raise TrackStopped("Track stopped by the operator")
                if poll is None:
                    silent += 1
                else:
                    # A controller that queued replies to the unanswered polls
                    # must not leave them for the VP read that follows.
                    for _ in range(silent):
                        started = monotonic()
                        late = self.transport.read_raw_until()
                        if not late:
                            break
                        self._record("(late %)", late, started, "queued poll reply drained")
                    silent = 0
                if poll is not None and poll is not Smc25PollCode.INDEXING:
                    self._check_poll(poll)
                    motion = TrackMotion(poll, self._position(), self._verify("G"))
                    if motion.remaining == 0:
                        self.last_motion = motion
                        with self._state_lock:
                            self.last_position = motion.position
                        self._observe(
                            "monitor", position_steps=motion.position, remaining_steps=0, moving=False,
                            motion_verified=True, message="",
                        )
                        return motion
                if self._stopped.wait(self.POLL_INTERVAL):
                    raise TrackStopped("Track stopped by the operator")
        except TrackStopped:
            raise
        except Exception as exc:
            if not self._stopped.is_set():
                try:
                    self.abort()
                except Exception as stop_error:
                    raise TrackError(9001, f"{exc}. ABORT write failed: {stop_error}") from exc
            raise

    # -- slew to a limit switch (Track Utilities CW/CCW Limit Switch) -----

    def slew_commands(self, direction: int | str) -> tuple[str, str]:
        return Commands.slew(direction)

    def slew_to_limit(self, direction: int | str, *, authorization: MotionAuthorization) -> TrackMotion:
        sign, slew = commands = self.slew_commands(direction)
        with self._operation():
            with self._state_lock:
                self._staged_move = None
            self._begin(commands, authorization)
            profile = self._profile()
            self._check_profile(profile)
            if profile.max_speed > SLEW_MAX_SPEED:
                raise TrackError(6502, f"set M to {SLEW_MAX_SPEED} or less before slewing (M is {profile.max_speed})")
            self._exchange(sign, authorization=authorization)
            self._check_poll(self._poll())
            start = self._position()
            self.last_motion = None
            try:
                self._exchange(slew, authorization=authorization)
                deadline = monotonic() + self.HOME_SEARCH_STEPS / profile.max_speed * 3 + 5
                self._observe(
                    "monitor", position_steps=start, target_steps=None, remaining_steps=None, inputs=None,
                    direction=1 if sign == "+" else -1, max_speed_steps_s=profile.max_speed, moving=True,
                    motion_verified=False, message="Slewing to the limit switch",
                )
                while True:
                    if self._stopped.is_set():
                        raise TrackStopped("Track stopped by the operator")
                    if monotonic() >= deadline:
                        raise TrackError(6509, "slew did not reach a limit before the deadline")
                    poll = self._poll()
                    position = self._position()
                    if poll is Smc25PollCode.HARD_LIMIT:
                        # The expected end of a slew. The reference is no longer trusted.
                        self._invalidate_reference()
                        motion = TrackMotion(poll, position, self._verify("G"))
                        self.last_motion = motion
                        self._observe(
                            "status", position_steps=position, remaining_steps=None, moving=False,
                            motion_verified=True, message="limit switch reached",
                        )
                        return motion
                    self._check_poll(poll)
                    self._observe("monitor", position_steps=position, moving=True, motion_verified=True)
                    if self._stopped.wait(self.POLL_INTERVAL):
                        raise TrackStopped("Track stopped by the operator")
            except TrackStopped:
                raise
            except Exception as exc:
                if not self._stopped.is_set():
                    try:
                        self.abort()
                    except Exception as stop_error:
                        raise TrackError(9001, f"{exc}. ABORT write failed: {stop_error}") from exc
                raise

    # -- position register and expert frames (Driver.vi Z, @, CX, W) ------

    def position_register_commands(self, value: int) -> tuple[str]:
        return (Commands.set_position_register(encode_smc25_position(value)),)

    def set_position_register(self, value: int, *, authorization: MotionAuthorization) -> int:
        commands = self.position_register_commands(value)
        with self._operation():
            with self._state_lock:
                self._homed = False
                self._staged_move = None
            self._begin(commands, authorization)
            self._exchange(commands[0], authorization=authorization)
            self._check_poll(self._poll())
            position = self._position()
            if position != value:
                raise TrackError(6502, f"VP reads {position} after Z, expected {value}")
            with self._state_lock:
                self.last_position = position
            self._observe("status", position_steps=position, moving=False, motion_verified=True, message="")
            return position

    @staticmethod
    def check_expert_frames(commands: tuple[str, ...]) -> tuple[str, ...]:
        if not commands:
            raise ValueError("enter at least one frame")
        for command in commands:
            if command in MOTION_START_COMMANDS:
                raise ValueError(f"{command!r} starts motion; use the Move, Home or Slew controls")
            if not _supported_track_write(command):
                raise ValueError(f"{command!r} is not an SMC25 command this panel can send")
        return commands

    def send_frames(self, commands: tuple[str, ...], *, authorization: MotionAuthorization) -> tuple[FrameResult, ...]:
        """Send non-motion setters one at a time and report the poll after each."""
        commands = self.check_expert_frames(tuple(commands))
        results = []
        with self._operation():
            with self._state_lock:
                self._staged_move = None
                if any(command.startswith(("Z", "@", "CX")) for command in commands):
                    self._homed = False
            self._begin(commands, authorization)
            for command in commands:
                self._exchange(command, authorization=authorization)
                poll = self._poll()
                results.append(FrameResult(command, poll))
                if poll.value in "1234":
                    break
            with self._state_lock:
                self.last_position = None
        return tuple(results)
