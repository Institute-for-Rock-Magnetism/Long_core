"""LabVIEW Long Core ``.DAT`` run files: one header row, then one row per position.

The rows come from the correction chain (``domain/processing.py``): one
processed record per position, with the keys in
``domain.measurement.READING_KEYS`` + ``PROCESSED_KEYS``. Positions are in cm
and moments in emu, as LabVIEW wrote them.

Evidence (string constants inflated from the VI heaps of ``Labview_source/``;
the HTML report ``reconstructions/html_reports/Save_Yes-No.txt`` lines
1171-1366 lists the same VIs and their controls):

* Column names and their order: ``Labview_source/File/Long Core Header
  Writer.vi``, the 97 header string constants in heap order (``Sample ID`` ...
  ``Z feedback``), followed by the constants ``?`` (the header of an unknown
  data type), a tab and ``\\r\\n``. ``DAT_COLUMNS`` keeps the LabVIEW spelling,
  including ``Sample Azimiuth`` and ``X responce``. **Confirmed.**
* Separator tab, line end CR LF: the same VI's constants ``\\t`` and ``\\r\\n``.
  The 2009 ``.DAT`` files are tab separated with one header row
  (reconstructions/sample_handler/SITE_SETUP_VALUES.md lines 152-155).
  **Confirmed.**
* Which columns a file holds is set by ``File Format Data.ctl``: a ``File Format
  Array`` of ``File Data Types.ctl`` (94 data types, one per column group, plus
  ``<blank>``) and ``Save Leader/Trailer Data?``. The saved site array is not
  recovered, so ``DAT_COLUMNS`` is every column in Header Writer order and
  ``write_dat`` takes a ``columns`` subset. Four data types give two headers
  each (94 types - ``<blank>`` + 4 = 97 headers); for ``AF Demag X-Y amplitude``
  (``AF Y`` + ``AF X``, Data Writer format ``%d\\t%d``) and ``ARM amplitude``
  (``ARM Gauss`` + ``ARM axis``, ``%.2f\\tAXIAL`` / ``%.2f\\tTRANS``) the Data
  Writer constants confirm both columns. ``Sample ID`` + ``Time Stamp`` and
  ``Continuous area or discrete sample volume`` -> ``Area`` + ``Volume`` are
  **inferred** to write both columns as well.
* Values: ``Labview_source/File/Long Core Data Writer.vi`` constants. Missing
  values are written ``NA``; moments ``%.4e``; angles and sample geometry
  ``%.2f``; counts and DAQ timer values ``%d``; SQUID calibration ``%.2e``
  (2009 value ``2.46E-5``); response ``%.2f`` (2009: ``7.44``); filter ``1 Hz``
  / ``10 Hz`` / ``100 Hz`` / ``Wide Band``; range ``1 x`` / ``10 x`` /
  ``100 x`` / ``Extended``; slew ``Slow`` / ``Fast``; ``YES`` / ``NO``;
  ``SAMPLE/CONTINUOUS``, ``TRAY/CONTINUOUS``, ``SAMPLE/DISCRETE``,
  ``TRAY/DISCRETE``; ``LEADER`` / ``SAMPLE`` / ``TRAILER``; ``Normal +X +Y`` /
  ``Flipped -X -Y``; the treatment names of ``TREATMENT_NAMES``. The format
  constants are **confirmed**; which column uses which format follows their
  heap order and is **inferred** for Position (``%.1f``), the lengths and
  settling time (``%.1f``), IRM Gauss (``%.2f``) and Temp C (``%d``).
* Numbers follow LabVIEW's ``%e``: upper-case ``E`` and no zero padding in the
  exponent (``2.46E-5``, SITE_SETUP_VALUES.md line 68). The ``+`` on positive
  exponents is **inferred**.
* Time stamps are written ``YYYY-MM-DD HH:MM:SS`` in local time, as the 2009
  ``Tray Timestamp`` values are quoted (SITE_SETUP_VALUES.md lines 214-216);
  LabVIEW's own date format is **not recovered**.
* DAQ timer values (``MM drift time``, ``Bkg #1/#2 time``) were LabVIEW
  millisecond tick counts; here they are milliseconds since the run started
  (``elapsed_s`` x 1000), which keeps the differences drift correction uses.
* Background readings have no row of their own: the Data type column only
  knows LEADER / SAMPLE / TRAILER, and the backgrounds appear in the ``bkg``
  columns of every row.

Columns the processed rows do not carry (run number, area, orientation, SQUID
settings, treatment, ...) come from the ``context`` mapping, keyed by column
name; ``treatment_columns`` fills the treatment block. Unknown values are
``NA``.
"""

