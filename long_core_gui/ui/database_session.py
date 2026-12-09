"""Shared IRM database session and specimen display helpers.

Owns the single open ``IrmDatabase`` connection, background worker thread,
chosen user, and loaded specimens so both the Queue and Database pages stay
in sync without duplicating connections or blocking the GUI thread.
"""

from __future__ import annotations

import math
from dataclasses import replace
from typing import TYPE_CHECKING, Any, Callable, Mapping

from PySide6.QtCore import QObject, QThread, Signal

from ..domain import SampleMetadata
from ..infrastructure.config import IrmDatabaseSettings
from ..infrastructure.irm_database import (
    IrmDatabase,
    Specimen,
    open_odbc,
    open_simulated,
)


if TYPE_CHECKING:
    from .main_window import MainWindow

SIMULATED, LIVE = "simulated", "live"
LAST_USER_SETTING_KEY = "database/last_user"
LAST_LOGIN_SETTING_KEY = "database/last_login"

# (suggested login, where the database is) -> Credentials, or None when cancelled.
# See database_login.SignInDialog; each person signs in with their own login.
CredentialsPrompt = Callable[[str, str], Any]


class _Task(QThread):
    done = Signal(object, str)

    def __init__(self, work: Callable[[], Any], parent: QObject) -> None:
        super().__init__(parent)
        self.work = work

    def run(self) -> None:
        try:
            self.done.emit(self.work(), "")
        except Exception as exc:  # reported in UI state, never raised into Qt
            self.done.emit(None, str(exc) or type(exc).__name__)


# ---------------------------------------------------------------- formatting


def format_sig(value: float, sig: int = 4) -> str:
    """Format a float with about *sig* significant digits without losing small values."""
    if not math.isfinite(value):
        return ""
    if value == 0:
        return "0"
    mag = abs(value)
    if 1e-3 <= mag < 1e6:
        order = math.floor(math.log10(mag))
        decimals = max(0, sig - 1 - order)
        text = f"{value:.{decimals}f}"
        if "." in text:
            text = text.rstrip("0").rstrip(".")
        return text
    return f"{value:.{sig}g}"


def format_mass(value: float | None) -> str:
    """Format specimen mass with mg precision below 1 g (4 significant digits)."""
    if value is None:
        return ""
    if 0 < value < 1.0:
        return f"{format_sig(value * 1000.0)} mg"
    return f"{format_sig(value)} g"


def format_volume(value: float | None) -> str:
    """Format specimen volume with ~4 significant digits."""
    if value is None:
        return ""
    return f"{format_sig(value)} cc"


def format_length(value: float | None) -> str:
    """Format specimen length with ~4 significant digits."""
    if value is None:
        return ""
    return f"{format_sig(value)} cm"


def format_orientation(azimuth_deg: float | None, plunge_deg: float | None) -> str:
    """Format azimuth / plunge pair in degrees."""
    if azimuth_deg is None and plunge_deg is None:
        return ""
    az = "—" if azimuth_deg is None else f"{format_sig(azimuth_deg)}°"
    pl = "—" if plunge_deg is None else f"{format_sig(plunge_deg)}°"
    return f"{az} / {pl}"


def is_placeholder_mass(value: float | None) -> bool:
    """True when mass looks like the 1000 g placeholder common in IRM records."""
    return value is not None and math.isclose(value, 1000.0, rel_tol=0.0, abs_tol=1e-9)


