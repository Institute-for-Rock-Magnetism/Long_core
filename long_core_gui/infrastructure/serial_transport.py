"""Side-effect-free serial transport interfaces and implementations."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections import deque
from dataclasses import dataclass, field
from math import isfinite
import os
from threading import RLock
from time import monotonic
from typing import Any, Iterable

from .config import TRACK_PORT, SerialProfile, Subsystem
from .protocols import ProtocolValidationError, SMC25_VERIFY_CODES, SampleHandlerCommands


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
    def write(self, command: str, *, authorization: MotionAuthorization | None = None) -> int:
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
        authorization: MotionAuthorization | None = None,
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
                and isinstance(authorization, MotionAuthorization)
                and authorization.permits(self, frame)
            ):
                raise TrackCommandDenied(f"{command!r} is not authorized for this TRACK session")
        return frame

    def check_motion_frames(self, commands: Iterable[str], authorization: MotionAuthorization) -> None:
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

    def write(self, command: str, *, authorization: MotionAuthorization | None = None) -> int:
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

    def write(self, command: str, *, authorization: MotionAuthorization | None = None) -> int:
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

    def write(self, command: str, *, authorization: MotionAuthorization | None = None) -> int:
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
