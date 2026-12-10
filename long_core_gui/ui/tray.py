"""Tray targets, speeds and cup helpers shared by the Home, Twin and Queue pages.

The UI never moves the tray itself. It names a target (home, a cup, a
station) and hands it to ``MainWindow.move_tray_to`` when the operator presses
Move; on hardware that opens the operator-confirmed Motor page.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import time
from typing import Any, Iterable, Mapping, Sequence

from ..domain import DomainValidationError, MeasurementMode, QueueStep
from ..domain.tray import TrayTarget, validate_tray
from ..domain.twin import MAX_TRAY_HOLDERS, StationKind, TrackGeometry

# Named speeds, as on the Motor page (MainWindow.TRAY_SPEEDS).
TRAY_SPEEDS: tuple[str, ...] = ("Slow", "Normal", "Fast")
DEFAULT_SPEED = "Normal"

# A cup target brings that cup's centre to the measurement position, as the
# LabVIEW Discrete run does for each holder.
CUP_STATION = StationKind.SQUID


@dataclass(frozen=True)
class TrayTargetChoice:
    """What the operator picked on the twin: ``home``, ``holder`` or ``station``."""

    kind: str
    holder: int | None = None
    station: StationKind | None = None

    @staticmethod
    def home() -> "TrayTargetChoice":
        return TrayTargetChoice("home")

    @staticmethod
    def cup(holder: int) -> "TrayTargetChoice":
        return TrayTargetChoice("holder", holder=holder)

    @staticmethod
    def at_station(kind: StationKind) -> "TrayTargetChoice":
        return TrayTargetChoice("station", station=kind)

    def label(self) -> str:
        if self.kind == "home":
            return "Home"
        if self.kind == "holder":
            return f"Cup {self.holder}"
        from .twin.formatting import STATION_SHORT_LABELS

        return STATION_SHORT_LABELS.get(self.station, self.station.value if self.station else "Station")

    def describe(self) -> str:
        """A plain sentence of what Move will do."""
        if self.kind == "home":
            return "Move the tray to the home switch."
        if self.kind == "holder":
            return f"Bring cup {self.holder} to the SQUID (measurement position)."
        return f"Move the tray reference (start of the sample) to {self.label()}."


def backend_target(choice: TrayTargetChoice) -> TrayTarget:
    """The ``TrayTarget`` passed to ``MainWindow.move_tray_to``."""
    if choice.kind == "home":
        return TrayTarget.home()
    if choice.kind == "holder":
        return TrayTarget.for_holder(choice.holder, at=CUP_STATION)
    return TrayTarget.for_station(choice.station)


# ------------------------------------------------------------------- cups


def cup_capacity(geometry: TrackGeometry | None) -> int:
    count = getattr(geometry, "holder_count", MAX_TRAY_HOLDERS) if geometry is not None else MAX_TRAY_HOLDERS
    return max(1, min(MAX_TRAY_HOLDERS, int(count)))


def cups_in_use(steps: Iterable[QueueStep]) -> dict[int, int]:
    """Cup -> index of the first queue row that holds it."""
    used: dict[int, int] = {}
    for index, step in enumerate(steps):
        if step.holder is not None and step.holder not in used:
            used[step.holder] = index
    return used


def free_cups(steps: Sequence[QueueStep], capacity: int) -> list[int]:
    used = cups_in_use(steps)
    return [cup for cup in range(1, capacity + 1) if cup not in used]


def can_hold_cup(step: QueueStep) -> bool:
    return step.measurement_mode is MeasurementMode.DISCRETE


def tray_count(steps: Iterable[QueueStep]) -> int:
    return sum(1 for step in steps if step.holder is not None)


def holder_offsets_cm(geometry: TrackGeometry) -> list[float]:
    """Each cup's centre measured from the top (home-end edge) of the tray."""
    return [geometry.holder_offset_cm + i * geometry.holder_spacing_cm for i in range(geometry.holder_count)]


def track_positions(window: Any) -> dict[int, float]:
    """Cup -> track position (cm) from ``window.holder_track_positions_cm()``, if offered."""
    getter = getattr(window, "holder_track_positions_cm", None)
    if not callable(getter):
        return {}
    try:
        values = getter()
    except Exception:  # the backend may not be ready (no geometry, not homed)
        return {}
    if isinstance(values, Mapping):
        return {int(k): float(v) for k, v in values.items() if v is not None}
    try:
        return {i + 1: float(v) for i, v in enumerate(values) if v is not None}
    except (TypeError, ValueError):
        return {}


def homed_time_text(value: Any) -> str:
    """'HH:MM' for a homed timestamp (datetime, epoch or monotonic seconds); '' if unknown."""
    if value is None or value is False:
        return ""
    if isinstance(value, datetime):
        return value.astimezone().strftime("%H:%M") if value.tzinfo else value.strftime("%H:%M")
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value).strftime("%H:%M")
        except ValueError:
            return ""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        seconds = float(value)
        if seconds < 1e9:  # time.monotonic()
            seconds = time.time() - (time.monotonic() - seconds)
        return datetime.fromtimestamp(seconds).strftime("%H:%M")
    return ""


def homed_at(window: Any, snapshot: Any = None) -> Any:
    """Time of the latest completed homing: ``window.tray_homed_at()``, else the snapshot's ``homed_at``.

    It is never cleared, so show it only while the track still reports homed.
    """
    getter = getattr(window, "tray_homed_at", None)
    if callable(getter):
        try:
            return getter()
        except Exception:
            return None
    return getattr(snapshot, "homed_at", None) if snapshot is not None else None


def tray_problem(steps: Sequence[QueueStep], geometry: TrackGeometry) -> str:
    """Why the samples on the tray cannot run together, in words; '' when they can."""
    on_tray = [step for step in steps if step.holder is not None]
    if not on_tray:
        return ""
    try:
        validate_tray(on_tray, geometry)
    except DomainValidationError as exc:
        return plain_message(exc)
    return ""


def plain_message(exc: Exception) -> str:
    """A DomainValidationError's messages as one sentence."""
    errors = getattr(exc, "errors", None)
    if isinstance(errors, Mapping):
        parts = [str(m) for messages in errors.values() for m in (messages if isinstance(messages, (list, tuple)) else [messages])]
        if parts:
            text = "; ".join(parts)
            return text[:1].upper() + text[1:] + ("" if text.endswith(".") else ".")
    text = str(exc)
    return text[:1].upper() + text[1:]
