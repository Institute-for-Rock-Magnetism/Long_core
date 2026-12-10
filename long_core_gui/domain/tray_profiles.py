"""Named tray types: each tray's own length, holder layout and reference.

The lab has several trays (discrete cup trays, u-channel trays), so the tray
values live in named profiles, separate from the track and station
calibration. One profile is active; its values are the tray fields of
``TrackGeometry`` that the Home page, the run and the twin use.

LabVIEW kept a single holder layout in Translation Data (Set Up Sample
Handler Discrete.vi: on a multi-tray furnace system "every tray must have the
same" Center Offset and Center Separation) and up to three trays in
Measurement Data (``Tray #1``..``#3`` with ``Tray #1..#3 Max``; Tray data.vi
``Tray #1/#2/#3 z(t)``), chosen per queue action by ``Current Tray #``
(Action Cluster.ctl; Calculate Int-Inc-Dec.vi picks the tray correction by
it); reconstructions/html_reports/Case_Control.txt:114-126, 229, 759-768;
reconstructions/GLOBALS_REVERSE_ENGINEERING.md:86-100. A profile here may
carry that LabVIEW tray number (1-3) so a run record says which LabVIEW tray
it corresponds to.

Track Type ``Standard``/``Furnance`` (Global/Track Type.vi): the three-tray
mode (Discrete Sample Selection.vi ``Tray One/Two/Three``) belongs to the
furnace track. This instrument ran a single tray on the Standard track (at
most 8 holders per run in the IRM database), so one tray is active at a time
(reconstructions/sample_handler/SITE_SETUP_VALUES.md, "Tray types").

Not modelled yet: LabVIEW's tray correction subtracts an empty-tray scan
stored per tray number (Tray Information.vi "Clean tray and then click GO",
Tray data.vi ``NRM Tray #1..#3``, Long Core Tray Correction.vi). A profile
does not hold such a scan, and the high-power Tray Clean demag is not built.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Mapping

from .twin import MAX_TRAY_HOLDERS, TrackGeometry

#: TrackGeometry fields that belong to the tray rather than the track.
TRAY_FIELDS: tuple[str, ...] = (
    "full_tray_length_cm", "holder_offset_cm", "holder_spacing_cm", "holder_count",
    "tray_offset_cm", "tray_reference", "tray_kind",
)
#: Fields of TRAY_FIELDS that can be calibrated (tray_kind is a choice, not a measurement).
TRAY_MEASURED = tuple(name for name in TRAY_FIELDS if name != "tray_kind")
DEFAULT_TRAY_NAME = "Discrete tray (8 holders)"
UCHANNEL_TRAY_NAME = "U-channel tray (continuous)"
_TRAYS = "reconstructions/sample_handler/SITE_SETUP_VALUES.md, Tray types"


@dataclass(frozen=True, slots=True)
class TrayProfile:
    name: str
    full_tray_length_cm: float = 150.0
    holder_offset_cm: float = 5.0
    holder_spacing_cm: float = 20.0
    holder_count: int = MAX_TRAY_HOLDERS
    tray_offset_cm: float = 0.0
    tray_reference: str = "home"
    tray_kind: str = "discrete"
    labview_tray_number: int | None = None
    notes: str = ""
    calibrated: frozenset[str] = frozenset()
    sources: tuple[tuple[str, str], ...] = field(default=())

    def __post_init__(self):
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("a tray needs a name")
        object.__setattr__(self, "name", self.name.strip())
        if self.labview_tray_number is not None and self.labview_tray_number not in (1, 2, 3):
            raise ValueError("the LabVIEW tray number is 1, 2 or 3 (Measurement Data Tray #1..#3)")
        if not isinstance(self.notes, str):
            raise ValueError("notes must be text")
        calibrated = frozenset(self.calibrated)
        if calibrated - set(TRAY_MEASURED):
            raise ValueError("unknown calibrated tray field")
        object.__setattr__(self, "calibrated", calibrated)
        object.__setattr__(self, "sources", tuple(sorted(dict(self.sources).items())))
        # Validate the values the same way the geometry does.
        self.apply_to(TrackGeometry(leader_length_cm=0.0, sample_length_cm=0.0, trailer_length_cm=0.0))

    def apply_to(self, geometry: TrackGeometry) -> TrackGeometry:
        """The geometry with this tray's values, calibration flags and sources."""
        values = {name: getattr(self, name) for name in TRAY_FIELDS}
        calibrated = (geometry.calibrated - set(TRAY_FIELDS)) | self.calibrated
        sources = {k: v for k, v in geometry.sources if k not in TRAY_FIELDS}
        sources.update(dict(self.sources))
        return replace(geometry, calibrated=calibrated, sources=tuple(sources.items()), **values)

    @classmethod
    def from_geometry(cls, name: str, geometry: TrackGeometry, **extra) -> "TrayProfile":
        values = {field_name: getattr(geometry, field_name) for field_name in TRAY_FIELDS}
        return cls(
            name=name, calibrated=geometry.calibrated & set(TRAY_MEASURED),
            sources=tuple((k, v) for k, v in geometry.sources if k in TRAY_FIELDS), **values, **extra,
        )

    def matches(self, geometry: TrackGeometry) -> bool:
        return self.apply_to(geometry) == geometry

    @property
    def holders_calibrated(self) -> bool:
        return set(TrackGeometry.HOLDERS) <= self.calibrated

    def to_dict(self) -> dict:
        values = {name: getattr(self, name) for name in (
            "name", *TRAY_FIELDS, "labview_tray_number", "notes")}
        values["calibrated"] = sorted(self.calibrated)
        values["sources"] = dict(self.sources)
        return values

    @classmethod
    def from_dict(cls, data: Mapping) -> "TrayProfile":
        try:
            values = dict(data)
            values["calibrated"] = frozenset(values.get("calibrated", ()))
            values["sources"] = tuple(dict(values.get("sources", {})).items())
            return cls(**values)
        except (TypeError, KeyError) as exc:
            raise ValueError("invalid tray profile") from exc

    def summary(self) -> str:
        if self.tray_kind == "continuous":
            return f"{self.name}: {self.full_tray_length_cm:g} cm u-channel tray, no holders"
        holders = f"{self.holder_count} holders, {self.holder_offset_cm:g} + n x {self.holder_spacing_cm:g} cm"
        state = "measured" if self.holders_calibrated else "to verify"
        return f"{self.name}: {self.full_tray_length_cm:g} cm tray, {holders} ({state})"