from __future__ import annotations

import math
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from ..domain.models import TreatmentType

#: Long Core Header Writer.vi header constants, in order (LabVIEW spelling).
DAT_COLUMNS: tuple[str, ...] = (
    "Sample ID", "Time Stamp", "Run #", "Tray #", "Position", "Sample Timestamp", "Tray Timestamp",
    "Area", "Volume", "Depth",
    "Inclination: Unrotated", "Inclination: Sample Rotated", "Inclination: Formation Rotated",
    "Declination: Unrotated", "Declination: Sample Rotated", "Declination: Formation Rotated",
    "Intensity", "Sample Azimiuth", "Sample Dip", "Formation Dip Azimuth", "Formation Dip", "Mag Dev",
    "X intensity", "X meter", "X mean", "X corr", "X std dev",
    "Y intensity", "Y meter", "Y mean", "Y corr", "Y std dev",
    "Z intensity", "Z meter", "Z mean", "Z corr", "Z std dev",
    "# MM averaged", "X drift", "Y drift", "Z drift", "MM drift time",
    "X bkg #1", "X bkg #2", "Y bkg #1", "Y bkg #2", "Z bkg #1", "Z bkg #2", "Bkg #1 time", "Bkg #2 time",
    "MS mean", "MS corr", "MS std dev", "# MS averaged", "MS drift", "MS drift time",
    "MS bkg #1", "MS bkg #2", "MS bkg #1 time", "MS bkg #2 time", "MS range", "MS unit",
    "Treatment Type", "AF Y", "AF X", "AF Z", "ARM Gauss", "ARM axis", "IRM Gauss", "Temp C", "Offline Comment",
    "Meas. type", "Data type", "Orientation", "Leader length", "Trailer length", "Settling time",
    "Drift corrected", "Tray corrected",
    "X calib", "Y calib", "Z calib", "X responce", "Y responce", "Z responce",
    "X filter", "Y filter", "Z filter", "X range", "Y range", "Z range",
    "X slew", "Y slew", "Z slew", "X feedback", "Y feedback", "Z feedback",
)

DAT_SEPARATOR = "\t"
DAT_NEWLINE = "\r\n"
#: Long Core Data Writer.vi writes NA where a value does not apply.
DAT_MISSING = "NA"
#: Data types that get a row; LabVIEW's Save Leader/Trailer Data? drops LEADER and TRAILER.
ROW_DATA_TYPES = ("Leader", "Sample", "Trailer")

#: Long Core Data Writer.vi Treatment Type strings for this app's treatments.
#: ``Degauss + ARM`` is written as LabVIEW's three-axis variant (inferred).
TREATMENT_NAMES: dict[TreatmentType, str] = {
    TreatmentType.DEGAUSS_XYZ: "Degauss X, Y, & Z",
    TreatmentType.DEGAUSS_XY: "Degauss X & Y",
    TreatmentType.DEGAUSS_Z: "Degauss Z",
    TreatmentType.DEGAUSS_ARM_AXIAL: "Degauss X, Y, & Z - ARM axial",
    TreatmentType.DEGAUSS_ARM_TRANSVERSE: "Degauss X, Y, & Z - ARM transverse",
    TreatmentType.ARM_AXIAL: "ARM axial",
    TreatmentType.ARM_TRANSVERSE: "ARM Transverse",
    TreatmentType.IRM: "IRM",
    TreatmentType.FURNACE: "Thermal Demag",
    TreatmentType.PAUSE: "Offline",
    TreatmentType.NONE: "None",
}
#: Offline kinds of User's Pause.vi, as Long Core Data Writer.vi names them.
OFFLINE_NAMES: dict[str, str] = {
    "Degauss": "Offline Degauss", "IRM": "Offline IRM", "ARM": "Offline ARM",
    "Thermal": "Offline Thermal", "Pause": "Offline other", "other": "Offline other",
}

FILTERS = ("1 Hz", "10 Hz", "100 Hz", "Wide Band")
RANGES = ("1 x", "10 x", "100 x", "Extended")
SLEWS = ("Slow", "Fast")


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def labview_e(value: float, digits: int) -> str:
    """LabVIEW ``%.<digits>e``: ``2.46E-5``, ``-1.2340E+2``, ``0.00E+0``."""

    mantissa, exponent = f"{value:.{digits}e}".split("e")
    return f"{mantissa}E{int(exponent):+d}"


def _fixed(digits: int) -> Callable[[Any], str | None]:
    def format_(value: Any) -> str | None:
        number = _number(value)
        return None if number is None else f"{number:.{digits}f}"
    return format_