def specimen_field_warning(field: str, specimen: Specimen) -> str:
    """Return a plain-words warning if *field* will be ignored or looks like a placeholder."""
    if field == "mass_g":
        if specimen.mass_g is not None and specimen.mass_g <= 0:
            return f"Mass ({format_mass(specimen.mass_g)}) is not positive and will not be copied to the queue."
        if is_placeholder_mass(specimen.mass_g):
            return "Mass is 1000 g, which is often a placeholder value in the IRM database."
    elif field == "volume_cc":
        if specimen.volume_cc is not None and specimen.volume_cc <= 0:
            return f"Volume ({format_volume(specimen.volume_cc)}) is not positive and will not be copied to the queue."
    elif field == "length_cm":
        if specimen.length_cm is not None and specimen.length_cm <= 0:
            return f"Length ({format_length(specimen.length_cm)}) is not positive and will not be copied to the queue."
    elif field == "orientation":
        if specimen.azimuth_deg is not None and specimen.plunge_deg is not None:
            if not (-90 <= specimen.plunge_deg <= 90):
                return (
                    f"Orientation ({format_orientation(specimen.azimuth_deg, specimen.plunge_deg)}) "
                    "has plunge outside [-90°, 90°] and will not be copied."
                )
    return ""


def specimen_issues(specimen: Specimen) -> list[tuple[str, str]]:
    """Return ``(label, tone)`` chips describing missing or ignored fields on *specimen*."""
    issues: list[tuple[str, str]] = []
    if specimen.mass_g is not None and specimen.mass_g <= 0:
        issues.append(("Mass ignored: not positive", "warning"))
    elif is_placeholder_mass(specimen.mass_g):
        issues.append(("Mass is 1000 g: check placeholder", "warning"))
    if specimen.volume_cc is not None and specimen.volume_cc <= 0:
        issues.append(("Volume ignored: not positive", "warning"))
    if specimen.length_cm is not None and specimen.length_cm <= 0:
        issues.append(("Length ignored: not positive", "warning"))
    if specimen.azimuth_deg is None or specimen.plunge_deg is None:
        issues.append(("No orientation: geographic results unavailable", "warning"))
    elif not (-90 <= specimen.plunge_deg <= 90):
        issues.append(("Orientation ignored: plunge out of range", "warning"))
    valid_mass = specimen.mass_g is not None and specimen.mass_g > 0
    valid_vol = specimen.volume_cc is not None and specimen.volume_cc > 0
    if not valid_mass and not valid_vol:
        issues.append(("No mass or volume: J normalization unavailable", "neutral"))
    return issues


def sample_issues(sample: SampleMetadata, specimen: Specimen | None = None) -> list[tuple[str, str]]:
    """Return ``(label, tone)`` chips describing missing or ignored fields on a queued *sample*."""
    issues: list[tuple[str, str]] = []
    if specimen is not None:
        if specimen.mass_g is not None and specimen.mass_g <= 0:
            issues.append(("Mass ignored: not positive", "warning"))
        if specimen.volume_cc is not None and specimen.volume_cc <= 0:
            issues.append(("Volume ignored: not positive", "warning"))
        if specimen.length_cm is not None and specimen.length_cm <= 0:
            issues.append(("Length ignored: not positive", "warning"))
        if (
            specimen.azimuth_deg is not None
            and specimen.plunge_deg is not None
            and not (-90 <= specimen.plunge_deg <= 90)
        ):
            issues.append(("Orientation ignored: plunge out of range", "warning"))
    if is_placeholder_mass(sample.mass_g):
        issues.append(("Mass is 1000 g: check placeholder", "warning"))
    if sample.azimuth_deg is None or sample.plunge_deg is None:
        if not any("Orientation ignored" in text for text, _ in issues):
            issues.append(("No orientation: geographic results unavailable", "warning"))
    if sample.mass_g is None and sample.volume_cc is None:
        issues.append(("No mass or volume: J normalization unavailable", "neutral"))
    if not sample.owner:
        issues.append(("Manual ID: not linked to database", "neutral"))
    return issues


