"""LabVIEW Set Up values for the sample handler, and the track calibration math.

The fields mirror LabVIEW's ``Translation Data`` cluster (Translation
Subsystem.ctl), edited by Set Up Sample Handler Configuration.vi, Set Up
Sample Handler Positions.vi and Set Up Sample Handler Discrete.vi and taught
with Track Utilities.vi, plus the tray lengths and interval of
``Measurement Parameters.ctl`` (docs/DIGITAL_TWIN_LABVIEW_EVIDENCE.md
section 2; reconstructions/sample_handler/DISCRETE_HOLDER_GEOMETRY.md).
The VIs store no site values (all zero), so every value here is a placeholder
until it is measured on the Motor page or entered from a site record.

Calibration follows the LabVIEW meaning of each field:

* Scale (steps/cm): move a known number of steps and measure the travel with
  a ruler (docs/MOTOR_COMMISSIONING.md step 6), in both directions.
* Track Length (cm): "the distance between limit switches" = |VP_far -
  VP_near| / Scale, with VP read at each limit switch (Find LS.vi runs to a
  switch, backs off and approaches again slowly, then reads the position).
* Home Offset (cm): "the distance between the limit and home switch" =
  |VP_home - VP_near| / Scale, with VP_home = 0 after Find Home (H1).
* The VP sign follows from the two limits: VP_far > VP_near means VP grows
  away from home, which this app calls vp_sign "negative" (VP falls toward
  home; Sample Handler Globals ``Pos/Neg`` default ``negative``).
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from math import isfinite
from typing import Iterable

from .twin import StationKind, TrackGeometry

CM_PER_INCH = 2.54


@dataclass(frozen=True, slots=True)
class SetupField:
    """One Translation Data value with its LabVIEW label."""

    name: str  # TrackGeometry field
    labview: str  # LabVIEW label, as on the Set Up panels
    unit: str
    page: str  # LabVIEW Set Up page (or cluster) that holds it
    meaning: str


SETUP_FIELDS: tuple[SetupField, ...] = (
    SetupField("track_length_cm", "Track Length", "cm", "Sample Handler Configuration",
               "the distance between limit switches"),
    SetupField("steps_per_cm", "Scale", "steps/cm", "Sample Handler Configuration",
               "motor steps per cm of tray travel (Scale.vi)"),
    SetupField("full_tray_length_cm", "Full Tray Length", "cm", "Sample Handler Configuration",
               "measured from the opposite edges of the tray"),
    SetupField("home_offset_cm", "Home Offset", "cm", "Sample Handler Configuration",
               "distance between the limit and home switch; 2 cm if the limit switch is used as the home switch"),
    SetupField("tray_offset_cm", "Tray Offset", "cm", "Sample Handler Configuration",
               "distance from the Home switch to the Tray reference point when the tray is in the home position"),
    SetupField("home_side", "Home Switch Type", "", "Sample Handler Configuration",
               "which end has home, and whether it is a home switch or the limit switch"),
    SetupField("home_switch_kind", "Home Switch Type (home or limit switch)", "", "Sample Handler Configuration",
               "Find Home.vi homes on a separate home switch or on the limit switch"),
    SetupField("tray_reference", "Home & Tray Ref", "", "Sample Handler Configuration",
               "which edge of the tray is the tray reference point"),
    SetupField("vp_sign", "Pos/Neg", "", "Sample Handler Globals",
               "direction of the position counter; negative = VP falls toward home"),
    SetupField("sensor_velocity_cm_s", "Sensor Velocity", "cm/s", "Sample Handler Configuration",
               "maximum velocity for Leader, Sample and Trailer moves"),
    SetupField("degauss_velocity_cm_s", "Degauss Velocity", "cm/s", "Sample Handler Configuration",
               "maximum velocity for MOVE TO STAGE 1/2 and through the AF coil"),
    SetupField("background_velocity_cm_s", "Background Velocity", "cm/s", "Sample Handler Configuration",
               "maximum velocity for Bkgnd #1, Bkgnd #2 and Zero MS moves"),
    SetupField("load_unload_velocity_cm_s", "Load/Unload Velocity", "cm/s", "Sample Handler Configuration",
               "maximum velocity for MOVE TO UNLOAD"),
    SetupField("holder_offset_cm", "Center Offset", "cm", "Sample Handler Discrete",
               "as measured from the tray reference point: to the centre of holder 1"),
    SetupField("holder_spacing_cm", "Center Separation", "cm", "Sample Handler Discrete",
               "centre-to-centre spacing of the holders"),
    SetupField("holder_count", "Max # of Discrete Samples", "", "Sample Handler Discrete",
               "holders on the discrete tray (Discrete Sample Selection.vi allows at most 8)"),
    SetupField("leader_length_cm", "Leader length", "cm", "Measurement Parameters",
               "empty tray ahead of a u-channel core"),
    SetupField("trailer_length_cm", "Trailer length", "cm", "Measurement Parameters",
               "empty tray behind a u-channel core"),
    SetupField("sample_interval_cm", "Sample interval", "cm", "Measurement Parameters",
               "spacing of u-channel measurement positions"),
)
SETUP_FIELD = {field.name: field for field in SETUP_FIELDS}

# LabVIEW station labels (Set Up Sample Handler Positions.vi; Track Utilities.vi).
STATION_LABELS: dict[StationKind, str] = {
    StationKind.SQUID: "SQUID",
    StationKind.MS: "Magnetic Susceptibility (Mag. Susc.)",
    StationKind.BACKGROUND_1: "Background stage #1 (Bkgnd #1)",
    StationKind.DEGAUSS_STAGE_1: "Degauss stage #1 (Stage #1)",
    StationKind.DEGAUSS_STAGE_2: "Degauss stage #2 (Stage #2)",
    StationKind.LOAD_UNLOAD: "Load / Unload",
    StationKind.BACKGROUND_2: "Background stage #2 (Bkgnd #2)",
    StationKind.IRM_STAGE: "IRM Stage",
    StationKind.AF_COIL: "DG Coil center",
    StationKind.IRM_COIL: "IRM Coil center",
}
# Track Utilities.vi teaching order: SQUID first, then the others.
TEACH_ORDER: tuple[StationKind, ...] = (
    StationKind.SQUID, StationKind.MS, StationKind.BACKGROUND_1, StationKind.DEGAUSS_STAGE_1,
    StationKind.DEGAUSS_STAGE_2, StationKind.LOAD_UNLOAD, StationKind.BACKGROUND_2, StationKind.IRM_STAGE,
    StationKind.AF_COIL, StationKind.IRM_COIL,
)

# Needed before any hardware move or run (Translation Data, Set Up Sample
# Handler Configuration).
HARDWARE_FIELDS: tuple[str, ...] = (
    "track_length_cm", "steps_per_cm", "full_tray_length_cm", "home_offset_cm", "tray_offset_cm",
    "home_side", "home_switch_kind", "tray_reference", "vp_sign", "sensor_velocity_cm_s",
    "degauss_velocity_cm_s", "background_velocity_cm_s", "load_unload_velocity_cm_s",
)
RUN_FIELDS: tuple[str, ...] = ("leader_length_cm", "trailer_length_cm", "sample_interval_cm")


def entered(geometry: TrackGeometry, name: str) -> bool:
    """Measured on the instrument or entered from a record (not a placeholder or a simulator reading)."""
    return name in geometry.calibrated and not geometry.measured_on_simulator(name)


def station_entered(geometry: TrackGeometry, kind: StationKind) -> bool:
    station = geometry.station(kind)
    return station.calibrated and not geometry.measured_on_simulator(f"station:{station.name}")


def missing_setup(
    geometry: TrackGeometry, *, tray: bool = False, stations: Iterable[StationKind] | None = None,
    run: bool = True,
) -> tuple[str, ...]:
    """Plain list of the Set Up values still placeholders, by LabVIEW name.

    ``tray`` adds the discrete holder geometry; ``stations`` limits the station
    check (default: every station); ``run`` adds the Measurement Parameters
    lengths. A value measured on the simulated motor counts as missing.
    """
    missing = []
    names = list(HARDWARE_FIELDS)
    if run:
        names += RUN_FIELDS
    if tray:
        names += list(TrackGeometry.HOLDERS)
    for name in names:
        if not entered(geometry, name):
            field = SETUP_FIELD[name]
            unit = f" ({field.unit})" if field.unit else ""
            simulated = " (measured on the simulated motor)" if geometry.measured_on_simulator(name) else ""
            missing.append(f"{field.labview}{unit}{simulated}")
    if geometry.tray_reference == "far":
        missing.append("Home & Tray Ref: a tray reference at the far edge of the tray is not modelled yet")
    kinds = TEACH_ORDER if stations is None else tuple(stations)
    for kind in kinds:
        if not station_entered(geometry, kind):
            missing.append(f"{STATION_LABELS[kind]} position (cm)")
    # One message per LabVIEW control: home_side and home_switch_kind are both Home Switch Type.
    return tuple(dict.fromkeys(item.replace(" (home or limit switch)", "") for item in missing))


def smc25_speed(velocity_cm_s: float, geometry: TrackGeometry, max_speed: int) -> tuple[int, bool]:
    """SMC25 maximum speed M (steps/s) for a LabVIEW velocity in cm/s, and whether it was capped.

    Velocity x Scale, rounded, never above ``max_speed`` (motor_test.max_speed)
    and never below the controller's 50 steps/s floor for M.
    """
    if not isfinite(velocity_cm_s) or velocity_cm_s <= 0:
        raise ValueError("velocity must be positive")
    steps = round(velocity_cm_s * geometry.steps_per_cm)
    capped = steps > max_speed
    return max(50, min(max_speed, steps)), capped


def inches(cm: float) -> float:
    """Track Utilities.vi shows each station in IN beside cm and steps (IN read as inches)."""
    return cm / CM_PER_INCH


# -- site values ------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SiteValue:
    """A Set Up value recovered for this instrument, with its citation.

    ``name`` is a TrackGeometry field, or ``station:<StationKind name>`` (for
    example ``station:SQUID``) for a station position in cm.
    """

    name: str
    value: object
    citation: str
    #: confirmed, inferred (strong), inferred (weak) or default (SITE_SETUP_VALUES.md wording).
    confidence: str
    #: True: counts as entered (calibrated). False: a better default that the
    #: operator must still verify and save before it counts.
    entered: bool = False

    def describe(self) -> str:
        state = "" if self.entered else "; verify and save to confirm"
        return f"site record ({self.confidence}): {self.citation}{state}"


_SITE = "reconstructions/sample_handler/SITE_SETUP_VALUES.md"

#: Site values for the IRM long-core system (2G 755, IRM database instrument
#: 27), from reconstructions/sample_handler/SITE_SETUP_VALUES.md. Everything
#: that file lists as "not found" (Scale, Track Length, Home Offset, Tray
#: Offset, Home Switch Type, Home & Tray Ref, station positions, velocities)
#: is absent here and stays a placeholder until measured.
SITE_VALUES: tuple[SiteValue, ...] = (
    SiteValue("holder_offset_cm", 5.0, f"{_SITE}, Center Offset: every discrete IRM database row (5,782, "
              "2009-2025) sits at 5, 25, ..., 145 cm", "inferred (strong)"),
    SiteValue("holder_spacing_cm", 20.0, f"{_SITE}, Center Separation: consecutive holders 20.0 cm apart",
              "inferred (strong)"),
    SiteValue("holder_count", 8, f"{_SITE}, Max # of Discrete Samples: never more than 8 positions per tray; "
              "Discrete Sample Selection.vi constant 8", "inferred (strong)"),
    SiteValue("full_tray_length_cm", 150.0, f"{_SITE}, Full Tray Length: 8 holders at 5-145 cm sit 5 cm from "
              "each end of a 150 cm tray", "inferred (weak)"),
    SiteValue("leader_length_cm", 15.0, f"{_SITE}, Leader length 15.0 in all 2009 LabVIEW .DAT runs",
              "confirmed (per-run choice)", entered=True),
    SiteValue("trailer_length_cm", 15.0, f"{_SITE}, Trailer length 15.0 in all 2009 LabVIEW .DAT runs",
              "confirmed (per-run choice)", entered=True),
    SiteValue("sample_interval_cm", 0.5, f"{_SITE}, Sample interval 0.5 cm in the 2009 LabVIEW .DAT runs",
              "confirmed (per-run choice)", entered=True),
    SiteValue("delay_after_move_s", 2.0, f"{_SITE}, Settling time 2.0 s in every 2009 LabVIEW .DAT run",
              "confirmed (2009)", entered=True),
)

#: LabVIEW's last SMC25 profile, read from the controller registers on
#: 2026-12-08 (SITE_SETUP_VALUES.md; SMC25_PROBE_2026-12-08.md): A, D, B, M.
#: M 5235 steps/s is LabVIEW's velocity x Scale for its last move, the top
#: speed reference; the app still caps M at motor_test.max_speed.
LABVIEW_LAST_PROFILE = (50, 50, 1000, 5235)


def apply_site_values(geometry: TrackGeometry, values: Iterable[SiteValue] = SITE_VALUES) -> TrackGeometry:
    """Fill placeholders with recorded site values; the operator's own values win.

    A value is applied only where the field is not yet calibrated. Entered
    site values are marked calibrated; the others stay placeholders (better
    defaults to verify). Each citation is kept in ``geometry.sources``. A
    value that does not fit the operator's own entries (for example holders
    that would not sit on a tray they measured) is skipped.
    """
    changes: dict[str, object] = {}
    marked: set[str] = set()
    sources: dict[str, str] = {}
    stations: dict[StationKind, tuple[float, str, bool]] = {}
    for item in values:
        if item.name.startswith("station:"):
            kind = StationKind[item.name.split(":", 1)[1]]
            if not geometry.station(kind).calibrated:
                stations[kind] = (float(item.value), item.describe(), item.entered)
            continue
        if item.name not in TrackGeometry.SCALARS:
            raise ValueError(f"unknown site value {item.name}")
        if item.name not in geometry.calibrated:
            changes[item.name] = item.value
            sources[item.name] = item.describe()
            if item.entered:
                marked.add(item.name)
    if not changes and not stations:
        return geometry
    try:
        result = replace(geometry, calibrated=geometry.calibrated | marked, **changes)
    except ValueError:
        # Apply what fits, one value (or the holder group) at a time.
        result = geometry
        groups = [tuple(name for name in TrackGeometry.HOLDERS if name in changes)]
        groups += [(name,) for name in changes if name not in TrackGeometry.HOLDERS]
        for group in filter(None, groups):
            try:
                result = replace(result, calibrated=result.calibrated | (marked & set(group)),
                                 **{name: changes[name] for name in group})
            except ValueError:
                for name in group:
                    sources.pop(name, None)
    for kind, (position, citation, is_entered) in stations.items():
        name = result.station(kind).name
        result = result.with_station(name, position, calibrated=is_entered)
        sources[f"station:{name}"] = citation
    return result.with_sources(**sources)


# -- track calibration --------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ScaleRun:
    """One ruler measurement: VP before and after a move, and the travel read off the ruler."""

    vp_start: int
    vp_end: int
    measured_cm: float

    def __post_init__(self):
        if type(self.vp_start) is not int or type(self.vp_end) is not int or self.vp_start == self.vp_end:
            raise ValueError("a scale run needs two different VP readings")
        if not isinstance(self.measured_cm, (int, float)) or not isfinite(self.measured_cm) or self.measured_cm <= 0:
            raise ValueError("enter the ruler travel in cm, more than zero")

    @property
    def steps(self) -> int:
        return self.vp_end - self.vp_start

    @property
    def scale(self) -> float:
        return abs(self.steps) / self.measured_cm


def average_scale(runs: Iterable[ScaleRun]) -> tuple[float, bool]:
    """Mean steps/cm over the runs, and True when both directions were measured."""
    runs = tuple(runs)
    if not runs:
        raise ValueError("measure at least one move against the ruler")
    directions = {run.steps > 0 for run in runs}
    return sum(run.scale for run in runs) / len(runs), len(directions) == 2


@dataclass(frozen=True, slots=True)
class LimitCalibration:
    """VP at the home-end limit, the home switch (0 after H1) and the far-end limit."""

    scale: float
    vp_near: int
    vp_far: int
    vp_home: int = 0

    def __post_init__(self):
        if not isfinite(self.scale) or self.scale <= 0:
            raise ValueError("calibrate the scale first")
        if self.vp_near == self.vp_far:
            raise ValueError("the two limit readings are the same: run to each limit switch")
        if not (min(self.vp_near, self.vp_far) <= self.vp_home <= max(self.vp_near, self.vp_far)):
            raise ValueError(
                "the home switch reading does not lie between the two limit switches: check that Find home "
                "stopped on the home switch and that each run reached the limit at its own end"
            )

    @property
    def vp_away_sign(self) -> int:
        """+1 when VP grows from the home-end limit to the far-end limit."""
        return 1 if self.vp_far > self.vp_near else -1

    @property
    def vp_sign(self) -> str:
        """TrackGeometry.vp_sign: "negative" means VP falls toward home."""
        return "negative" if self.vp_away_sign > 0 else "positive"

    @property
    def track_length_cm(self) -> float:
        return (self.vp_far - self.vp_near) * self.vp_away_sign / self.scale

    @property
    def home_offset_cm(self) -> float:
        return (self.vp_home - self.vp_near) * self.vp_away_sign / self.scale

    def apply(self, geometry: TrackGeometry, source: str) -> TrackGeometry:
        """Geometry with Track Length, Home Offset, Scale and VP sign from these readings.

        Placeholder (uncalibrated) stations keep their fraction of the track,
        so they stay on it when the length changes; a taught station that would
        fall off the new track is refused.
        """
        length = round(self.track_length_cm, 3)
        offset = round(self.home_offset_cm, 3)
        stations = []
        for station in geometry.stations:
            position = station.position_cm
            if not station.calibrated:
                position = round(position / geometry.track_length_cm * length, 3)
            elif position > length:
                raise ValueError(
                    f"{station.name} was taught at {position:g} cm, beyond the measured {length:g} cm track; "
                    "teach it again after saving"
                )
            stations.append(replace(station, position_cm=position))
        fields = ("track_length_cm", "home_offset_cm", "steps_per_cm", "vp_sign")
        result = replace(
            geometry, track_length_cm=length, home_offset_cm=offset, steps_per_cm=self.scale,
            vp_sign=self.vp_sign, stations=tuple(stations), calibrated=geometry.calibrated | set(fields),
        )
        return result.with_sources(**{name: source for name in fields})


def changed_bits(baseline: int, reading: int) -> tuple[int, ...]:
    """Input bits (0-7) that differ between two VI readings."""
    return tuple(bit for bit in range(8) if ((baseline ^ reading) >> bit) & 1)


def switch_bits(
    baseline: int | None, home: int | None, near: int | None, far: int | None,
) -> dict[str, int]:
    """Input-bit mapping that is unambiguous from VI read away from, and at, each switch.

    A switch gets a bit only when exactly one bit changed at it and no other
    switch changed that bit. The home-end limit is ``cw_limit_bit`` and the
    far-end limit ``ccw_limit_bit`` (twin schematic; System Globals
    ``CW - & CCW+``).
    """
    if baseline is None:
        return {}
    readings = {"home_switch_bit": home, "cw_limit_bit": near, "ccw_limit_bit": far}
    changes = {name: changed_bits(baseline, value) for name, value in readings.items() if value is not None}
    result = {}
    for name, bits in changes.items():
        others = {bit for other, other_bits in changes.items() if other != name for bit in other_bits}
        if len(bits) == 1 and bits[0] not in others:
            result[name] = bits[0]
    return result
