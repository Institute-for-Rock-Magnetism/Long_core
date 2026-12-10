"""LabVIEW Long Core Data Processor chain for one sample's measurement.

``process_measurement`` turns the averaged reading records of one sample's
measurement (Bkgnd #1, leader/sample/trailer or holder readings, Bkgnd #2;
``measurement.READING_KEYS``) into processed rows (``PROCESSED_KEYS``). The
steps and their order follow LabVIEW:

1. Drift correction (``Scan/Long Core Dift Correction.vi``) when
   ``MeasurementSettings.drift_corrected``.
2. Tray correction (``Scan/Long Core Tray Correction.vi``, which takes Drift
   Corrected as an input, so it runs after drift) when ``tray_corrected``.
3. Strip leader and trailer (``Scan/Long Core Strip Leader-Trailer.vi``) when
   ``strip_leader_trailer``.
4. Normalisation, orientation flip, Int/Inc/Dec and rotations
   (``Calc/Calculate Int-Inc-Dec.vi``, ``Calc/IID Calc.vi``,
   ``Calc/Rotate.vi``, ``Calc/Reprocess Inc-Int-Dec.vi``).

Evidence notes. The VIs are LabVIEW 8.6 files whose block-diagram heaps
(``BDHc``) pylabview cannot decode, so wiring is read from the OCR in
``reconstructions/`` and from strings and default data in the VI heaps.
Formula-node text is exact; anything else marked "(inferred)" is a reading
of names, constants and the physics, not of recovered wiring.

Pure domain code: no serial I/O, no Qt.
"""

from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from typing import Any, ClassVar, Mapping, Sequence

from .calculations import (
    geographic_to_tilt_labview,
    iid_calc,
    specimen_to_geographic_labview,
)
from .measurement import SUBJECT_TRAY, MeasurementSettings, TrayScan
from .models import DAQType, DomainValidationError, MeasurementMode, SampleMetadata

#: Measurement Data.ctl ``Orientation`` ring (Calculate Int-Inc-Dec.vi strings).
ORIENTATION_NORMAL = "Normal: +X +Y"
ORIENTATION_FLIPPED = "Flipped: -X -Y"
ORIENTATIONS = (ORIENTATION_NORMAL, ORIENTATION_FLIPPED)

#: ``intensity_units`` values.
UNITS_PER_VOLUME = "emu/cm^3"
UNITS_MOMENT = "emu"

#: Keys this module adds beyond PROCESSED_KEYS.
EXTRA_PROCESSED_KEYS: tuple[str, ...] = (
    "x_intensity", "y_intensity", "z_intensity",  # Calculate Int-Inc-Dec.vi X/Y/Z intensity: normalised, flipped
    "intensity_units",                            # UNITS_PER_VOLUME or UNITS_MOMENT
    "normaliser",                                 # "volume", "area*response" or None
    "orientation",                                # ORIENTATION_NORMAL or ORIENTATION_FLIPPED
    "mag_dev_deg",                                # declination correction applied to sample/formation azimuths
)

#: Tolerance for position matches (cm) and span edges.
POSITION_TOLERANCE_CM = 1e-6


def _finite(value: object) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and isfinite(value)