def format_sample_tooltip(sample: SampleMetadata) -> str:
    """Multi-line tooltip summarizing sample metadata for a queue table cell."""
    lines = [f"Sample: {sample.sample_id}"]
    if sample.owner:
        lines.append(f"Owner: {sample.owner}")
    if sample.name:
        lines.append(f"Description: {sample.name}")
    if sample.collection:
        lines.append(f"Batch: {sample.collection}")
    orient = format_orientation(sample.azimuth_deg, sample.plunge_deg)
    lines.append(f"Orientation (Az/Pl): {orient or 'Not set'}")
    lines.append(f"Mass: {format_mass(sample.mass_g) or 'Not set'}")
    lines.append(f"Volume: {format_volume(sample.volume_cc) or 'Not set'}")
    lines.append(f"Length: {format_length(sample.length_cm) or 'Not set'}")
    return "\n".join(lines)


def format_specimen_tooltip(specimen: Specimen, extra_warning: str = "") -> str:
    """Multi-line tooltip for a specimen table cell, leading with warning & full description."""
    lines: list[str] = []
    if extra_warning:
        lines.append(f"WARNING: {extra_warning}")
    if specimen.description:
        lines.append(specimen.description)
    if specimen.raw:
        if lines:
            lines.append("")
        lines.extend(
            f"{key}: {'' if value is None else value}" for key, value in specimen.raw.items()
        )
    else:
        lines.append(f"Specimen: {specimen.specimen_id}")
        if specimen.batch_id:
            lines.append(f"Batch: {specimen.batch_id}")
        if specimen.owner:
            lines.append(f"Owner: {specimen.owner}")
    return "\n".join(lines)


# --------------------------------------------------------------- session


def sign_in_problem(error: str) -> str:
    """Say in plain words why signing in failed; the raw driver text goes to the log."""
    text = error.casefold()
    if "access denied" in text or "28000" in text or "authentication" in text:
        return "the user name or password was not accepted."
    if "data source name not found" in text or "im002" in text or "pyodbc" in text and "not installed" in text:
        return "this computer is not set up for the IRM lab database (ask the lab manager)."
    if any(word in text for word in ("can't connect", "cannot connect", "2003", "2005", "timeout", "timed out", "unreachable")):
        return "the database server could not be reached. Check the network (campus network or VPN)."
    return error


