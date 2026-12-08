"""Operator-gated hardware probing with raw capture.

A probe session opens a transport only when the caller explicitly allows it,
sends only read-only ID/status/poll commands from a per-subsystem allowlist,
and records every byte exchanged (hex + decoded text) for parser verification.

No motion, treatment, or high-power command is ever part of a probe plan.
Commands outside the allowlist raise ``ProbeCommandDenied``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from time import monotonic, perf_counter
from typing import Any, Iterable, Mapping, Sequence

from ..domain.twin import Provenance, SquidAxisState, SquidState
from .config import Subsystem
from .protocols import SquidFeedback
from .serial_transport import TRACK_READ_ONLY_COMMANDS, SerialTransport, TrackCommandDenied, TransportError
from .squid import SquidReplyError, verify_connection_reply


class ProbeError(RuntimeError):
    """Base class for probe-session failures."""


class ProbeCommandDenied(ProbeError):
    """Raised when a command is not on the read-only probe allowlist."""


@dataclass(frozen=True, slots=True)
class ProbeStep:
    """One read-only probe command and its expected reply shape."""

    name: str
    command: str
    description: str = ""
    expected_reply_bytes: int | None = None
    expected_marker: str | None = None
    expected_reply_lines: int | None = None


@dataclass(frozen=True, slots=True)
class ProbeStepResult:
    name: str
    command: str
    tx_hex: str
    rx_bytes: int
    rx_hex: str
    rx_text: str
    duration_ms: int
    ok: bool
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "command": self.command,
            "tx_hex": self.tx_hex,
            "rx_bytes": self.rx_bytes,
            "rx_hex": self.rx_hex,
            "rx_text": self.rx_text,
            "duration_ms": self.duration_ms,
            "ok": self.ok,
            "note": self.note,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ProbeStepResult":
        return cls(**dict(data))


@dataclass(frozen=True, slots=True)
class ProbeCapture:
    """Full record of one probe session, persisted as JSON."""

    subsystem: str
    profile: dict[str, Any]
    started_at: str
    steps: tuple[ProbeStepResult, ...]
    custom: tuple[ProbeStepResult, ...] = ()
    ok: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "subsystem": self.subsystem,
            "profile": dict(self.profile),
            "started_at": self.started_at,
            "ok": self.ok,
            "steps": [step.to_dict() for step in self.steps],
            "custom": [step.to_dict() for step in self.custom],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ProbeCapture":
        return cls(
            subsystem=data["subsystem"],
            profile=dict(data["profile"]),
            started_at=data["started_at"],
            steps=tuple(ProbeStepResult.from_dict(item) for item in data.get("steps", [])),
            custom=tuple(ProbeStepResult.from_dict(item) for item in data.get("custom", [])),
            ok=bool(data.get("ok", True)),
        )


def squid_probe_state(capture: ProbeCapture) -> SquidState | None:
    """Build a live status snapshot from the axes actually queried in a capture."""
    if capture.subsystem != Subsystem.SQUID.value:
        return None
    axes = {}
    for step in (*capture.steps, *capture.custom):
        if step.command not in {"XSSA", "YSSA", "ZSSA"}:
            continue
        try:
            status = verify_connection_reply(step.rx_text)
        except SquidReplyError:
            continue
        axes[step.command[0].lower()] = SquidAxisState(
            locked={SquidFeedback.OPEN: False, SquidFeedback.CLOSE: True}.get(status.feedback),
            range=status.range.value, filter=status.filter.value, slew=status.slew.value,
        )
    return SquidState(provenance=Provenance.LIVE, t=monotonic(), **axes) if axes else None


# --------------------------------------------------------------------------
# Read-only probe plans per subsystem. Commands come from the recovered
# command tables (reconstructions/*_REVERSE_ENGINEERING.md); everything here
# is an ID, status, or poll query. MS ``Z``/``M`` are meter operations the
# legacy driver itself uses for verification; they are retained with notes.
# --------------------------------------------------------------------------

PROBE_PLANS: dict[Subsystem, tuple[ProbeStep, ...]] = {
    # Live SQUID and SMC25 reply shapes are recorded in AGENTS.md (2026-12-08).
    Subsystem.SQUID: (
        ProbeStep("all-status", "ZSSA", "Z-axis status, 11 characters followed by CR",
                  expected_reply_bytes=12),
    ),
    Subsystem.MS: (
        ProbeStep("verify", "Z", "legacy verify/zero command; 6-byte reply expected",
                  expected_reply_bytes=6),
        ProbeStep("measure", "M", "measure; 6-byte reply expected",
                  expected_reply_bytes=6),
    ),
    Subsystem.TRACK: (
        ProbeStep("identify", "?", "SMC25 ID string", expected_reply_lines=2),
        ProbeStep("poll", "%", "SMC25 poll reply", expected_reply_lines=1),
    ),
    Subsystem.DG: (
        ProbeStep("status", "DSS", "degausser status reply"),
    ),
    Subsystem.ARM: (
        ProbeStep("status", "ARMSS", "ARM status reply; [OF] marker expected",
                  expected_marker="[OF]"),
    ),
    Subsystem.IRM: (
        ProbeStep("status", "PSS", "IRM status reply"),
    ),
    Subsystem.FURNACE: (),
}

_ALLOWED: dict[Subsystem, frozenset[str]] = {
    subsystem: frozenset(step.command for step in steps)
    for subsystem, steps in PROBE_PLANS.items()
}


def allowed_commands(subsystem: Subsystem | str) -> frozenset[str]:
    key = subsystem if isinstance(subsystem, Subsystem) else Subsystem(str(subsystem).upper())
    return _ALLOWED[key]


class ProbeSession:
    """Run a read-only probe plan over one transport and capture everything.

    The transport is created by the caller; this session opens and closes it.
    Every step is recorded even when the read times out, so empty replies are
    visible in the capture.
    """

    def __init__(self, subsystem: Subsystem | str, transport: SerialTransport):
        key = subsystem if isinstance(subsystem, Subsystem) else Subsystem(str(subsystem).upper())
        self.subsystem = key
        self.transport = transport
        self._custom: list[ProbeStepResult] = []

    def run(self, steps: Sequence[ProbeStep] | None = None) -> ProbeCapture:
        plan = tuple(steps) if steps is not None else PROBE_PLANS[self.subsystem]
        framed_plan = [(step, self._probe_frame(step.command, checked=True)) for step in plan]
        results: list[ProbeStepResult] = []
        started = datetime.now(timezone.utc).isoformat()
        try:
            self.transport.open()
            for step, tx in framed_plan:
                results.append(self._execute(step, tx))
        except TransportError as exc:
            results.append(ProbeStepResult(
                name="transport", command="", tx_hex="", rx_bytes=0, rx_hex="",
                rx_text="", duration_ms=0, ok=False, note=str(exc),
            ))
        finally:
            self.transport.close()
        profile = self.transport.profile.to_dict()
        return ProbeCapture(
            subsystem=self.subsystem.value,
            profile=profile,
            started_at=started,
            steps=tuple(results),
            custom=tuple(self._custom),
            ok=all(step.ok for step in results),
        )

    def custom(self, command: str, note: str = "operator-entered raw command") -> ProbeStepResult:
        """Send one operator-entered command (recorded as ``custom``)."""
        step, tx = self._custom_step(command, note)
        result = self._execute(step, tx)
        self._custom.append(result)
        return result

    def run_custom(self, command: str, note: str = "operator-entered raw command") -> ProbeCapture:
        """Open the transport, send one operator command, capture, close."""
        step, tx = self._custom_step(command, note)
        started = datetime.now(timezone.utc).isoformat()
        try:
            self.transport.open()
            result = self._execute(step, tx)
        except TransportError as exc:
            result = ProbeStepResult(
                name="custom", command=command, tx_hex="", rx_bytes=0, rx_hex="",
                rx_text="", duration_ms=0, ok=False, note=str(exc),
            )
        finally:
            self.transport.close()
        self._custom.append(result)
        return ProbeCapture(
            subsystem=self.subsystem.value,
            profile=self.transport.profile.to_dict(),
            started_at=started,
            steps=(),
            custom=tuple(self._custom),
            ok=result.ok,
        )

    def _custom_step(self, command: str, note: str) -> tuple[ProbeStep, bytes]:
        if not isinstance(command, str) or not command.strip():
            raise ProbeError("custom probe command must be non-empty text")
        command = command.strip()
        lines = None
        if self.transport._targets_track(self.subsystem):
            lines = next((step.expected_reply_lines for step in PROBE_PLANS[Subsystem.TRACK]
                          if step.command == command), 1)
        step = ProbeStep("custom", command, note, expected_reply_lines=lines)
        return step, self._probe_frame(command, checked=False)

    def _probe_frame(self, command: str, *, checked: bool) -> bytes:
        if checked and command not in _ALLOWED[self.subsystem]:
            raise ProbeCommandDenied(
                f"{command!r} is not on the read-only probe allowlist for {self.subsystem.value}"
            )
        if self.transport._targets_track(self.subsystem) and command not in TRACK_READ_ONLY_COMMANDS:
            raise ProbeCommandDenied(f"{command!r} is not a read-only TRACK probe")
        try:
            return self.transport._frame(command, subsystem=self.subsystem)
        except TrackCommandDenied as exc:
            raise ProbeCommandDenied(str(exc)) from exc

    def _execute(self, step: ProbeStep, tx: bytes) -> ProbeStepResult:
        started_ms = perf_counter()
        reply = ""
        problems: list[str] = []
        squid_status = self.subsystem is Subsystem.SQUID and step.command == "ZSSA"
        try:
            self.transport.write(step.command)
            if step.expected_reply_lines is not None:
                for _ in range(step.expected_reply_lines):
                    part = self.transport.read_raw_until()
                    reply += part
                    if not part.endswith("\r\n") or reply.count("\r\n") >= step.expected_reply_lines:
                        break
            elif squid_status:
                reply = self.transport.read_raw_until()
            else:
                reply = self.transport.read_until()
        except TransportError as exc:
            problems.append(str(exc))
        duration_ms = int(round((perf_counter() - started_ms) * 1000))
        raw = reply.encode(self.transport.profile.encoding, errors="replace")
        if step.expected_reply_bytes is not None and len(raw) != step.expected_reply_bytes:
            problems.append(f"expected {step.expected_reply_bytes} reply bytes, got {len(raw)}")
        if step.expected_marker and step.expected_marker not in reply:
            problems.append(f"expected marker {step.expected_marker!r} not found in reply")
        if step.expected_reply_lines is not None:
            if reply.count("\r\n") != step.expected_reply_lines or not reply.endswith("\r\n"):
                problems.append(f"expected {step.expected_reply_lines} CRLF-terminated reply lines")
        if squid_status:
            try:
                verify_connection_reply(reply)
            except SquidReplyError as exc:
                problems.append(str(exc))
        return ProbeStepResult(
            name=step.name,
            command=step.command,
            tx_hex=tx.hex(" "),
            rx_bytes=len(raw),
            rx_hex=raw.hex(" "),
            rx_text=reply,
            duration_ms=duration_ms,
            ok=not problems,
            note="; ".join(problems),
        )


def iter_available_ports() -> Iterable[str]:
    """Yield available serial port names without importing pyserial eagerly."""
    try:
        from serial.tools import list_ports
    except ImportError:
        return
    for info in list_ports.comports():
        yield info.device
