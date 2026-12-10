"""Read-only instrument snapshots and physical coordinates for the digital twin."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from enum import Enum
from math import isfinite
from types import MappingProxyType
from typing import ClassVar, Mapping

TRACK_POLL_INTERVAL = 0.25
TRACK_STALE_SECONDS = 2.0


class Provenance(str, Enum):
    SIMULATED = "SIMULATED"
    LIVE = "LIVE"
    NONE = "NONE"


class StationKind(str, Enum):
    LOAD_UNLOAD = "Load/Unload"
    BACKGROUND_1 = "Bkgnd #1"
    DEGAUSS_STAGE_1 = "Degauss stage #1"
    AF_COIL = "AF coil center"
    DEGAUSS_STAGE_2 = "Degauss stage #2"
    SQUID = "SQUID"
    BACKGROUND_2 = "Bkgnd #2"
    MS = "Mag Susc (MS)"
    IRM_STAGE = "IRM stage"
    IRM_COIL = "IRM coil center"


@dataclass(frozen=True, slots=True)
class Station:
    name: str
    kind: StationKind
    position_cm: float
    calibrated: bool = False

    def __post_init__(self):
        if not isinstance(self.name, str) or not self.name.strip() or not isinstance(self.kind, StationKind):
            raise ValueError("station requires a name and station kind")
        if not _finite(self.position_cm) or self.position_cm < 0 or type(self.calibrated) is not bool:
            raise ValueError("station requires a nonnegative position and boolean calibration flag")


def _finite(value):
    try:
        return type(value) in (int, float) and isfinite(value)
    except OverflowError:
        return False


# LabVIEW "Maxium Number of Discrete Samples Allowed" (Discrete Sample Selection.vi): 8.
MAX_TRAY_HOLDERS = 8


@dataclass(frozen=True, slots=True)
class TrackGeometry:
    """Translation Data in cm and cm/s, with x increasing from the left limit.

    No measured defaults exist (DIGITAL_TWIN_LABVIEW_EVIDENCE.md, section 5).
    The VP sign describes travel toward home. Its negative default follows
    the unverified convention in MOTOR_COMMISSIONING.md.
    Home offset is inward from its limit. Tray offset is signed inward from
    the home switch to the tray reference. Tray extents increase away from
    the home end, with the sample starting at the tray reference.

    Discrete holders follow LabVIEW Translation Data (Set Up Sample Handler
    Discrete.vi, panel caption "As measured from the tray reference point
    (cm)"): ``holder_offset_cm`` is Center Offset, from the tray end to the
    centre of holder 1; ``holder_spacing_cm`` is Center Separation between
    holder centres; ``holder_count`` is Max # of Discrete Samples, capped at 8
    (Discrete Sample Selection.vi). Holder n sits at Center Offset + (n - 1) x
    Center Separation, both from the tray reference point, which is the
    home-end edge of the tray (``tray_top_cm`` = 0): LabVIEW's Home & Tray Ref
    names the reference by a tray edge, and every discrete measurement in the
    IRM database sits at sample position 5, 25, ..., 145 cm, i.e. Center
    Offset 5 and Center Separation 20 from position 0
    (reconstructions/sample_handler/SITE_SETUP_VALUES.md). The u-channel
    leader (negative positions) lies ahead of that edge. The far-end tray
    reference case is not modelled. The VIs store no site values (all zero;
    the real ones lived in the runtime file LONG CORE.SET UP), so the class
    defaults here are placeholders and stay out of ``calibrated`` until an
    operator enters measured values; ApplicationConfig drops in the recorded
    site values (domain/track_setup.SITE_VALUES).
    """

    track_length_cm: float = 170.0
    steps_per_cm: float = 1000.0
    full_tray_length_cm: float = 100.0
    home_offset_cm: float = 0.0
    tray_offset_cm: float = 0.0
    home_side: str = "left"
    stations: tuple[Station, ...] = ()
    sensor_velocity_cm_s: float = 1.0
    degauss_velocity_cm_s: float = 1.5
    background_velocity_cm_s: float = 1.5
    load_unload_velocity_cm_s: float = 2.0
    leader_length_cm: float = 9.0
    sample_length_cm: float = 70.0
    trailer_length_cm: float = 15.0
    home_switch_bit: int | None = None
    ccw_limit_bit: int | None = None
    cw_limit_bit: int | None = None
    calibrated: frozenset[str] = frozenset()
    vp_sign: str = "negative"
    holder_offset_cm: float = 5.0
    holder_spacing_cm: float = 10.0
    holder_count: int = MAX_TRAY_HOLDERS
    # LabVIEW Home Switch Type: the home side is ``home_side``; this says
    # whether that end has a separate home switch ("home") or homes on the
    # limit switch ("limit"), as Find Home.vi dispatches.
    home_switch_kind: str = "home"
    # LabVIEW Home & Tray Ref: the tray reference point at the tray's
    # home-end edge ("home") or at its far-end edge ("far").
    tray_reference: str = "home"
    # Measurement Parameters.ctl "Sample interval" (cm), typedef default 1.
    sample_interval_cm: float = 1.0
    # The active tray type: "discrete" (holders) or "continuous" (a u-channel
    # tray with no holders); see domain/tray_profiles.py.
    tray_kind: str = "discrete"
    # Measurement Parameters.ctl "Delay after move (sec)": the engine's MOVE
    # DONE? waits this long before the next DAQ (typedef default 1).
    delay_after_move_s: float = 1.0
    # Where each entered value came from: (field, citation) pairs, for example
    # a site record or "Motor page calibration 2026-12-09". Stations use the
    # key "station:<name>". A source starting "simulated" was measured on the
    # simulated motor and does not count for hardware.
    sources: tuple[tuple[str, str], ...] = ()

    VELOCITIES: ClassVar[tuple[str, ...]] = (
        "sensor_velocity_cm_s", "degauss_velocity_cm_s",
        "background_velocity_cm_s", "load_unload_velocity_cm_s",
    )
    EXTENTS: ClassVar[tuple[str, ...]] = ("leader_length_cm", "sample_length_cm", "trailer_length_cm")
    INPUT_BITS: ClassVar[tuple[str, ...]] = ("home_switch_bit", "ccw_limit_bit", "cw_limit_bit")
    HOLDERS: ClassVar[tuple[str, ...]] = ("holder_offset_cm", "holder_spacing_cm", "holder_count")
    SCALARS: ClassVar[frozenset[str]] = frozenset((
        "track_length_cm", "steps_per_cm", "full_tray_length_cm", "home_offset_cm",
        "tray_offset_cm", "home_side", "vp_sign", "home_switch_kind", "tray_reference",
        "sample_interval_cm", "delay_after_move_s", *VELOCITIES, *EXTENTS, *INPUT_BITS, *HOLDERS,
    ))
    # Fields added after the first config format; to_dict leaves them out at
    # their defaults so an older build can still read the file.
    _OPTIONAL_KEYS: ClassVar[tuple[str, ...]] = (
        "home_switch_kind", "tray_reference", "sample_interval_cm", "delay_after_move_s", "tray_kind", "sources",
    )

    def __post_init__(self):
        for name in self.SCALARS - {"home_side", "vp_sign", "home_switch_kind", "tray_reference", *self.INPUT_BITS}:
            if not _finite(getattr(self, name)):
                raise ValueError(f"{name} must be finite")
        for name in ("track_length_cm", "steps_per_cm", "full_tray_length_cm", "sample_interval_cm", *self.VELOCITIES):
            if getattr(self, name) <= 0:
                raise ValueError(f"{name} must be positive")
        if self.home_side not in ("left", "right"):
            raise ValueError("home_side must be left or right")
        if self.vp_sign not in ("negative", "positive"):
            raise ValueError("vp_sign must be negative or positive")
        if self.home_switch_kind not in ("home", "limit"):
            raise ValueError("home_switch_kind must be home or limit")
        if self.delay_after_move_s < 0:
            raise ValueError("delay_after_move_s must be zero or more")
        if self.tray_kind not in ("discrete", "continuous"):
            raise ValueError("tray_kind must be discrete or continuous")
        if self.tray_reference not in ("home", "far"):
            raise ValueError("tray_reference must be home or far")
        sources = tuple(sorted(dict(self.sources).items()))
        if any(not isinstance(k, str) or not isinstance(v, str) for k, v in sources):
            raise ValueError("sources must map field names to text")
        object.__setattr__(self, "sources", sources)
        if not 0 <= self.home_offset_cm <= self.track_length_cm:
            raise ValueError("home offset must be within the track")
        if abs(self.tray_offset_cm) > self.track_length_cm:
            raise ValueError("tray offset must be within the track length")
        if type(self.holder_count) is not int or not 1 <= self.holder_count <= MAX_TRAY_HOLDERS:
            raise ValueError(f"holder_count must be a whole number from 1 to {MAX_TRAY_HOLDERS}")
        if self.holder_offset_cm < 0 or self.holder_spacing_cm <= 0:
            raise ValueError("holder offset must be zero or more and holder spacing positive")
        if self.holder_offset_cm + (self.holder_count - 1) * self.holder_spacing_cm > self.full_tray_length_cm:
            raise ValueError("every holder must sit on the tray")
        lengths = tuple(getattr(self, name) for name in self.EXTENTS)
        # Leader and trailer: Measurement Parameters.ctl range 0-50 cm. The
        # leader lies ahead of the tray reference (the tray edge), so the
        # extents are not bounded by the tray length.
        if min(lengths) < 0 or max(self.leader_length_cm, self.trailer_length_cm) > 50:
            raise ValueError("leader and trailer must be 0 to 50 cm and the sample length zero or more")
        for name in self.INPUT_BITS:
            bit = getattr(self, name)
            if bit is not None and (type(bit) is not int or not 0 <= bit <= 7):
                raise ValueError(f"{name} must be an input bit from 0 to 7 or null")
        calibrated = frozenset(self.calibrated)
        if calibrated - self.SCALARS:
            raise ValueError("unknown calibrated field")
        if any(getattr(self, name) is None and name in calibrated for name in self.INPUT_BITS):
            raise ValueError("a calibrated input bit must have a mapping")
        stations = tuple(self.stations)
        if not stations:
            stations = tuple(
                Station(kind.value, kind, self.track_length_cm * (f if self.home_side == "left" else 1 - f))
                for kind, f in zip(StationKind, (.02, .11, .21, .32, .43, .55, .67, .75, .86, .94))
            )
        if any(not isinstance(s, Station) or s.position_cm > self.track_length_cm for s in stations):
            raise ValueError("stations must be within the track")
        if len({s.name for s in stations}) != len(stations) or len({s.kind for s in stations}) != len(stations):
            raise ValueError("station names and kinds must be unique")
        if {s.kind for s in stations} != set(StationKind):
            raise ValueError("geometry requires all Translation Data stations")
        object.__setattr__(self, "stations", stations)
        object.__setattr__(self, "calibrated", calibrated)

    @property
    def tray_extents_cm(self) -> tuple[tuple[float, float], ...]:
        """Leader, sample and trailer intervals from the tray reference."""
        end = self.sample_length_cm
        return (-self.leader_length_cm, 0.0), (0.0, end), (end, end + self.trailer_length_cm)

    @property
    def holders_calibrated(self) -> bool:
        """True once Center Offset, Center Separation and holder count were entered, not placeholders."""
        return set(self.HOLDERS) <= self.calibrated

    @property
    def tray_top_cm(self) -> float:
        """Top (home-end edge) of the tray, from the tray reference: the reference is that edge."""
        return 0.0

    @property
    def holder_centers_cm(self) -> tuple[float, ...]:
        """Centre of holders 1..holder_count, from the tray reference (as tray_extents_cm)."""
        top = self.tray_top_cm
        return tuple(top + self.holder_offset_cm + i * self.holder_spacing_cm for i in range(self.holder_count))

    def holder_center_cm(self, holder: int) -> float:
        if type(holder) is not int or not 1 <= holder <= self.holder_count:
            raise ValueError(f"holder must be 1 to {self.holder_count}")
        return self.holder_centers_cm[holder - 1]

    def reference_for_holder(self, holder: int, kind: "StationKind") -> float:
        """Track position of the tray reference that puts the holder's centre at a station."""
        return self.station(kind).position_cm - self.away_sign * self.holder_center_cm(holder)

    def with_holders(
        self, offset_cm: float, spacing_cm: float, count: int, calibrated: bool = True,
    ) -> "TrackGeometry":
        fields = set(self.calibrated)
        fields = fields | set(self.HOLDERS) if calibrated else fields - set(self.HOLDERS)
        return replace(
            self, holder_offset_cm=offset_cm, holder_spacing_cm=spacing_cm, holder_count=count,
            calibrated=frozenset(fields),
        )

    @property
    def away_sign(self) -> int:
        return 1 if self.home_side == "left" else -1

    @property
    def vp_away_sign(self) -> int:
        """Sign of the VP change when traveling away from home."""
        return 1 if self.vp_sign == "negative" else -1

    @property
    def reference_cm(self) -> float:
        """Track coordinate of the tray reference when VP is zero."""
        home_end = 0.0 if self.home_side == "left" else self.track_length_cm
        return home_end + self.away_sign * (self.home_offset_cm + self.tray_offset_cm)

    def station(self, kind: StationKind) -> Station:
        return next(s for s in self.stations if s.kind is kind)

    def with_station(self, name: str, position_cm: float, calibrated: bool = True) -> TrackGeometry:
        if not any(s.name == name for s in self.stations):
            raise ValueError(f"unknown station: {name}")
        return replace(self, stations=tuple(
            replace(s, position_cm=position_cm, calibrated=calibrated) if s.name == name else s
            for s in self.stations
        ))

    def with_scale(self, steps_per_cm: float, calibrated: bool = True) -> TrackGeometry:
        fields = self.calibrated | {"steps_per_cm"} if calibrated else self.calibrated - {"steps_per_cm"}
        return replace(self, steps_per_cm=steps_per_cm, calibrated=fields)

    # -- LabVIEW Translation Data views ------------------------------------

    @property
    def home_switch_type(self) -> str:
        """LabVIEW Home Switch Type, e.g. "Left-hand Home Switch" (Find Home.vi cases)."""
        side = "Left" if self.home_side == "left" else "Right"
        return f"{side}-hand {'Home' if self.home_switch_kind == 'home' else 'Limit'} Switch"

    @property
    def home_tray_ref(self) -> str:
        """LabVIEW Home & Tray Ref, e.g. "Left-Hand Home & Left-Hand Tray Reference"."""
        home = "Left" if self.home_side == "left" else "Right"
        far = "Right" if self.home_side == "left" else "Left"
        tray = home if self.tray_reference == "home" else far
        return f"{home}-Hand Home & {tray}-Hand Tray Reference"

    def source(self, name: str) -> str:
        """Where an entered value came from ("" when not recorded)."""
        return dict(self.sources).get(name, "")

    def with_sources(self, **sources: str) -> TrackGeometry:
        merged = dict(self.sources)
        merged.update(sources)
        return replace(self, sources=tuple(merged.items()))

    def measured_on_simulator(self, name: str) -> bool:
        return self.source(name).lower().startswith("simulated")

    @property
    def travel_cm(self) -> tuple[float, float]:
        """Lowest and highest track position of the tray reference, limit switch to limit switch.

        LabVIEW Track Length is "the distance between limit switches" and Home
        Offset "the distance between the limit and home switch": the tray
        reference sits Home Offset beyond home at the home-end limit and Track
        Length further on at the far-end limit.
        """
        near = self.reference_cm - self.away_sign * self.home_offset_cm
        far = near + self.away_sign * self.track_length_cm
        return (near, far) if near <= far else (far, near)

    def travel_problem(self, position_cm: float, what: str) -> str:
        """A plain reason why the tray reference cannot go to position_cm, or ""."""
        if not _finite(position_cm):
            return f"{what}: the target position is not a number"
        low, high = self.travel_cm
        tolerance = 0.5 / self.steps_per_cm
        if low - tolerance <= position_cm <= high + tolerance:
            return ""
        side = "home-end" if (position_cm < low) == (self.home_side == "left") else "far-end"
        return (f"{what} needs the tray reference at {position_cm:.1f} cm, beyond the {side} limit switch "
                f"(travel is {low:.1f} to {high:.1f} cm with Track Length {self.track_length_cm:g} cm and "
                f"Home Offset {self.home_offset_cm:g} cm). Check the station positions, holder offsets and "
                "track calibration on the Track setup page.")

    def to_dict(self) -> dict:
        values = asdict(self)
        values["calibrated"] = sorted(self.calibrated)
        values["stations"] = [dict(asdict(s), kind=s.kind.value) for s in self.stations]
        values["sources"] = dict(self.sources)
        defaults = TrackGeometry.__dataclass_fields__
        for name in self._OPTIONAL_KEYS:
            default = defaults[name].default
            if values[name] == ({} if name == "sources" else default):
                del values[name]
        return values

    @classmethod
    def from_dict(cls, data: Mapping) -> TrackGeometry:
        try:
            values = dict(data)
            if "sources" in values:
                sources = values["sources"]
                values["sources"] = tuple(dict(sources).items()) if isinstance(sources, Mapping) else tuple(
                    tuple(pair) for pair in sources)
            if "stations" in values:
                values["stations"] = tuple(
                    Station(**dict(station, kind=StationKind(station["kind"]))) for station in values["stations"]
                )
            return cls(**values)
        except (TypeError, KeyError) as exc:
            raise ValueError("invalid track geometry") from exc


def calibrate_scale(steps_moved: float, measured_cm: float) -> float:
    if not _finite(steps_moved) or not _finite(measured_cm) or not steps_moved or not measured_cm:
        raise ValueError("calibration requires finite, nonzero travel")
    scale = abs(steps_moved / measured_cm)
    if not isfinite(scale) or scale <= 0:
        raise ValueError("calibration scale must be finite and positive")
    return scale


def _position_steps(position_cm: float, geometry: TrackGeometry) -> float:
    return (position_cm - geometry.reference_cm) * geometry.away_sign * geometry.vp_away_sign * geometry.steps_per_cm


def cm_to_steps(position_cm: float, geometry: TrackGeometry) -> int:
    return round(_position_steps(position_cm, geometry))


def steps_to_cm(position_steps: float, geometry: TrackGeometry) -> float:
    return geometry.reference_cm + position_steps * geometry.away_sign * geometry.vp_away_sign / geometry.steps_per_cm


@dataclass(frozen=True, slots=True)
class TrackSample:
    t: float
    position_steps: int | None = None
    remaining_steps: int | None = None
    poll_code: str = ""
    inputs: int | None = None
    target_steps: int | None = None
    direction: int = 0
    max_speed_steps_s: int | None = None
    moving: bool = False
    homed: bool = False
    refresh_required: bool = False
    stop_failed: bool = False
    event: str = "status"
    message: str = ""
    motion_verified: bool = True
    time_scale: float = 1.0

    def __post_init__(self):
        if not _finite(self.time_scale) or self.time_scale <= 0:
            raise ValueError("time_scale must be finite and positive")


@dataclass(frozen=True, slots=True)
class TrackState:
    provenance: Provenance = Provenance.NONE
    last: TrackSample | None = None
    previous: TrackSample | None = None
    error: str = ""
    source: str = ""


@dataclass(frozen=True, slots=True)
class CoilState:
    kind: str
    status: str
    axis: str | None = None
    amplitude: float | None = None
    unit: str = ""
    unit_verified: bool = False
    provenance: Provenance = Provenance.NONE
    t: float | None = None


@dataclass(frozen=True, slots=True)
class SquidAxisState:
    value: float | None = None
    locked: bool | None = None
    range: str | None = None
    filter: str | None = None
    slew: str | None = None
    flux_jumps: int | None = None


@dataclass(frozen=True, slots=True)
class SquidState:
    status: str = "Stand By"
    x: SquidAxisState = SquidAxisState()
    y: SquidAxisState = SquidAxisState()
    z: SquidAxisState = SquidAxisState()
    position_cm: float | None = None
    provenance: Provenance = Provenance.NONE
    t: float | None = None


@dataclass(frozen=True, slots=True)
class QueueProgress:
    run_state: str = "Idle"
    queue_line_index: int = 0
    queue_line_total: int = 0
    sample_id: str | None = None
    action_index: int = 0
    action_total: int = 0
    completed_actions: int = 0
    action_name: str = ""
    program_state: str = ""
    daq_type: str | None = None
    axis: str | None = None
    daq_index: int = 0
    daq_total: int = 0
    provenance: Provenance = Provenance.NONE
    t: float | None = None


@dataclass(frozen=True, slots=True)
class Alarm:
    severity: str
    code: str
    message: str
    source: str


@dataclass(frozen=True, slots=True)
class InstrumentState:
    geometry: TrackGeometry = field(default_factory=TrackGeometry)
    track: TrackState = TrackState()
    coils: Mapping[str, CoilState] = field(default_factory=dict)
    squid: SquidState = SquidState()
    queue: QueueProgress = QueueProgress()
    alarms: tuple[Alarm, ...] = ()
    version: int = 0
    generated_at: float = 0.0
    simulated_track: TrackState = TrackState()
    # (holder, sample_id) for each loaded holder, and the holder now being
    # measured or treated (None between holders or with no tray run).
    tray_contents: tuple[tuple[int, str], ...] = ()
    active_holder: int | None = None
    # Wall-clock time (time.time()) of the latest completed homing, and whose
    # track it was. Holder track positions follow from that homing.
    homed_at: float | None = None
    homed_provenance: Provenance = Provenance.NONE

    def __post_init__(self):
        object.__setattr__(self, "coils", MappingProxyType(dict(self.coils)))
        object.__setattr__(self, "alarms", tuple(self.alarms))
        object.__setattr__(self, "tray_contents", tuple((int(h), str(s)) for h, s in self.tray_contents))


_DEFAULT_GEOMETRY = TrackGeometry()


def interpolate_track(
    state_or_samples: InstrumentState | TrackState | tuple[TrackSample | None, TrackSample | None],
    now: float, poll_interval: float = TRACK_POLL_INTERVAL, *, geometry: TrackGeometry | None = None,
) -> tuple[float | None, float, bool]:
    """Return position, velocity and staleness from a snapshot or (previous, last).

    Pass the full snapshot to use its geometry, or supply geometry explicitly
    with standalone samples. An unknown position returns None.
    """
    if isinstance(state_or_samples, InstrumentState):
        geometry = geometry or state_or_samples.geometry
        state_or_samples = state_or_samples.track
    if isinstance(state_or_samples, TrackState):
        previous, last = state_or_samples.previous, state_or_samples.last
    else:
        previous, last = state_or_samples
    if last is None:
        return None, 0.0, False
    position = last.position_steps
    if not last.moving:
        return float(position) if position is not None else None, 0.0, False
    age = max(0.0, now - last.t)
    stale = age > TRACK_STALE_SECONDS
    if position is None:
        return None, 0.0, stale
    velocity = 0.0
    if previous is not None and previous.position_steps is not None and last.t > previous.t:
        velocity = (position - previous.position_steps) / (last.t - previous.t)
    projected = position + min(age, 1.5 * poll_interval) * velocity
    if last.target_steps is not None and velocity:
        target = last.target_steps
        if velocity > 0 and target >= position:
            projected = min(projected, target)
        elif velocity < 0 and target <= position:
            projected = max(projected, target)
        else:
            projected = float(position)
    geometry = geometry or _DEFAULT_GEOMETRY
    low, high = sorted((_position_steps(0.0, geometry), _position_steps(geometry.track_length_cm, geometry)))
    return float(max(low, min(high, projected))), velocity, stale


@dataclass(frozen=True, slots=True)
class StationOffset:
    name: str
    offset_cm: float


@dataclass(frozen=True, slots=True)
class TrackReadout:
    position_cm: float | None
    velocity_cm_s: float
    speed_cm_s: float
    remaining_cm: float | None
    target_cm: float | None
    nearest_station: StationOffset | None
    direction: str
    position_steps: int | None
    remaining_steps: int | None
    velocity_steps_s: float
    units_calibrated: bool
    stale: bool
    max_speed_cm_s: float | None
    playback_speed: float = 1.0


def track_readout(state: TrackState, geometry: TrackGeometry, now: float) -> TrackReadout:
    steps, rate, stale = interpolate_track(state, now, geometry=geometry)
    sample = state.last or TrackSample(now)
    position = steps_to_cm(steps, geometry) if steps is not None else None
    physical_rate = rate / sample.time_scale
    velocity = physical_rate * geometry.away_sign * geometry.vp_away_sign / geometry.steps_per_cm
    remaining = sample.remaining_steps
    speed_limit = sample.max_speed_steps_s
    target = sample.target_steps
    nearest = None
    if position is not None:
        station = min(geometry.stations, key=lambda s: abs(position - s.position_cm))
        nearest = StationOffset(station.name, position - station.position_cm)
    direction = (sample.direction or rate) * geometry.vp_away_sign
    return TrackReadout(
        position, velocity, abs(velocity),
        abs(remaining) / geometry.steps_per_cm if remaining is not None else None,
        steps_to_cm(target, geometry) if target is not None else None,
        nearest, "toward home" if direction < 0 else "away from home" if direction > 0 else "",
        sample.position_steps, remaining, physical_rate, "steps_per_cm" in geometry.calibrated, stale,
        speed_limit / geometry.steps_per_cm if speed_limit is not None else None, sample.time_scale,
    )


def derive_alarms(state: InstrumentState, now: float) -> tuple[Alarm, ...]:
    alarms: list[Alarm] = []
    sample = state.track.last
    if sample:
        if sample.poll_code in {"HARD_LIMIT", "7"}:
            alarms.append(Alarm("fault", "HARD_LIMIT", "Track hard limit encountered", "track"))
        if sample.refresh_required:
            alarms.append(Alarm("warning", "REFRESH_REQUIRED", "Refresh track status", "track"))
        if sample.stop_failed:
            alarms.append(Alarm("fault", "STOP_FAILED", "Track stop write failed", "track"))
        if not sample.homed:
            alarms.append(Alarm("info", "NOT_HOMED", "Track home is unknown", "track"))
        if sample.moving and now - sample.t > TRACK_STALE_SECONDS:
            alarms.append(Alarm("warning", "TRACK_STALE", "Track motion data is stale", "track"))
        if sample.event == "fault":
            alarms.append(Alarm("fault", "TRACK_FAULT", sample.message or "Track fault", "track"))
    geometry = state.geometry
    if (geometry.SCALARS - set(geometry.INPUT_BITS) - geometry.calibrated
            or any(not station.calibrated for station in geometry.stations)):
        alarms.append(Alarm("info", "GEOMETRY_UNCALIBRATED", "Track geometry is uncalibrated", "geometry"))
    if not geometry.holders_calibrated:
        alarms.append(Alarm(
            "info", "HOLDERS_UNCALIBRATED",
            "Tray holder positions are placeholders: enter the measured Center Offset and Center Separation",
            "geometry",
        ))
    if set(geometry.INPUT_BITS) - geometry.calibrated:
        alarms.append(Alarm("info", "INPUT_MAPPING_UNVERIFIED", "Track input-bit mapping is unverified", "geometry"))
    for name in ("x", "y", "z"):
        axis = getattr(state.squid, name)
        if axis.locked is False:
            alarms.append(Alarm("warning", "SQUID_LOOP_OPEN", f"SQUID {name.upper()} loop is open", "squid"))
        if axis.flux_jumps is not None and axis.flux_jumps > 0:
            alarms.append(Alarm("warning", "SQUID_FLUX_JUMPS", f"SQUID {name.upper()} recorded flux jumps", "squid"))
    if state.queue.run_state == "Failed":
        alarms.append(Alarm("fault", "RUN_FAILED", "Run failed", "queue"))
    return tuple(alarms)
