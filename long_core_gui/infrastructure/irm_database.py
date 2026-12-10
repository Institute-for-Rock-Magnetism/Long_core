"""Client for the IRM specimen database (LabVIEW ``IRM Database`` VIs).

Evidence (reconstructions/IRM_DATABASE_REVERSE_ENGINEERING.md):

* ``get_usernames.vi``: ``DB Tools Open Connec (String)`` with data source
  ``irmdb`` and login ``user``, then ``DB Tools Select Data`` on table
  ``irm_users``, column ``user``.
* ``get_specimens.vi``: ``SELECT IRM_Specimens.* FROM `IRM_Specimens` WHERE
  IRM_Specimens.`Specimen_owner` LIKE '<user>%'`` (backtick quoting: MySQL).
* ``rem_prop_table.vi`` / ``write_to_IRM_DB2.vi`` (HTML export only; the VIs
  are not in the recovered source): one row per measurement with the fields in
  ``REM_PROP_COLUMNS``. Table and column names are unverified; the irm_dbview
  views suggest ``irm_remanence_measurements`` (see the reconstruction notes).
* The irm_dbview views (read 2026-12-09) name the login column ``IRM_user`` and
  use ``Specimen_mass[g]`` and ``Specimen_length[cm]``; the server matches table
  names case-insensitively, so LabVIEW's ``IRM_Specimens`` still resolves.

The live database is reached through ODBC (``pyodbc``, optional). Simulation
and tests use an in-memory SQLite stand-in with the same tables and SQL.
"""

from __future__ import annotations

import re
import sqlite3
import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Mapping, Sequence

from .config import IrmDatabaseSettings

# LabVIEW selected irm_users.user; the irm_dbview views name it IRM_user, so the
# login column is matched by name (_USER_COLUMNS).
USERS_SQL = "SELECT * FROM `irm_users`"
_USER_COLUMNS = ("irmuser", "user", "username", "login")
SPECIMENS_SQL = (
    "SELECT IRM_Specimens.* FROM `IRM_Specimens` "
    "WHERE IRM_Specimens.`Specimen_owner` LIKE ?"
)

#: rem_prop_table.vi cluster labels, in order (HTML export of Extract Input Data).
REM_PROP_COLUMNS: tuple[str, ...] = (
    "SpecOwner", "SpecID", "Date", "Time", "Mx", "My", "Mz", "M_N", "M_E", "M_V",
    "Moment", "Dec", "Inc", "Drift ratio", "N meas", "Meas position", "Run number",
    "comment", "Inst Code", "J (Am2/kg or A/m)", "norm area or mass", "Tmax or AF max",
    "Num1", "Num2", "Num3", "Num4", "Num5", "Num6", "Num7", "core offset (cm)",
    "Meas Code", "Meas Type",
)


class IrmDatabaseError(RuntimeError):
    """The database could not be reached or refused a statement."""


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


# get_specimens.vi returns IRM_Specimens.*; its column names are not in the
# recovered source, so columns are matched by name (Specimen_owner is known).
_ALIASES: dict[str, tuple[str, ...]] = {
    "specimen_id": ("specimenid", "specid", "specimen", "specimenname", "sampleid", "sample", "name"),
    "description": ("specimendescription", "description", "descrip", "specimendescrip", "desc"),
    "owner": ("specimenowner", "owner", "user", "userid"),
    "batch_id": ("batchid", "batch", "specimenbatch"),
    "length_cm": ("specimenlengthcm", "lengthcm", "length", "specimenlength", "len"),
    "azimuth_deg": ("specimenazimuth", "azimuth", "specaz", "az", "specimenaz"),
    "plunge_deg": ("specimenplunge", "plunge", "specpl", "specimendip", "pl", "dip"),
    "site_azimuth_deg": ("siteazimuth", "siteaz"),
    "site_plunge_deg": ("siteplunge", "sitepl", "sitedip"),
    "mass_g": ("specimenmassg", "specimenmass", "massg", "mass"),
    "volume_cc": ("specimenvolumecc", "specimenvolume", "volumecc", "volume", "vol"),
    "key": ("key", "specimenkey", "pk", "id"),
}


@dataclass(frozen=True)
class Specimen:
    """One IRM_Specimens row, with the fields get_specimens.vi shows."""

    specimen_id: str
    description: str = ""
    owner: str = ""
    batch_id: str = ""
    length_cm: float | None = None
    azimuth_deg: float | None = None
    plunge_deg: float | None = None
    site_azimuth_deg: float | None = None
    site_plunge_deg: float | None = None
    mass_g: float | None = None
    volume_cc: float | None = None
    key: str = ""
    raw: Mapping[str, Any] = field(default_factory=dict, compare=False)


