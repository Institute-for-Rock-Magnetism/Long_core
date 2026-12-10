"""LabVIEW measurement parameters, scan positions, averaged readings and tray scans.

This module is the shared contract between the action builder, the run
executors (simulated and hardware), the correction chain
(``domain/processing.py``) and the writers (.DAT file, IRM database).

LabVIEW evidence:

* ``Measurement Parameters.ctl`` (reconstructions/html_reports/Case_Control.txt
  lines 136-150): Measurement Type, Sample interval, Leader length, Trailer
  length, Delay after move (sec), Drift Corrected, Tray Corrected, Homing. The
  track-side values (interval, leader, trailer, delay) live on
  ``TrackGeometry``; the run-side switches live on ``MeasurementSettings``.
* ``Build Measurement Array.vi``: ``# DAQs to Average`` per queue line
  (Case_Control.txt line 151); SQUID Measure.vi averages that many DAQs at a
  position into a mean and a standard deviation.
* Continuous positions run from -Leader to Core Length + Trailer in steps of
  Sample interval (IRM database scan ranges:
  reconstructions/sample_handler/SITE_SETUP_VALUES.md, "Continuous runs":
  27.3 cm core, 15/15 cm, 0.5 cm -> -15 ... 42.0; 149.8 cm body, 20/20 cm,
  0.1 cm -> -20 ... 169.8; 150 cm u-channel, 10/10 cm, 1 cm -> -10 ... 160).
* ``Measurement Mode`` is ``Sample`` or ``Tray``; the .DAT ``Meas. type``
  column writes ``SAMPLE/CONTINUOUS``, ``TRAY/DISCRETE`` and so on.
* Tray scans: ``Tray Information.vi`` ("Clean tray and then click GO") runs a
  scan in Tray mode; ``Update Tray Data.vi`` stores the result per tray number
  with the Measurement Parameters used and a ``Tray Time Stamp``;
  ``Long Core Tray Correction.vi`` subtracts ``X/Y/Z tray`` from the sample's
  ``X/Y/Z corr`` when Tray Corrected = Yes.

Positions here are in centimetres, as in LabVIEW and the IRM database.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from math import floor, isfinite
from typing import Any, ClassVar, Mapping

from .models import DAQType, DomainValidationError, MeasurementMode, _check_unknown

#: Measurement Mode (LabVIEW): what is on the tray.
SUBJECT_SAMPLE = "SAMPLE"
SUBJECT_TRAY = "TRAY"
SUBJECTS = (SUBJECT_SAMPLE, SUBJECT_TRAY)

#: Rounding for generated positions, so 0.1 cm steps do not drift (e.g. 169.79999).
POSITION_DECIMALS = 6


def _finite(value: object) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and isfinite(value)


@dataclass(frozen=True)
class MeasurementSettings:
    """Run-level LabVIEW measurement switches (the track values are on TrackGeometry)."""

    #: Build Measurement Array.vi ``# DAQs to Average``: DAQs per position.
    daqs_to_average: int = 1
    #: Measurement Parameters ``Drift Corrected``: correct with Bkgnd #1 and #2.
    drift_corrected: bool = False
    #: Measurement Parameters ``Tray Corrected``: subtract the active tray's scan.
    tray_corrected: bool = False
    #: Long Core Strip Leader-Trailer.vi ``Strip Leader & Trailer (T)``.
    strip_leader_trailer: bool = False

    _FIELDS: ClassVar[set[str]] = {
        "daqs_to_average", "drift_corrected", "tray_corrected", "strip_leader_trailer",
    }

    def __post_init__(self) -> None:
        errors: dict[str, str] = {}
        if type(self.daqs_to_average) is not int or not 1 <= self.daqs_to_average <= 100:
            errors["daqs_to_average"] = "must be a whole number from 1 to 100"
        for name in ("drift_corrected", "tray_corrected", "strip_leader_trailer"):
            if not isinstance(getattr(self, name), bool):
                errors[name] = "must be true or false"
        if errors:
            raise DomainValidationError(errors)

    def to_dict(self) -> dict[str, Any]:
        return {name: getattr(self, name) for name in sorted(self._FIELDS)}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "MeasurementSettings":
        _check_unknown(data, cls._FIELDS)
        return cls(**dict(data))


@dataclass(frozen=True)
class ScanPoint:
    """One continuous-scan position, in the sample frame (0 = the core's first end)."""

    role: DAQType
    position_cm: float


def scan_positions(
    core_length_cm: float, leader_cm: float, trailer_cm: float, interval_cm: float,
) -> tuple[ScanPoint, ...]:
    """Positions -leader, -leader + interval, ... up to core length + trailer.

    A position below 0 is LEADER, above the core length TRAILER, otherwise
    SAMPLE. The last position is the largest step that does not pass
    ``core_length + trailer`` (27.3 cm core, 15/15, 0.5 -> last 42.0).
    """

    errors: dict[str, str] = {}
    for name, value in (
        ("core_length_cm", core_length_cm), ("leader_cm", leader_cm),
        ("trailer_cm", trailer_cm), ("interval_cm", interval_cm),
    ):
        if not _finite(value) or value < 0:
            errors[name] = "must be a finite number, zero or more"
    if "interval_cm" not in errors and interval_cm <= 0:
        errors["interval_cm"] = "must be positive"
    if errors:
        raise DomainValidationError(errors)
    end = core_length_cm + trailer_cm
    count = floor((end + leader_cm) / interval_cm + 1e-9) + 1
    if count > 20_000:
        raise DomainValidationError({"interval_cm": f"gives {count} positions; at most 20000"})
    points = []
    for index in range(count):
        position = float(round(-leader_cm + index * interval_cm, POSITION_DECIMALS))
        if position < 0:
            role = DAQType.LEADER
        elif position > core_length_cm + 1e-9:
            role = DAQType.TRAILER
        else:
            role = DAQType.SAMPLE
        points.append(ScanPoint(role, position))
    return tuple(points)


#: Keys of one averaged reading record (one row per position, or per background).
#: Every executor emits these; extra keys are allowed.
READING_KEYS: tuple[str, ...] = (
    "run_id",            # run identifier
    "sample_id",         # specimen ID, or None for a tray scan / bare background
    "subject",           # SUBJECT_SAMPLE or SUBJECT_TRAY
    "measurement_mode",  # "Continuous" or "Discrete"
    "daq_type",          # DAQType value: Background / Leader / Sample / Trailer
    "background_index",  # 1 or 2 for a background, else None
    "position_cm",       # sample-frame position (continuous), holder centre (discrete), None for backgrounds
    "holder",            # tray holder 1..8 (discrete tray run), else None
    "n_averaged",        # number of DAQs in the mean
    "x", "y", "z",       # mean moment after the meter offset and calibration (emu)
    "x_std", "y_std", "z_std",  # standard deviation of the DAQs (emu); 0 when n_averaged == 1
    "elapsed_s",         # seconds since the run started, at the middle of the DAQs
    "timestamp",         # ISO 8601 UTC time of the reading
)


@dataclass(frozen=True)
class TrayScan:
    """An empty-tray scan, stored per tray profile (LabVIEW ``NRM Tray #n``).

    ``points`` are (position_cm in the tray frame, x, y, z) in emu, after the
    scan's own background (and drift correction when ``drift_corrected``).
    The tray frame puts 0 at the tray reference point; a continuous sample's
    frame equals it (LabVIEW Core Offset 0), and a discrete holder sits at
    ``TrackGeometry.holder_center_cm(n)``.
    """

    tray_name: str
    taken_at: str
    measurement_mode: MeasurementMode
    sample_interval_cm: float
    leader_cm: float
    trailer_cm: float
    daqs_to_average: int
    drift_corrected: bool
    points: tuple[tuple[float, float, float, float], ...]
    source: str = ""  # e.g. "hardware" or "simulated"; a simulated scan never corrects a hardware run

    _FIELDS: ClassVar[set[str]] = {
        "tray_name", "taken_at", "measurement_mode", "sample_interval_cm", "leader_cm",
        "trailer_cm", "daqs_to_average", "drift_corrected", "points", "source",
    }

    def __post_init__(self) -> None:
        errors: dict[str, str] = {}
        if not isinstance(self.tray_name, str) or not self.tray_name.strip():
            errors["tray_name"] = "is required"
        if not isinstance(self.taken_at, str) or not self.taken_at:
            errors["taken_at"] = "is required"
        if not isinstance(self.measurement_mode, MeasurementMode):
            errors["measurement_mode"] = "must be MeasurementMode"
        for name in ("sample_interval_cm", "leader_cm", "trailer_cm"):
            if not _finite(getattr(self, name)) or getattr(self, name) < 0:
                errors[name] = "must be a finite number, zero or more"
        points = tuple(tuple(point) for point in self.points)
        if not points:
            errors["points"] = "must hold at least one position"
        elif any(len(point) != 4 or not all(_finite(v) for v in point) for point in points):
            errors["points"] = "must be (position_cm, x, y, z) finite numbers"
        elif any(b[0] <= a[0] for a, b in zip(points, points[1:])):
            errors["points"] = "positions must increase"
        if errors:
            raise DomainValidationError(errors)
        object.__setattr__(self, "points", tuple(tuple(float(v) for v in p) for p in points))

    @property
    def span_cm(self) -> tuple[float, float]:
        return self.points[0][0], self.points[-1][0]

    def to_dict(self) -> dict[str, Any]:
        return {
            "tray_name": self.tray_name, "taken_at": self.taken_at,
            "measurement_mode": self.measurement_mode.value,
            "sample_interval_cm": self.sample_interval_cm, "leader_cm": self.leader_cm,
            "trailer_cm": self.trailer_cm, "daqs_to_average": self.daqs_to_average,
            "drift_corrected": self.drift_corrected,
            "points": [list(point) for point in self.points], "source": self.source,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "TrayScan":
        _check_unknown(data, cls._FIELDS)
        values = dict(data)
        values["measurement_mode"] = MeasurementMode(values["measurement_mode"])
        values["points"] = tuple(tuple(point) for point in values.get("points", ()))
        return cls(**values)


@dataclass(frozen=True)
class TrayScanLibrary:
    """Latest tray scan per tray profile name (LabVIEW kept one per tray number)."""

    scans: tuple[TrayScan, ...] = field(default=())

    def latest(self, tray_name: str) -> TrayScan | None:
        matches = [scan for scan in self.scans if scan.tray_name == tray_name]
        return max(matches, key=lambda scan: scan.taken_at) if matches else None

    def with_scan(self, scan: TrayScan) -> "TrayScanLibrary":
        kept = tuple(s for s in self.scans if s.tray_name != scan.tray_name)
        return TrayScanLibrary(kept + (scan,))

    def to_dict(self) -> dict[str, Any]:
        return {"scans": [scan.to_dict() for scan in self.scans]}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "TrayScanLibrary":
        _check_unknown(data, {"scans"})
        return cls(tuple(TrayScan.from_dict(item) for item in data.get("scans", ())))


#: Keys a processed row adds to READING_KEYS (domain/processing.py fills them;
#: the .DAT writer and the IRM database export read them). Names follow the
#: LabVIEW Long Core Header Writer.vi columns where one exists.
PROCESSED_KEYS: tuple[str, ...] = (
    "x_meter", "y_meter", "z_meter",          # SQUID meter offsets captured at Bkgnd #1 (emu); None if not captured
    "bkg1_x", "bkg1_y", "bkg1_z", "bkg1_elapsed_s",  # Bkgnd #1 of this sample's measurement
    "bkg2_x", "bkg2_y", "bkg2_z", "bkg2_elapsed_s",  # Bkgnd #2; None when not measured
    "x_drift", "y_drift", "z_drift",          # drift subtracted at this reading (emu); 0 when not drift corrected
    "x_tray", "y_tray", "z_tray",             # tray scan value subtracted (emu); 0 when not tray corrected
    "x_corr", "y_corr", "z_corr",             # mean - drift - tray (emu)
    "drift_corrected", "tray_corrected",      # bool flags as applied
    "tray_taken_at",                          # TrayScan.taken_at used, or None
    "intensity",                              # |corr| / normaliser (emu/cm^3 for volume or area*response)
    "inc_unrotated", "dec_unrotated",         # specimen frame
    "inc_sample", "dec_sample",               # Rotate.vi Sample case (azimuth/dip); None without orientation
    "inc_formation", "dec_formation",         # Rotate.vi Formation case; None without bedding
)

#: Action contract (domain/actions.py emits, run executors consume):
#:
#: * MOVE HOME / LOAD / UNLOAD: move_target names the station; no parameters needed.
#: * SQUID_DAQ BACKGROUND: parameters {"background_index": 1 | 2,
#:   "daqs_to_average": n, "delay_after_move_s": s, "subject": ..., "measurement_mode": ...,
#:   "sample_metadata": {...} | None}. The executor moves the tray to the
#:   background station (StationKind.BACKGROUND_1 / _2), waits the delay, then
#:   averages n DAQs. Bkgnd #1 also captures the SQUID meter offsets.
#: * SQUID_DAQ LEADER / SAMPLE / TRAILER: parameters {"points": [{"position_cm": p,
#:   "reference_cm": r, "holder": h | None}, ...], "daqs_to_average": n,
#:   "delay_after_move_s": s, "subject": ..., "measurement_mode": ..., "sample_metadata": {...} | None}.
#:   For each point: move the tray reference to track position ``reference_cm``
#:   (that puts ``position_cm`` under the SQUID), wait ``delay_after_move_s``,
#:   average n DAQs, emit one READING_KEYS record.
#: * DG / ARM: one treatment; value is the peak field (mT for AF, as LabVIEW
#:   enters it) and axis the coil axis; parameters carry "treatment_type" and,
#:   for ARM, "bias_field". Each needs its own operator confirmation on hardware.
#: * PAUSE with parameters {"offline": "IRM" | "Pause", "value": v | None}: wait for the
#:   operator's RESUME (LabVIEW User's Pause.vi) and record the offline
#:   treatment and an 80-character comment.
#: * SAVE: parameters {"run_number": n, ...}; the executor checkpoints the run's
#:   records so far.
