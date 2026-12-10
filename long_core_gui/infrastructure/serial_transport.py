"""Side-effect-free serial transport interfaces and implementations."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
from math import isfinite
import os
from threading import Event, RLock
from time import monotonic
from typing import Any, Iterable

from .config import TRACK_PORT, SerialProfile, Subsystem
from .protocols import (
    ProtocolValidationError, SMC25_VERIFY_CODES, SampleHandlerCommands, encode_smc25_position,
)


# reconstructions/sample_handler/SMC25_PROBE_2026-12-08.md
TRACK_READ_ONLY_COMMANDS = frozenset({"?", "%", *(f"V{code}" for code in SMC25_VERIFY_CODES)})
TRACK_STOP_COMMANDS = frozenset({"Q", "."})
# Every non-read frame still needs an operator MotionAuthorization for its
# exact bytes. The set mirrors the 2G Sample Handler Driver.vi command enum
# (reconstructions/sample_handler/2G_Sample_Handler_Driver, diagram pages
# 2-43) and the SMC25 dictionary in
# reconstructions/SAMPLE_HANDLER_REVERSE_ENGINEERING.md: direction, Go, Go &
# Wait (GF), Home (H0/H1), Slew (S), Crystal (CX) and Wait (W).
_TRACK_MOTION_COMMANDS = frozenset({"+", "-", "G", "GF", "H0", "H1", "S", "CX", "W"})
_TRACK_PARAMETER_BUILDERS = {
    "A": SampleHandlerCommands.acceleration,
    "B": SampleHandlerCommands.base_rate,
    "D": SampleHandlerCommands.deceleration,
    "M": SampleHandlerCommands.maximum_speed,
    "N": SampleHandlerCommands.relative_move,
    # Track Utilities.vi "Absolute move - P" and the Driver.vi setters.
    "P": SampleHandlerCommands.absolute_move,
    "J": SampleHandlerCommands.slow_jog_speed,
    "CH": SampleHandlerCommands.hold_time,
    "Z": SampleHandlerCommands.set_position_register,
    "@": SampleHandlerCommands.select_axis,
}


def hardware_access_enabled() -> bool:
    return os.environ.get("LONG_CORE_HARDWARE") == "1"


def _supported_track_write(command: str) -> bool:
    if command in _TRACK_MOTION_COMMANDS:
        return True
    prefix = "CH" if command.startswith("CH") else command[0]
    digits = command[len(prefix):]
    builder = _TRACK_PARAMETER_BUILDERS.get(prefix)
    if builder is None or not digits.isascii() or not digits.isdecimal() or len(digits) > 8:
        return False
    try:
        return command == builder(int(digits))
    except ProtocolValidationError:
        return False


def _port_key(port: str) -> str:
    return port.strip().upper().removeprefix("\\\\.\\").removeprefix("\\\\?\\").removesuffix(":")


class TransportError(RuntimeError):
    """Base class for serial transport failures."""


class TransportDisconnectedError(TransportError):
    """Raised when an operation requires a connected transport."""


class TrackCommandDenied(TransportError):
    """Raised when a command is unsafe for the track motor."""


@dataclass(frozen=True, slots=True)
class MotionAuthorization:
    """Operator consent for exact wire frames on one open TRACK session."""

    transport: SerialTransport
    frames: frozenset[bytes]
    ttl_seconds: float = 120
    _generation: object = field(init=False, repr=False)
    _expires_at: float = field(init=False, repr=False)

    def __post_init__(self) -> None:
        if not self.transport.is_open or not self.transport._targets_track():
            raise TrackCommandDenied("authorization requires an open TRACK transport")
        if not isfinite(self.ttl_seconds) or not 0 < self.ttl_seconds <= 120:
            raise ValueError("authorization lifetime must be between 0 and 120 seconds")
        object.__setattr__(self, "frames", frozenset(self.frames))
        object.__setattr__(self, "_generation", self.transport._motion_generation)
        object.__setattr__(self, "_expires_at", monotonic() + self.ttl_seconds)

    def permits(self, transport: SerialTransport, frame: bytes) -> bool:
        return (
            self.transport is transport
            and self._generation is transport._motion_generation
            and monotonic() < self._expires_at
            and frame in self.frames
        )


# -- run-scoped authorization ("confirm once per run", operator decision 2026-12-10) --
#
# Before a hardware run the operator is shown every track target, the speed of
# each move and the calibrated travel limits, and confirms once at the
# instrument. That confirmation authorizes exactly those absolute moves (P<n>
# then G), the profile setters for the shown speeds, and the shown home search,
# only on the open TRACK session it was granted on, until the run ends, fails
# or is stopped. Every frame is still checked against the authorized set.

#: Command families a run may send besides P<target> and G: the profile setters
#: (A/D/B/M) for the confirmed speeds and the home search (direction, H1).
_RUN_PROFILE_PREFIXES = frozenset("ADBM")
_RUN_HOME_ONLY = frozenset({"+", "-", "H1"})
# Only RunMotionPlan.confirm holds this; a confirmation built any other way is refused.
_CONFIRMATION_TOKEN = object()


def _run_frame(command: str) -> bytes:
    return command.encode("ascii") + b"\r"


def _check_profile_commands(commands: tuple[str, ...], what: str) -> None:
    if len(commands) != 4 or tuple(command[:1] for command in commands) != ("A", "D", "B", "M"):
        raise ValueError(f"{what}: a profile is A, D, B and M setters, in that order")
    for command in commands:
        if not _supported_track_write(command):
            raise ValueError(f"{what}: {command!r} is not a valid SMC25 profile setter")


@dataclass(frozen=True, slots=True)
class RunTarget:
    """One absolute track target of a run, as the operator sees it."""

    label: str
    steps: int
    position_cm: float
    velocity_cm_s: float
    profile: tuple[str, ...]  # A, D, B, M setters for this move's speed


@dataclass(frozen=True, slots=True)
class RunMotionPlan:
    """Everything one run's confirmation authorizes on the track, and nothing more.

    ``limit_steps`` and ``limit_cm`` are the calibrated travel between the limit
    switches (TrackGeometry.travel_cm). Every target must lie inside them, or
    the plan cannot be built. ``home_commands`` is empty when the run never
    homes; otherwise it is the profile, direction and H1 of the home search.
    """

    run_id: str
    targets: tuple[RunTarget, ...]
    home_commands: tuple[str, ...]
    limit_steps: tuple[int, int]
    limit_cm: tuple[float, float]

    def __post_init__(self) -> None:
        if not isinstance(self.run_id, str) or not self.run_id.strip():
            raise ValueError("a run plan needs a run id")
        low, high = self.limit_steps
        if type(low) is not int or type(high) is not int or not low < high:
            raise ValueError("track limits must be two increasing step counts")
        encode_smc25_position(low)
        encode_smc25_position(high)
        targets = tuple(self.targets)
        if not targets and not self.home_commands:
            raise ValueError("a run plan with no motion needs no authorization")
        for target in targets:
            if not isinstance(target, RunTarget) or type(target.steps) is not int:
                raise ValueError("run targets must be RunTarget values with integer steps")
            if not low <= target.steps <= high:
                raise ValueError(
                    f"{target.label}: {target.steps} steps is outside the calibrated travel {low} to {high} steps"
                )
            if not isfinite(target.velocity_cm_s) or target.velocity_cm_s <= 0:
                raise ValueError(f"{target.label}: the velocity must be positive")
            _check_profile_commands(tuple(target.profile), target.label)
        home = tuple(self.home_commands)
        if home:
            _check_profile_commands(home[:4], "home")
            if len(home) != 6 or home[4] not in {"+", "-"} or home[5] != "H1":
                raise ValueError("home is the home profile, one direction and H1")
        object.__setattr__(self, "targets", targets)
        object.__setattr__(self, "home_commands", home)

    @property
    def target_steps(self) -> frozenset[int]:
        return frozenset(target.steps for target in self.targets)

    @property
    def profiles(self) -> frozenset[tuple[str, ...]]:
        return frozenset(tuple(target.profile) for target in self.targets)

    @property
    def frames(self) -> frozenset[bytes]:
        """Exact wire frames the plan permits on the TRACK session."""
        commands = {SampleHandlerCommands.absolute_move(encode_smc25_position(t.steps)) for t in self.targets}
        if self.targets:
            commands.add(SampleHandlerCommands.go())
        for profile in self.profiles:
            commands.update(profile)
        commands.update(self.home_commands)
        return frozenset(_run_frame(command) for command in commands)

    @property
    def digest(self) -> str:
        """Fingerprint of what the operator was shown; the confirmation must quote it."""
        body = json.dumps({
            "run_id": self.run_id,
            "targets": [[t.label, t.steps, t.position_cm, t.velocity_cm_s, list(t.profile)] for t in self.targets],
            "home": list(self.home_commands),
            "limit_steps": list(self.limit_steps),
            "limit_cm": list(self.limit_cm),
        }, sort_keys=True)
        return hashlib.sha256(body.encode("utf-8")).hexdigest()

    def summary_lines(self) -> tuple[str, ...]:
        """The list the operator confirms: limits, home, then every target with its speed."""
        low_cm, high_cm = self.limit_cm
        lines = [
            f"Run {self.run_id}",
            f"Calibrated travel: {low_cm:.2f} to {high_cm:.2f} cm "
            f"({self.limit_steps[0]} to {self.limit_steps[1]} steps)",
        ]
        if self.home_commands:
            lines.append(
                f"Home search: direction {self.home_commands[4]}, H1, profile {' '.join(self.home_commands[:4])}"
            )
        for target in self.targets:
            lines.append(
                f"{target.label}: {target.position_cm:.2f} cm = {target.steps} steps at "
                f"{target.velocity_cm_s:g} cm/s ({' '.join(target.profile)})"
            )
        return tuple(lines)

    def confirm(self, *, operator: str, displayed_digest: str, at_instrument: bool) -> "OperatorRunConfirmation":
        """Record the operator's single confirmation of this exact plan.

        ``displayed_digest`` is the digest shown with the list in the dialog;
        it ties the click to the plan that was on screen. ``at_instrument``
        is the operator's tick that they are at the instrument, the track is
        clear and STOP is within reach.
        """
        if at_instrument is not True:
            raise TrackCommandDenied("a run is confirmed only by an operator at the instrument")
        if not isinstance(operator, str) or not operator.strip():
            raise TrackCommandDenied("the confirmation must name the operator")
        if displayed_digest != self.digest:
            raise TrackCommandDenied("the confirmed list differs from this run's motion plan")
        return OperatorRunConfirmation(
            self, operator.strip(), datetime.now(timezone.utc).isoformat(), Event(), _CONFIRMATION_TOKEN,
        )


@dataclass(frozen=True, slots=True)
class OperatorRunConfirmation:
    """One operator confirmation of one RunMotionPlan. Built only by RunMotionPlan.confirm."""

    plan: RunMotionPlan
    operator: str
    confirmed_at: str
    _claimed: Event = field(repr=False, compare=False)
    _token: object = field(repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._token is not _CONFIRMATION_TOKEN:
            raise TypeError("an operator run confirmation comes only from RunMotionPlan.confirm")


class RunAuthorization:
    """Run-scoped consent for the motion frames of one confirmed RunMotionPlan.

    Bound to the open TRACK transport and its motion generation at grant time.
    It has no short lifetime; it ends when ``revoke`` is called (run finished,
    failed or stopped), when a STOP/ABORT frame is written (the transport
    starts a new motion generation), or when the transport closes. Each
    confirmation grants at most one authorization.
    """

    __slots__ = ("_transport", "_plan", "_operator", "_frames", "_generation", "_revoked")

    def __init__(self, transport: SerialTransport, confirmation: OperatorRunConfirmation):
        if not isinstance(confirmation, OperatorRunConfirmation) or confirmation._token is not _CONFIRMATION_TOKEN:
            raise TrackCommandDenied("a run authorization requires the operator's run confirmation")
        if not isinstance(transport, SerialTransport) or not transport.is_open or not transport._targets_track():
            raise TrackCommandDenied("a run authorization requires an open TRACK transport")
        if confirmation._claimed.is_set():
            raise TrackCommandDenied("this confirmation already authorized a run; confirm again")
        confirmation._claimed.set()
        self._transport = transport
        self._plan = confirmation.plan
        self._operator = confirmation.operator
        self._frames = confirmation.plan.frames
        self._generation = transport._motion_generation
        self._revoked = Event()

    @property
    def transport(self) -> SerialTransport:
        return self._transport

    @property
    def plan(self) -> RunMotionPlan:
        return self._plan

    @property
    def run_id(self) -> str:
        return self._plan.run_id

    @property
    def operator(self) -> str:
        return self._operator

    @property
    def frames(self) -> frozenset[bytes]:
        return self._frames

    @property
    def active(self) -> bool:
        return (
            not self._revoked.is_set() and self._transport.is_open
            and self._generation is self._transport._motion_generation
        )

    def revoke(self) -> None:
        self._revoked.set()

    def permits(self, transport: SerialTransport, frame: bytes) -> bool:
        return transport is self._transport and self.active and frame in self._frames

    def check_target(self, steps: int, profile: tuple[str, ...]) -> None:
        """Refuse a move that the confirmation did not cover, before anything is sent."""
        if not self.active:
            raise TrackCommandDenied("the run authorization has ended")
        low, high = self._plan.limit_steps
        if type(steps) is not int or not low <= steps <= high:
            raise TrackCommandDenied(f"target {steps} steps is outside the calibrated travel {low} to {high}")
        if steps not in self._plan.target_steps:
            raise TrackCommandDenied(f"target {steps} steps was not in the confirmed run")
        if not any(t.steps == steps and t.profile == tuple(profile) for t in self._plan.targets):
            raise TrackCommandDenied(f"target {steps} steps was not confirmed at profile {' '.join(profile)}")


class SerialTransport(ABC):
    """Minimal synchronous transport boundary used by instrument drivers."""

    def __init__(self, profile: SerialProfile):
        self._profile = profile
        self._session_key = object()
        self._motion_generation = object()

    @property
    def profile(self) -> SerialProfile:
        return self._profile

    @property
    def session_key(self) -> object:
        return self._session_key

    @property
    @abstractmethod
    def is_open(self) -> bool:
        raise NotImplementedError

    @abstractmethod
    def open(self) -> None:
        raise NotImplementedError

    @abstractmethod
    def close(self) -> None:
        raise NotImplementedError

    @abstractmethod
    def write(self, command: str, *, authorization: MotionAuthorization | RunAuthorization | None = None) -> int:
        raise NotImplementedError

    @abstractmethod
    def read_until(self) -> str:
        raise NotImplementedError

    def read_raw_until(self) -> str:
        """Read one reply segment, retaining any received terminator."""
        return self.read_until()

    def query(self, command: str) -> str:
        self.write(command)
        return self.read_until()

    def __enter__(self) -> "SerialTransport":
        self.open()
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _targets_track(self, subsystem: Subsystem | None = None) -> bool:
        if Subsystem.TRACK in (subsystem, self.profile.subsystem):
            return True
        port = self.profile.port
        track_port = self.profile.track_port
        return port is not None and _port_key(port) in {TRACK_PORT, _port_key(track_port or "")}

    def _frame(
        self, command: str, *, subsystem: Subsystem | None = None,
        authorization: MotionAuthorization | RunAuthorization | None = None,
    ) -> bytes:
        if not isinstance(command, str) or not command:
            raise ValueError("command must be non-empty text")
        for terminator in {"\r", "\n", self.profile.write_terminator}:
            if terminator and terminator in command:
                raise ValueError("command must not contain framing terminators")
        try:
            text = self.profile.write_prefix + command + self.profile.write_terminator
            frame = text.encode(self.profile.encoding)
        except UnicodeEncodeError as exc:
            raise ValueError("command cannot be encoded by the serial profile") from exc
        if self._targets_track(subsystem):
            if not command.isascii() or frame != command.encode("ascii") + b"\r":
                raise TrackCommandDenied("TRACK requires ASCII commands followed by CR")
            if command in TRACK_READ_ONLY_COMMANDS:
                return frame
            if self.is_open and command in TRACK_STOP_COMMANDS:
                return frame
            if not (
                self.is_open and _supported_track_write(command)
                and isinstance(authorization, (MotionAuthorization, RunAuthorization))
                and authorization.permits(self, frame)
            ):
                raise TrackCommandDenied(f"{command!r} is not authorized for this TRACK session")
        return frame

    def check_motion_frames(
        self, commands: Iterable[str], authorization: MotionAuthorization | RunAuthorization,
    ) -> None:
        if not self.is_open or not self._targets_track():
            raise TrackCommandDenied("motion requires an open TRACK transport")
        for command in commands:
            self._frame(command, authorization=authorization)

    def _revoke_motion_on_stop(self, command: str) -> None:
        if self._targets_track() and command in TRACK_STOP_COMMANDS:
            self._motion_generation = object()


class DisconnectedTransport(SerialTransport):
    """Fail-closed transport used when no hardware port is configured."""

    @property
    def is_open(self) -> bool:
        return False

    def open(self) -> None:
        raise TransportDisconnectedError("serial port is not configured")

    def close(self) -> None:
        return None

    def write(self, command: str, *, authorization: MotionAuthorization | RunAuthorization | None = None) -> int:
        raise TransportDisconnectedError("serial transport is disconnected")

    def read_until(self) -> str:
        raise TransportDisconnectedError("serial transport is disconnected")


class SimulatedSerialTransport(SerialTransport):
    """Deterministic in-memory transport that can never perform device I/O."""

    def __init__(self, profile: SerialProfile, responses: Iterable[str] = ()):
        super().__init__(profile)
        self._open = False
        self._responses = deque(responses)
        self._writes: list[bytes] = []
        self._lock = RLock()

    @property
    def is_open(self) -> bool:
        return self._open

    @property
    def writes(self) -> tuple[bytes, ...]:
        return tuple(self._writes)

    def queue_response(self, response: str) -> None:
        if not isinstance(response, str):
            raise TypeError("simulated response must be text")
        with self._lock:
            self._responses.append(response)

    def open(self) -> None:
        with self._lock:
            self._open = True

    def close(self) -> None:
        with self._lock:
            self._open = False
            self._session_key = object()
            self._motion_generation = object()

    def _require_open(self) -> None:
        if not self._open:
            raise TransportDisconnectedError("simulated transport is closed")

    def write(self, command: str, *, authorization: MotionAuthorization | RunAuthorization | None = None) -> int:
        with self._lock:
            self._require_open()
            frame = self._frame(command, authorization=authorization)
            self._revoke_motion_on_stop(command)
            self._writes.append(frame)
            return len(frame)

    def read_until(self) -> str:
        with self._lock:
            self._require_open()
            return self._responses.popleft() if self._responses else ""


class PySerialTransport(SerialTransport):
    """pyserial-backed transport; the dependency and port open are both lazy."""

    def __init__(self, profile: SerialProfile):
        if profile.port is None:
            raise ValueError("PySerialTransport requires a configured port")
        super().__init__(profile)
        self._serial: Any | None = None
        self._lock = RLock()
        self._write_lock = RLock()

    @property
    def is_open(self) -> bool:
        return bool(self._serial is not None and self._serial.is_open)

    def open(self) -> None:
        with self._lock:
            if not hardware_access_enabled():
                raise TransportError("real serial ports require LONG_CORE_HARDWARE=1")
            if self.is_open:
                return
            if self._targets_track() and (
                self.profile.baudrate != 1200 or self.profile.bytesize != 8
                or self.profile.parity.upper() != "N" or self.profile.stopbits != 1
                or self.profile.write_prefix or self.profile.write_terminator != "\r"
                or self.profile.read_terminator != "\r\n" or self.profile.encoding != "ascii"
            ):
                raise TrackCommandDenied("use verified TRACK settings (1200 8N1, ASCII, TX CR, RX CRLF)")
            if self._targets_track() and not 0 < self.profile.write_timeout <= 1:
                raise TrackCommandDenied("TRACK writes need a timeout of at most one second for STOP")
            try:
                import serial
            except ImportError as exc:
                raise TransportError("pyserial is required for hardware transport") from exc
            try:
                self._serial = serial.Serial(
                    port=self.profile.port,
                    baudrate=self.profile.baudrate,
                    bytesize=self.profile.bytesize,
                    parity=self.profile.parity.upper(),
                    stopbits=self.profile.stopbits,
                    timeout=self.profile.read_timeout,
                    write_timeout=self.profile.write_timeout,
                    inter_byte_timeout=self.profile.inter_byte_timeout,
                )
            except Exception as exc:
                self._serial = None
                raise TransportError(f"failed to open serial port {self.profile.port!r}") from exc

    def close(self) -> None:
        with self._lock, self._write_lock:
            if self._serial is not None:
                try:
                    self._serial.close()
                finally:
                    self._serial = None
                    self._session_key = object()
                    self._motion_generation = object()

    def _require_open(self) -> Any:
        if not self.is_open:
            raise TransportDisconnectedError("serial transport is closed")
        return self._serial

    def write(self, command: str, *, authorization: MotionAuthorization | RunAuthorization | None = None) -> int:
        # A TRACK stop can write while a query is waiting for its RX terminator.
        # Serialize writes so a stop revokes pending motion before any later TX.
        lock = self._write_lock if self._targets_track() else self._lock
        with lock:
            connection = self._require_open()
            try:
                frame = self._frame(command, authorization=authorization)
                self._revoke_motion_on_stop(command)
                return int(connection.write(frame))
            except TrackCommandDenied:
                raise
            except Exception as exc:
                raise TransportError("serial write failed") from exc

    def read_until(self) -> str:
        return self.read_raw_until().removesuffix(self.profile.read_terminator)

    def read_raw_until(self) -> str:
        with self._lock:
            connection = self._require_open()
            terminator = self.profile.read_terminator.encode(self.profile.encoding)
            try:
                data = connection.read_until(terminator or b"\n")
                return data.decode(
                    self.profile.encoding, errors="surrogateescape" if self._targets_track() else "strict",
                )
            except Exception as exc:
                raise TransportError("serial read failed") from exc


def create_transport(profile: SerialProfile, *, simulation: bool = True) -> SerialTransport:
    """Create a safe transport without opening it or importing pyserial."""

    if simulation:
        return SimulatedSerialTransport(profile)
    if profile.port is None:
        return DisconnectedTransport(profile)
    return PySerialTransport(profile)
