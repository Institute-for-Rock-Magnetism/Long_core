"""Demagnetization series per sample, for the live Results view.

Pure Python (no Qt). From the run engine's result records and the run's queue
plan, this builds for every sample the measured positions and, per position,
the ordered treatment steps with their averaged vector in the specimen,
geographic and tilt-corrected frames.

Step to treatment mapping follows ``irm_database.rem_prop_rows``: the Sample
readings of one DAQ action (same ``sequence``) at one position are averaged,
and the n-th measurement (sequence) of a sample in a run is matched to the
n-th queue step of that sample that has a measurement. On top of that, the
treatment shown for a measurement is the state of the specimen when it was
measured: a step with ``After Measurement`` order is measured before its own
treatment, so it shows the treatment applied earlier (NRM if none).
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from math import asin, atan2, cos, degrees, isfinite, radians, sin, sqrt
from typing import Any, Iterable, Mapping, Sequence

from ..domain.calculations import DirectionalVector, geographic_to_tilt, specimen_to_geographic, vector_properties
from ..domain.models import (
    DomainValidationError, MeasurementMode, MeasurementType, QueuePlan, QueueStep, SampleMetadata,
    TreatmentOrder, TreatmentType, VectorMeasurementResult,
)

SPECIMEN, GEOGRAPHIC, TILT_CORRECTED = "specimen", "geographic", "tilt_corrected"
FRAMES = (SPECIMEN, GEOGRAPHIC, TILT_CORRECTED)
FRAME_LABELS = {SPECIMEN: "Specimen", GEOGRAPHIC: "Geographic", TILT_CORRECTED: "Tilt-corrected"}
NO_ORIENTATION = "No orientation"
NO_BEDDING = "No bedding"
NO_DATA = "No data"
#: Plain-words explanations for an unavailable frame.
FRAME_HELP = {
    NO_ORIENTATION: "needs the specimen orientation (azimuth and plunge)",
    NO_BEDDING: "needs the bedding strike and dip",
    NO_DATA: "has no measurements",
}

_AF = {
    TreatmentType.DEGAUSS_XYZ, TreatmentType.DEGAUSS_XY, TreatmentType.DEGAUSS_Z,
}
_DG_ARM = {TreatmentType.DEGAUSS_ARM_AXIAL, TreatmentType.DEGAUSS_ARM_TRANSVERSE}
_ARM = {TreatmentType.ARM_AXIAL, TreatmentType.ARM_TRANSVERSE}


def treatment_unit(treatment: TreatmentType) -> str:
    """Units as the Queue page shows them (AF in mT, ARM in G, IRM in Oe, furnace in C)."""
    if treatment in _AF or treatment in _DG_ARM:
        return "mT"
    if treatment in _ARM:
        return "G"
    if treatment is TreatmentType.IRM:
        return "Oe"
    if treatment is TreatmentType.FURNACE:
        return "°C"
    return ""


def _treatment_kind(treatment: TreatmentType) -> str:
    if treatment in _AF:
        return "AF"
    if treatment in _DG_ARM:
        return "AF+ARM"
    if treatment in _ARM:
        return "ARM"
    if treatment is TreatmentType.IRM:
        return "IRM"
    if treatment is TreatmentType.FURNACE:
        return "TH"
    return "NRM"


@dataclass(frozen=True)
class Treatment:
    """The treatment state of a specimen when it was measured."""

    kind: str  # NRM, AF, AF+ARM, ARM, IRM, TH, or "" when the run has no plan
    value: float | None = None
    unit: str = ""
    treatment_type: str = TreatmentType.NONE.value

    @classmethod
    def from_step(cls, step: QueueStep) -> "Treatment | None":
        """The treatment a step applies, or None for None and Pause."""
        if step.treatment_type in (TreatmentType.NONE, TreatmentType.PAUSE):
            return None
        return cls(
            _treatment_kind(step.treatment_type), step.treatment_value,
            treatment_unit(step.treatment_type), step.treatment_type.value,
        )

    @property
    def known(self) -> bool:
        return bool(self.kind)

    @property
    def value_text(self) -> str:
        """Short label for plot points: "NRM", "20" (the unit is on the axis)."""
        if not self.kind:
            return "?"
        if self.kind == "NRM" or self.value is None:
            return self.kind
        return f"{self.value:g}"

    @property
    def label(self) -> str:
        if not self.kind:
            return "Unknown treatment"
        if self.kind == "NRM" or self.value is None:
            return self.kind
        return f"{self.kind} {self.value:g} {self.unit}".rstrip()


NRM = Treatment("NRM")
UNKNOWN = Treatment("")


def measurement_treatments(steps: Sequence[QueueStep]) -> list[Treatment]:
    """Treatment state at each measurement of one sample's queue steps.

    ``steps`` are all of one sample's steps in queue order, including steps
    without a measurement (a treatment-only step still treats the specimen).
    """
    state = NRM
    states: list[Treatment] = []
    for step in steps:
        applied = Treatment.from_step(step)
        if applied and step.treatment_order is TreatmentOrder.BEFORE_MEASUREMENT:
            state = applied
        if step.measurement_type is not MeasurementType.NONE:
            states.append(state)
        if applied and step.treatment_order is TreatmentOrder.AFTER_MEASUREMENT:
            state = applied
    return states


def frame_vectors(
    x: float, y: float, z: float, metadata: SampleMetadata,
) -> tuple[DirectionalVector, DirectionalVector | None, DirectionalVector | None]:
    """The same specimen vector in the specimen, geographic and tilt-corrected frames."""
    specimen = vector_properties(x, y, z)
    if metadata.azimuth_deg is None or metadata.plunge_deg is None:
        return specimen, None, None
    rotated = specimen_to_geographic(VectorMeasurementResult(x, y, z), metadata.azimuth_deg, metadata.plunge_deg)
    geographic = vector_properties(rotated.x, rotated.y, rotated.z)
    if metadata.bedding_strike_deg is None or metadata.bedding_dip_deg is None:
        return specimen, geographic, None
    tilted = geographic_to_tilt(rotated, metadata.bedding_strike_deg, metadata.bedding_dip_deg)
    return specimen, geographic, vector_properties(tilted.x, tilted.y, tilted.z)


def frame_reason(metadata: SampleMetadata, frame: str) -> str | None:
    """None when ``frame`` can be computed from ``metadata``, else the reason."""
    if frame == SPECIMEN:
        return None
    if metadata.azimuth_deg is None or metadata.plunge_deg is None:
        return NO_ORIENTATION
    if frame == TILT_CORRECTED and (metadata.bedding_strike_deg is None or metadata.bedding_dip_deg is None):
        return NO_BEDDING
    return None


@dataclass(frozen=True)
class DemagStep:
    """One treatment step at one position: averaged readings in every frame."""

    number: int  # 1-based measurement index of the sample (shared by all positions)
    run_id: str
    sequence: Any
    treatment: Treatment
    n: int
    specimen: DirectionalVector
    geographic: DirectionalVector | None
    tilt_corrected: DirectionalVector | None
    m_over_m0: float | None
    timestamp: str = ""
    #: The sample metadata the frames were computed with (from the queue step).
    metadata: SampleMetadata | None = field(default=None, compare=False, repr=False)

    def vector(self, frame: str) -> DirectionalVector | None:
        return getattr(self, frame) if frame in FRAMES else None

    @property
    def intensity(self) -> float:
        return self.specimen.intensity


@dataclass(frozen=True)
class PositionSeries:
    """The demag steps measured at one position (or the mean of all positions)."""

    position_mm: float | None
    label: str
    steps: tuple[DemagStep, ...]

    def step(self, number: int) -> DemagStep | None:
        return next((step for step in self.steps if step.number == number), None)


@dataclass(frozen=True)
class SampleSeries:
    sample_id: str
    metadata: SampleMetadata
    mode: str  # "Discrete", "Continuous" or "" (no plan)
    position_unit: str  # "mm" or "reading" (continuous without speed and rate)
    positions: tuple[PositionSeries, ...]
    run_ids: tuple[str, ...]
    reading_count: int
    last_timestamp: str = ""
    notes: tuple[str, ...] = ()
    _reasons: Mapping[str, str | None] = field(default_factory=dict, repr=False)

    def frame_reason(self, frame: str) -> str | None:
        """None when at least one step has ``frame``; else why not."""
        return self._reasons.get(frame, NO_DATA)

    def frame_available(self, frame: str) -> bool:
        return self.frame_reason(frame) is None

    def position(self, position_mm: float | None) -> PositionSeries | None:
        return next((p for p in self.positions if p.position_mm == position_mm), None)

    def step_choices(self) -> list[tuple[int, Treatment]]:
        """Distinct steps (number, treatment) over all positions, in order."""
        seen: dict[int, Treatment] = {}
        for position in self.positions:
            for step in position.steps:
                seen.setdefault(step.number, step.treatment)
        return sorted(seen.items())

    @property
    def latest_step(self) -> int | None:
        choices = self.step_choices()
        return choices[-1][0] if choices else None

    def mean_series(self) -> PositionSeries:
        """Per step, the vector mean of all positions that have that step."""
        if len(self.positions) == 1:
            return self.positions[0]
        sums: dict[int, list] = {}
        for position in self.positions:
            for step in position.steps:
                entry = sums.setdefault(step.number, [step, 0.0, 0.0, 0.0, 0, 0])
                entry[1] += step.specimen.x
                entry[2] += step.specimen.y
                entry[3] += step.specimen.z
                entry[4] += 1
                entry[5] += step.n
        steps: list[DemagStep] = []
        first: float | None = None
        for number in sorted(sums):
            template, sx, sy, sz, count, n = sums[number]
            metadata = template.metadata or self.metadata
            specimen, geographic, tilt = frame_vectors(sx / count, sy / count, sz / count, metadata)
            if first is None:
                first = specimen.intensity
            steps.append(DemagStep(
                number, template.run_id, template.sequence, template.treatment, n, specimen, geographic, tilt,
                _ratio(specimen.intensity, first), template.timestamp, metadata,
            ))
        return PositionSeries(None, f"Mean of {len(self.positions)} positions", tuple(steps))

    def positions_at_step(self, step_number: int) -> list[tuple[PositionSeries, DemagStep]]:
        """Every position (in position order) that has a measurement for one step."""
        found = []
        for position in self.positions:
            step = position.step(step_number)
            if step is not None:
                found.append((position, step))
        return found


def _ratio(value: float, reference: float | None) -> float | None:
    return value / reference if reference else None


def _finite(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if isfinite(number) else None


def _position_text(position_mm: float | None, unit: str) -> str:
    if position_mm is None:
        return "Whole sample"
    if unit == "reading":
        return f"Reading {position_mm:g}"
    return f"{position_mm:g} mm"


class _Group:
    """Readings of one sample from one DAQ action (run_id, sequence)."""

    __slots__ = ("run_id", "sequence", "squid", "sums", "timestamp")

    def __init__(self, run_id: str, sequence: Any) -> None:
        self.run_id, self.sequence = run_id, sequence
        self.squid = False
        # key -> [sum x, sum y, sum z, count]; key is ("mm", position) or ("reading", n)
        self.sums: dict[tuple, list] = {}
        self.timestamp = ""


class SeriesBuilder:
    """Incremental store of Sample readings; builds a sample's series on demand.

    ``add`` is O(1) per reading, and a sample's series is cached until a new
    reading for that sample arrives, so the view can rebuild on every update.
    """

    def __init__(
        self, plans: Mapping[str, QueuePlan | Mapping[str, Any] | None] | None = None, *, run_id: str | None = None,
    ) -> None:
        #: Only readings of this run are kept (None keeps every run).
        self.run_id = run_id
        #: (sample_id, run_id) of the most recent Sample reading.
        self.latest: tuple[str, str] | None = None
        self._run_ids: dict[str, None] = {}
        self._plans: dict[str, QueuePlan | None] = {}
        self._groups: dict[str, dict[tuple, _Group]] = {}
        self._order: dict[str, int] = {}  # sample -> index of its latest reading
        self._counts: dict[str, int] = {}
        self._cache: dict[str, SampleSeries] = {}
        self._source: Sequence[Mapping[str, Any]] | None = None
        self._seen = 0
        self._added = 0
        if plans:
            self.set_plans(plans)

    # ---------------------------------------------------------------- input
    def set_plans(self, plans: Mapping[str, QueuePlan | Mapping[str, Any] | None]) -> None:
        """Queue plans by run_id (QueuePlan or its dict form); unknown runs have none."""
        changed = False
        for run_id, plan in plans.items():
            if self._plans.get(run_id) is not None:
                continue  # a run's plan does not change; parse it once
            if isinstance(plan, Mapping):
                try:
                    plan = QueuePlan.from_dict(plan)
                except (DomainValidationError, KeyError, TypeError, ValueError):
                    plan = None
            if plan is None and run_id in self._plans:
                continue
            self._plans[run_id] = plan
            changed = True
        if changed:
            self._cache.clear()

    def add(self, record: Mapping[str, Any]) -> None:
        self._added += 1
        if record.get("daq_type") != "Sample":
            return
        sample_id = str(record.get("sample_id") or "")
        if not sample_id:
            return
        run_id = str(record.get("run_id") or "")
        if self.run_id is not None and run_id != self.run_id:
            return
        self._run_ids[run_id] = None
        self.latest = (sample_id, run_id)
        groups = self._groups.setdefault(sample_id, {})
        key = (run_id, record.get("sequence"))
        group = groups.get(key)
        if group is None:
            group = groups[key] = _Group(*key)
        self._order[sample_id] = self._added
        self._cache.pop(sample_id, None)
        # MS readings keep their place in the step mapping but carry no remanence vector.
        if record.get("instrument", "SQUID") != "SQUID":
            return
        x, y, z = (_finite(record.get(axis)) for axis in ("x", "y", "z"))
        if x is None or y is None or z is None:
            return
        group.squid = True
        position = _finite(record.get("position_mm"))
        if position is not None:
            slot = ("mm", position)
        else:
            reading = record.get("reading")
            slot = ("reading", int(reading) if isinstance(reading, int) and not isinstance(reading, bool) else 1)
        sums = group.sums.get(slot)
        if sums is None:
            sums = group.sums[slot] = [0.0, 0.0, 0.0, 0]
        sums[0] += x
        sums[1] += y
        sums[2] += z
        sums[3] += 1
        group.timestamp = str(record.get("timestamp") or group.timestamp)
        self._counts[sample_id] = self._counts.get(sample_id, 0) + 1

    def extend(self, records: Iterable[Mapping[str, Any]]) -> None:
        for record in records:
            self.add(record)

    def sync(self, results: Sequence[Mapping[str, Any]]) -> bool:
        """Follow a growing results list; rebuild when it is another list or shrank.

        Returns True when anything new was read.
        """
        if results is not self._source or len(results) < self._seen:
            self.reset()
            self._source = results
        if len(results) == self._seen:
            return False
        self.extend(results[self._seen:])
        self._seen = len(results)
        return True

    def reset(self) -> None:
        self._groups.clear()
        self._order.clear()
        self._counts.clear()
        self._cache.clear()
        self._run_ids.clear()
        self.latest = None
        self._source, self._seen, self._added = None, 0, 0

    # --------------------------------------------------------------- output
    def samples(self) -> list[str]:
        """Samples with Sample readings, the most recently measured first."""
        return sorted(self._order, key=lambda name: -self._order[name])

    def run_ids(self) -> list[str]:
        """Runs with Sample readings, in the order they first appeared."""
        return list(self._run_ids)

    def planned_steps(self, sample_id: str, run_id: str) -> int:
        """Magnetic-moment measurements of a sample in a run's queue plan (0 without a plan)."""
        return sum(
            1 for step in self._sample_steps(self._plans.get(run_id), sample_id)
            if step.measurement_type is MeasurementType.MAGNETIC_MOMENT
        )

    def measured_steps(self, sample_id: str, run_id: str) -> int:
        """Measurements (DAQ actions with SQUID readings) of a sample so far in a run."""
        return sum(1 for group in self._groups.get(sample_id, {}).values() if group.run_id == run_id and group.squid)

    def reading_count(self, sample_id: str) -> int:
        return self._counts.get(sample_id, 0)

    def series(self, sample_id: str) -> SampleSeries | None:
        if sample_id not in self._groups:
            return None
        cached = self._cache.get(sample_id)
        if cached is None:
            cached = self._cache[sample_id] = self._build(sample_id)
        return cached

    def _sample_steps(self, plan: QueuePlan | None, sample_id: str) -> list[QueueStep]:
        return [step for step in (plan.steps if plan else ()) if step.sample.sample_id == sample_id]

    def _build(self, sample_id: str) -> SampleSeries:
        groups = list(self._groups[sample_id].values())
        fallback = SampleMetadata(sample_id=sample_id)
        for run_id in dict.fromkeys(group.run_id for group in groups):
            steps = self._sample_steps(self._plans.get(run_id), sample_id)
            if steps:
                fallback = steps[-1].sample
        modes: list[str] = []
        notes: list[str] = []
        per_run_index: dict[str, int] = {}
        measured: dict[str, tuple[list[QueueStep], list[Treatment]]] = {}
        positions: dict[Any, list[DemagStep]] = {}
        position_unit = "mm"
        number = 0
        for group in groups:
            run_id = group.run_id
            if run_id not in measured:
                steps = self._sample_steps(self._plans.get(run_id), sample_id)
                measuring = [s for s in steps if s.measurement_type is not MeasurementType.NONE]
                measured[run_id] = (measuring, measurement_treatments(steps))
            measuring, treatments = measured[run_id]
            index = per_run_index.get(run_id, 0)
            per_run_index[run_id] = index + 1
            step = measuring[index] if index < len(measuring) else (measuring[-1] if measuring else None)
            treatment = treatments[index] if index < len(treatments) else (treatments[-1] if treatments else UNKNOWN)
            if step is not None and step.measurement_type is not MeasurementType.MAGNETIC_MOMENT:
                continue
            if not group.squid or not group.sums:
                continue
            number += 1
            metadata = step.sample if step else fallback
            mode = step.measurement_mode.value if step and step.measurement_mode else ""
            modes.append(mode)
            spacing = None
            if step and step.measurement_mode is MeasurementMode.CONTINUOUS and step.continuous:
                speed, rate = step.continuous.traverse_speed_mm_s, step.continuous.sample_rate_hz
                if speed and rate:
                    spacing = speed / rate
            per_position: dict[Any, list] = {}
            for (kind, value), sums in group.sums.items():
                if kind == "mm":
                    position: float | None = value
                elif mode == MeasurementMode.CONTINUOUS.value:
                    # Continuous readings are taken along the core while it moves.
                    if spacing is not None:
                        position = (value - 1) * spacing
                    else:
                        position = float(value)
                        position_unit = "reading"
                else:
                    position = None  # repeated readings of the whole sample
                total = per_position.setdefault(position, [0.0, 0.0, 0.0, 0])
                for axis in range(4):
                    total[axis] += sums[axis]
            for position, (sx, sy, sz, count) in per_position.items():
                specimen, geographic, tilt = frame_vectors(sx / count, sy / count, sz / count, metadata)
                positions.setdefault(position, []).append(DemagStep(
                    number, run_id, group.sequence, treatment, count, specimen, geographic, tilt, None,
                    group.timestamp, metadata,
                ))
        if position_unit == "reading":
            notes.append("Continuous positions are reading numbers: the queue step has no traverse speed or sample rate.")
        elif any(mode == MeasurementMode.CONTINUOUS.value for mode in modes):
            notes.append("Continuous positions are estimated from the traverse speed and sample rate.")
        built_positions: list[PositionSeries] = []
        for position in sorted(positions, key=lambda p: (p is not None, p if p is not None else 0.0)):
            entries = positions[position]
            reference = entries[0].intensity
            steps = tuple(replace(step, m_over_m0=_ratio(step.intensity, reference)) for step in entries)
            built_positions.append(PositionSeries(position, _position_text(position, position_unit), steps))
        reasons: dict[str, str | None] = {}
        all_steps = [step for position in built_positions for step in position.steps]
        latest = all_steps[-1].metadata if all_steps and all_steps[-1].metadata else fallback
        for frame in FRAMES:
            if any(step.vector(frame) is not None for step in all_steps):
                reasons[frame] = None
            else:
                reasons[frame] = frame_reason(latest, frame) if all_steps else NO_DATA
        mode = next((m for m in reversed(modes) if m), "")
        timestamps = [group.timestamp for group in groups if group.timestamp]
        return SampleSeries(
            sample_id, fallback, mode, position_unit, tuple(built_positions),
            tuple(dict.fromkeys(group.run_id for group in groups)), self._counts.get(sample_id, 0),
            max(timestamps) if timestamps else "", tuple(notes), reasons,
        )