@dataclass(frozen=True)
class ProcessingMetadata:
    """What the calculation step needs to know about the sample.

    Orientation angles use the Python convention of ``SampleMetadata`` and
    :func:`calculations.specimen_to_geographic`: ``azimuth_deg``/``plunge_deg``
    of the specimen +X axis, bedding by right-hand-rule strike and dip.

    * ``volume_cc``: Sample Input ``Volume Col`` (discrete normaliser).
    * ``area_cm2``: Measurement Data ``Area`` (continuous normaliser).
    * ``orientation``: Measurement Data ``Orientation``; ``Flipped: -X -Y``
      negates X and Y before Int/Inc/Dec.
    * ``mag_dev_deg``: Sample Input ``Mag Dev Col``; added to the sample
      azimuth and bedding strike, i.e. to the geographic and tilt-corrected
      declinations, not to the specimen-frame one (inferred: Calculate
      Int-Inc-Dec.vi holds three 360 constants, consistent with wrapping
      declinations after an addition; the wiring is not recovered).
    """

    volume_cc: float | None = None
    area_cm2: float | None = None
    azimuth_deg: float | None = None
    plunge_deg: float | None = None
    bedding_strike_deg: float | None = None
    bedding_dip_deg: float | None = None
    mag_dev_deg: float = 0.0
    orientation: str = ORIENTATION_NORMAL

    _FIELDS: ClassVar[set[str]] = {
        "volume_cc", "area_cm2", "azimuth_deg", "plunge_deg", "bedding_strike_deg",
        "bedding_dip_deg", "mag_dev_deg", "orientation",
    }

    def __post_init__(self) -> None:
        errors: dict[str, str] = {}
        for name in ("volume_cc", "area_cm2"):
            value = getattr(self, name)
            if value is not None and (not _finite(value) or value <= 0):
                errors[name] = "must be a positive number or null"
        for name in ("azimuth_deg", "plunge_deg", "bedding_strike_deg", "bedding_dip_deg"):
            value = getattr(self, name)
            if value is not None and not _finite(value):
                errors[name] = "must be a finite number or null"
        if not _finite(self.mag_dev_deg):
            errors["mag_dev_deg"] = "must be a finite number"
        if self.orientation not in ORIENTATIONS:
            errors["orientation"] = f"must be one of: {', '.join(ORIENTATIONS)}"
        for first, second in (("azimuth_deg", "plunge_deg"), ("bedding_strike_deg", "bedding_dip_deg")):
            if (getattr(self, first) is None) != (getattr(self, second) is None):
                errors[first] = f"must be provided together with {second}"
        if errors:
            raise DomainValidationError(errors)

    @classmethod
    def coerce(cls, metadata: "ProcessingMetadata | SampleMetadata | Mapping[str, Any] | None") -> "ProcessingMetadata":
        """Accept a ProcessingMetadata, a SampleMetadata, a mapping of the fields, or None."""

        if metadata is None:
            return cls()
        if isinstance(metadata, ProcessingMetadata):
            return metadata
        if isinstance(metadata, SampleMetadata):
            return cls(
                volume_cc=metadata.volume_cc, azimuth_deg=metadata.azimuth_deg,
                plunge_deg=metadata.plunge_deg, bedding_strike_deg=metadata.bedding_strike_deg,
                bedding_dip_deg=metadata.bedding_dip_deg,
            )
        unknown = sorted(set(metadata) - cls._FIELDS)
        if unknown:
            raise DomainValidationError({name: "is not a recognized field" for name in unknown})
        return cls(**dict(metadata))


# ---------------------------------------------------------------------------
# Record handling
# ---------------------------------------------------------------------------

def _daq_type(record: Mapping[str, Any], index: int) -> DAQType:
    try:
        return DAQType(record.get("daq_type"))
    except ValueError:
        raise DomainValidationError({f"records[{index}].daq_type": "must be a DAQType value"}) from None


def _vector(record: Mapping[str, Any], label: str) -> tuple[float, float, float]:
    values = tuple(record.get(axis) for axis in ("x", "y", "z"))
    bad = [axis for axis, value in zip("xyz", values) if not _finite(value)]
    if bad:
        raise DomainValidationError({f"{label}.{axis}": "must be a finite number" for axis in bad})
    return tuple(float(v) for v in values)  # type: ignore[return-value]


def split_backgrounds(
    records: Sequence[Mapping[str, Any]],
) -> tuple[Mapping[str, Any] | None, Mapping[str, Any] | None, list[Mapping[str, Any]]]:
    """Return (Bkgnd #1, Bkgnd #2, position rows) of one sample's measurement.

    Background records are identified by ``daq_type == Background`` and
    ``background_index`` 1 or 2; at most one of each is allowed. All
    position rows must share one ``sample_id`` and one ``measurement_mode``.
    """

    bkg: dict[int, Mapping[str, Any]] = {}
    rows: list[Mapping[str, Any]] = []
    for index, record in enumerate(records):
        if not isinstance(record, Mapping):
            raise DomainValidationError({f"records[{index}]": "must be a mapping"})
        if _daq_type(record, index) is DAQType.BACKGROUND:
            which = record.get("background_index")
            if which not in (1, 2):
                raise DomainValidationError({f"records[{index}].background_index": "must be 1 or 2 for a background"})
            if which in bkg:
                raise DomainValidationError({"records": f"hold more than one Bkgnd #{which}"})
            bkg[which] = record
        else:
            rows.append(record)
    if not rows:
        raise DomainValidationError({"records": "hold no leader, sample or trailer readings"})
    sample_ids = {row.get("sample_id") for row in rows}
    if len(sample_ids) > 1:
        raise DomainValidationError({"records": "must belong to one sample; process each sample separately"})
    modes = {row.get("measurement_mode") for row in rows}
    if len(modes) > 1:
        raise DomainValidationError({"records": "mix Continuous and Discrete readings"})
    return bkg.get(1), bkg.get(2), rows


