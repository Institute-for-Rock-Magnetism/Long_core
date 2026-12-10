"""Versioned, validated application and instrument configuration models."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import Enum
from math import isfinite
from pathlib import Path
from typing import Any, Mapping

from ..domain.track_setup import apply_site_values
from ..domain.measurement import MeasurementSettings
from ..domain.tray_profiles import TrayProfile, sync_profiles
from ..domain.twin import TrackGeometry

APPLICATION_CONFIG_VERSION = 1
INSTRUMENT_CONFIG_VERSION = 2
TRACK_PORT = "COM4"


class ConfigValidationError(ValueError):
    """Raised when persisted or user-provided configuration is unsafe."""


class Subsystem(str, Enum):
    TRACK = "TRACK"
    SQUID = "SQUID"
    MS = "MS"
    DG = "DG"
    ARM = "ARM"
    IRM = "IRM"
    FURNACE = "FURNACE"


@dataclass(frozen=True, slots=True)
class TrackCommissioningLimits:
    min_relative_steps: int = 10
    max_relative_steps: int = 2000
    min_accel_decel: int = 20
    max_speed: int = 2000

    def __post_init__(self) -> None:
        bounds = {
            "min_relative_steps": (10, 2000),
            "max_relative_steps": (self.min_relative_steps, 2000),
            "min_accel_decel": (20, 127),
            "max_speed": (50, 2000),
        }
        for name, (low, high) in bounds.items():
            value = getattr(self, name)
            if type(value) is not int or not low <= value <= high:
                raise ConfigValidationError(f"{name} must be an integer between {low} and {high}")
            if name.endswith("_steps") and value % 10:
                raise ConfigValidationError(f"{name} must be a multiple of 10")


@dataclass(frozen=True, slots=True)
class MotorTestLimits:
    """Bounds for the operator-run Motor test page.

    These reach the LabVIEW manual values: Track Utilities.vi moves at
    velocity 6000, Set ADV.vi defaults to 12000, Find Home Switch.vi uses
    A10/D10 (reconstructions/SAMPLE_HANDLER_REVERSE_ENGINEERING.md). The
    defaults stay below the controller maximum; raise them in the config file.
    """

    min_relative_steps: int = 10
    max_relative_steps: int = 170_000
    min_accel_decel: int = 10
    max_speed: int = 6000

    def __post_init__(self) -> None:
        bounds = {
            "min_relative_steps": (10, 1000),
            "max_relative_steps": (self.min_relative_steps, 16_777_210),
            "min_accel_decel": (0, 127),
            "max_speed": (50, 12000),
        }
        for name, (low, high) in bounds.items():
            value = getattr(self, name)
            if type(value) is not int or not low <= value <= high:
                raise ConfigValidationError(f"{name} must be an integer between {low} and {high}")
            if name.endswith("_steps") and value % 10:
                raise ConfigValidationError(f"{name} must be a multiple of 10")


@dataclass(frozen=True, slots=True)
class IrmDatabaseSettings:
    """Connection to the IRM specimen database (LabVIEW ``IRM Database`` VIs).

    ``get_usernames.vi`` and ``get_specimens.vi`` open the connection with
    ``DB Tools Open Connec (String)`` using the constants ``irmdb`` (ODBC data
    source), ``user`` (login); see reconstructions/IRM_DATABASE_REVERSE_ENGINEERING.md.
    ``user`` is only the user name suggested at sign-in: each person signs in
    with their own login, and the password is typed then and never stored.

    The results table follows ``rem_prop_table.vi``, whose VI is not in the
    recovered source; its name is unverified, so writing stays off until an
    operator enables it.
    """

    connection_string: str = "DSN=irmdb"
    user: str = "user"
    results_table: str = "rem_prop"
    writes_enabled: bool = False
    instrument_code: str = "2G long core"
    ask_after_run: bool = True

    def __post_init__(self) -> None:
        for name in ("connection_string", "results_table", "instrument_code"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ConfigValidationError(f"irm_database.{name} must be non-empty text")
        if not isinstance(self.user, str):
            raise ConfigValidationError("irm_database.user must be text")
        if not self.results_table.replace("_", "").isalnum():
            raise ConfigValidationError("irm_database.results_table may hold only letters, digits and _")
        for name in ("writes_enabled", "ask_after_run"):
            if not isinstance(getattr(self, name), bool):
                raise ConfigValidationError(f"irm_database.{name} must be boolean")
        if "pwd=" in self.connection_string.lower() or "password=" in self.connection_string.lower():
            raise ConfigValidationError("irm_database.connection_string must not contain a password")


def _default_profiles() -> dict[Subsystem, "SerialProfile"]:
    profiles = {subsystem: SerialProfile() for subsystem in Subsystem}
    # Live read-only probe capture in AGENTS.md, 2026-12-08.
    profiles[Subsystem.SQUID] = SerialProfile(
        port="COM3", baudrate=1200, write_prefix="\r", read_terminator="\r",
    )
    profiles[Subsystem.TRACK] = SerialProfile(port=TRACK_PORT, baudrate=1200)
    return profiles


@dataclass(frozen=True, slots=True)
class SerialProfile:
    """Serial framing for one subsystem; ``port=None`` means disconnected."""

    port: str | None = None
    baudrate: int = 9600
    bytesize: int = 8
    parity: str = "N"
    stopbits: float = 1.0
    read_timeout: float = 1.0
    write_timeout: float = 1.0
    inter_byte_timeout: float | None = None
    read_terminator: str = "\r\n"
    write_terminator: str = "\r"
    encoding: str = "ascii"
    write_prefix: str = ""
    # Routing information supplied by the owning config, including after a port edit.
    subsystem: Subsystem | None = field(default=None, repr=False, compare=False)
    track_port: str | None = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self.port is not None and (not isinstance(self.port, str) or not self.port.strip()):
            raise ConfigValidationError("port must be a non-empty string or None")
        if not isinstance(self.baudrate, int) or isinstance(self.baudrate, bool) or self.baudrate <= 0:
            raise ConfigValidationError("baudrate must be a positive integer")
        if self.bytesize not in {5, 6, 7, 8}:
            raise ConfigValidationError("bytesize must be one of 5, 6, 7, or 8")
        if self.parity.upper() not in {"N", "E", "O", "M", "S"}:
            raise ConfigValidationError("parity must be N, E, O, M, or S")
        if self.stopbits not in {1, 1.0, 1.5, 2, 2.0}:
            raise ConfigValidationError("stopbits must be 1, 1.5, or 2")
        for name in ("read_timeout", "write_timeout"):
            value = getattr(self, name)
            if not isinstance(value, (int, float)) or isinstance(value, bool) or value < 0:
                raise ConfigValidationError(f"{name} must be a non-negative number")
        if self.inter_byte_timeout is not None and (
            not isinstance(self.inter_byte_timeout, (int, float))
            or isinstance(self.inter_byte_timeout, bool)
            or self.inter_byte_timeout < 0
        ):
            raise ConfigValidationError("inter_byte_timeout must be non-negative or None")
        for name in ("read_terminator", "write_terminator", "write_prefix"):
            value = getattr(self, name)
            if not isinstance(value, str):
                raise ConfigValidationError(f"{name} must be text")
            try:
                value.encode(self.encoding)
            except (LookupError, UnicodeEncodeError) as exc:
                raise ConfigValidationError(f"invalid {name} or encoding") from exc
        try:
            "test".encode(self.encoding)
        except LookupError as exc:
            raise ConfigValidationError(f"unknown encoding: {self.encoding}") from exc

    def to_dict(self) -> dict[str, Any]:
        return {
            "port": self.port,
            "baudrate": self.baudrate,
            "bytesize": self.bytesize,
            "parity": self.parity.upper(),
            "stopbits": self.stopbits,
            "read_timeout": self.read_timeout,
            "write_timeout": self.write_timeout,
            "inter_byte_timeout": self.inter_byte_timeout,
            "read_terminator": self.read_terminator,
            "write_terminator": self.write_terminator,
            "write_prefix": self.write_prefix,
            "encoding": self.encoding,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "SerialProfile":
        if not isinstance(data, Mapping):
            raise ConfigValidationError("serial profile must be an object")
        allowed = set(cls.__dataclass_fields__) - {"subsystem", "track_port"}
        unknown = set(data) - allowed
        if unknown:
            raise ConfigValidationError(f"unknown serial profile fields: {sorted(unknown)}")
        try:
            return cls(**dict(data))
        except TypeError as exc:
            raise ConfigValidationError("invalid serial profile") from exc


# Keep the v1 factory settings fixed so later defaults cannot change migration.
_V1_DEFAULT_SERIAL_PROFILE = SerialProfile(
    port=None, baudrate=9600, bytesize=8, parity="N", stopbits=1.0,
    read_timeout=1.0, write_timeout=1.0, inter_byte_timeout=None,
    read_terminator="\r\n", write_terminator="\r", encoding="ascii", write_prefix="",
)


@dataclass(frozen=True, slots=True)
class InstrumentConfig:
    """Versioned serial configuration for all recovered LabVIEW subsystems."""

    version: int = INSTRUMENT_CONFIG_VERSION
    profiles: dict[Subsystem, SerialProfile] = field(default_factory=_default_profiles)

    def __post_init__(self) -> None:
        if self.version != INSTRUMENT_CONFIG_VERSION:
            raise ConfigValidationError(
                f"unsupported instrument config version {self.version}; "
                f"expected {INSTRUMENT_CONFIG_VERSION}"
            )
        normalized: dict[Subsystem, SerialProfile] = {}
        try:
            items = self.profiles.items()
        except AttributeError as exc:
            raise ConfigValidationError("profiles must be a mapping") from exc
        for key, profile in items:
            try:
                subsystem = key if isinstance(key, Subsystem) else Subsystem(str(key).upper())
            except ValueError as exc:
                raise ConfigValidationError(f"unknown subsystem: {key}") from exc
            if not isinstance(profile, SerialProfile):
                raise ConfigValidationError(f"profile for {subsystem.value} must be a SerialProfile")
            normalized[subsystem] = profile
        missing = set(Subsystem) - set(normalized)
        if missing:
            names = ", ".join(sorted(item.value for item in missing))
            raise ConfigValidationError(f"missing serial profiles: {names}")
        track_port = normalized[Subsystem.TRACK].port
        object.__setattr__(self, "profiles", {
            subsystem: replace(profile, subsystem=subsystem, track_port=track_port)
            for subsystem, profile in normalized.items()
        })

    def profile(self, subsystem: Subsystem | str) -> SerialProfile:
        key = subsystem if isinstance(subsystem, Subsystem) else Subsystem(subsystem.upper())
        return self.profiles[key]

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "profiles": {
                subsystem.value: self.profiles[subsystem].to_dict()
                for subsystem in Subsystem
            },
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "InstrumentConfig":
        if not isinstance(data, Mapping):
            raise ConfigValidationError("instrument config must be an object")
        unknown = set(data) - {"version", "profiles"}
        if unknown:
            raise ConfigValidationError(f"unknown instrument config fields: {sorted(unknown)}")
        version = data.get("version", 0)
        raw_profiles = data.get("profiles")
        if not isinstance(raw_profiles, Mapping):
            raise ConfigValidationError("instrument profiles must be an object")
        defaults = _default_profiles() if version == 1 else {}
        profiles: dict[Subsystem, SerialProfile] = {}
        for name, raw_profile in raw_profiles.items():
            try:
                subsystem = Subsystem(str(name).upper())
            except ValueError as exc:
                raise ConfigValidationError(f"unknown subsystem: {name}") from exc
            profile = SerialProfile.from_dict(raw_profile)
            if version == 1 and "write_prefix" not in raw_profile:
                if (
                    subsystem in {Subsystem.SQUID, Subsystem.TRACK}
                    and profile == _V1_DEFAULT_SERIAL_PROFILE
                ):
                    profile = defaults[subsystem]
                elif subsystem is Subsystem.SQUID:
                    profile = replace(profile, write_prefix="\r")
            profiles[subsystem] = profile
        if version == 1:
            version = INSTRUMENT_CONFIG_VERSION
        return cls(version=version, profiles=profiles)


#: SQUID Configuration of the site (reconstructions/sample_handler/SITE_SETUP_VALUES.md,
#: "Calibration X / Y / Z (current)": DFDS of Set Up SQUID Configuration.vi and
#: SQUID Subsystem.ctl, the same values the instrument PC used in 2026).
SITE_SQUID_CALIBRATION = (8.21e-5, 8.34e-5, 4.32e-5)
SQUID_RANGE_NAMES = ("1x range", "10x range", "100x range", "Extended range")


@dataclass(frozen=True, slots=True)
class SquidRunSettings:
    """SQUID calibration for hardware runs (Set Up SQUID Configuration.vi).

    ``reading_sign`` is the sign of ``counter + analog``. The recovered SQUID
    DAQ.vi gives +1; the live probe note in AGENTS.md gives -(data + count).
    It starts at 0, not set, and hardware runs are refused until the operator
    settles it on a known sample.
    """

    x_cal: float = SITE_SQUID_CALIBRATION[0]
    y_cal: float = SITE_SQUID_CALIBRATION[1]
    z_cal: float = SITE_SQUID_CALIBRATION[2]
    reading_sign: int = 0
    x_range: str = "1x range"
    y_range: str = "1x range"
    z_range: str = "1x range"

    def __post_init__(self) -> None:
        for name in ("x_cal", "y_cal", "z_cal"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value) or value == 0:
                raise ConfigValidationError(f"SQUID {name} must be a finite, nonzero number")
        if type(self.reading_sign) is not int or self.reading_sign not in (-1, 0, 1):
            raise ConfigValidationError("SQUID reading_sign must be -1, +1, or 0 (not set)")
        for name in ("x_range", "y_range", "z_range"):
            if getattr(self, name) not in SQUID_RANGE_NAMES:
                raise ConfigValidationError(f"SQUID {name} must be one of {', '.join(SQUID_RANGE_NAMES)}")

    def missing(self) -> tuple[str, ...]:
        """What still blocks a hardware run."""
        if self.reading_sign == 0:
            return ("the SQUID reading sign (+1 or -1): settle it on a known sample",)
        return ()

    def to_dict(self) -> dict[str, Any]:
        return {name: getattr(self, name) for name in type(self).__dataclass_fields__}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "SquidRunSettings":
        if not isinstance(data, Mapping):
            raise ConfigValidationError("squid_run must be an object")
        unknown = set(data) - set(cls.__dataclass_fields__)
        if unknown:
            raise ConfigValidationError(f"unknown squid_run fields: {sorted(unknown)}")
        return cls(**data)


@dataclass(frozen=True, slots=True)
class ApplicationConfig:
    """Top-level application configuration with conservative hardware defaults."""

    version: int = APPLICATION_CONFIG_VERSION
    application_name: str = "Long Core Control"
    simulation_mode: bool = True
    #: Explicit operator consent is required before any serial port can open.
    hardware_enabled: bool = False
    data_directory: str = "data"
    log_directory: str = "logs"
    log_level: str = "INFO"
    log_max_bytes: int = 5_000_000
    log_backup_count: int = 5
    instruments: InstrumentConfig = field(default_factory=InstrumentConfig)
    track_commissioning: TrackCommissioningLimits = field(default_factory=TrackCommissioningLimits)
    simulation_speed: float = 10.0
    # Placeholders, with any recorded site values (domain/track_setup.SITE_VALUES) dropped in.
    track_geometry: TrackGeometry = field(default_factory=lambda: apply_site_values(TrackGeometry()))
    motor_test: MotorTestLimits = field(default_factory=MotorTestLimits)
    irm_database: IrmDatabaseSettings = field(default_factory=IrmDatabaseSettings)
    # Named tray types; track_geometry holds the active one's values and the
    # active profile mirrors it (domain/tray_profiles.py). Empty means "make
    # the current holder geometry the default profile" (configs saved before
    # tray types).
    trays: tuple[TrayProfile, ...] = ()
    active_tray: str = ""
    # LabVIEW Measurement Parameters switches (# DAQs, Drift/Tray Corrected,
    # strip leader/trailer); domain/measurement.py.
    measurement: MeasurementSettings = field(default_factory=MeasurementSettings)
    squid_run: SquidRunSettings = field(default_factory=SquidRunSettings)

    def __post_init__(self) -> None:
        if self.version != APPLICATION_CONFIG_VERSION:
            raise ConfigValidationError(
                f"unsupported application config version {self.version}; "
                f"expected {APPLICATION_CONFIG_VERSION}"
            )
        if not isinstance(self.application_name, str) or not self.application_name.strip():
            raise ConfigValidationError("application_name must be non-empty")
        if not isinstance(self.simulation_mode, bool):
            raise ConfigValidationError("simulation_mode must be boolean")
        if not isinstance(self.hardware_enabled, bool):
            raise ConfigValidationError("hardware_enabled must be boolean")
        for name in ("data_directory", "log_directory"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip() or "\x00" in value:
                raise ConfigValidationError(f"{name} must be a valid non-empty path")
            Path(value)
        if self.log_level.upper() not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ConfigValidationError("unsupported log_level")
        if not isinstance(self.log_max_bytes, int) or self.log_max_bytes <= 0:
            raise ConfigValidationError("log_max_bytes must be a positive integer")
        if not isinstance(self.log_backup_count, int) or self.log_backup_count < 0:
            raise ConfigValidationError("log_backup_count must be a non-negative integer")
        if not isinstance(self.instruments, InstrumentConfig):
            raise ConfigValidationError("instruments must be an InstrumentConfig")
        if not isinstance(self.track_commissioning, TrackCommissioningLimits):
            raise ConfigValidationError("track_commissioning must be TrackCommissioningLimits")
        if (type(self.simulation_speed) not in (int, float)
                or not isfinite(self.simulation_speed) or self.simulation_speed <= 0):
            raise ConfigValidationError("simulation_speed must be finite and positive")
        if not isinstance(self.track_geometry, TrackGeometry):
            raise ConfigValidationError("track_geometry must be a TrackGeometry")
        if not isinstance(self.motor_test, MotorTestLimits):
            raise ConfigValidationError("motor_test must be MotorTestLimits")
        if not isinstance(self.irm_database, IrmDatabaseSettings):
            raise ConfigValidationError("irm_database must be IrmDatabaseSettings")
        if not isinstance(self.measurement, MeasurementSettings):
            raise ConfigValidationError("measurement must be MeasurementSettings")
        if not isinstance(self.squid_run, SquidRunSettings):
            raise ConfigValidationError("squid_run must be SquidRunSettings")
        if any(not isinstance(tray, TrayProfile) for tray in self.trays):
            raise ConfigValidationError("trays must be TrayProfile values")
        try:
            trays, active = sync_profiles(tuple(self.trays), self.active_tray, self.track_geometry)
        except ValueError as exc:
            raise ConfigValidationError(str(exc)) from exc
        object.__setattr__(self, "trays", trays)
        object.__setattr__(self, "active_tray", active)

    @property
    def tray(self) -> TrayProfile:
        """The active tray profile."""
        return next(tray for tray in self.trays if tray.name == self.active_tray)

    def with_active_tray(self, name: str) -> "ApplicationConfig":
        """Select another tray type: its values replace the tray fields of track_geometry."""
        profile = next((tray for tray in self.trays if tray.name == name), None)
        if profile is None:
            raise ConfigValidationError(f"no tray named {name!r}")
        return replace(self, track_geometry=profile.apply_to(self.track_geometry), active_tray=name)

    def with_tray(self, profile: TrayProfile, *, select: bool = False) -> "ApplicationConfig":
        """Add or replace a tray profile (by name); select it when asked or when it is active."""
        if any(tray.name == profile.name for tray in self.trays):
            trays = tuple(profile if tray.name == profile.name else tray for tray in self.trays)
        else:
            trays = self.trays + (profile,)
        config = replace(self, trays=trays)
        if select or profile.name == self.active_tray:
            config = replace(config, track_geometry=profile.apply_to(config.track_geometry), active_tray=profile.name)
        return config

    def to_dict(self) -> dict[str, Any]:
        values = self._to_dict()
        # Earlier builds reject unknown keys; keep their shared config readable
        # unless the operator changed these sections.
        if self.motor_test == MotorTestLimits():
            del values["motor_test"]
        if self.irm_database == IrmDatabaseSettings():
            del values["irm_database"]
        if self.measurement == MeasurementSettings():
            del values["measurement"]
        if self.squid_run == SquidRunSettings():
            del values["squid_run"]
        return values

    def _to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "application_name": self.application_name,
            "simulation_mode": self.simulation_mode,
            "hardware_enabled": self.hardware_enabled,
            "data_directory": self.data_directory,
            "log_directory": self.log_directory,
            "log_level": self.log_level.upper(),
            "log_max_bytes": self.log_max_bytes,
            "log_backup_count": self.log_backup_count,
            "instruments": self.instruments.to_dict(),
            "track_commissioning": {
                name: getattr(self.track_commissioning, name)
                for name in TrackCommissioningLimits.__dataclass_fields__
            },
            "simulation_speed": self.simulation_speed,
            "track_geometry": self.track_geometry.to_dict(),
            "motor_test": {
                name: getattr(self.motor_test, name) for name in MotorTestLimits.__dataclass_fields__
            },
            "irm_database": {
                name: getattr(self.irm_database, name) for name in IrmDatabaseSettings.__dataclass_fields__
            },
            "trays": [tray.to_dict() for tray in self.trays],
            "active_tray": self.active_tray,
            "measurement": self.measurement.to_dict(),
            "squid_run": self.squid_run.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ApplicationConfig":
        if not isinstance(data, Mapping):
            raise ConfigValidationError("application config must be an object")
        allowed = set(cls.__dataclass_fields__)
        unknown = set(data) - allowed
        if unknown:
            raise ConfigValidationError(f"unknown application config fields: {sorted(unknown)}")
        values = dict(data)
        if "instruments" in values:
            values["instruments"] = InstrumentConfig.from_dict(values["instruments"])
        try:
            if "track_commissioning" in values:
                values["track_commissioning"] = TrackCommissioningLimits(**values["track_commissioning"])
            if "motor_test" in values:
                values["motor_test"] = MotorTestLimits(**values["motor_test"])
            if "irm_database" in values:
                values["irm_database"] = IrmDatabaseSettings(**values["irm_database"])
            if "track_geometry" in values:
                try:
                    values["track_geometry"] = apply_site_values(TrackGeometry.from_dict(values["track_geometry"]))
                except ValueError as exc:
                    raise ConfigValidationError(f"invalid track_geometry: {exc}") from exc
            if "measurement" in values:
                try:
                    values["measurement"] = MeasurementSettings.from_dict(values["measurement"])
                except ValueError as exc:
                    raise ConfigValidationError(f"invalid measurement settings: {exc}") from exc
            if "squid_run" in values:
                values["squid_run"] = SquidRunSettings.from_dict(values["squid_run"])
            if "trays" in values:
                try:
                    values["trays"] = tuple(TrayProfile.from_dict(tray) for tray in values["trays"])
                except ValueError as exc:
                    raise ConfigValidationError(f"invalid trays: {exc}") from exc
            return cls(**values)
        except TypeError as exc:
            raise ConfigValidationError("invalid application config") from exc