def build_series(
    results: Iterable[Mapping[str, Any]],
    plans: Mapping[str, QueuePlan | Mapping[str, Any] | None] | None = None,
) -> dict[str, SampleSeries]:
    """Every sample's series from a results list (most recently measured first)."""
    builder = SeriesBuilder(plans)
    builder.extend(results)
    return {sample: builder.series(sample) for sample in builder.samples()}


# ------------------------------------------------------------- projections
def equal_area_xy(declination_deg: float, inclination_deg: float) -> tuple[float, float, bool]:
    """Lambert (Schmidt) equal-area projection on the unit circle.

    Returns ``(x, y, lower)``: x east, y north, r = sqrt(1 - |sin(inc)|), and
    whether the direction points into the lower hemisphere (inc >= 0).
    """
    r = sqrt(max(0.0, 1.0 - abs(sin(radians(inclination_deg)))))
    dec = radians(declination_deg)
    return r * sin(dec), r * cos(dec), inclination_deg >= 0


def schmidt_net(step_deg: float = 10.0, samples: int = 36) -> list[list[tuple[float, float]]]:
    """Polylines of a Schmidt net (unit circle, x east, y north).

    Great circles through N and S that dip east and west every ``step_deg``,
    and small circles about the N-S axis every ``step_deg``. The primitive
    circle and the N-S/E-W diameters are drawn by the caller.
    """
    lines: list[list[tuple[float, float]]] = []
    angles = [step_deg * k for k in range(1, int(round(90 / step_deg)))]

    def project(n: float, e: float, d: float) -> tuple[float, float]:
        length = sqrt(n * n + e * e + d * d)
        inc = degrees(asin(min(1.0, abs(d) / length)))
        dec = degrees(atan2(e, n))
        x, y, _ = equal_area_xy(dec, inc)
        return x, y

    for dip in angles:
        for side in (1.0, -1.0):
            d = radians(dip)
            line = []
            for k in range(samples + 1):
                t = radians(180.0 * k / samples)
                line.append(project(cos(t), side * sin(t) * cos(d), sin(t) * sin(d)))
            lines.append(line)
    for cone in angles + [90.0 + a for a in angles]:
        a = radians(cone)
        line = []
        for k in range(samples + 1):
            phi = radians(180.0 * k / samples)
            line.append(project(cos(a), sin(a) * cos(phi), sin(a) * sin(phi)))
        lines.append(line)
    return lines


#: Axis names of an orthogonal plot: (right, left, top, bottom).
ZIJDERVELD_AXES = {
    SPECIMEN: ("+X", "-X", "-Y, -Z", "+Y, +Z"),
    GEOGRAPHIC: ("N", "S", "W, Up", "E, Down"),
    TILT_CORRECTED: ("N", "S", "W, Up", "E, Down"),
}


def zijderveld_points(vector: DirectionalVector) -> tuple[tuple[float, float], tuple[float, float]]:
    """Horizontal and vertical projections of one vector (plot coordinates, y up).

    Standard paleomagnetic convention (North to the right): the horizontal
    projection plots N against E and the vertical projection plots N against
    Down, with E and Down pointing down the page. In the specimen frame x, y
    and z take the places of N, E and Down.
    """
    return (vector.x, -vector.y), (vector.x, -vector.z)