def _mode(rows: Sequence[Mapping[str, Any]]) -> MeasurementMode:
    try:
        return MeasurementMode(rows[0].get("measurement_mode"))
    except ValueError:
        raise DomainValidationError({"records.measurement_mode": "must be Continuous or Discrete"}) from None


# ---------------------------------------------------------------------------
# 1. Drift correction
# ---------------------------------------------------------------------------

def drift_at(
    elapsed_s: float, bkg1: Mapping[str, Any] | None, bkg2: Mapping[str, Any] | None,
) -> tuple[float, float, float]:
    """Background to subtract at ``elapsed_s``: the line through Bkgnd #1 and #2.

    ``drift = B1 + (B2 - B1) * (t - t1) / (t2 - t1)`` per axis, so
    ``corr = mean - drift`` removes Bkgnd #1 as the baseline and the change
    from Bkgnd #1 to Bkgnd #2 in proportion to time.

    Evidence: Long Core Dift Correction.vi reads per row ``time``, ``X/Y/Z
    mean`` and writes ``X/Y/Z corr`` and ``X/Y/Z drift``
    (reconstructions/scan/Long_Core_Dift_Correction/diagram_page0.txt:3-23);
    it reads the Bkgnd.vi globals ``NRM Bkg #1 X`` ... ``NRM Bkg #2 Z``,
    ``NRM Bkg #1 time`` and ``NRM Bkg #2 time`` (VI heap strings; OCR
    diagram_page0.txt:59-87). Linear interpolation in time between the two
    is inferred from those inputs; the arithmetic wiring is not recovered.

    Refuses when either background is missing or t2 <= t1.
    """

    errors: dict[str, str] = {}
    if bkg1 is None:
        errors["bkgnd_1"] = "drift correction needs Bkgnd #1"
    if bkg2 is None:
        errors["bkgnd_2"] = "drift correction needs Bkgnd #2, which was not measured"
    if errors:
        raise DomainValidationError(errors)
    assert bkg1 is not None and bkg2 is not None
    t1, t2 = bkg1.get("elapsed_s"), bkg2.get("elapsed_s")
    if not _finite(t1) or not _finite(t2):
        raise DomainValidationError({"elapsed_s": "both backgrounds need a finite elapsed_s for drift correction"})
    if not _finite(elapsed_s):
        raise DomainValidationError({"elapsed_s": "every reading needs a finite elapsed_s for drift correction"})
    if t2 <= t1:
        raise DomainValidationError({"bkgnd_2": "must be measured after Bkgnd #1 for drift correction"})
    b1, b2 = _vector(bkg1, "bkgnd_1"), _vector(bkg2, "bkgnd_2")
    fraction = (elapsed_s - t1) / (t2 - t1)
    return tuple(a + (b - a) * fraction for a, b in zip(b1, b2))  # type: ignore[return-value]


# ---------------------------------------------------------------------------
# 2. Tray correction
# ---------------------------------------------------------------------------

def check_tray_scan_source(scan: TrayScan, records: Sequence[Mapping[str, Any]]) -> None:
    """Refuse a simulated tray scan for records that are not simulated.

    A record without a ``source`` key is unknown and allowed; any other
    explicit source (e.g. "hardware") with a ``simulated`` scan is refused.
    """

    if scan.source != "simulated":
        return
    for record in records:
        source = record.get("source")
        if source is not None and source != "simulated":
            raise DomainValidationError({
                "tray_scan": f"is simulated; it cannot correct {source} readings. Run a tray scan on the instrument"
            })


