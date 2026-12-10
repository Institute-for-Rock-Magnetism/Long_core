"""Inline AF-demag (DG) and ARM treatment drivers, with per-treatment operator consent.

Operator decision 2026-12-10: the inline AF and ARM coils are commissioned one
treatment at a time. Each DG/ARM treatment is planned into an exact, ordered
list of steps; the operator sees every serial command and amplitude
(``TreatmentPlan.describe()``) and confirms that one plan; the confirmation
becomes a single-use ``TreatmentAuthorization`` bound to the plan's frames and
the open DG/ARM ports. The driver sends nothing else, except the fixed
safe-state frames of ``safe_state()`` (ramp down, field off), which, like a
TRACK stop, never need consent.

A plan interleaves two kinds of step (LabVIEW ``Treatment Array.vi`` order,
``git show 3f761c2:docs/LABVIEW_ACTION_SEQUENCE.md`` "Degauss XYZ/XY/Z",
"Degauss with ARM", "Stand-alone ARM"):

* ``CoilStep``: DG/ARM frames this driver sends (DG SET AXIS, DG RAMP UP,
  DG TRACKING?, DG RAMP DOWN, DG ZERO?, ARM SET AXIS, ARM ON, ARM OFF).
* ``MoveStep``: a tray move (MOVE TO STAGE n + MOVE DONE?) the run executor
  makes under its own motion authorization, through the ``move_tray``
  callback of ``run()``. ``field_up`` marks a move made with the AF field (or
  the ARM bias) on: the tray passes through the coil. If it fails or is
  stopped, the field must come down (``run()`` does that when ``move_tray``
  raises; a STOP from another thread calls ``safe_state()``).

Evidence (string tables extracted from ``Labview_source/Degauss``,
``Labview_source/ARM``, ``Labview_source/Set Up``, ``Labview_source/Scan``;
OCR in ``reconstructions/degauss``, ``reconstructions/arm``,
``reconstructions/scan/Abort_Subsystens``):

* ``Degausser Driver.vi`` command enum, verbatim: ``select coil: DCC``,
  ``set amplitude: DCA`` with format ``%04d``, ``DCD1``..``DCD9``,
  ``DCR1/3/5/7/9``, ``ramp UP: DERU``, ``ramp DOWN: DERD``,
  ``send status:DSS``, ``read DERU/DERD status``; reply scan pattern ``[AC]``.
* ``Set Up Degauss Configuration.vi`` help: "Coil Constant = max. Thumbwheel
  switch value / (unit / Oe)", example max thumbwheel 1999. Site constants
  X/Y/Z 4.49213 / 4.71462 / 1.57899 = 1999/445, 1999/424, 1999/1266
  (``reconstructions/sample_handler/SITE_SETUP_VALUES.md``).
* ``Degauss Wait On Track.vi`` / ``Wait On Zero.vi``: Poll, Get Status, Check
  For Time Out; timeout dialogs "Check the TRACK (ZERO) indicator ... click
  Continue; otherwise click Abort"; error codes 6406, 6407, 6410.
* ``Degauss Power Up Time Out.vi`` + error 6411: 30 s power-up limit from the
  Tracking Start Time ("the tray is moving too slowly").
* ``Degauss set axis-amp.vi``: Set Axis, Set Amp, Verify (DSS), 1st Failure,
  2nd Failure (two strikes), error 6404.
* ``ARM Driver.vi``: ``ARMCAA`` / ``ARMCAT`` "Setting ARM axis", ``ARMCF``
  "Setting ARM field", ``ARMSS`` "Getting ARM status"; reply markers ``Man``
  (manual mode, 6302) and ``OVER`` (overrange, 6303). ``ARM Manual Axis &
  Amp.vi``: field in Gauss, ``%.2f``.
* ``Abort Subsystens.vi``: connected degausser -> ``ramp DOWN: DERD`` then
  ``send status:DSS`` ("Check Demag Responce"); no reply -> dialog "AF
  Degausser is not reponding! -Turn the CREST AUDIO amplifier down. -Switch
  the Degausser System Controller to MANUAL -Press the RAMP DOWN button";
  connected ARM -> ``ARM Set Axis & Field.vi`` with the field input; manual
  mode -> ``Degauss Manual Ramp Down.vi`` / ``ARM Manual Off.vi`` ("Set the
  ARM the field to 0 Gauss").
* ``Degauss Comm Delays.vi`` global: 50 ms character delay.

Inferred items (each makes ``plan()`` refuse on hardware until its
calibration entry is marked commissioned): the mT -> DCA count conversion,
the DSS reply layout used for TRACKING?/ZERO?/verify, the ARMCF field
encoding, and sending whole frames instead of 50 ms per character.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
import hashlib
import json
from math import isfinite
import random
import re
import threading
import time
from typing import Any, Callable, ClassVar, Mapping, Protocol, Sequence, runtime_checkable

from ..domain.actions import Action
from ..domain.models import ActionOpcode, Axis as DomainAxis, TreatmentType
from ..domain.twin import StationKind
from ..infrastructure.config import Subsystem
from ..infrastructure.error_codes import LegacyErrorCatalog
from ..infrastructure.protocols import ArmCommands, DegaussCommands
from ..infrastructure.serial_transport import SerialTransport, SimulatedSerialTransport


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class TreatmentError(RuntimeError):
    """A treatment failed; ``code`` is the LabVIEW error code when one applies."""

    def __init__(self, message: str, *, code: int | None = None) -> None:
        legacy = LegacyErrorCatalog.lookup(code) if code is not None else None
        text = f"{message} [{code}: {legacy.short}]" if legacy else message
        super().__init__(text)
        self.code = code
        self.legacy = legacy
        #: What ``safe_state()`` did after the failure, when the driver ran it.
        self.safe_state: SafeStateReport | None = None


class TreatmentDenied(TreatmentError):
    """Refused before any frame was sent (no authorization, wrong port, reused consent)."""


class TreatmentPlanRefused(TreatmentError):
    """The action cannot be planned, or not on hardware with uncommissioned values."""


class TreatmentAborted(TreatmentError):
    """Stopped by the operator, ``should_abort``, or a failed tray move."""


# ---------------------------------------------------------------------------
# Calibration (each inferred item carries a ``commissioned`` flag)
# ---------------------------------------------------------------------------

#: Set Up Degauss Configuration.vi help text: "max. Thumbwheel switch value = 1999".
THUMBWHEEL_MAX = 1999
OE_PER_MT = 10.0
_AXES = ("X", "Y", "Z")
_COIL_NUMBER = {"X": 1, "Y": 2, "Z": 3}  # DegaussCommands.coil: X/Y/Z -> DCC1/2/3


def _finite(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value)


@dataclass(frozen=True)
class CoilCalibration:
    """AF coil constants (thumbwheel units per Oe) and the count limit.

    Conversion (INFERRED): ``DCA counts = round(field_mT x 10 Oe/mT x coil
    constant)``. The help text defines the constant as max thumbwheel value
    (1999) over the coil's units/Oe figure, i.e. thumbwheel units per Oe, so
    full scale is 445 Oe (X), 424 Oe (Y), 1266 Oe (Z). Supporting: 2009 runs
    used "Degauss Z" at AF 1000 (G), inside Z's 1266 Oe but not X's 445 Oe.
    The arithmetic node itself is not recoverable from the VI string tables.
    """

    x: float = 4.4921348314609997
    y: float = 4.714622641509
    z: float = 1.5789889415480001
    max_counts: int = THUMBWHEEL_MAX
    #: Set Up Degauss Configuration "AF Field Limits" Maximum (mapping unresolved); None = counts cap only.
    max_field_mt: float | None = None
    commissioned: bool = False
    source: str = "Set Up Degauss Configuration.vi DFDS defaults; conversion formula inferred"

    def __post_init__(self) -> None:
        for name in ("x", "y", "z"):
            if not _finite(getattr(self, name)) or getattr(self, name) <= 0:
                raise ValueError(f"coil constant {name} must be a positive number")
        if type(self.max_counts) is not int or not 1 <= self.max_counts <= 9999:
            raise ValueError("max_counts must be 1..9999 (DCA %04d)")
        if self.max_field_mt is not None and (not _finite(self.max_field_mt) or self.max_field_mt <= 0):
            raise ValueError("max_field_mt must be positive or None")

    def constant(self, axis: str) -> float:
        return {"X": self.x, "Y": self.y, "Z": self.z}[axis]

    def counts(self, axis: str, field_mt: float) -> int:
        if not _finite(field_mt) or field_mt <= 0:
            raise TreatmentPlanRefused(f"AF peak field must be a positive number of mT, not {field_mt!r}")
        if self.max_field_mt is not None and field_mt > self.max_field_mt:
            raise TreatmentPlanRefused(f"AF {field_mt:g} mT exceeds the AF field limit {self.max_field_mt:g} mT")
        counts = round(field_mt * OE_PER_MT * self.constant(axis))
        if counts > self.max_counts:
            limit = self.max_counts / (OE_PER_MT * self.constant(axis))
            raise TreatmentPlanRefused(
                f"AF {field_mt:g} mT on {axis} needs DCA{counts:04d}, above the thumbwheel maximum "
                f"{self.max_counts} ({limit:.1f} mT on {axis} with constant {self.constant(axis):.5f})"
            )
        if counts < 1:
            raise TreatmentPlanRefused(f"AF {field_mt:g} mT on {axis} rounds to 0 counts")
        return counts


@dataclass(frozen=True)
class DegausserSettings:
    """Degausser controller timing and the inferred reply layout."""

    #: DCR1/3/5/7/9 and DCD1..9 (Degauss set ramp-dwell.vi). None: not sent; the
    #: controller keeps its setting (LabVIEW sent them once at configure).
    ramp_rate: int | None = None
    dwell_s: int | None = None
    #: Set Up "Tracking Timeout (sec)"; error 6411 states a 30 s power-up limit.
    tracking_timeout_s: float = 30.0
    zero_timeout_s: float = 30.0  # inferred: same bound as tracking
    #: Set Up Degauss Configuration DFDS "500 ms wait" (SITE_SETUP_VALUES.md).
    poll_interval_s: float = 0.5
    #: Error 6411: field up for at most 30 s from the Tracking Start Time.
    field_up_limit_s: float = 30.0
    #: Degauss Comm Delays.vi: 50 ms per character. The transports write whole frames.
    character_delay_ms: int = 50
    #: DSS reply layout (coil, amplitude, TRACK/ZERO) is inferred from the [AC] scan pattern.
    status_format_commissioned: bool = False
    #: True once the controller is shown to accept unpaced frames (or the transport paces them).
    character_pacing_commissioned: bool = False

    def __post_init__(self) -> None:
        if self.ramp_rate is not None:
            DegaussCommands.ramp(self.ramp_rate)
        if self.dwell_s is not None:
            DegaussCommands.delay(self.dwell_s)
        for name in ("tracking_timeout_s", "zero_timeout_s", "poll_interval_s", "field_up_limit_s"):
            if not _finite(getattr(self, name)) or getattr(self, name) <= 0:
                raise ValueError(f"{name} must be positive")


@dataclass(frozen=True)
class ArmCalibration:
    """ARM bias-field encoding for ``ARMCF`` (INFERRED).

    ``ARM Driver.vi`` shows ``ARMCF`` "Setting ARM field" with an Amplitude
    input but no format string; the manual dialog shows the field as
    ``%.2f Gauss``. Assumed: ``ARMCF`` + ``%0{digits}d`` of Gauss x
    ``units_per_gauss`` (0.01 G steps, by analogy with DCA ``%04d``).
    """

    units_per_gauss: float = 100.0
    digits: int = 4
    commissioned: bool = False
    source: str = "ARM Driver.vi ARMCF + ARM Manual Axis & Amp.vi '%.2f Gauss'; encoding inferred"

    def __post_init__(self) -> None:
        if not _finite(self.units_per_gauss) or self.units_per_gauss <= 0:
            raise ValueError("units_per_gauss must be positive")
        if type(self.digits) is not int or not 1 <= self.digits <= 6:
            raise ValueError("digits must be 1..6")

    def units(self, field_g: float) -> int:
        if not _finite(field_g) or field_g < 0:
            raise TreatmentPlanRefused(f"ARM bias field must be zero or more Gauss, not {field_g!r}")
        units = round(field_g * self.units_per_gauss)
        if units >= 10 ** self.digits:
            raise TreatmentPlanRefused(f"ARM bias {field_g:g} G does not fit ARMCF with {self.digits} digits")
        return units

    def field_command(self, field_g: float) -> str:
        return f"ARMCF{self.units(field_g):0{self.digits}d}"


@dataclass(frozen=True)
class TreatmentCalibration:
    coils: CoilCalibration = field(default_factory=CoilCalibration)
    degausser: DegausserSettings = field(default_factory=DegausserSettings)
    arm: ArmCalibration = field(default_factory=ArmCalibration)

    def uncommissioned(self, *, uses_dg: bool, uses_arm: bool) -> tuple[str, ...]:
        items = []
        if uses_dg and not self.coils.commissioned:
            items.append("AF conversion DCA = round(mT x 10 x coil constant) and coil constants (inferred)")
        if uses_dg and not self.degausser.status_format_commissioned:
            items.append("DSS reply layout for TRACKING?/ZERO?/axis-amp verify (inferred from [AC])")
        if uses_dg and not self.degausser.character_pacing_commissioned:
            items.append(
                f"{self.degausser.character_delay_ms} ms character delay (Degauss Comm Delays): "
                "frames are sent unpaced"
            )
        if uses_arm and not self.arm.commissioned:
            items.append("ARM field frame ARMCF + %04d of Gauss x 100 (inferred)")
        return tuple(items)


# ---------------------------------------------------------------------------
# Reply parsing (INFERRED layouts; commissioned flags above gate hardware use)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DegausserStatus:
    raw: str
    coil: int | None
    amplitude: int | None
    state: str  # "tracking" | "zero" | "error" | "unknown"


def parse_degausser_status(reply: str) -> DegausserStatus:
    """Read a DSS reply. INFERRED: ``C<coil>``, ``A<amplitude>``, ``T``/``TRACK``, ``Z``/``ZERO``.

    The driver's scan pattern is ``[AC]`` (Degausser Driver.vi); the Degauss
    Data status enum is Zero / Tracking / Unknown. The exact layout needs a
    probe capture.
    """

    text = reply.strip().upper()
    coil = re.search(r"C\s*([123])\b", text)
    amplitude = re.search(r"A\s*(\d{1,4})\b", text)
    if re.search(r"\bERR", text):
        state = "error"
    elif re.search(r"\bT(RACK\w*)?\b", text):
        state = "tracking"
    elif re.search(r"\bZ(ERO)?\b", text):
        state = "zero"
    else:
        state = "unknown"
    return DegausserStatus(
        reply, int(coil.group(1)) if coil else None,
        int(amplitude.group(1)) if amplitude else None, state,
    )


def parse_arm_status(reply: str) -> str:
    """``manual`` (``Man``, 6302), ``overrange`` (``OVER``, 6303), ``none`` (no reply) or ``normal``."""

    if not reply.strip():
        return "none"
    if "OVER" in reply:
        return "overrange"
    if "Man" in reply:
        return "manual"
    return "normal"


# ---------------------------------------------------------------------------
# Plan
# ---------------------------------------------------------------------------


class StepKind(str, Enum):
    COIL = "coil"
    MOVE = "move"


class Wait(str, Enum):
    NONE = "none"
    VERIFY_AXIS = "verify axis & amplitude (DSS)"
    TRACKING = "TRACKING?"
    ZERO = "ZERO?"
    ARM_STATUS = "ARM status (ARMSS)"


@dataclass(frozen=True)
class Frame:
    """One command for the DG or ARM port (the transport adds the terminator)."""

    subsystem: Subsystem
    command: str
    purpose: str
    evidence: str
    #: True: spelling read verbatim from the VI string table. False: inferred.
    confirmed: bool


@dataclass(frozen=True)
class CoilStep:
    label: str
    frames: tuple[Frame, ...] = ()
    wait: Wait = Wait.NONE
    #: "dg_up", "dg_down", "arm_on", "arm_off" or "".
    field_change: str = ""
    expect_coil: int | None = None
    expect_amplitude: int | None = None
    max_attempts: int = 1
    error_code: int | None = None
    kind: ClassVar[StepKind] = StepKind.COIL


@dataclass(frozen=True)
class MoveStep:
    """A tray move the run executor makes (MOVE TO STAGE n, then MOVE DONE?)."""

    label: str
    station: StationKind
    #: TrackGeometry attribute holding the speed (DIGITAL_TWIN_LABVIEW_EVIDENCE.md:
    #: MOVE TO STAGE uses Degauss Velocity).
    velocity_field: str = "degauss_velocity_cm_s"
    #: The AF field or ARM bias is on during this move (the tray passes through the coil).
    field_up: bool = False
    #: Seconds the AF field may stay up, counted from TRACKING (error 6411); None if no limit.
    field_up_limit_s: float | None = None
    settle: bool = True
    kind: ClassVar[StepKind] = StepKind.MOVE


TreatmentStep = CoilStep | MoveStep

_DG_TYPES = {
    TreatmentType.DEGAUSS_XYZ.value, TreatmentType.DEGAUSS_XY.value, TreatmentType.DEGAUSS_Z.value,
}
_COMBO_TYPES = {TreatmentType.DEGAUSS_ARM_AXIAL.value, TreatmentType.DEGAUSS_ARM_TRANSVERSE.value}
_ARM_TYPES = {TreatmentType.ARM_AXIAL.value, TreatmentType.ARM_TRANSVERSE.value}
_DG_AXES = {DomainAxis.XYZ: ("X", "Y", "Z"), DomainAxis.XY: ("X", "Y"), DomainAxis.Z: ("Z",),
            DomainAxis.X: ("X",), DomainAxis.Y: ("Y",)}
_OPPOSITE = {StationKind.DEGAUSS_STAGE_1: StationKind.DEGAUSS_STAGE_2,
             StationKind.DEGAUSS_STAGE_2: StationKind.DEGAUSS_STAGE_1}

_EV_DRIVER = "Degausser Driver.vi command enum"
_EV_ARM = "ARM Driver.vi string table"


def _dg(command: str, purpose: str, evidence: str = _EV_DRIVER, confirmed: bool = True) -> Frame:
    return Frame(Subsystem.DG, command, purpose, evidence, confirmed)


def _arm(command: str, purpose: str, evidence: str = _EV_ARM, confirmed: bool = True) -> Frame:
    return Frame(Subsystem.ARM, command, purpose, evidence, confirmed)


DSS_FRAME = _dg(DegaussCommands.status(), "degausser status query", "Degausser Driver.vi 'send status:DSS'")
ARMSS_FRAME = _arm(ArmCommands.status(), "ARM status query", "ARM Driver.vi 'ARMSS' Getting ARM status")
DERD_FRAME = _dg(DegaussCommands.ramp_down(), "ramp the AF field down", "Degausser Driver.vi 'ramp DOWN: DERD'")


def _jsonable(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Mapping):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return value


@dataclass(frozen=True)
class TreatmentPlan:
    """Everything one DG/ARM treatment will send, in order, for the operator to confirm."""

    treatment_type: str
    actions: tuple[Action, ...]
    axis_order: tuple[str, ...]
    peak_field_mt: float | None
    amplitudes: tuple[tuple[str, int], ...]
    bias_axis: str | None
    bias_field_g: float | None
    start_station: StationKind
    steps: tuple[TreatmentStep, ...]
    query_frames: tuple[Frame, ...]
    safe_frames: tuple[Frame, ...]
    uncommissioned: tuple[str, ...]
    hardware: bool
    conversion: str
    digest: str = field(init=False)

    def __post_init__(self) -> None:
        payload = {
            "treatment_type": self.treatment_type,
            "actions": [a.to_dict() for a in self.actions],
            "axis_order": list(self.axis_order), "peak_field_mt": self.peak_field_mt,
            "amplitudes": [list(a) for a in self.amplitudes], "bias_axis": self.bias_axis,
            "bias_field_g": self.bias_field_g, "start_station": self.start_station.value,
            "steps": [{"kind": s.kind.value, **_jsonable(asdict(s))} for s in self.steps],
            "query_frames": [_jsonable(asdict(f)) for f in self.query_frames],
            "safe_frames": [_jsonable(asdict(f)) for f in self.safe_frames],
            "uncommissioned": list(self.uncommissioned), "hardware": self.hardware,
        }
        text = json.dumps(payload, sort_keys=True, default=str)
        object.__setattr__(self, "digest", hashlib.sha256(text.encode()).hexdigest())

    @property
    def subsystems(self) -> frozenset[Subsystem]:
        return frozenset(f.subsystem for f in (*self.frames, *self.query_frames))

    @property
    def frames(self) -> tuple[Frame, ...]:
        """Every frame of the coil steps, in order (not counting status polls)."""
        return tuple(f for s in self.steps if isinstance(s, CoilStep) for f in s.frames)

    @property
    def moves(self) -> tuple[MoveStep, ...]:
        return tuple(s for s in self.steps if isinstance(s, MoveStep))

    def describe(self) -> str:
        """Confirmation text: the exact commands, amplitudes and moves, in order."""

        lines = [f"{self.treatment_type}: plan {self.digest[:12]}"]
        if self.peak_field_mt is not None:
            amps = ", ".join(f"{axis} DCA{counts:04d}" for axis, counts in self.amplitudes)
            lines.append(f"AF peak {self.peak_field_mt:g} mT, axis order {'-'.join(self.axis_order)}: {amps}")
            lines.append(f"  conversion: {self.conversion}")
        if self.bias_axis is not None:
            lines.append(f"ARM bias {self.bias_axis} {self.bias_field_g:.2f} G")
        for number, step in enumerate(self.steps, 1):
            if isinstance(step, MoveStep):
                state = "FIELD ON during move" if step.field_up else "field off"
                limit = f", field up at most {step.field_up_limit_s:g} s" if step.field_up_limit_s else ""
                lines.append(f"{number:2d}. {step.label}: tray to {step.station.value} at "
                             f"{step.velocity_field} ({state}{limit}), then MOVE DONE?")
                continue
            sent = ", ".join(
                f"{f.subsystem.value} {f.command}" + ("" if f.confirmed else " [inferred format]")
                for f in step.frames
            )
            extra = ""
            if step.wait is Wait.VERIFY_AXIS:
                extra = f"; verify with DSS (up to {step.max_attempts} tries)"
            elif step.wait in (Wait.TRACKING, Wait.ZERO):
                extra = f"poll DSS until {step.wait.value.rstrip('?')}"
            elif step.wait is Wait.ARM_STATUS:
                extra = "; check ARMSS (Man/OVER fail)"
            lines.append(f"{number:2d}. {step.label}: {sent}{extra}".replace(": ;", ":"))
        safe = ", ".join(f"{f.subsystem.value} {f.command}" for f in self.safe_frames)
        if self.bias_axis is not None and not any(f.subsystem is Subsystem.ARM for f in self.safe_frames):
            safe = (safe + "; " if safe else "") + "ARM: operator sets 0 G by hand (ARM Manual Off)"
        lines.append(f"On abort or failure: {safe or 'none'}")
        if self.uncommissioned:
            lines.append("UNCOMMISSIONED: " + "; ".join(self.uncommissioned))
        return "\n".join(lines)


def treatment_actions_at(actions: Sequence[Action], index: int) -> tuple[Action, ...]:
    """The actions one plan covers, starting at ``index``.

    ``ActionBuilder`` emits "Degauss + ARM" as a DG action followed by an ARM
    action; LabVIEW runs them as one treatment (ARM on during the last AF
    pass), so both go into one plan. Everything else is one action.
    """

    action = actions[index]
    kind = action.parameters.get("treatment_type")
    if (
        action.opcode is ActionOpcode.DG and kind in _COMBO_TYPES and index + 1 < len(actions)
        and actions[index + 1].opcode is ActionOpcode.ARM
        and actions[index + 1].parameters.get("treatment_type") == kind
    ):
        return (action, actions[index + 1])
    return (action,)


def build_plan(
    action: Action, companion: Action | None, calibration: TreatmentCalibration, *,
    hardware: bool, rng: random.Random | None = None,
) -> TreatmentPlan:
    """Pure planner; see ``SerialTreatmentDriver.plan``."""

    if not isinstance(action, Action):
        raise TreatmentPlanRefused("plan() needs a DG or ARM Action")
    kind = action.parameters.get("treatment_type")
    if action.opcode is ActionOpcode.DG:
        if kind in _COMBO_TYPES:
            if companion is None or companion.opcode is not ActionOpcode.ARM:
                raise TreatmentPlanRefused(f"{kind} needs its ARM action (use treatment_actions_at)")
            if companion.parameters.get("treatment_type") != kind:
                raise TreatmentPlanRefused("the ARM action belongs to a different treatment")
        elif kind not in _DG_TYPES:
            raise TreatmentPlanRefused(f"DG action has unsupported treatment_type {kind!r}")
        elif companion is not None:
            raise TreatmentPlanRefused(f"{kind} takes no companion action")
        dg_action, arm_action = action, companion
    elif action.opcode is ActionOpcode.ARM:
        if kind in _COMBO_TYPES:
            raise TreatmentPlanRefused(f"plan {kind} from its DG action (the ARM runs in the last AF pass)")
        if kind not in _ARM_TYPES:
            raise TreatmentPlanRefused(f"ARM action has unsupported treatment_type {kind!r}")
        if companion is not None:
            raise TreatmentPlanRefused("a stand-alone ARM takes no companion action")
        dg_action, arm_action = None, action
    else:
        raise TreatmentPlanRefused(f"{action.opcode.value} is not an AF/ARM treatment (IRM is offline)")

    uncommissioned = calibration.uncommissioned(uses_dg=dg_action is not None, uses_arm=arm_action is not None)
    if hardware and uncommissioned:
        raise TreatmentPlanRefused(
            "refused on hardware until commissioned: " + "; ".join(uncommissioned)
        )

    bias_axis = bias_g = None
    arm_on = arm_off = arm_axis_frame = None
    if arm_action is not None:
        if arm_action.axis not in (DomainAxis.AXIAL, DomainAxis.TRANSVERSE):
            raise TreatmentPlanRefused("ARM axis must be Axial or Transverse")
        bias_axis = arm_action.axis.value
        bias_g = arm_action.parameters.get("bias_field")
        if bias_g is None:
            raise TreatmentPlanRefused("ARM action has no 'bias_field' parameter (Gauss)")
        if not _finite(bias_g) or bias_g <= 0:
            raise TreatmentPlanRefused(f"ARM bias_field must be a positive number of Gauss, not {bias_g!r}")
        bias_g = float(bias_g)
        arm_axis_frame = _arm(ArmCommands.select_axis(bias_axis), f"select ARM {bias_axis} coil",
                              f"{_EV_ARM}: ARMCA{'A' if bias_axis == 'Axial' else 'T'} Setting ARM axis")
        arm_on = _arm(calibration.arm.field_command(bias_g), f"ARM bias on, {bias_g:.2f} G",
                      f"{_EV_ARM}: ARMCF Setting ARM field; value encoding inferred",
                      confirmed=calibration.arm.commissioned)
        arm_off = _arm(calibration.arm.field_command(0.0), "ARM bias off (0 G)",
                       f"{_EV_ARM}: ARMCF; Abort Subsystens sets field 0; encoding inferred",
                       confirmed=calibration.arm.commissioned)

    steps: list[TreatmentStep] = []
    safe: list[Frame] = []
    query: list[Frame] = []
    if dg_action is None:
        # Stand-alone ARM: STAGE 1, ARM SET AXIS, ARM ON, STAGE 2, ARM OFF (sequence doc, "I").
        start = StationKind.DEGAUSS_STAGE_1
        steps += [
            MoveStep("MOVE TO STAGE 1", start),
            CoilStep("ARM SET AXIS", (arm_axis_frame,), error_code=6304),
            CoilStep("ARM ON", (arm_on,), Wait.ARM_STATUS, "arm_on", error_code=6304),
            MoveStep("MOVE TO STAGE 2", StationKind.DEGAUSS_STAGE_2, field_up=True),
            CoilStep("ARM OFF", (arm_off,), Wait.ARM_STATUS, "arm_off", error_code=6304),
        ]
        query.append(ARMSS_FRAME)
        if calibration.arm.commissioned:
            safe.append(arm_off)
        return TreatmentPlan(
            kind, (arm_action,), (), None, (), bias_axis, bias_g, start, tuple(steps), tuple(query),
            tuple(safe), uncommissioned, hardware, "",
        )

    peak = dg_action.value
    if not _finite(peak) or peak <= 0:
        raise TreatmentPlanRefused(f"DG action needs a positive peak field in mT, not {peak!r}")
    peak = float(peak)
    if dg_action.axis not in _DG_AXES:
        raise TreatmentPlanRefused(f"DG axis must be XYZ, XY, X, Y or Z, not {dg_action.axis!r}")
    order = list(_DG_AXES[dg_action.axis])
    if len(order) > 1 and dg_action.parameters.get("randomize_dg_axis") is True:
        # Random Axis Selection.vi ("Randomize DG Axis"): a permutation of the requested axes.
        seed = dg_action.parameters.get("axis_seed")
        (random.Random(seed) if seed is not None else (rng or random.Random())).shuffle(order)
    amplitudes = tuple((axis, calibration.coils.counts(axis, peak)) for axis in order)
    # Set Up Sample Handler Positions.vi DFDS 0x79e: 3-axis and 1-axis runs start
    # at stage #1, 2-axis runs at stage #2.
    start = StationKind.DEGAUSS_STAGE_2 if len(order) == 2 else StationKind.DEGAUSS_STAGE_1
    settings = calibration.degausser
    steps.append(MoveStep(f"MOVE TO STAGE {1 if start is StationKind.DEGAUSS_STAGE_1 else 2}", start))
    setup = []
    if settings.ramp_rate is not None:
        setup.append(_dg(DegaussCommands.ramp(settings.ramp_rate), f"ramp rate {settings.ramp_rate}"))
    if settings.dwell_s is not None:
        setup.append(_dg(DegaussCommands.delay(settings.dwell_s), f"dwell {settings.dwell_s} s"))
    if setup:
        steps.append(CoilStep("DG SET RAMP & DWELL", tuple(setup), error_code=6405))
    stage = start
    for index, (axis, counts) in enumerate(amplitudes):
        last = index == len(amplitudes) - 1
        steps.append(CoilStep(
            f"DG SET AXIS {axis}",
            (
                _dg(DegaussCommands.coil(_COIL_NUMBER[axis]), f"select {axis} coil",
                    "Degausser Driver.vi 'select coil: DCC' (axis X/Y/Z = 1/2/3)"),
                _dg(DegaussCommands.amplitude(counts), f"{axis} amplitude {peak:g} mT",
                    "Degausser Driver.vi 'set amplitude: DCA' + '%04d'; counts inferred"),
            ),
            Wait.VERIFY_AXIS, expect_coil=_COIL_NUMBER[axis], expect_amplitude=counts,
            max_attempts=2, error_code=6404,  # Degauss set axis-amp.vi: 1st/2nd Failure
        ))
        if arm_action is not None and last:
            steps.append(CoilStep("ARM SET AXIS", (arm_axis_frame,), error_code=6304))
            steps.append(CoilStep("ARM ON", (arm_on,), Wait.ARM_STATUS, "arm_on", error_code=6304))
        steps.append(CoilStep("DG RAMP UP", (_dg(DegaussCommands.ramp_up(), f"ramp {axis} field up"),),
                              field_change="dg_up", error_code=6401))
        steps.append(CoilStep("DG TRACKING?", (), Wait.TRACKING, error_code=6406))
        stage = _OPPOSITE[stage]
        steps.append(MoveStep(
            f"MOVE TO STAGE {1 if stage is StationKind.DEGAUSS_STAGE_1 else 2}", stage,
            field_up=True, field_up_limit_s=settings.field_up_limit_s,
        ))
        steps.append(CoilStep("DG RAMP DOWN", (DERD_FRAME,), field_change="dg_down", error_code=6402))
        steps.append(CoilStep("DG ZERO?", (), Wait.ZERO, error_code=6407))
        if arm_action is not None and last:
            steps.append(CoilStep("ARM OFF", (arm_off,), Wait.ARM_STATUS, "arm_off", error_code=6304))
    query.append(DSS_FRAME)
    safe += [DERD_FRAME, DSS_FRAME]
    if arm_action is not None:
        query.append(ARMSS_FRAME)
        if calibration.arm.commissioned:  # otherwise safe_state() asks for ARM Manual Off
            safe.append(arm_off)
    actions = (dg_action,) if arm_action is None else (dg_action, arm_action)
    conversion = " ".join(
        f"{axis}: {peak:g} mT x 10 x {calibration.coils.constant(axis):.5f} = {counts};"
        for axis, counts in amplitudes
    ) + (" (commissioned)" if calibration.coils.commissioned else " (INFERRED formula)")
    return TreatmentPlan(
        kind, actions, tuple(order), peak, amplitudes, bias_axis, bias_g, start, tuple(steps),
        tuple(query), tuple(safe), uncommissioned, hardware, conversion,
    )


# ---------------------------------------------------------------------------
# Authorization
# ---------------------------------------------------------------------------

_CONFIRMATION = object()


def _wire(transport: SerialTransport, command: str) -> bytes:
    profile = transport.profile
    return (profile.write_prefix + command + profile.write_terminator).encode(profile.encoding)


def _check_port(subsystem: Subsystem, transport: SerialTransport | None) -> SerialTransport:
    if transport is None:
        raise TreatmentDenied(f"no {subsystem.value} transport is configured")
    if not transport.is_open:
        raise TreatmentDenied(f"the {subsystem.value} transport is not open")
    if transport._targets_track():
        # The SMC25 parses D/E/R/U, A/R/M, ... as motor commands: never on COM4.
        raise TreatmentDenied(f"the {subsystem.value} transport points at the TRACK port")
    owner = transport.profile.subsystem
    if owner is not None and owner is not subsystem:
        raise TreatmentDenied(f"the transport belongs to {owner.value}, not {subsystem.value}")
    return transport


class TreatmentAuthorization:
    """Single-use operator consent for one confirmed plan on the open DG/ARM ports.

    Build it only from the operator's confirmation of ``plan.describe()``:
    ``from_operator_confirmation(plan, transports, confirmed_digest=<digest
    shown with the text>, operator=<who confirmed>)``. It permits the plan's
    frames (and its status queries) as encoded for those transports, on their
    current sessions, once.
    """

    __slots__ = ("plan", "operator", "_digest", "_bindings", "_expires_at", "_used", "_lock")

    def __init__(self, token: object, plan: TreatmentPlan, operator: str,
                 bindings: Mapping[Subsystem, tuple[SerialTransport, object, frozenset[bytes]]],
                 expires_at: float) -> None:
        if token is not _CONFIRMATION:
            raise TreatmentDenied("use TreatmentAuthorization.from_operator_confirmation")
        self.plan = plan
        self.operator = operator
        self._digest = plan.digest
        self._bindings = dict(bindings)
        self._expires_at = expires_at
        self._used = False
        self._lock = threading.Lock()

    @classmethod
    def from_operator_confirmation(
        cls, plan: TreatmentPlan, transports: Mapping[Subsystem, SerialTransport], *,
        confirmed_digest: str, operator: str, ttl_seconds: float = 300.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> "TreatmentAuthorization":
        if not isinstance(plan, TreatmentPlan):
            raise TreatmentDenied("authorization needs a TreatmentPlan")
        if confirmed_digest != plan.digest:
            raise TreatmentDenied("the confirmation does not match this plan")
        if not isinstance(operator, str) or not operator.strip():
            raise TreatmentDenied("the confirming operator must be named")
        if not _finite(ttl_seconds) or not 0 < ttl_seconds <= 600:
            raise TreatmentDenied("confirmation lifetime must be 0-600 s")
        bindings = {}
        for subsystem in plan.subsystems:
            transport = _check_port(subsystem, transports.get(subsystem))
            commands = {f.command for f in (*plan.frames, *plan.query_frames) if f.subsystem is subsystem}
            bindings[subsystem] = (
                transport, transport.session_key, frozenset(_wire(transport, c) for c in commands),
            )
        return cls(_CONFIRMATION, plan, operator.strip(), bindings, clock() + ttl_seconds)

    @property
    def used(self) -> bool:
        return self._used

    def _consume(self, plan: TreatmentPlan, transports: Mapping[Subsystem, SerialTransport],
                 now: float) -> None:
        with self._lock:
            if self._used:
                raise TreatmentDenied("this treatment confirmation was already used")
            self._used = True  # any attempt burns it
        if plan is not self.plan or plan.digest != self._digest:
            raise TreatmentDenied("the confirmation was for a different plan")
        if now >= self._expires_at:
            raise TreatmentDenied("the treatment confirmation expired; confirm again")
        for subsystem, (transport, session, _) in self._bindings.items():
            current = transports.get(subsystem)
            if current is not transport or not transport.is_open or transport.session_key is not session:
                raise TreatmentDenied(f"the {subsystem.value} port changed since the confirmation")

    def permits(self, subsystem: Subsystem, transport: SerialTransport, wire: bytes) -> bool:
        binding = self._bindings.get(subsystem)
        return (
            binding is not None and binding[0] is transport and transport.session_key is binding[1]
            and transport.is_open and wire in binding[2]
        )


# ---------------------------------------------------------------------------
# Driver
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SentFrame:
    subsystem: Subsystem
    command: str
    reply: str
    step: str


@dataclass(frozen=True)
class WaitTimeout:
    """Passed to ``on_wait_timeout``: LabVIEW asks the operator to check the panel light."""

    step: str
    target: str  # "tracking" or "zero"
    elapsed_s: float
    last_reply: str
    message: str


@dataclass(frozen=True)
class SafeStateReport:
    sent: tuple[SentFrame, ...]
    degausser_responded: bool | None  # None when no DG port
    manual_actions: tuple[str, ...]
    errors: tuple[str, ...]


@dataclass(frozen=True)
class TreatmentResult:
    plan_digest: str
    operator: str
    sent: tuple[SentFrame, ...]
    completed_steps: int


MoveCallback = Callable[[MoveStep], None]

_NOT_RESPONDING = (
    "AF Degausser is not responding: turn the CREST AUDIO amplifier down, switch the "
    "Degausser System Controller to MANUAL and press the RAMP DOWN button "
    "(Abort Subsystens.vi)."
)
_ARM_MANUAL_OFF = "Set the ARM field to 0 Gauss on the ARM controller (ARM Manual Off.vi)."


@runtime_checkable
class TreatmentDriver(Protocol):
    def plan(self, action: Action, companion: Action | None = None) -> TreatmentPlan: ...

    def run(self, plan: TreatmentPlan, authorization: TreatmentAuthorization, *,
            move_tray: MoveCallback, should_abort: Callable[[], bool] | None = None,
            on_wait_timeout: Callable[[WaitTimeout], bool] | None = None) -> TreatmentResult: ...

    def safe_state(self) -> SafeStateReport: ...


class SerialTreatmentDriver:
    """DG/ARM driver over ``SerialTransport`` objects keyed by ``Subsystem.DG`` / ``Subsystem.ARM``.

    ``hardware`` defaults to True unless every transport is a
    ``SimulatedSerialTransport``; on hardware, ``plan()`` refuses while any
    inferred value it needs is uncommissioned.
    """

    def __init__(
        self, transports: Mapping[Subsystem, SerialTransport],
        calibration: TreatmentCalibration | None = None, *, hardware: bool | None = None,
        clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep,
        rng: random.Random | None = None,
    ) -> None:
        unknown = set(transports) - {Subsystem.DG, Subsystem.ARM}
        if unknown:
            raise ValueError(f"treatment transports are DG and ARM only, not {sorted(s.value for s in unknown)}")
        self._transports = dict(transports)
        self.calibration = calibration or TreatmentCalibration()
        simulated = all(isinstance(t, SimulatedSerialTransport) for t in self._transports.values())
        self.hardware = (not simulated) if hardware is None else bool(hardware)
        if not self.hardware and not simulated:
            raise ValueError("a real transport cannot run as simulation")
        self._clock = clock
        self._sleep = sleep
        self._rng = rng
        self._lock = threading.RLock()
        self._abort = threading.Event()
        self._field_up_since: float | None = None

    @property
    def field_up_since(self) -> float | None:
        """Clock time the AF field reached TRACKING in the running pass, else None.

        A field-up ``MoveStep`` must finish by ``field_up_since +
        step.field_up_limit_s`` (error 6411); the executor can stop the move
        early with it. ``run()`` also checks after the move returns.
        """
        return self._field_up_since

    @property
    def transports(self) -> Mapping[Subsystem, SerialTransport]:
        return dict(self._transports)

    def plan(self, action: Action, companion: Action | None = None) -> TreatmentPlan:
        return build_plan(action, companion, self.calibration, hardware=self.hardware, rng=self._rng)

    def request_abort(self) -> None:
        """Ask a running ``run()`` to stop at its next check; it then ramps down."""
        self._abort.set()

    # -- running -------------------------------------------------------------

    def run(
        self, plan: TreatmentPlan, authorization: TreatmentAuthorization, *,
        move_tray: MoveCallback, should_abort: Callable[[], bool] | None = None,
        on_wait_timeout: Callable[[WaitTimeout], bool] | None = None,
    ) -> TreatmentResult:
        if not isinstance(plan, TreatmentPlan):
            raise TreatmentDenied("run() needs a TreatmentPlan")
        if not isinstance(authorization, TreatmentAuthorization):
            raise TreatmentDenied("run() needs the operator's TreatmentAuthorization for this plan")
        if plan.hardware != self.hardware:
            raise TreatmentDenied("the plan was made for a different mode (simulation vs hardware)")
        for subsystem in plan.subsystems:
            _check_port(subsystem, self._transports.get(subsystem))
        authorization._consume(plan, self._transports, self._clock())
        self._abort.clear()
        sent: list[SentFrame] = []
        done = 0
        tracking_since: float | None = None
        self._field_up_since = None
        try:
            for step in plan.steps:
                self._check_abort(should_abort, step.label)
                if isinstance(step, MoveStep):
                    try:
                        move_tray(step)
                    except Exception as exc:
                        raise TreatmentAborted(f"{step.label} failed: {exc}") from exc
                    if step.field_up and step.field_up_limit_s and tracking_since is not None:
                        elapsed = self._clock() - tracking_since
                        if elapsed > step.field_up_limit_s:
                            raise TreatmentError(
                                f"AF field was up {elapsed:.1f} s (limit {step.field_up_limit_s:g} s)",
                                code=6411,
                            )
                else:
                    self._coil_step(step, plan, authorization, sent, should_abort, on_wait_timeout)
                    if step.wait is Wait.TRACKING:
                        tracking_since = self._clock()  # Degauss Power Up Time Out.vi
                    elif step.field_change == "dg_down":
                        tracking_since = None
                    self._field_up_since = tracking_since
                done += 1
        except BaseException as exc:
            self._field_up_since = None
            report = self.safe_state() if sent or done else None
            if isinstance(exc, TreatmentError):
                exc.safe_state = report
                raise
            if isinstance(exc, Exception):
                error = TreatmentAborted(f"treatment stopped: {exc}")
                error.safe_state = report
                raise error from exc
            raise
        return TreatmentResult(plan.digest, authorization.operator, tuple(sent), done)

    def _check_abort(self, should_abort: Callable[[], bool] | None, label: str) -> None:
        if self._abort.is_set() or (should_abort is not None and should_abort()):
            raise TreatmentAborted(f"aborted before {label}")

    def _send(self, frame: Frame, auth: TreatmentAuthorization, sent: list[SentFrame], label: str,
              error_code: int | None) -> str:
        transport = self._transports.get(frame.subsystem)
        if transport is None or not auth.permits(frame.subsystem, transport, _wire(transport, frame.command)):
            raise TreatmentDenied(f"{frame.command!r} is not in the confirmed plan for this port")
        try:
            with self._lock:
                transport.write(frame.command)
                reply = transport.read_until()
        except Exception as exc:
            raise TreatmentError(f"{label}: serial error on {frame.command!r}: {exc}",
                                 code=error_code or 9001) from exc
        sent.append(SentFrame(frame.subsystem, frame.command, reply, label))
        return reply

    def _coil_step(self, step: CoilStep, plan: TreatmentPlan, auth: TreatmentAuthorization,
                   sent: list[SentFrame], should_abort, on_wait_timeout) -> None:
        for attempt in range(1, step.max_attempts + 1):
            for frame in step.frames:
                self._send(frame, auth, sent, step.label, step.error_code)
            if step.wait is Wait.VERIFY_AXIS:
                status = parse_degausser_status(self._send(DSS_FRAME, auth, sent, step.label, 6404))
                if status.coil == step.expect_coil and status.amplitude == step.expect_amplitude:
                    return
                if attempt == step.max_attempts:
                    raise TreatmentError(
                        f"{step.label}: DSS reported coil {status.coil}, amplitude {status.amplitude}; "
                        f"wanted coil {step.expect_coil}, amplitude {step.expect_amplitude}", code=6404,
                    )
                continue
            if step.wait in (Wait.TRACKING, Wait.ZERO):
                self._wait_for(step, auth, sent, should_abort, on_wait_timeout)
            elif step.wait is Wait.ARM_STATUS:
                state = parse_arm_status(self._send(ARMSS_FRAME, auth, sent, step.label, 6304))
                if state == "manual":
                    raise TreatmentError(f"{step.label}: ARM reports manual mode", code=6302)
                if state == "overrange":
                    raise TreatmentError(f"{step.label}: ARM reports overrange", code=6303)
                if state == "none":
                    raise TreatmentError(f"{step.label}: no ARM status reply", code=6304)
            return

    def _wait_for(self, step: CoilStep, auth, sent, should_abort, on_wait_timeout) -> None:
        settings = self.calibration.degausser
        target = "tracking" if step.wait is Wait.TRACKING else "zero"
        timeout = settings.tracking_timeout_s if target == "tracking" else settings.zero_timeout_s
        start = self._clock()
        while True:
            self._check_abort(should_abort, step.label)
            reply = self._send(DSS_FRAME, auth, sent, step.label, step.error_code)
            status = parse_degausser_status(reply)
            if status.state == "error":
                raise TreatmentError(f"{step.label}: degausser reported a tracking error", code=6410)
            if status.state == target:
                return
            elapsed = self._clock() - start
            if elapsed >= timeout:
                light = "TRACK" if target == "tracking" else "ZERO"
                message = (f"Waiting for the degausser to {'track' if target == 'tracking' else 'zero'} "
                           f"timed out after {elapsed:.0f} s. Check the {light} indicator on the "
                           "degausser's control panel: Continue if it is lit, otherwise Abort.")
                if on_wait_timeout is not None and on_wait_timeout(
                    WaitTimeout(step.label, target, elapsed, reply, message)
                ):
                    return
                raise TreatmentError(f"{step.label}: timed out after {elapsed:.0f} s", code=step.error_code)
            self._sleep(settings.poll_interval_s)

    # -- safe state ------------------------------------------------------------

    def safe_state(self) -> SafeStateReport:
        """Ramp the AF field down and turn the ARM bias off; needs no authorization.

        Sends only DERD then DSS (Abort Subsystens.vi) on the DG port and, when
        the ARM encoding is commissioned, the ARM zero-field frame. Never
        raises: problems are reported with the manual steps LabVIEW showed.
        Safe to call from another thread while ``run()`` waits on a move.
        """

        self._abort.set()
        sent: list[SentFrame] = []
        manual: list[str] = []
        errors: list[str] = []
        responded: bool | None = None
        dg = self._transports.get(Subsystem.DG)
        if dg is not None:
            responded = False
            try:
                _check_port(Subsystem.DG, dg)
                with self._lock:
                    dg.write(DERD_FRAME.command)
                    sent.append(SentFrame(Subsystem.DG, DERD_FRAME.command, dg.read_until(), "SAFE STATE"))
                    dg.write(DSS_FRAME.command)
                    reply = dg.read_until()
                sent.append(SentFrame(Subsystem.DG, DSS_FRAME.command, reply, "SAFE STATE"))
                responded = bool(reply.strip())
            except Exception as exc:  # the abort path must not stop at the first failure
                errors.append(f"DG: {exc}")
            if not responded:
                manual.append(_NOT_RESPONDING)
        arm = self._transports.get(Subsystem.ARM)
        if arm is not None:
            if self.calibration.arm.commissioned:
                command = self.calibration.arm.field_command(0.0)
                try:
                    _check_port(Subsystem.ARM, arm)
                    with self._lock:
                        arm.write(command)
                        sent.append(SentFrame(Subsystem.ARM, command, arm.read_until(), "SAFE STATE"))
                except Exception as exc:
                    errors.append(f"ARM: {exc}")
                    manual.append(_ARM_MANUAL_OFF)
            else:
                manual.append(_ARM_MANUAL_OFF)
        return SafeStateReport(tuple(sent), responded, tuple(manual), tuple(errors))


__all__ = [
    "ARMSS_FRAME", "ArmCalibration", "CoilCalibration", "CoilStep", "DERD_FRAME", "DSS_FRAME",
    "DegausserSettings", "DegausserStatus", "Frame", "MoveStep", "SafeStateReport", "SentFrame",
    "SerialTreatmentDriver", "StepKind", "THUMBWHEEL_MAX", "TreatmentAborted", "TreatmentAuthorization",
    "TreatmentCalibration", "TreatmentDenied", "TreatmentDriver", "TreatmentError", "TreatmentPlan",
    "TreatmentPlanRefused", "TreatmentResult", "TreatmentStep", "Wait", "WaitTimeout", "build_plan",
    "parse_arm_status", "parse_degausser_status", "treatment_actions_at",
]