def _scientific(digits: int) -> Callable[[Any], str | None]:
    def format_(value: Any) -> str | None:
        number = _number(value)
        return None if number is None else labview_e(number, digits)
    return format_


def _integer(value: Any) -> str | None:
    number = _number(value)
    return None if number is None else str(int(round(number)))


def _milliseconds(value: Any) -> str | None:
    number = _number(value)
    return None if number is None else str(int(round(number * 1000.0)))


def _yes_no(value: Any) -> str | None:
    return None if value is None else ("YES" if value else "NO")


def _text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value.value if hasattr(value, "value") else value)
    # A tab or line break inside a value would shift every later column.
    return " ".join(text.replace("\t", " ").splitlines()) or None


def _timestamp(value: Any) -> str | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        when = value
    else:
        try:
            when = datetime.fromisoformat(str(value))
        except ValueError:
            return _text(value)
    if when.tzinfo is not None:
        when = when.astimezone()
    return when.strftime("%Y-%m-%d %H:%M:%S")


def _choice(options: Sequence[str]) -> Callable[[Any], str | None]:
    """LabVIEW ring text; matched case-insensitively, other text kept as is.

    Writing never fails on an odd value: losing a run's file is worse than an
    unusual word in one column.
    """

    by_lower = {option.lower(): option for option in options}

    def format_(value: Any) -> str | None:
        text = _text(value)
        return None if text is None else by_lower.get(text.lower(), text)
    return format_


def _feedback(value: Any) -> str | None:
    text = _text(value)
    if text is None:
        return None
    lowered = text.lower()
    if lowered in ("close", "closed"):
        return "Close"
    if lowered in ("open",):
        return "Open"
    return text


