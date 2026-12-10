"""Apply the LabVIEW correction chain to a run's averaged readings.

A run's records (domain/measurement.py READING_KEYS) are grouped by
``(run_id, measurement_id)``: one queue line, or one tray. Each group holds
Bkgnd #1, the readings of one or more samples (a tray has several), and
Bkgnd #2. Once Bkgnd #2 is in, every sample of the group goes through
``domain.processing.process_measurement`` with the group's two backgrounds,
as LabVIEW's Long Core Data Processor did after each measurement.

The processed keys (PROCESSED_KEYS, EXTRA_PROCESSED_KEYS) are written back
onto the raw records, so the run record, the Data and Results pages, the
.DAT file and the database export all read one list. Leader and trailer
rows are kept and flagged ``stripped`` when Strip Leader & Trailer is on,
so the raw readings are never lost.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, Mapping, MutableMapping

from ..domain.measurement import (
    SUBJECT_TRAY, MeasurementSettings, TrayScan,
)
from ..domain.models import DAQType, DomainValidationError, MeasurementMode
from ..domain.processing import EXTRA_PROCESSED_KEYS, process_measurement
from ..domain.measurement import PROCESSED_KEYS

_BACKGROUND = DAQType.BACKGROUND.value
_ENDS = (DAQType.LEADER.value, DAQType.TRAILER.value)
_WRITTEN = tuple(PROCESSED_KEYS) + tuple(EXTRA_PROCESSED_KEYS)


def group_key(record: Mapping[str, Any]) -> tuple[Any, Any] | None:
    """(run_id, measurement_id), or None for a record from before the contract."""
    if record.get("measurement_id") is None:
        return None
    return record.get("run_id"), record.get("measurement_id")


def group_records(records: Iterable[Mapping[str, Any]], key: tuple[Any, Any]) -> list[MutableMapping[str, Any]]:
    return [record for record in records if group_key(record) == key]  # type: ignore[misc]


def is_complete(group: Iterable[Mapping[str, Any]]) -> bool:
    """True once the group's Bkgnd #2 has been read."""
    return any(r.get("daq_type") == _BACKGROUND and r.get("background_index") == 2 for r in group)


def process_group(
    group: list[MutableMapping[str, Any]],
    settings: MeasurementSettings,
    *,
    tray_scan: TrayScan | None = None,
    metadata_for: Callable[[str | None], Any] = lambda sample_id: None,
    response_cm: float | tuple[float, float, float] | None = None,
) -> list[str]:
    """Process every sample of one group in place; return the problems, one per sample refused.

    A refused sample (no tray scan, a position outside the scan, a missing
    background with drift on, ...) keeps its raw readings and gets
    ``processing_problem``; the others are still processed.
    """
    backgrounds = [r for r in group if r.get("daq_type") == _BACKGROUND]
    samples: dict[Any, list[MutableMapping[str, Any]]] = {}
    for record in group:
        if record.get("daq_type") != _BACKGROUND:
            samples.setdefault(record.get("sample_id"), []).append(record)
    keep_all = replace(settings, strip_leader_trailer=False)
    problems = []
    for sample_id, rows in samples.items():
        try:
            processed = process_measurement(
                backgrounds + rows, keep_all, tray_scan=tray_scan,
                metadata=metadata_for(sample_id), response_cm=response_cm,
            )
        except DomainValidationError as exc:
            text = "; ".join(f"{name} {message}" for name, message in exc.errors.items())
            problems.append(f"{sample_id or 'tray'}: {text}")
            for row in rows:
                row["processing_problem"] = text
            continue
        for row, out in zip(rows, processed):
            for name in _WRITTEN:
                if name in out:
                    row[name] = out[name]
            row["stripped"] = settings.strip_leader_trailer and row.get("daq_type") in _ENDS
            row.pop("processing_problem", None)
    return problems


def tray_scan_from_records(
    records: Iterable[Mapping[str, Any]], tray_name: str, *, source: str,
    taken_at: str | None = None, sample_interval_cm: float, leader_cm: float, trailer_cm: float,
) -> TrayScan:
    """The empty-tray scan of one tray-scan run (Update Tray Data.vi).

    Drift corrected between its own Bkgnd #1 and #2 when both were read;
    the stored points are (position_cm, x_corr, y_corr, z_corr) in emu.
    """
    records = [r for r in records if r.get("subject") == SUBJECT_TRAY]
    rows = [r for r in records if r.get("daq_type") != _BACKGROUND]
    if not rows:
        raise DomainValidationError({"tray_scan": "the run has no tray readings"})
    complete = is_complete(records)
    settings = MeasurementSettings(
        daqs_to_average=int(rows[0].get("n_averaged") or 1), drift_corrected=complete,
    )
    processed = process_measurement(records, settings)
    mode = MeasurementMode(rows[0].get("measurement_mode"))
    points = sorted(
        (float(p["position_cm"]), p["x_corr"], p["y_corr"], p["z_corr"]) for p in processed
    )
    return TrayScan(
        tray_name=tray_name, taken_at=taken_at or datetime.now(timezone.utc).isoformat(),
        measurement_mode=mode, sample_interval_cm=sample_interval_cm, leader_cm=leader_cm,
        trailer_cm=trailer_cm, daqs_to_average=settings.daqs_to_average,
        drift_corrected=complete, points=tuple(points), source=source,
    )
