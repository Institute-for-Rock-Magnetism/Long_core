"""IRM database workflows: specimens into the queue, results into rem_prop.

LabVIEW counterparts: ``Discrete Sample Selection_DB.vi`` / ``Section
Information_DB.vi`` (Get Spec, Limit Specimen, Limit Batch ID, Add2Batch,
Update len/area) and ``assemble_and_write_DB.vi`` with ``rem_prop_table.vi``
(write one remanence row per measurement after a run, if "DB Yes").

Units of a result row (reconstructions/IRM_DATABASE_REVERSE_ENGINEERING.md
lines 45-57; reconstructions/sample_handler/SITE_SETUP_VALUES.md lines 250-256):
the database is SI. The columns are ``Mx[Am2]`` ... ``moment[Am2]``,
``measurement_position[cm]`` and ``core_offset[cm]``, and the stored LabVIEW
moments are 1E-11 to 1E-5 Am². The app measures in emu, so moments are
multiplied by ``EMU_TO_AM2`` (1 emu = 1E-3 Am²) and positions are in cm.
Continuous runs stored every scan position, leader and trailer included
(-15 ... 42 cm for a 27.3 cm core), so a continuous run gives one row per position.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from ..domain import QueuePlan, SampleMetadata
from ..domain.calculations import specimen_to_geographic, vector_properties
from ..domain.models import DomainValidationError, MeasurementType, TreatmentType, VectorMeasurementResult
from ..infrastructure import atomic_write_json
from ..infrastructure.config import IrmDatabaseSettings
from ..infrastructure.irm_database import REM_PROP_COLUMNS, Specimen


def specimen_matches(specimen: Specimen, text: str = "", batch: str = "") -> bool:
    """Limit Specimen (substring of ID or description) and Limit Batch ID."""
    text = text.strip().casefold()
    if text and text not in specimen.specimen_id.casefold() and text not in specimen.description.casefold():
        return False
    return not batch or specimen.batch_id == batch


def specimen_to_sample(specimen: Specimen) -> tuple[SampleMetadata, list[str]]:
    """Sample metadata for a queue step; returns notes on values left out."""
    notes: list[str] = []
    values: dict[str, Any] = {
        "sample_id": specimen.specimen_id,
        "name": specimen.description or None,
        "collection": specimen.batch_id or None,
        "owner": specimen.owner or None,
    }
    for name, value in (("mass_g", specimen.mass_g), ("volume_cc", specimen.volume_cc), ("length_cm", specimen.length_cm)):
        if value is not None and value > 0:
            values[name] = value
        elif value is not None:
            notes.append(f"{name.split('_')[0]} {value:g} ignored (must be positive)")
    az, pl = specimen.azimuth_deg, specimen.plunge_deg
    if az is not None and pl is not None:
        if -90 <= pl <= 90:
            values["azimuth_deg"], values["plunge_deg"] = az % 360.0, pl
        else:
            notes.append(f"orientation {az:g}/{pl:g} ignored (plunge out of range)")
    site = []
    if specimen.site_azimuth_deg is not None and specimen.site_plunge_deg is not None:
        site.append(f"Site azimuth {specimen.site_azimuth_deg:g}, plunge {specimen.site_plunge_deg:g}")
    if specimen.key:
        site.append(f"IRM database key {specimen.key}")
    if site:
        values["notes"] = "; ".join(site)
    try:
        return SampleMetadata(**values), notes
    except DomainValidationError as exc:
        values = {"sample_id": specimen.specimen_id, "name": values.get("name"), "collection": values.get("collection")}
        return SampleMetadata(**values), [str(exc)]


def fill_from_specimen(sample: SampleMetadata, specimen: Specimen) -> SampleMetadata:
    """Update len/area: keep the queued ID, take every database value that is set."""
    fresh, _ = specimen_to_sample(specimen)
    merged = sample.to_dict()
    for name, value in fresh.to_dict().items():
        if name != "sample_id" and value is not None:
            merged[name] = value
    return SampleMetadata.from_dict(merged)


#: Table name in rem_prop_table.vi / write_to_IRM_DB2.vi. LabVIEW's table name
#: is not in the recovered source; this is the app's default (config
#: ``IrmDatabaseSettings.results_table``).
LABVIEW_RESULTS_TABLE = "rem_prop"
#: The irm_dbview table whose columns map one-to-one onto the rem_prop_table.vi
#: cluster and whose rows carry Instrument_code 27 (live schema read
#: 2026-12-09, IRM_DATABASE_REVERSE_ENGINEERING.md lines 45-57). Almost
#: certainly LabVIEW's target, but its column names differ from the cluster
#: labels, so writing to it needs IRM_DBVIEW_COLUMNS and the DBA's confirmation.
IRM_DBVIEW_RESULTS_TABLE = "irm_remanence_measurements"
#: rem_prop_table.vi label -> irm_remanence_measurements column, where the
#: schema read names it. J (Jnrm/Jarm/Jirm by type and unit), the
#: normalizer (mass or area) and Tmax/AFmax split into several columns there.
IRM_DBVIEW_COLUMNS: dict[str, str] = {
    "SpecOwner": "Specimen_owner", "SpecID": "Specimen_ID", "Date": "Date", "Time": "Time",
    "Mx": "Mx[Am2]", "My": "My[Am2]", "Mz": "Mz[Am2]",
    "M_N": "M_N[Am2]", "M_E": "M_E[Am2]", "M_V": "M_V[Am2]", "Moment": "moment[Am2]",
    "Dec": "Dec", "Inc": "Inc", "Drift ratio": "Drift_ratio", "N meas": "N_measurements",
    "Meas position": "measurement_position[cm]", "comment": "Comment", "Inst Code": "Instrument_code",
    "core offset (cm)": "core_offset[cm]", "Meas Code": "Measurement_code",
}

#: 1 emu = 1E-3 Am² (the database is SI: ``Mx[Am2]``, ``moment[Am2]``).
EMU_TO_AM2 = 1e-3
#: 1 emu/cm³ = 1E3 A/m.
EMU_PER_CC_TO_A_PER_M = 1e3

#: irm_remanence_codes (live read, IRM_DATABASE_REVERSE_ENGINEERING.md lines 42-44).
NRM_DEMAG_CODE = 1        # NRM_demag(T,Hac)
ARM_DEMAG_CODE = 5        # ARMdemag(T,Hac)
IRM_ACQUISITION_CODE = 7  # IRMaq(Hdc)
IRM_DEMAG_CODE = 8        # IRMdemag(T,Hac)

_ARM_TREATMENTS = (
    TreatmentType.ARM_AXIAL, TreatmentType.ARM_TRANSVERSE,
    TreatmentType.DEGAUSS_ARM_AXIAL, TreatmentType.DEGAUSS_ARM_TRANSVERSE,
)
_DEMAG_TREATMENTS = (
    TreatmentType.NONE, TreatmentType.DEGAUSS_XYZ, TreatmentType.DEGAUSS_XY,
    TreatmentType.DEGAUSS_Z, TreatmentType.FURNACE,
)


def _remanence_type(treatment: TreatmentType, value: float | None) -> str:
    """Meas Type text. The numeric Meas Code of find_ARM_type.vi is not recovered."""
    if treatment in (TreatmentType.NONE, TreatmentType.PAUSE):
        return "NRM"
    if treatment.value.startswith("Degauss + ARM") or treatment.value.startswith("ARM"):
        return "ARM"
    if treatment.value.startswith("Degauss"):
        return "AF"
    if treatment is TreatmentType.FURNACE:
        return "TH"
    return treatment.value


def measurement_code(treatment: TreatmentType, earlier: Sequence[TreatmentType] = ()) -> int | None:
    """irm_remanence_codes number for a measurement; None where it is not derivable.

    Inferred (find_ARM_type.vi, which LabVIEW used, is not recovered): an IRM
    step is IRMaq(Hdc); a demagnetisation step (AF, thermal, or none) is the
    demag of the last remanence this run's queue gave the sample (ARM -> 5,
    IRM -> 8, none -> NRM 1). ARM acquisition steps (Hac or Hdc series?) and
    offline pauses are left empty. A remanence given in an earlier run is not
    seen, so the operator should check codes before writing.
    """

    if treatment is TreatmentType.IRM:
        return IRM_ACQUISITION_CODE
    if treatment not in _DEMAG_TREATMENTS:
        return None
    for previous in reversed(earlier):
        if previous in _ARM_TREATMENTS:
            return ARM_DEMAG_CODE
        if previous is TreatmentType.IRM:
            return IRM_DEMAG_CODE
        if previous is TreatmentType.PAUSE:
            return None  # an offline treatment of unknown kind
    return NRM_DEMAG_CODE


@dataclass(frozen=True)
class RemPropRow:
    """One rem_prop row and the local key that prevents writing it twice."""

    key: str
    values: Mapping[str, Any]

    @property
    def sample_id(self) -> str:
        return str(self.values["SpecID"])


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _is_processed(record: Mapping[str, Any]) -> bool:
    """A domain/processing.py row (position in cm, corrected moments)."""
    return "position_cm" in record or "x_corr" in record


def _position_cm(record: Mapping[str, Any]) -> float | None:
    if "position_cm" in record:
        return _number(record.get("position_cm"))
    mm = _number(record.get("position_mm"))  # RunEngine records before processing
    return None if mm is None else round(mm / 10.0, 6)


def _corrected(record: Mapping[str, Any]) -> tuple[float, float, float]:
    """Corrected moment (emu): x_corr when processed, else the mean x/y/z."""
    values = []
    for axis in ("x", "y", "z"):
        value = _number(record.get(f"{axis}_corr"))
        if value is None:
            value = _number(record.get(axis))
        if value is None:
            raise ValueError(f"no {axis} moment")
        values.append(value)
    return values[0], values[1], values[2]


def _first(readings: Sequence[Mapping[str, Any]], key: str) -> Any:
    return next((r[key] for r in readings if r.get(key) is not None), None)


def rem_prop_rows(
    run: Mapping[str, Any], results: Sequence[Mapping[str, Any]], settings: IrmDatabaseSettings,
) -> list[RemPropRow]:
    """assemble_and_write_DB.vi: one row per sample measurement and position.

    ``results`` are processed rows (``domain.measurement`` READING_KEYS +
    PROCESSED_KEYS: position_cm, x_corr ... in emu) or the RunEngine's raw
    records (position_mm, x/y/z, sequence). Processed Leader, Sample and
    Trailer rows with a position each give a row, so a continuous scan gives
    one row per position; background rows give none. Raw records give Sample
    rows only, as before; raw readings of one DAQ action (same ``sequence``)
    at one position are averaged.

    A sample's measurements are told apart by ``sequence``, else by the
    measurement's Bkgnd #1 time, else by a position coming round again. The
    n-th measurement of a sample is matched to the n-th queue step of that
    sample that has a measurement, which gives its treatment.

    Moments are written in Am² (``EMU_TO_AM2``), positions in cm.
    """
    run_id = str(run.get("run_id", ""))
    plan = QueuePlan.from_dict(run["plan"]) if run.get("plan") else None
    steps_by_sample: dict[str, list] = {}
    for step in (plan.steps if plan else ()):
        if step.measurement_type is not MeasurementType.NONE:
            steps_by_sample.setdefault(step.sample.sample_id, []).append(step)

    groups: dict[tuple, list[Mapping[str, Any]]] = {}
    order: list[tuple] = []
    state: dict[str, dict[str, Any]] = {}
    for record in results:
        if record.get("run_id") != run_id:
            continue
        daq_type = str(getattr(record.get("daq_type"), "value", record.get("daq_type")))
        position = _position_cm(record)
        # Raw RunEngine records keep the earlier rule (Sample readings only).
        scan_point = _is_processed(record) and daq_type in ("Leader", "Trailer") and position is not None
        if daq_type != "Sample" and not scan_point:
            continue
        sample_id = str(record.get("sample_id"))
        sequence = record.get("sequence")
        marker = sequence if sequence is not None else record.get("bkg1_elapsed_s")
        current = state.setdefault(sample_id, {"index": -1, "marker": None, "positions": set()})
        if (
            current["index"] < 0
            or (marker is not None and marker != current["marker"])
            or (marker is None and position in current["positions"])
        ):
            current.update(index=current["index"] + 1, marker=marker, positions=set())
        current["positions"].add(position)
        label = sequence if sequence is not None else f"m{current['index']}"
        key = (sample_id, current["index"], label, position, record.get("position_mm"))
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(record)

    rows: list[RemPropRow] = []
    for key in order:
        sample_id, index, label, position, position_mm = key
        readings = groups[key]
        steps = steps_by_sample.get(sample_id, [])
        step = steps[index] if index < len(steps) else (steps[-1] if steps else None)
        earlier = [s.treatment_type for s in steps[:index]] if step and index < len(steps) else []
        sample = step.sample if step else SampleMetadata(sample_id=sample_id)
        try:
            vectors = [_corrected(r) for r in readings]
        except ValueError:
            continue
        mean_emu = [sum(v[axis] for v in vectors) / len(vectors) for axis in range(3)]
        mean = [value * EMU_TO_AM2 for value in mean_emu]
        vector = vector_properties(*mean)
        processed = _is_processed(readings[0])

        # Direction: the processing chain's sample-rotated direction when it
        # gave one (Rotate.vi), else rotate here; specimen frame without orientation.
        geographic = None
        inc_sample, dec_sample = _number(_first(readings, "inc_sample")), _number(_first(readings, "dec_sample"))
        if processed and inc_sample is not None and dec_sample is not None:
            inc, dec = math.radians(inc_sample), math.radians(dec_sample)
            geographic = (
                vector.intensity * math.cos(inc) * math.cos(dec),
                vector.intensity * math.cos(inc) * math.sin(dec),
                vector.intensity * math.sin(inc),
            )
        elif sample.azimuth_deg is not None and sample.plunge_deg is not None:
            rotated = specimen_to_geographic(
                VectorMeasurementResult(mean[0], mean[1], mean[2], "Am2", sample_id), sample.azimuth_deg, sample.plunge_deg,
            )
            geographic = (rotated.x, rotated.y, rotated.z)
        if geographic and processed and inc_sample is not None:
            declination, inclination = dec_sample % 360.0, inc_sample
        else:
            direction = vector_properties(*geographic) if geographic else vector
            declination, inclination = direction.declination_deg, direction.inclination_deg

        mode = str(_first(readings, "measurement_mode") or "")
        intensity = _number(_first(readings, "intensity"))
        j_value, label_norm = None, None
        if sample.mass_g:
            j_value, label_norm = vector.intensity / (sample.mass_g / 1000.0), "mass"
        elif processed and intensity is not None:
            # processing.py intensity is emu/cm³ (volume, or area x response for continuous).
            j_value = intensity * EMU_PER_CC_TO_A_PER_M
            label_norm = "area" if mode.lower() == "continuous" else "volume"
        elif sample.volume_cc:
            j_value, label_norm = vector.intensity / (sample.volume_cc * 1e-6), "volume"

        stamp = str(readings[0].get("timestamp") or "")
        try:
            when = datetime.fromisoformat(stamp).astimezone()
        except ValueError:
            when = None
        treatment = step.treatment_type if step else TreatmentType.NONE
        treatment_value = step.treatment_value if step else None
        run_number = _first(readings, "run_number")
        if run_number is None:
            run_number = run.get("run_number")
        core_offset = _number(_first(readings, "core_offset_cm"))
        if core_offset is None:
            core_offset = _number(run.get("core_offset_cm"))
        if core_offset is None and processed and mode.lower() == "continuous":
            core_offset = 0.0  # LabVIEW Core Offset 0: the sample frame is the tray frame
        n_meas = sum(int(r.get("n_averaged") or 1) for r in readings) if processed else len(readings)

        values = {column: None for column in REM_PROP_COLUMNS}
        values.update({
            "SpecOwner": sample.owner or "",
            "SpecID": sample_id,
            "Date": when.strftime("%Y-%m-%d") if when else "",
            "Time": when.strftime("%H:%M:%S") if when else "",
            "Mx": mean[0], "My": mean[1], "Mz": mean[2],
            "M_N": geographic[0] if geographic else None,
            "M_E": geographic[1] if geographic else None,
            "M_V": geographic[2] if geographic else None,
            "Moment": vector.intensity,
            "Dec": declination,
            "Inc": inclination,
            # Not derivable: LabVIEW's definition is not recovered; passed through if processing adds it.
            "Drift ratio": _number(_first(readings, "drift_ratio")),
            "N meas": n_meas,
            "Meas position": position,
            "Run number": int(run_number) if _number(run_number) is not None else None,
            "comment": f"Long Core run {run_id[:8]}",
            "Inst Code": settings.instrument_code,
            "J (Am2/kg or A/m)": j_value,
            "norm area or mass": label_norm,
            "Tmax or AF max": treatment_value,
            "core offset (cm)": core_offset,
            "Meas Code": measurement_code(treatment, earlier),
            "Meas Type": _remanence_type(treatment, treatment_value),
        })
        # Raw records keep the earlier key (sequence and position in mm), so
        # the local log still recognises rows written before this change.
        where = position_mm if not processed else f"{position:g}cm" if position is not None else None
        rows.append(RemPropRow(f"{run_id}:{sample_id}:{label}:{where}", values))
    return rows


class DatabaseLog:
    """Local record of every write attempt (workspace ``database_log.json``)."""

    def __init__(self, directory: str | Path) -> None:
        self.path = Path(directory) / "database_log.json"
        self.entries: list[dict[str, Any]] = []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, list):
                self.entries = [entry for entry in data if isinstance(entry, dict)]
        except (OSError, ValueError):
            self.entries = []

    def written_keys(self, target: str | None = None) -> set[str]:
        """Rows already written; per target, so practice writes never block real ones."""
        return {
            key for entry in self.entries
            if entry.get("ok") and (target is None or entry.get("target") == target)
            for key in entry.get("keys", ())
        }

    def record(self, *, run_id: str, table: str, target: str, keys: Iterable[str], ok: bool, error: str = "") -> dict[str, Any]:
        keys = list(keys)
        entry = {
            "time": datetime.now().astimezone().isoformat(timespec="seconds"),
            "run_id": run_id, "table": table, "target": target,
            "rows": len(keys), "keys": keys, "ok": ok, "error": error,
        }
        self.entries.append(entry)
        atomic_write_json(self.path, self.entries)
        return entry