def seed_profiles(geometry: TrackGeometry) -> tuple[TrayProfile, ...]:
    """The tray types found in the records, for a config that has none yet.

    The discrete tray takes the config's current holder geometry (so a
    config saved before tray types keeps its values); its site values come
    from SITE_VALUES. Neither is marked measured: verify with a ruler.
    """
    discrete = TrayProfile.from_geometry(
        DEFAULT_TRAY_NAME, replace(geometry, tray_kind="discrete"), labview_tray_number=1,
        notes=("8 holders at 5, 25, ..., 145 cm from the tray reference in every discrete IRM database run "
               "(2010-2025), filled from holder 1 with no gaps; 8 cc, 1 cc and 0.1 cc cubes and chips. "
               f"Inferred: verify with a ruler. {_TRAYS}."),
    )
    uchannel = TrayProfile(
        UCHANNEL_TRAY_NAME, full_tray_length_cm=150.0, holder_offset_cm=0.0, holder_spacing_cm=1.0,
        holder_count=1, tray_kind="continuous",
        notes=("Pass-through scans of u-channels (about 2 x 2 cm, up to 150 cm) and other long objects; core "
               "offset 0; leader and trailer 10-20 cm; scans -10 to 160 cm. Length inferred: verify with a "
               f"ruler. {_TRAYS}."),
        sources=(("full_tray_length_cm", f"site record (inferred, weak): {_TRAYS}; verify and save to confirm"),),
    )
    return discrete, uchannel


def sync_profiles(
    profiles: tuple[TrayProfile, ...], active: str, geometry: TrackGeometry,
) -> tuple[tuple[TrayProfile, ...], str]:
    """Profiles with the active one updated from the geometry (the geometry holds the active tray).

    With no profiles (a config saved before tray types), the current single
    holder geometry becomes the default profile.
    """
    if not profiles:
        profiles = seed_profiles(geometry)
        return profiles, profiles[0].name
    names = [profile.name for profile in profiles]
    if len(set(names)) != len(names):
        raise ValueError("tray names must be unique")
    if active not in names:
        raise ValueError(f"the active tray {active!r} is not in the tray list")
    updated = tuple(
        TrayProfile.from_geometry(p.name, geometry, labview_tray_number=p.labview_tray_number, notes=p.notes)
        if p.name == active else p
        for p in profiles
    )
    return updated, active