def _orientation(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return "Flipped -X -Y" if value else "Normal +X +Y"
    text = str(value).lower()
    if text.startswith("flip"):
        return "Flipped -X -Y"
    if text.startswith("normal"):
        return "Normal +X +Y"
    return _text(value)


def _treatment(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, TreatmentType):
        return TREATMENT_NAMES[value]
    try:
        return TREATMENT_NAMES[TreatmentType(str(value))]
    except ValueError:
        return _text(value)


_MOMENT = _scientific(4)
_ANGLE = _fixed(2)
_LENGTH = _fixed(1)

#: Column -> formatter (Long Core Data Writer.vi formats; see the module notes).
COLUMN_FORMATS: dict[str, Callable[[Any], str | None]] = {
    "Sample ID": _text, "Time Stamp": _timestamp, "Run #": _integer, "Tray #": _integer,
    "Position": _LENGTH, "Sample Timestamp": _timestamp, "Tray Timestamp": _timestamp,
    "Area": _ANGLE, "Volume": _ANGLE, "Depth": _ANGLE,
    "Inclination: Unrotated": _ANGLE, "Inclination: Sample Rotated": _ANGLE,
    "Inclination: Formation Rotated": _ANGLE, "Declination: Unrotated": _ANGLE,
    "Declination: Sample Rotated": _ANGLE, "Declination: Formation Rotated": _ANGLE,
    "Intensity": _MOMENT, "Sample Azimiuth": _ANGLE, "Sample Dip": _ANGLE,
    "Formation Dip Azimuth": _ANGLE, "Formation Dip": _ANGLE, "Mag Dev": _ANGLE,
    "# MM averaged": _integer, "MM drift time": _milliseconds,
    "Bkg #1 time": _milliseconds, "Bkg #2 time": _milliseconds,
    "MS mean": _MOMENT, "MS corr": _MOMENT, "MS std dev": _MOMENT, "# MS averaged": _integer,
    "MS drift": _MOMENT, "MS drift time": _milliseconds, "MS bkg #1": _MOMENT, "MS bkg #2": _MOMENT,
    "MS bkg #1 time": _milliseconds, "MS bkg #2 time": _milliseconds, "MS range": _text, "MS unit": _text,
    "Treatment Type": _treatment, "AF Y": _integer, "AF X": _integer, "AF Z": _integer,
    "ARM Gauss": _fixed(2), "ARM axis": _choice(("AXIAL", "TRANS")), "IRM Gauss": _fixed(2),
    "Temp C": _integer, "Offline Comment": _text,
    "Meas. type": _choice(("SAMPLE/CONTINUOUS", "TRAY/CONTINUOUS", "SAMPLE/DISCRETE", "TRAY/DISCRETE")),
    "Data type": _choice(("LEADER", "SAMPLE", "TRAILER")), "Orientation": _orientation,
    "Leader length": _LENGTH, "Trailer length": _LENGTH, "Settling time": _LENGTH,
    "Drift corrected": _yes_no, "Tray corrected": _yes_no,
}
for _axis in "XYZ":
    COLUMN_FORMATS.update({
        f"{_axis} intensity": _MOMENT, f"{_axis} meter": _MOMENT, f"{_axis} mean": _MOMENT,
        f"{_axis} corr": _MOMENT, f"{_axis} std dev": _MOMENT, f"{_axis} drift": _MOMENT,
        f"{_axis} bkg #1": _MOMENT, f"{_axis} bkg #2": _MOMENT,
        f"{_axis} calib": _scientific(2), f"{_axis} responce": _fixed(2),
        f"{_axis} filter": _choice(FILTERS), f"{_axis} range": _choice(RANGES),
        f"{_axis} slew": _choice(SLEWS), f"{_axis} feedback": _feedback,
    })
del _axis
assert set(COLUMN_FORMATS) == set(DAT_COLUMNS), set(DAT_COLUMNS) ^ set(COLUMN_FORMATS)

#: Columns filled from a processed row (READING_KEYS + PROCESSED_KEYS); the
#: row wins over ``context`` when it holds a value.
ROW_KEYS: dict[str, str] = {
    "Sample ID": "sample_id", "Time Stamp": "timestamp", "Position": "position_cm",
    "Tray Timestamp": "tray_taken_at",
    "Inclination: Unrotated": "inc_unrotated", "Inclination: Sample Rotated": "inc_sample",
    "Inclination: Formation Rotated": "inc_formation", "Declination: Unrotated": "dec_unrotated",
    "Declination: Sample Rotated": "dec_sample", "Declination: Formation Rotated": "dec_formation",
    "Intensity": "intensity", "# MM averaged": "n_averaged", "MM drift time": "elapsed_s",
    "Bkg #1 time": "bkg1_elapsed_s", "Bkg #2 time": "bkg2_elapsed_s",
    "Drift corrected": "drift_corrected", "Tray corrected": "tray_corrected",
}
for _axis in "XYZ":
    _key = _axis.lower()
    ROW_KEYS.update({
        f"{_axis} intensity": f"{_key}_intensity",  # not in the contract yet; NA unless a row adds it
        f"{_axis} meter": f"{_key}_meter", f"{_axis} mean": _key, f"{_axis} corr": f"{_key}_corr",
        f"{_axis} std dev": f"{_key}_std", f"{_axis} drift": f"{_key}_drift",
        f"{_axis} bkg #1": f"bkg1_{_key}", f"{_axis} bkg #2": f"bkg2_{_key}",
    })
del _axis, _key


def treatment_columns(
    treatment: TreatmentType | str | None,
    value: float | None = None,
    *,
    bias_gauss: float | None = None,
    offline: str | None = None,
    comment: str | None = None,
) -> dict[str, Any]:
    """The treatment block of a row (``context`` values for one measurement).

    ``value`` is the peak AF field (mT, as LabVIEW enters it), the IRM field or
    the furnace temperature (C). AF X-Y amplitude goes to both ``AF Y`` and
    ``AF X`` (Data Writer ``%d\\t%d``). ``bias_gauss`` is the ARM bias field.
    ``offline`` is the User's Pause.vi kind (``Degauss``, ``IRM``, ``ARM``,
    ``Thermal`` or ``other``).
    """

    kind = TreatmentType(treatment.value if isinstance(treatment, TreatmentType) else treatment) \
        if treatment is not None else TreatmentType.NONE
    columns: dict[str, Any] = {"Treatment Type": TREATMENT_NAMES[kind], "Offline Comment": comment}
    if kind in (TreatmentType.DEGAUSS_XYZ, TreatmentType.DEGAUSS_XY,
                TreatmentType.DEGAUSS_ARM_AXIAL, TreatmentType.DEGAUSS_ARM_TRANSVERSE):
        columns["AF Y"] = columns["AF X"] = value
    if kind in (TreatmentType.DEGAUSS_XYZ, TreatmentType.DEGAUSS_Z,
                TreatmentType.DEGAUSS_ARM_AXIAL, TreatmentType.DEGAUSS_ARM_TRANSVERSE):
        columns["AF Z"] = value
    if kind in (TreatmentType.DEGAUSS_ARM_AXIAL, TreatmentType.ARM_AXIAL):
        columns["ARM Gauss"], columns["ARM axis"] = bias_gauss, "AXIAL"
    if kind in (TreatmentType.DEGAUSS_ARM_TRANSVERSE, TreatmentType.ARM_TRANSVERSE):
        columns["ARM Gauss"], columns["ARM axis"] = bias_gauss, "TRANS"
    if kind is TreatmentType.IRM:
        columns["IRM Gauss"] = value
    if kind is TreatmentType.FURNACE:
        columns["Temp C"] = value
    if kind is TreatmentType.PAUSE and offline:
        columns["Treatment Type"] = OFFLINE_NAMES.get(offline, f"Offline {offline}")
    return columns


def _check_columns(columns: Sequence[str]) -> tuple[str, ...]:
    unknown = [name for name in columns if name not in COLUMN_FORMATS]
    if unknown:
        raise ValueError(f"unknown .DAT columns: {', '.join(unknown)}")
    if not columns:
        raise ValueError("a .DAT file needs at least one column")
    return tuple(columns)


def dat_header(columns: Sequence[str] = DAT_COLUMNS) -> str:
    """Long Core Header Writer.vi: the header line, CR LF included."""

    return DAT_SEPARATOR.join(_check_columns(columns)) + DAT_NEWLINE


def dat_values(row: Mapping[str, Any], context: Mapping[str, Any] | None = None) -> dict[str, str]:
    """Every column of one processed row, formatted; ``NA`` where unknown."""

    context = context or {}
    unknown = [name for name in context if name not in COLUMN_FORMATS]
    if unknown:
        raise ValueError(f"unknown .DAT columns in context: {', '.join(unknown)}")
    values: dict[str, Any] = dict(context)
    for column, key in ROW_KEYS.items():
        if row.get(key) is not None:
            values[column] = row[key]
    subject, mode = row.get("subject"), row.get("measurement_mode")
    if subject and mode:
        values["Meas. type"] = f"{_text(subject).upper()}/{_text(mode).upper()}"
    daq_type = row.get("daq_type")
    if daq_type:
        values["Data type"] = _text(daq_type).upper()
    out: dict[str, str] = {}
    for column in DAT_COLUMNS:
        text = COLUMN_FORMATS[column](values.get(column))
        out[column] = DAT_MISSING if text is None else text
    return out


def dat_line(
    row: Mapping[str, Any], context: Mapping[str, Any] | None = None, columns: Sequence[str] = DAT_COLUMNS,
) -> str:
    """Long Core Data Writer.vi: one data line, CR LF included."""

    values = dat_values(row, context)
    return DAT_SEPARATOR.join(values[name] for name in _check_columns(columns)) + DAT_NEWLINE


def dat_rows(rows: Iterable[Mapping[str, Any]], save_leader_trailer: bool = True) -> list[Mapping[str, Any]]:
    """The rows a .DAT file holds: no backgrounds; Leader/Trailer only if saved."""

    kept = ROW_DATA_TYPES if save_leader_trailer else ("Sample",)
    return [row for row in rows if _text(row.get("daq_type")) in kept]


def format_dat(
    rows: Iterable[Mapping[str, Any]],
    context: Mapping[str, Any] | Callable[[Mapping[str, Any]], Mapping[str, Any]] | None = None,
    *,
    columns: Sequence[str] = DAT_COLUMNS,
    save_leader_trailer: bool = True,
    header: bool = True,
) -> str:
    """Header (optional) and one line per Leader/Sample/Trailer row.

    ``context`` is a column -> value mapping shared by every row, or a function
    of the row that returns one (e.g. to give each queue step its treatment).
    """

    columns = _check_columns(columns)
    lines = [dat_header(columns)] if header else []
    for row in dat_rows(rows, save_leader_trailer):
        row_context = context(row) if callable(context) else context
        lines.append(dat_line(row, row_context, columns))
    return "".join(lines)


def write_dat(
    path: str | Path,
    rows: Iterable[Mapping[str, Any]],
    context: Mapping[str, Any] | Callable[[Mapping[str, Any]], Mapping[str, Any]] | None = None,
    *,
    columns: Sequence[str] = DAT_COLUMNS,
    save_leader_trailer: bool = True,
    append: bool = False,
) -> Path:
    """Write (or append to) a .DAT file; the header goes only into a new or empty file.

    LabVIEW called the Header Writer once per file and the Data Writer after
    each measurement, so a run's file grows by appending.
    """

    path = Path(path)
    new_file = not append or not path.exists() or path.stat().st_size == 0
    text = format_dat(rows, context, columns=columns, save_leader_trailer=save_leader_trailer, header=new_file)
    path.parent.mkdir(parents=True, exist_ok=True)
    # newline="" keeps CR LF exactly; cp1252 is the Windows code page LabVIEW wrote.
    with path.open("w" if new_file else "a", encoding="cp1252", errors="replace", newline="") as handle:
        handle.write(text)
    return path