def tray_value(scan: TrayScan, position_cm: float) -> tuple[float, float, float]:
    """Tray scan X/Y/Z at a tray-frame position.

    * Continuous scan: linear interpolation between the two scan points
      around ``position_cm``; refused outside the scan span.
    * Discrete scan: the scan point at exactly ``position_cm`` (a holder
      centre); refused when there is none.

    LabVIEW (Long Core Tray Correction.vi) indexes the ``NRM Tray #n``
    X/Y/Z arrays using ``Sample Interval``, ``Core Offset`` and
    ``Measurement Type`` (front_panel.txt:1-9;
    diagram_page0.txt "X tray"/"Y tray"/"Z tray"), which assumes the tray
    scan used the sample's positions. Interpolating by position gives the
    same values when the grids match and stays correct when they do not;
    refusing outside the span replaces LabVIEW's silent out-of-range index
    (a LabVIEW Index Array returns 0 there).
    """

    if not _finite(position_cm):
        raise DomainValidationError({"position_cm": "must be a finite number for tray correction"})
    points = scan.points
    if scan.measurement_mode is MeasurementMode.DISCRETE:
        for pos, x, y, z in points:
            if abs(pos - position_cm) <= POSITION_TOLERANCE_CM:
                return (x, y, z)
        raise DomainValidationError({
            "tray_scan": f"has no holder at {position_cm:g} cm (discrete scan of {scan.tray_name!r})"
        })
    low, high = scan.span_cm
    if position_cm < low - POSITION_TOLERANCE_CM or position_cm > high + POSITION_TOLERANCE_CM:
        raise DomainValidationError({
            "tray_scan": f"covers {low:g} to {high:g} cm; position {position_cm:g} cm is outside it"
        })
    for (p0, *v0), (p1, *v1) in zip(points, points[1:]):
        if position_cm <= p1 + POSITION_TOLERANCE_CM:
            if abs(position_cm - p1) <= POSITION_TOLERANCE_CM:
                return tuple(v1)  # type: ignore[return-value]
            fraction = max(0.0, (position_cm - p0) / (p1 - p0))
            return tuple(a + (b - a) * fraction for a, b in zip(v0, v1))  # type: ignore[return-value]
    return tuple(points[-1][1:])  # single-point scan at its own position


# ---------------------------------------------------------------------------
# 3. Strip leader and trailer
# ---------------------------------------------------------------------------