class DatabaseSession(QObject):
    """Single shared IRM database connection owned by ``MainWindow``."""

    changed = Signal()
    connection_changed = Signal(bool)
    users_changed = Signal()
    specimens_changed = Signal()
    busy_changed = Signal(bool)
    message_changed = Signal(str)

    def __init__(self, window: "MainWindow") -> None:
        super().__init__(window)
        self._window = window
        self.database: IrmDatabase | None = None
        self.source: str = SIMULATED
        self.users: list[str] = []
        self.user: str = ""
        self.specimens: list[Specimen] = []
        self._specimens_by_id: dict[str, Specimen] = {}
        self.last_message: str = "Connect to load users and browse specimens."
        self.last_level: str = "neutral"
        self._task: _Task | None = None
        self.login: str = ""  # database login of the signed-in person (IRM database only)
        self._attempted_login: str = ""

    # ------------------------------------------------------------ properties

    @property
    def settings(self) -> IrmDatabaseSettings:
        return self._window.config.irm_database

    @property
    def busy(self) -> bool:
        return self._task is not None

    @property
    def connected(self) -> bool:
        return self.database is not None and self.database.is_open

    @property
    def is_simulated(self) -> bool:
        return self.database is not None and self.database.simulated

    @property
    def practice_path(self) -> str:
        return str(self._window.repository.directory / "practice_database.sqlite")

    # --------------------------------------------------------------- helpers

    def target_label(self) -> str:
        if self.database is None:
            return ""
        return "simulated database" if self.database.simulated else f"IRM database ({self.database.description})"

    def connection_chip_state(self) -> tuple[str, str]:
        """Return ``(text, tone)`` for header/strip connection chips."""
        if self.busy:
            return ("Working", "accent")
        if self.connected:
            if self.database is not None and self.database.simulated:
                return ("Practice database", "accent")
            return (f"IRM database: {self.login}" if self.login else "IRM database", "success")
        return ("Not connected", "neutral")

    def prefixed_status(self) -> tuple[str, str]:
        """Return ``(prefixed_text, level)`` so status is clear without colour."""
        prefixes = {
            "ready": "READY",
            "working": "WORKING",
            "warning": "WARNING",
            "error": "ERROR",
            "neutral": "OFFLINE",
        }
        level = "working" if self.busy else self.last_level
        prefix = prefixes.get(level, "INFO")
        return (f"{prefix} - {self.last_message}", level)

    def batches(self) -> list[str]:
        return sorted({s.batch_id for s in self.specimens if s.batch_id}, key=str.casefold)

    def specimen_by_id(self, sample_id: str) -> Specimen | None:
        key = sample_id.strip()
        if not key:
            return None
        return self._specimens_by_id.get(key)

    def set_source(self, source: str) -> None:
        if source not in (SIMULATED, LIVE) or self.connected or self.busy:
            return
        if self.source != source:
            self.source = source
            self.changed.emit()

    def set_message(self, text: str, level: str = "neutral") -> None:
        self.last_message = text
        self.last_level = level
        self.message_changed.emit(text)

    # ------------------------------------------------------------ QSettings

    def _settings_store(self):
        # Only the window's own store: a window built without one (tests) must
        # never read or write the operator's saved settings.
        return getattr(self._window, "_ui_settings", None)

    def last_saved_user(self) -> str:
        store = self._settings_store()
        if store is None:
            return ""
        try:
            value = store.value(LAST_USER_SETTING_KEY, "")
        except Exception:
            return ""
        return str(value or "").strip()

    def _save_last_user(self, name: str) -> None:
        store = self._settings_store()
        if not name or store is None:
            return
        try:
            store.setValue(LAST_USER_SETTING_KEY, name)
            store.sync()
        except Exception:
            pass

    # --------------------------------------------------------- async runner

    def run_task(
        self,
        work: Callable[[], Any],
        done: Callable[[Any, str], None],
        message: str,
    ) -> bool:
        """Run *work* on a worker thread and invoke *done(result, error)* on the GUI thread."""
        if self._task is not None:
            return False
        task = _Task(work, self)
        self._task = task
        self.set_message(message, "working")
        self.busy_changed.emit(True)
        self.changed.emit()

        def finished(result: Any, error: str) -> None:
            self._task = None
            done(result, error)
            # done() may have queued a follow-up task (e.g. auto-choosing last user).
            if self._task is None:
                self.busy_changed.emit(False)
                self.changed.emit()

        task.done.connect(finished)
        task.finished.connect(task.deleteLater)
        task.start()
        return True

    def insert_rows(
        self,
        table: str,
        rows: list[Mapping[str, Any]],
        done: Callable[[Any, str], None],
        message: str,
    ) -> bool:
        """Insert result rows on the background thread through the open connection."""
        if not self.connected or self.busy or self.database is None:
            return False
        database = self.database
        return self.run_task(lambda: database.insert_rows(table, rows), done, message)

    # ----------------------------------------------------------- connection

    def default_login(self) -> str:
        """User name to suggest in the sign-in dialog."""
        return self._attempted_login or self.saved_login() or self.settings.user

    def saved_login(self) -> str:
        store = self._settings_store()
        return str(store.value(LAST_LOGIN_SETTING_KEY, "") or "").strip() if store is not None else ""

    def _remember_login(self, login: str, remember: bool) -> None:
        store = self._settings_store()
        if store is None:
            return
        if remember:
            store.setValue(LAST_LOGIN_SETTING_KEY, login)
        else:
            store.remove(LAST_LOGIN_SETTING_KEY)
        store.sync()

    def connect(
        self,
        source: str | None = None,
        *,
        credentials_prompt: CredentialsPrompt | None = None,
        auto_choose_user: str = "",
    ) -> bool:
        """Connect; the IRM database asks each person for their own login and password.

        The password goes to the connection attempt only; it is not kept.
        """
        if self.connected or self.busy:
            return False
        target = source if source in (SIMULATED, LIVE) else self.source
        self.source = target
        if target == LIVE:
            if credentials_prompt is None:
                return False
            credentials = credentials_prompt(self.default_login(), self.settings.connection_string)
            if credentials is None or not credentials.login.strip() or not credentials.password:
                return False
            login = credentials.login.strip()
            self._attempted_login = login
            self._remember_login(login, credentials.remember_login)
            settings = replace(self.settings, user=login)
            password = credentials.password
            del credentials

            def work():
                database = open_odbc(settings, password)
                return database, database.users()

            # The person signing in is usually also the specimen owner.
            choose = auto_choose_user or login
        else:
            login = ""
            practice = self.practice_path
            choose = auto_choose_user

            def work():
                database = open_simulated(practice)
                return database, database.users()

        return self.run_task(
            work,
            lambda result, error: self._on_connected(result, error, choose, login),
            "Signing in..." if target == LIVE else "Connecting...",
        )

    def _on_connected(self, result: Any, error: str, auto_choose_user: str, login: str = "") -> None:
        if error:
            self.login = ""
            if login:
                self.set_message(f"Could not sign in as {login}: {sign_in_problem(error)}", "error")
            else:
                self.set_message(f"Could not connect: {error}", "error")
            self._window.log_event(f"Database: could not connect: {error}", 30)
            self.connection_changed.emit(False)
            return
        self.database, self.users = result
        self.login = login
        self.user = ""
        self.specimens = []
        self._specimens_by_id = {}
        self._window.log_event(
            f"Database: signed in to the {self.target_label()} as {login}" if login
            else f"Database: connected to the {self.target_label()}"
        )
        self.connection_changed.emit(True)
        self.users_changed.emit()

        matched = self._match_user(auto_choose_user) if auto_choose_user else ""
        if matched:
            self.choose_user(matched)
            return
        if self.users:
            signed_in = f"Signed in as {login}. " if login else ""
            self.set_message(
                f"{signed_in}Connected to the {self.target_label()}. "
                f"{len(self.users)} user{'s' if len(self.users) != 1 else ''}. Choose one to see their specimens.",
                "ready",
            )
        else:
            self.set_message(f"Connected to the {self.target_label()}, but no users were returned.", "warning")

    def _match_user(self, candidate: str) -> str:
        wanted = candidate.strip()
        if not wanted:
            return ""
        if wanted in self.users:
            return wanted
        lowered = wanted.casefold()
        for name in self.users:
            if name.casefold() == lowered:
                return name
        return ""

    def disconnect(self) -> None:
        if self.busy:
            return
        if self.database is not None:
            self.database.close()
        self.database = None
        self.login = ""
        self.users = []
        self.specimens = []
        self._specimens_by_id = {}
        self.user = ""
        self.set_message("Signed out." if self.source == LIVE else "Disconnected.", "neutral")
        self.connection_changed.emit(False)
        self.users_changed.emit()
        self.specimens_changed.emit()
        self.changed.emit()

    # ------------------------------------------------------------ specimens

    def choose_user(self, name: str) -> None:
        name = name.strip()
        if not self.connected or self.busy or not name or self.database is None:
            return
        database = self.database
        self.run_task(
            lambda: (name, database.specimens(name)),
            self._on_specimens_loaded,
            f"Loading specimens for {name}...",
        )

    def _on_specimens_loaded(self, result: Any, error: str) -> None:
        if error:
            self.set_message(f"Could not load specimens: {error}", "error")
            return
        self.user, self.specimens = result
        self._specimens_by_id = {s.specimen_id: s for s in self.specimens}
        self._save_last_user(self.user)
        if self.specimens:
            self.set_message(
                f"{len(self.specimens)} specimen{'s' if len(self.specimens) != 1 else ''} for {self.user}.",
                "ready",
            )
        else:
            self.set_message(f"No specimens are registered to {self.user}.", "warning")
        self.specimens_changed.emit()