def _number(value: Any) -> float | None:
    """convert_null.vi: NULL (and blanks) become 'not set' rather than zero."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and abs(number) != float("inf") else None


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def specimen_from_row(columns: Sequence[str], row: Sequence[Any]) -> Specimen:
    raw = dict(zip(columns, row))
    normalized = {_norm(name): name for name in columns}
    found: dict[str, Any] = {}
    used: set[str] = set()
    for target, aliases in _ALIASES.items():
        for alias in aliases:
            column = normalized.get(alias)
            if column is not None and column not in used:
                found[target] = raw[column]
                used.add(column)
                break
    return Specimen(
        specimen_id=_text(found.get("specimen_id")),
        description=_text(found.get("description")),
        owner=_text(found.get("owner")),
        batch_id=_text(found.get("batch_id")),
        length_cm=_number(found.get("length_cm")),
        azimuth_deg=_number(found.get("azimuth_deg")),
        plunge_deg=_number(found.get("plunge_deg")),
        site_azimuth_deg=_number(found.get("site_azimuth_deg")),
        site_plunge_deg=_number(found.get("site_plunge_deg")),
        mass_g=_number(found.get("mass_g")),
        volume_cc=_number(found.get("volume_cc")),
        key=_text(found.get("key")),
        raw=raw,
    )


def _quote(name: str) -> str:
    if "`" in name:
        raise IrmDatabaseError(f"invalid column name {name!r}")
    return f"`{name}`"


class IrmDatabase:
    """A DB-API connection with the LabVIEW queries. Calls are serialized."""

    def __init__(self, connection: Any, description: str, *, simulated: bool = False) -> None:
        self._connection = connection
        self._lock = threading.Lock()
        self.description = description
        self.simulated = simulated

    @property
    def is_open(self) -> bool:
        return self._connection is not None

    def close(self) -> None:
        with self._lock:
            if self._connection is not None:
                try:
                    self._connection.close()
                finally:
                    self._connection = None

    def _execute(self, sql: str, parameters: Sequence[Any] = ()) -> tuple[list[str], list[tuple]]:
        with self._lock:
            if self._connection is None:
                raise IrmDatabaseError("not connected")
            try:
                cursor = self._connection.cursor()
                cursor.execute(sql, tuple(parameters))
                columns = [item[0] for item in cursor.description or ()]
                rows = [tuple(row) for row in cursor.fetchall()] if columns else []
                cursor.close()
                return columns, rows
            except IrmDatabaseError:
                raise
            except Exception as exc:  # driver-specific error types
                raise IrmDatabaseError(str(exc)) from exc

    def users(self) -> list[str]:
        """get_usernames.vi: every login in irm_users, sorted case-insensitively."""
        columns, rows = self._execute(USERS_SQL)
        normalized = [_norm(name) for name in columns]
        index = next((normalized.index(alias) for alias in _USER_COLUMNS if alias in normalized), None)
        if index is None:
            raise IrmDatabaseError(f"irm_users has no login column (columns: {', '.join(columns)})")
        names = {_text(row[index]) for row in rows if _text(row[index])}
        return sorted(names, key=str.casefold)

    def specimens(self, owner: str) -> list[Specimen]:
        """get_specimens.vi: specimens whose owner starts with ``owner``."""
        owner = owner.strip()
        if not owner:
            raise IrmDatabaseError("choose a user first")
        columns, rows = self._execute(SPECIMENS_SQL, (owner.replace("%", "") + "%",))
        specimens = [specimen_from_row(columns, row) for row in rows]
        return sorted((s for s in specimens if s.specimen_id), key=lambda s: s.specimen_id.casefold())

    def insert_rows(self, table: str, rows: Iterable[Mapping[str, Any]], columns: Sequence[str] = REM_PROP_COLUMNS) -> int:
        """write_to_IRM_DB2.vi: insert rows in one transaction; all or nothing."""
        if not table.replace("_", "").isalnum():
            raise IrmDatabaseError(f"invalid table name {table!r}")
        rows = list(rows)
        if not rows:
            return 0
        sql = (
            f"INSERT INTO {_quote(table)} ({', '.join(_quote(c) for c in columns)}) "
            f"VALUES ({', '.join('?' for _ in columns)})"
        )
        with self._lock:
            if self._connection is None:
                raise IrmDatabaseError("not connected")
            try:
                cursor = self._connection.cursor()
                for row in rows:
                    cursor.execute(sql, tuple(row.get(column) for column in columns))
                self._connection.commit()
                cursor.close()
            except Exception as exc:
                try:
                    self._connection.rollback()
                except Exception:
                    pass
                raise IrmDatabaseError(str(exc)) from exc
        return len(rows)


_SYSTEM_DATABASES = {"information_schema", "performance_schema", "mysql", "sys"}


def _databases_for_login(pyodbc: Any, parts: list[str], timeout_s: int) -> list[str] | None:
    """Databases a MySQL login may open, signing in with no default database; None if unknown."""
    try:
        connection = pyodbc.connect(";".join([*parts, "DATABASE="]), timeout=timeout_s, autocommit=True)
    except Exception:
        return None
    try:
        cursor = connection.cursor()
        cursor.execute("SHOW DATABASES")
        return sorted(str(row[0]) for row in cursor.fetchall() if str(row[0]).lower() not in _SYSTEM_DATABASES)
    except Exception:
        return None
    finally:
        connection.close()


def open_odbc(settings: IrmDatabaseSettings, password: str, *, timeout_s: int = 10) -> IrmDatabase:
    """Open the live database over ODBC, as DB Tools Open Connection did."""
    try:
        import pyodbc  # type: ignore[import-not-found]
    except ImportError as exc:
        raise IrmDatabaseError(
            "the pyodbc package is not installed; install it with  python -m pip install pyodbc"
        ) from exc
    parts = [settings.connection_string.strip().rstrip(";")]
    if settings.user:
        parts.append(f"UID={settings.user}")
    if password:
        parts.append("PWD={" + password.replace("}", "}}") + "}")
    try:
        connection = pyodbc.connect(";".join(parts), timeout=timeout_s, autocommit=False)
    except Exception as exc:
        message = str(exc)
        if "(1044)" in message:
            # The login was accepted but may not open the configured database
            # (MySQL error 1044). Say which databases it can open (read-only).
            usable = _databases_for_login(pyodbc, parts, timeout_s)
            if usable is not None:
                message += f" Databases this login can open: {', '.join(usable) or 'none'}."
        if password:
            message = message.replace(password, "***")
        raise IrmDatabaseError(message) from exc
    return IrmDatabase(connection, settings.connection_string)


# Column names follow the irm_dbview views (checked 2026-12-09), plus LabVIEW's
# site orientation fields.
SIMULATED_SCHEMA = (
    "CREATE TABLE `irm_users` (`IRM_user` TEXT PRIMARY KEY, `Key` INTEGER)",
    "CREATE TABLE `IRM_Specimens` (`Specimen_ID` TEXT, `Specimen_description` TEXT, "
    "`Specimen_length[cm]` REAL, `Batch_ID` TEXT, `Specimen_azimuth` REAL, `Specimen_plunge` REAL, "
    "`Site_azimuth` REAL, `Site_plunge` REAL, `Specimen_mass[g]` REAL, `Specimen_volume` REAL, "
    "`Specimen_owner` TEXT, `Key` INTEGER PRIMARY KEY)",
    "CREATE TABLE `rem_prop` (" + ", ".join(f"`{c}`" for c in REM_PROP_COLUMNS) + ")",
)

SIMULATED_USERS = ("demo", "demo_student", "teaching")
SIMULATED_SPECIMENS = (
    ("LC-A01", "Lake core A, section 1", 150.0, "LAKE-A", 0.0, 90.0, None, None, None, None, "demo"),
    ("LC-A02", "Lake core A, section 2", 148.5, "LAKE-A", 0.0, 90.0, None, None, None, None, "demo"),
    ("LC-A03", "Lake core A, section 3", 92.0, "LAKE-A", 0.0, 90.0, None, None, None, None, "demo"),
    ("BX-101", "Basalt cube, flow 1", 2.2, "FLOW-1", 125.0, 30.0, 210.0, 12.0, 23.4, 10.6, "demo"),
    ("BX-102", "Basalt cube, flow 1", 2.2, "FLOW-1", 131.0, 28.0, 210.0, 12.0, 22.9, 10.6, "demo"),
    ("BX-201", "Basalt cube, flow 2", 2.2, "FLOW-2", 98.0, 41.0, 188.0, 8.0, None, 10.6, "demo"),
    ("TS-01", "Teaching set, sandstone", 2.4, "CLASS", 45.0, 10.0, None, None, 18.0, 11.0, "teaching"),
)


def open_simulated(
    path: str | None = None, *, users: Sequence[str] = SIMULATED_USERS, specimens: Sequence[tuple] = SIMULATED_SPECIMENS,
) -> IrmDatabase:
    """A SQLite stand-in with the LabVIEW tables, for practice and tests.

    With ``path`` the practice database is a file that keeps its rows between
    sessions; it is created and filled with demo specimens on first use.
    """
    connection = sqlite3.connect(path or ":memory:", check_same_thread=False)
    existing = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if {"irm_users", "IRM_Specimens", "rem_prop"} <= existing:
        return IrmDatabase(connection, "simulated database", simulated=True)
    for statement in SIMULATED_SCHEMA:
        connection.execute(statement)
    connection.executemany("INSERT INTO `irm_users` (`IRM_user`) VALUES (?)", [(name,) for name in users])
    connection.executemany(
        "INSERT INTO `IRM_Specimens` (`Specimen_ID`, `Specimen_description`, `Specimen_length[cm]`, `Batch_ID`, "
        "`Specimen_azimuth`, `Specimen_plunge`, `Site_azimuth`, `Site_plunge`, `Specimen_mass[g]`, "
        "`Specimen_volume`, `Specimen_owner`) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        specimens,
    )
    connection.commit()
    return IrmDatabase(connection, "simulated database", simulated=True)


def simulated_rows(database: IrmDatabase, table: str = "rem_prop") -> list[dict[str, Any]]:
    """Read back rows from the stand-in (tests and the simulated History view)."""
    columns, rows = database._execute(f"SELECT * FROM {_quote(table)}")
    return [dict(zip(columns, row)) for row in rows]


OpenDatabase = Callable[[IrmDatabaseSettings, str], IrmDatabase]
