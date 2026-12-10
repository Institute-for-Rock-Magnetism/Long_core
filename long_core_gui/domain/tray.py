"""Discrete tray runs: which queue steps sit in which holder, and move targets.

A tray holds up to ``TrackGeometry.holder_count`` discrete specimens, one per
holder (cup). The queue may hold any number of specimens; a tray run takes the
steps that have a holder and leaves the rest queued for a later run.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Iterable

from .models import DomainValidationError, MeasurementMode, QueueStep, TreatmentType
from .twin import StationKind, TrackGeometry


def tray_steps(steps: Iterable[QueueStep]) -> tuple[QueueStep, ...]:
    """Queue steps that are on the tray (holder set), sorted by holder."""
    return tuple(sorted((step for step in steps if step.holder is not None), key=lambda step: step.holder))


def is_tray_run(steps: Iterable[QueueStep]) -> bool:
    return any(step.holder is not None for step in steps)


def validate_tray(steps: Iterable[QueueStep], geometry: TrackGeometry) -> tuple[QueueStep, ...]:
    """Check the steps of one tray run and return them in holder order.

    Every step must be a Discrete step with its own holder, no more steps than
    the tray has holders, and one shared treatment: the whole tray passes
    through the AF coil (or the IRM coil, or out to the operator for a pause),
    so every specimen on it receives the same treatment.
    """
    steps = tuple(steps)
    errors: dict[str, list[str]] = {}

    def error(field: str, message: str) -> None:
        errors.setdefault(field, []).append(message)

    for step in steps:
        sample = step.sample.sample_id
        if step.measurement_mode is not MeasurementMode.DISCRETE:
            error("tray", f"{sample} is a u-channel (Continuous) step; measure it in its own run, not with the tray")
        elif step.holder is None:
            error("holder", f"{sample} has no holder; put it in a holder or leave it for a later run")
        elif not 1 <= step.holder <= geometry.holder_count:
            error("holder", f"{sample} is in holder {step.holder}, but the tray has holders 1 to {geometry.holder_count}")
    if len(steps) > geometry.holder_count:
        error("tray", f"the tray holds {geometry.holder_count} specimens, but this run has {len(steps)}")
    seen: dict[int, str] = {}
    for step in steps:
        if step.holder is None:
            continue
        if step.holder in seen:
            error("holder", f"holder {step.holder} has both {seen[step.holder]} and {step.sample.sample_id}; "
                            "give each specimen its own holder")
        else:
            seen[step.holder] = step.sample.sample_id
    if geometry.tray_kind == "continuous" and steps:
        error("tray", "the active tray is a u-channel (continuous) tray with no holders; "
                      "select a discrete tray on the Home page for a holder run")
    # LabVIEW Truncate Tray Array.vi: "A GAP was found in the sample list for
    # the tray(s)". The IRM database shows every tray filled from holder 1 on.
    used = sorted(seen)
    if used and used != list(range(1, len(used) + 1)):
        empty = [holder for holder in range(1, used[-1] + 1) if holder not in seen]
        error("holder", "A GAP was found in the sample list for the tray: fill the holders from holder 1 with no "
                        f"empty holder in between ({_holders_empty(empty)})")
    treatments = {_treatment_key(step) for step in steps}
    if len(treatments) > 1:
        error("treatment", "every specimen on the tray gets the same treatment, because the whole tray passes "
                           "through the coil; give the steps in this run one treatment and order")
    if errors:
        raise DomainValidationError(errors)
    return tray_steps(steps)


def _holders_empty(holders: list[int]) -> str:
    if len(holders) == 1:
        return f"holder {holders[0]} is empty"
    return f"holders {', '.join(map(str, holders))} are empty"


def _treatment_key(step: QueueStep) -> tuple:
    if step.treatment_type is TreatmentType.NONE:
        return (TreatmentType.NONE,)
    return step.treatment_type, step.treatment_value, step.pause_seconds, step.treatment_order


class TrayTargetKind(str, Enum):
    HOME = "Home"
    HOLDER = "Holder"
    STATION = "Station"


@dataclass(frozen=True, slots=True)
class TrayTarget:
    """Where to move the tray: home, a holder centred at a station, or a station.

    Build with ``TrayTarget.home()``, ``TrayTarget.for_holder(n)`` (holder n
    centred under the SQUID unless ``at`` names another station) or
    ``TrayTarget.for_station(kind)`` (the tray reference at that station, as
    the Motor test page's Go to station).
    """

    kind: TrayTargetKind
    holder: int | None = None
    station: StationKind | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.kind, TrayTargetKind):
            raise ValueError("kind must be a TrayTargetKind")
        if self.kind is TrayTargetKind.HOLDER:
            if type(self.holder) is not int or self.holder < 1:
                raise ValueError("a holder target needs a holder number from 1")
            if not isinstance(self.station, StationKind):
                raise ValueError("a holder target needs a station")
        elif self.kind is TrayTargetKind.STATION:
            if self.holder is not None or not isinstance(self.station, StationKind):
                raise ValueError("a station target needs a station and no holder")
        elif self.holder is not None or self.station is not None:
            raise ValueError("the home target takes no holder or station")

    @classmethod
    def home(cls) -> "TrayTarget":
        return cls(TrayTargetKind.HOME)

    @classmethod
    def for_holder(cls, holder: int, at: StationKind = StationKind.SQUID) -> "TrayTarget":
        return cls(TrayTargetKind.HOLDER, holder, at)

    @classmethod
    def for_station(cls, station: StationKind) -> "TrayTarget":
        return cls(TrayTargetKind.STATION, station=station)

    def reference_cm(self, geometry: TrackGeometry) -> float:
        """Track position of the tray reference for this target."""
        if self.kind is TrayTargetKind.HOME:
            return geometry.reference_cm
        if self.kind is TrayTargetKind.HOLDER:
            return geometry.reference_for_holder(self.holder, self.station)
        return geometry.station(self.station).position_cm

    @property
    def label(self) -> str:
        if self.kind is TrayTargetKind.HOME:
            return "home"
        if self.kind is TrayTargetKind.HOLDER:
            return f"holder {self.holder} at the {self.station.value}"
        return self.station.value
