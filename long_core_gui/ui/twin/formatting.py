"""Display-only formatting helpers for the instrument digital twin."""

from __future__ import annotations

from typing import Mapping

from ...domain.twin import (
    CoilState,
    Provenance,
    SquidAxisState,
    SquidState,
    StationKind,
    TrackReadout,
)

STATION_SHORT_LABELS: dict[StationKind, str] = {
    StationKind.LOAD_UNLOAD: "Load/Unload",
    StationKind.BACKGROUND_1: "Bkgnd #1",
    StationKind.DEGAUSS_STAGE_1: "Degauss stage #1",
    StationKind.AF_COIL: "AF coil center",
    StationKind.DEGAUSS_STAGE_2: "Degauss stage #2",
    StationKind.SQUID: "SQUID",
    StationKind.BACKGROUND_2: "Bkgnd #2",
    StationKind.MS: "MS",
    StationKind.IRM_STAGE: "IRM stage",
    StationKind.IRM_COIL: "IRM coil center",
}


def format_age(now: float, timestamp: float | None) -> str:
    if timestamp is None:
        return ""
    age = max(0.0, now - timestamp)
    if age < 60.0:
        return f"{age:.1f} s ago"
    minutes, seconds = divmod(int(age), 60)
    if minutes < 60:
        return f"{minutes}m {seconds:02d}s ago"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes:02d}m ago"


def format_steps(value: int | float | None) -> str:
    if value is None:
        return "—"
    return f"{round(value):,}".replace(",", " ")


def format_cm(value: float | None, calibrated: bool, *, signed: bool = False) -> str:
    if value is None:
        return "—"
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
    if coil is None or coil.provenance is Provenance.NONE or coil.amplitude is None:
        return "—"
    val = f"{coil.amplitude:g}"
    if not coil.unit:
        return val
    if coil.unit_verified:
        return f"{val} {coil.unit}"
    return f"{val} {coil.unit} (unit unverified)" if verbose else f"{val} {coil.unit} (?)"


def coils_provenance(coils: Mapping[str, CoilState]) -> tuple[Provenance, float | None]:
    live = [c for c in coils.values() if c.provenance is Provenance.LIVE]
    if live:
        times = [c.t for c in live if c.t is not None]
        return Provenance.LIVE, max(times) if times else None
    sim = [c for c in coils.values() if c.provenance is Provenance.SIMULATED]
    if sim:
        times = [c.t for c in sim if c.t is not None]
        return Provenance.SIMULATED, max(times) if times else None
    return Provenance.NONE, None


def format_squid_value(axis: SquidAxisState) -> str:
    if axis.value is None:
        return "—"
    return f"{axis.value:+.2e}"


def format_squid_lock(axis: SquidAxisState) -> tuple[str, str]:
    if axis.locked is True:
        return "LC", "good"
    if axis.locked is False:
        return "LO", "danger"
    return "—", "neutral"


def summarize_squid_setting(squid: SquidState, field: str) -> str:
    values = [getattr(getattr(squid, axis), field) for axis in ("x", "y", "z")]
    if all(v is None for v in values):
        return "—"
    short = [_compact_squid_token(v) for v in values]
    if short[0] == short[1] == short[2]:
        return short[0]
    return f"X:{short[0]} Y:{short[1]} Z:{short[2]}"


def _compact_squid_token(value: str | None) -> str:
    if not value:
        return "—"
    text = value.strip()
    replacements = {
        "1x range": "1x",
        "10x range": "10x",
        "100x range": "100x",
        "Extended range": "Ext",
        "Enable fast slew": "Fast",
        "Disable fast slew": "Slow",
    }
    return replacements.get(text, text)


def format_track_telemetry(readout: TrackReadout) -> str:
    vp = f"{format_steps(readout.position_steps)} st" if readout.position_steps is not None else "—"
    vg = f"{format_steps(readout.remaining_steps)} st" if readout.remaining_steps is not None else "—"
    if readout.position_steps is None:
        vel = "— st/s"
    else:
        vel = f"{format_steps(abs(readout.velocity_steps_s))} st/s"
    return f"VP {vp} · VG {vg} · {vel}"
