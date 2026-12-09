"""Display-only formatting helpers for the instrument digital twin."""

from __future__ import annotations

from typing import Mapping

from ...domain.twin import (
    CoilState,
    Provenance,
    SquidAxisState,
    SquidState,
    Station,
    StationKind,
    TrackGeometry,
    TrackReadout,
)

# This instrument has no susceptibility (MS) meter and no IRM pulse magnet.
# The recovered geometry still carries their LabVIEW stations, so the twin
# hides them instead of drawing hardware that does not exist.
HIDDEN_STATION_KINDS: frozenset[StationKind] = frozenset(
    {StationKind.MS, StationKind.IRM_STAGE, StationKind.IRM_COIL}
)

# Coils the twin shows. The IRM coil is not fitted on this instrument.
SHOWN_COILS: tuple[str, ...] = ("AF", "ARM")

STATION_SHORT_LABELS: dict[StationKind, str] = {
    StationKind.LOAD_UNLOAD: "Load/unload",
    StationKind.BACKGROUND_1: "Background 1",
    StationKind.DEGAUSS_STAGE_1: "Degauss stage 1",
    StationKind.AF_COIL: "AF coil center",
    StationKind.DEGAUSS_STAGE_2: "Degauss stage 2",
    StationKind.SQUID: "SQUID",
    StationKind.BACKGROUND_2: "Background 2",
}

# Recovered LabVIEW status strings shown in sentence case.
_STATUS_TEXT = {
    "Stand By": "Standby",
    "Stand-By": "Standby",
    "Ramp Up": "Ramp up",
    "Ramp Down": "Ramp down",
    "Axial ON": "Axial on",
    "Trans. ON": "Transverse on",
    "DAQ On": "Measuring",
}

NOT_READ = "Not read"


def visible_stations(geometry: TrackGeometry) -> tuple[Station, ...]:
    """Stations that exist on this instrument (MS and IRM ones are hidden)."""
    return tuple(s for s in geometry.stations if s.kind not in HIDDEN_STATION_KINDS)


def station_label(station: Station) -> str:
    return STATION_SHORT_LABELS.get(station.kind, station.name)


def nearest_visible_station(position_cm: float, geometry: TrackGeometry) -> tuple[Station, float]:
    """Nearest shown station and the signed offset of ``position_cm`` from it."""
    station = min(visible_stations(geometry), key=lambda s: abs(position_cm - s.position_cm))
    return station, position_cm - station.position_cm


def display_status(status: str | None) -> str:
    if not status:
        return ""
    return _STATUS_TEXT.get(status, status)


def format_age(now: float, timestamp: float | None) -> str:
    if timestamp is None:
        return ""
    age = max(0.0, now - timestamp)
    if age < 60.0:
        return f"{age:.1f} s ago"
    minutes, seconds = divmod(int(age), 60)
    if minutes < 60:
        return f"{minutes} min {seconds:02d} s ago"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes:02d} min ago"


def format_steps(value: int | float | None) -> str:
    if value is None:
        return ""
    return f"{round(value):,}".replace(",", " ")


def format_cm(value: float | None, calibrated: bool, *, signed: bool = False) -> str:
    if value is None:
        return NOT_READ
    prefix = "" if calibrated else "≈ "
    number = f"{value:+.1f}" if signed else f"{value:.1f}"
    return f"{prefix}{number} cm"


def format_playback(speed: float) -> str:
    if abs(speed - 1.0) <= 1e-6:
        return ""
    if abs(speed - round(speed)) <= 1e-6:
        return f"x{int(round(speed))} playback"
    return f"x{speed:g} playback"


def format_coil_amplitude(coil: CoilState | None, *, verbose: bool = False) -> str:
    """Amplitude with unit, or an empty string when there is nothing to show."""
    if coil is None or coil.provenance is Provenance.NONE or coil.amplitude is None:
        return ""
    val = f"{coil.amplitude:g}"
    if not coil.unit:
        return val
    if coil.unit_verified:
        return f"{val} {coil.unit}"
    return f"{val} {coil.unit} (unit unverified)" if verbose else f"{val} {coil.unit} (?)"


def coils_provenance(coils: Mapping[str, CoilState]) -> tuple[Provenance, float | None]:
    shown = [c for name, c in coils.items() if name in SHOWN_COILS]
    live = [c for c in shown if c.provenance is Provenance.LIVE]
    if live:
        times = [c.t for c in live if c.t is not None]
        return Provenance.LIVE, max(times) if times else None
    sim = [c for c in shown if c.provenance is Provenance.SIMULATED]
    if sim:
        times = [c.t for c in sim if c.t is not None]
        return Provenance.SIMULATED, max(times) if times else None
    return Provenance.NONE, None


def format_squid_value(axis: SquidAxisState) -> str:
    if axis.value is None:
        return NOT_READ
    return f"{axis.value:+.2e}"


def format_squid_lock(axis: SquidAxisState) -> tuple[str, str]:
    """Flux-locked loop state as chip text and tone (2G reply LC or LO)."""
    if axis.locked is True:
        return "Locked", "good"
    if axis.locked is False:
        return "Loop open", "danger"
    return "", "neutral"


def summarize_squid_setting(squid: SquidState, field: str) -> str:
    values = [getattr(getattr(squid, axis), field) for axis in ("x", "y", "z")]
    if all(v is None for v in values):
        return ""
    short = [_compact_squid_token(v) for v in values]
    if short[0] == short[1] == short[2]:
        return short[0]
    return f"X {short[0]}, Y {short[1]}, Z {short[2]}"


def _compact_squid_token(value: str | None) -> str:
    if not value:
        return "not read"
    text = value.strip()
    replacements = {
        "1x range": "x1",
        "10x range": "x10",
        "100x range": "x100",
        "Extended range": "extended",
        "Enable fast slew": "fast",
        "Disable fast slew": "slow",
    }
    return replacements.get(text, text)


def format_track_telemetry(readout: TrackReadout) -> str:
    """Raw SMC25 counters (VP position, VG remaining) for the engineering footnote."""
    if readout.position_steps is None:
        return "Motor counters not read (VP and VG in st, speed in st/s)"
    vp = f"{format_steps(readout.position_steps)} st"
    vg = f"{format_steps(readout.remaining_steps)} st" if readout.remaining_steps is not None else "not read"
    vel = f"{format_steps(abs(readout.velocity_steps_s))} st/s"
    return f"Motor counters: VP {vp}; VG {vg}; {vel}"
