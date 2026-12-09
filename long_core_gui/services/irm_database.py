"""IRM database workflows: specimens into the queue, results into rem_prop.

LabVIEW counterparts: ``Discrete Sample Selection_DB.vi`` / ``Section
Information_DB.vi`` (Get Spec, Limit Specimen, Limit Batch ID, Add2Batch,
Update len/area) and ``assemble_and_write_DB.vi`` with ``rem_prop_table.vi``
(write one remanence row per measurement after a run, if "DB Yes").
"""

from __future__ import annotations

import json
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


@dataclass(frozen=True)
class RemPropRow:
    """One rem_prop row and the local key that prevents writing it twice."""

    key: str
    values: Mapping[str, Any]

    @property
    def sample_id(self) -> str:
        return str(self.values["SpecID"])


def rem_prop_rows(
    run: Mapping[str, Any], results: Sequence[Mapping[str, Any]], settings: IrmDatabaseSettings,
) -> list[RemPropRow]:
    """assemble_and_write_DB.vi: one row per sample measurement and position.

    Readings of one Sample DAQ action (same ``sequence``) at one position are
    averaged. The n-th measurement of a sample is matched to the n-th queue
    step of that sample that has a measurement, which gives its treatment.
    """
    run_id = str(run.get("run_id", ""))
    plan = QueuePlan.from_dict(run["plan"]) if run.get("plan") else None
    steps_by_sample: dict[str, list] = {}
    for step in (plan.steps if plan else ()):
        if step.measurement_type is not MeasurementType.NONE:
            steps_by_sample.setdefault(step.sample.sample_id, []).append(step)

    groups: dict[tuple, list[Mapping[str, Any]]] = {}
    order: list[tuple] = []
    for record in results:
        if record.get("run_id") != run_id or record.get("daq_type") != "Sample":
            continue
        key = (str(record.get("sample_id")), record.get("sequence"), record.get("position_mm"))
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(record)

    seen_sequences: dict[str, list] = {}
    rows: list[RemPropRow] = []
    for key in order:
        sample_id, sequence, position = key
        readings = groups[key]
        sequences = seen_sequences.setdefault(sample_id, [])
        if sequence not in sequences:
            sequences.append(sequence)
        steps = steps_by_sample.get(sample_id, [])
        index = sequences.index(sequence)
        step = steps[index] if index < len(steps) else (steps[-1] if steps else None)
        sample = step.sample if step else SampleMetadata(sample_id=sample_id)
        try:
            mean = [sum(float(r[axis]) for r in readings) / len(readings) for axis in ("x", "y", "z")]
        except (KeyError, TypeError, ValueError):
            continue
        vector = vector_properties(*mean)
        geographic = None
        if sample.azimuth_deg is not None and sample.plunge_deg is not None:
            rotated = specimen_to_geographic(
                VectorMeasurementResult(mean[0], mean[1], mean[2], "a.u.", sample_id), sample.azimuth_deg, sample.plunge_deg,
            )
            geographic = (rotated.x, rotated.y, rotated.z)
        direction = vector_properties(*geographic) if geographic else vector
        normaliser, label = None, None
        if sample.mass_g:
            normaliser, label = sample.mass_g / 1000.0, "mass"
        elif sample.volume_cc:
            normaliser, label = sample.volume_cc * 1e-6, "volume"
        stamp = str(readings[0].get("timestamp") or "")
        try:
            when = datetime.fromisoformat(stamp).astimezone()
        except ValueError:
            when = None
        treatment = step.treatment_type if step else TreatmentType.NONE
        treatment_value = step.treatment_value if step else None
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
            "Dec": direction.declination_deg,
            "Inc": direction.inclination_deg,
            "N meas": len(readings),
            "Meas position": position,
            "comment": f"Long Core run {run_id[:8]}",
            "Inst Code": settings.instrument_code,
            "J (Am2/kg or A/m)": vector.intensity / normaliser if normaliser else None,
            "norm area or mass": label,
            "Tmax or AF max": treatment_value,
            "Meas Type": _remanence_type(treatment, treatment_value),
        })
        rows.append(RemPropRow(f"{run_id}:{sample_id}:{sequence}:{position}", values))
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
