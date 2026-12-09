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

from ..domain import MeasurementMode, QueueStep
from ..domain.twin import MAX_TRAY_HOLDERS, StationKind, TrackGeometry

# Named speeds, as on the Motor page (Slow, Normal, Fast).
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


def backend_target(choice: TrayTargetChoice) -> Any:
    """The target passed to ``MainWindow.move_tray_to``.

    Uses the backend's ``TrayTarget`` when it exists (``home()``, ``holder(n)``,
    ``station(kind)``); otherwise a plain tuple: ``("home",)``,
    ``("holder", n)`` or ``("station", StationKind)``.
    """
    tray_target = _tray_target_class()
    if tray_target is not None:
        try:
            if choice.kind == "home" and hasattr(tray_target, "home"):
                return tray_target.home()
            if choice.kind == "holder" and hasattr(tray_target, "holder"):
                return tray_target.holder(choice.holder)
            if choice.kind == "station" and hasattr(tray_target, "station"):
                return tray_target.station(choice.station)
        except TypeError:
            pass
    if choice.kind == "home":
        return ("home",)
    if choice.kind == "holder":
        return ("holder", choice.holder)
    return ("station", choice.station)


def _tray_target_class():
    for module in ("long_core_gui.domain.twin", "long_core_gui.domain", "long_core_gui.services.tray"):
        try:
            imported = __import__(module, fromlist=["TrayTarget"])
        except ImportError:
            continue
        found = getattr(imported, "TrayTarget", None)
        if found is not None:
            return found
    return None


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
    """The backend's homed timestamp from instrument state (or the window)."""
    for source in (snapshot, window):
        if source is None:
            continue
        for name in ("homed_at", "homed_timestamp", "track_homed_at"):
            value = getattr(source, name, None)
            if value is not None and not callable(value):
                return value
    return None