def strip_leader_trailer(rows: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """Drop LEADER and TRAILER rows (Long Core Strip Leader-Trailer.vi).

    The VI takes ``Data Array IN`` and ``Strip Leader & Trailer`` and has a
    formula/compare on ``lo``, ``hi`` and ``mark`` with constants 0, 2 and 4
    (VI heap strings; reconstructions/scan/Long_Core_Strip_Leader-Trailer/
    diagram_page0.txt). Which data-array field those bound is not recovered;
    dropping by DAQ type is the documented effect (inferred).
    """

    return [row for row in rows if DAQType(row.get("daq_type")) is DAQType.SAMPLE]


# ---------------------------------------------------------------------------
# 4. Normalisation, Int/Inc/Dec, rotations
# ---------------------------------------------------------------------------

def _responses(response_cm: float | Sequence[float] | None) -> tuple[float, float, float] | None:
    """Per-axis SQUID response lengths, or None when unknown (0 counts as unknown)."""

    if response_cm is None:
        return None
    values = (response_cm,) * 3 if _finite(response_cm) else tuple(response_cm)  # type: ignore[arg-type]
    if len(values) != 3 or not all(_finite(v) and v >= 0 for v in values):
        raise DomainValidationError({"response_cm": "must be a number or three numbers (x, y, z), zero or more"})
    if any(v == 0 for v in values):
        return None  # the VI defaults are 0: not commissioned
    return tuple(float(v) for v in values)  # type: ignore[return-value]


def normalise(
    corr: tuple[float, float, float],
    mode: MeasurementMode,
    meta: ProcessingMetadata,
    responses: tuple[float, float, float] | None,
) -> tuple[tuple[float, float, float], str, str | None]:
    """Return ((X, Y, Z) intensity, units, normaliser name).

    * Discrete: moment / volume (cc), when the volume is known.
    * Continuous: moment / (Area * SQUID-<axis> Responce) per axis, when both
      are known.
    * Otherwise the moment itself, in emu.

    Evidence: Calculate Int-Inc-Dec.vi takes ``SQUID Data IN`` with
    ``SQUID-X/Y/Z Responce``, ``Measurement Data`` with ``Area`` and ``Core
    Length``, and ``Sample Input`` with ``Volume Col`` / ``Use Volume (T)``,
    cases on ``Measurement Type`` Continuous/Discrete and outputs ``X/Y/Z
    intensity`` (VI heap strings; OCR
    reconstructions/calc/Calculate_Int-Inc-Dec/diagram_page0.txt:1-15 and
    diagram_page4.txt:1). The
    divide-by-volume and divide-by-(area x response) arithmetic is inferred.
    """

    if mode is MeasurementMode.DISCRETE and meta.volume_cc is not None:
        return tuple(v / meta.volume_cc for v in corr), UNITS_PER_VOLUME, "volume"  # type: ignore[return-value]
    if mode is MeasurementMode.CONTINUOUS and meta.area_cm2 is not None and responses is not None:
        return (
            tuple(v / (meta.area_cm2 * r) for v, r in zip(corr, responses)),  # type: ignore[return-value]
            UNITS_PER_VOLUME,
            "area*response",
        )
    return corr, UNITS_MOMENT, None


def directions(
    vector: tuple[float, float, float], meta: ProcessingMetadata,
) -> dict[str, Any]:
    """Int/Inc/Dec unrotated, after the Sample rotation and after the Formation rotation.

    Calculate Int-Inc-Dec.vi calls IID Calc.vi three times and Rotate.vi
    twice (VI heap strings), producing ``inclination``/``declination``,
    ``... rot #1`` and ``... rot #2``; Reprocess Inc-Int-Dec.vi labels them
    inc/dec, inc rot#1/dec rot #1, inc rot #2/dec rot #2. Rot #1 is the
    Sample case (specimen to geographic), rot #2 the Formation case applied
    to rot #1 (inferred from the order and Sample/Formation selectors).
    """

    unrotated = iid_calc(*vector)
    out: dict[str, Any] = {
        "intensity": unrotated.intensity,
        "inc_unrotated": unrotated.inclination_deg,
        "dec_unrotated": unrotated.declination_deg,
        "inc_sample": None, "dec_sample": None,
        "inc_formation": None, "dec_formation": None,
    }
    if meta.azimuth_deg is None or meta.plunge_deg is None:
        return out
    azimuth = (meta.azimuth_deg + meta.mag_dev_deg) % 360.0
    geographic = specimen_to_geographic_labview(*vector, azimuth, meta.plunge_deg)
    sample = iid_calc(*geographic)
    out["inc_sample"], out["dec_sample"] = sample.inclination_deg, sample.declination_deg
    if meta.bedding_strike_deg is None or meta.bedding_dip_deg is None:
        return out
    strike = (meta.bedding_strike_deg + meta.mag_dev_deg) % 360.0
    formation = iid_calc(*geographic_to_tilt_labview(*geographic, strike, meta.bedding_dip_deg))
    out["inc_formation"], out["dec_formation"] = formation.inclination_deg, formation.declination_deg
    return out


# ---------------------------------------------------------------------------
# The chain
# ---------------------------------------------------------------------------

def process_measurement(
    records: Sequence[Mapping[str, Any]],
    settings: MeasurementSettings,
    *,
    tray_scan: TrayScan | None = None,
    metadata: ProcessingMetadata | SampleMetadata | Mapping[str, Any] | None = None,
    response_cm: float | Sequence[float] | None = None,
    core_offset_cm: float = 0.0,
) -> list[dict[str, Any]]:
    """Process one sample's measurement the way LabVIEW's Data Processor did.

    ``records``: READING_KEYS dicts of one sample's measurement: optional
    Bkgnd #1 and #2 (``daq_type`` Background, ``background_index`` 1/2) and
    its leader/sample/trailer (continuous) or holder (discrete) readings.

    Returns one dict per position row, in input order (backgrounds are not
    rows; their values are on every row as ``bkg1_*``/``bkg2_*``). Each row
    is a copy of the reading plus PROCESSED_KEYS and EXTRA_PROCESSED_KEYS:

    * ``x_drift`` = Bkgnd line at the reading's time (see :func:`drift_at`)
      when ``settings.drift_corrected``, else 0. With drift correction off
      nothing else is subtracted: the SQUID meter offset captured at Bkgnd
      #1 is already removed from every reading (adjusted = raw - meter;
      SQUID_REVERSE_ENGINEERING.md:93-102), and Long Core Dift Correction.vi
      is the only processing VI that reads the Bkg #1/#2 globals.
    * ``x_tray`` = tray scan at the tray-frame position (``position_cm +
      core_offset_cm``; LabVIEW Core Offset, 0 for this instrument) when
      ``settings.tray_corrected``, else 0. Not applied to a tray scan's own
      records (subject TRAY): the scan is the correction.
    * ``x_corr`` = mean - drift - tray.
    * Leader and trailer rows are dropped when ``settings.strip_leader_trailer``.
    * ``x_intensity`` = corr normalised (see :func:`normalise`), then X and Y
      negated for ``Flipped: -X -Y``; intensity/inc/dec from those.

    ``response_cm``: SQUID-X/Y/Z Responce in cm, one number or (x, y, z);
    None or 0 means not commissioned and continuous intensity stays in emu.

    Raises DomainValidationError for: missing Bkgnd #1/#2 with drift on; no
    tray scan, a simulated scan for non-simulated readings, or a position
    outside the scan with tray correction on; malformed records.
    """

    if not isinstance(settings, MeasurementSettings):
        raise DomainValidationError({"settings": "must be MeasurementSettings"})
    if not _finite(core_offset_cm):
        raise DomainValidationError({"core_offset_cm": "must be a finite number"})
    meta = ProcessingMetadata.coerce(metadata)
    responses = _responses(response_cm)
    bkg1, bkg2, rows = split_backgrounds(records)
    mode = _mode(rows)

    is_tray_subject = any(row.get("subject") == SUBJECT_TRAY for row in rows)
    apply_tray = settings.tray_corrected and not is_tray_subject
    if apply_tray:
        if tray_scan is None:
            raise DomainValidationError({"tray_scan": "is required when Tray Corrected is on; run a tray scan first"})
        check_tray_scan_source(tray_scan, records)

    def bkg_fields(prefix: str, record: Mapping[str, Any] | None) -> dict[str, Any]:
        if record is None:
            return {f"{prefix}_x": None, f"{prefix}_y": None, f"{prefix}_z": None, f"{prefix}_elapsed_s": None}
        x, y, z = _vector(record, prefix)
        return {f"{prefix}_x": x, f"{prefix}_y": y, f"{prefix}_z": z, f"{prefix}_elapsed_s": record.get("elapsed_s")}

    common = {**bkg_fields("bkg1", bkg1), **bkg_fields("bkg2", bkg2)}
    for axis in "xyz":
        common[f"{axis}_meter"] = bkg1.get(f"{axis}_meter") if bkg1 is not None else None

    processed: list[dict[str, Any]] = []
    for index, row in enumerate(rows):
        mean = _vector(row, f"rows[{index}]")
        drift = drift_at(row.get("elapsed_s"), bkg1, bkg2) if settings.drift_corrected else (0.0, 0.0, 0.0)
        if apply_tray:
            position = row.get("position_cm")
            if not _finite(position):
                raise DomainValidationError({f"rows[{index}].position_cm": "is required for tray correction"})
            offset = core_offset_cm if mode is MeasurementMode.CONTINUOUS else 0.0
            tray = tray_value(tray_scan, position + offset)  # type: ignore[arg-type]
        else:
            tray = (0.0, 0.0, 0.0)
        corr = tuple(m - d - t for m, d, t in zip(mean, drift, tray))
        out = dict(row)
        out.update(common)
        for axis, d, t, c in zip("xyz", drift, tray, corr):
            out[f"{axis}_drift"], out[f"{axis}_tray"], out[f"{axis}_corr"] = d, t, c
        out["drift_corrected"] = settings.drift_corrected
        out["tray_corrected"] = apply_tray
        out["tray_taken_at"] = tray_scan.taken_at if apply_tray else None  # type: ignore[union-attr]
        processed.append(out)

    if settings.strip_leader_trailer:
        processed = strip_leader_trailer(processed)  # type: ignore[assignment]

    for out in processed:
        corr = (out["x_corr"], out["y_corr"], out["z_corr"])
        (xi, yi, zi), units, normaliser = normalise(corr, mode, meta, responses)
        if meta.orientation == ORIENTATION_FLIPPED:
            # Calculate Int-Inc-Dec.vi: constant "Flipped: -X -Y" compared with
            # Measurement Data Orientation (VI heap strings; OCR
            # reconstructions/calc/Calculate_Int-Inc-Dec/diagram_page0.txt:83).
            # Negating X and Y is the label's meaning (inferred).
            xi, yi = -xi, -yi
        out.update(x_intensity=xi, y_intensity=yi, z_intensity=zi, intensity_units=units,
                   normaliser=normaliser, orientation=meta.orientation, mag_dev_deg=meta.mag_dev_deg)
        out.update(directions((xi, yi, zi), meta))
    return processed
