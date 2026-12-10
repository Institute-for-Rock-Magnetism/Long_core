"""Deterministic translation from queue plans to semantic instrument actions."""

from __future__ import annotations

from dataclasses import dataclass, field
from math import isfinite
from types import MappingProxyType
from typing import Any, ClassVar, Mapping

from .models import (
    ActionOpcode,
    Axis,
    DAQType,
    DomainValidationError,
    HomingPolicy,
    MeasurementMode,
    MeasurementType,
    MoveTarget,
    QueuePlan,
    QueueStep,
    TreatmentOrder,
    TreatmentType,
    _check_unknown,
    _enum_value,
)
from .measurement import SUBJECT_SAMPLE, SUBJECT_TRAY, MeasurementSettings, scan_positions
from .tray import is_tray_run, validate_tray
from .twin import StationKind, TrackGeometry


@dataclass(frozen=True)
class Action:
    opcode: ActionOpcode
    sample_id: str | None = None
    purpose: str | None = None
    axis: Axis | None = None
    daq_type: DAQType | None = None
    move_target: MoveTarget | None = None
    value: float | None = None
    parameters: Mapping[str, Any] = field(default_factory=dict)

    _FIELDS: ClassVar[set[str]] = {
        "opcode",
        "sample_id",
        "purpose",
        "axis",
        "daq_type",
        "move_target",
        "value",
        "parameters",
    }

    def __post_init__(self) -> None:
        errors: dict[str, str] = {}
        if not isinstance(self.opcode, ActionOpcode):
            errors["opcode"] = "must be ActionOpcode"
        for name in ("sample_id", "purpose"):
            value = getattr(self, name)
            if value is not None and not isinstance(value, str):
                errors[name] = "must be text or null"
        if self.axis is not None and not isinstance(self.axis, Axis):
            errors["axis"] = "must be Axis or null"
        if self.daq_type is not None and not isinstance(self.daq_type, DAQType):
            errors["daq_type"] = "must be DAQType or null"
        if self.move_target is not None and not isinstance(self.move_target, MoveTarget):
            errors["move_target"] = "must be MoveTarget or null"
        if self.value is not None and (
            isinstance(self.value, bool)
            or not isinstance(self.value, (int, float))
            or not isfinite(self.value)
        ):
            errors["value"] = "must be a finite number or null"
        if not isinstance(self.parameters, Mapping):
            errors["parameters"] = "must be a mapping"
        if self.opcode is ActionOpcode.MOVE and self.move_target is None:
            errors["move_target"] = "is required for MOVE"
        if self.opcode in (ActionOpcode.SQUID_DAQ, ActionOpcode.MS_DAQ):
            if self.daq_type is None:
                errors["daq_type"] = "is required for a DAQ action"
        elif self.daq_type is not None:
            errors["daq_type"] = "is only valid for a DAQ action"
        if errors:
            raise DomainValidationError(errors)
        object.__setattr__(self, "parameters", MappingProxyType(dict(self.parameters)))

    def to_dict(self) -> dict[str, Any]:
        return {
            "opcode": self.opcode.value,
            "sample_id": self.sample_id,
            "purpose": self.purpose,
            "axis": self.axis.value if self.axis else None,
            "daq_type": self.daq_type.value if self.daq_type else None,
            "move_target": self.move_target.value if self.move_target else None,
            "value": self.value,
            "parameters": dict(self.parameters),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Action":
        _check_unknown(data, cls._FIELDS)
        if "opcode" not in data:
            raise DomainValidationError({"opcode": "is required"})
        return cls(
            opcode=_enum_value(ActionOpcode, data["opcode"], "opcode"),
            sample_id=data.get("sample_id"),
            purpose=data.get("purpose"),
            axis=(
                _enum_value(Axis, data["axis"], "axis")
                if data.get("axis") is not None
                else None
            ),
            daq_type=(
                _enum_value(DAQType, data["daq_type"], "daq_type")
                if data.get("daq_type") is not None
                else None
            ),
            move_target=(
                _enum_value(MoveTarget, data["move_target"], "move_target")
                if data.get("move_target") is not None
                else None
            ),
            value=data.get("value"),
            parameters=data.get("parameters", {}),
        )


class ActionBuilder:
    """Build an auditable semantic action list without hardware assumptions.

    U-channel (Continuous) steps and Discrete steps without a holder build one
    queue line each: Load, treatment and measurement in the step's order, Save,
    Unload.

    A plan with any holder set is a tray run (``build_tray``): every step must
    be a Discrete step in its own holder (see ``validate_tray``). The tray is
    loaded once and is one LabVIEW queue line: SQUID Bkgnd #1, then for each
    holder in holder order the tray reference moves so the holder centre is
    under the SQUID (MOVE Measure with ``holder`` and ``reference_cm``) and the
    SQUID averages ``# DAQs`` readings there, the step is saved, then Bkgnd #2;
    the tray is unloaded once at the end. The shared treatment runs once for
    the whole tray, before the first background or after Bkgnd #2, because
    the tray passes through the coil as one piece.

    Every measurement is bracketed by Bkgnd #1 and Bkgnd #2 so the drift
    correction (Long Core Dift Correction.vi) can use both. DAQ actions carry
    their positions as ``points`` (see ``domain/measurement.py``, the action
    contract); discrete runs skip leader and trailer
    (``Ignore Leader/Trailer (T)`` in Build Measurement Array.vi).
    """

    def build(
        self, plan: QueuePlan, geometry: TrackGeometry | None = None,
        settings: MeasurementSettings | None = None,
    ) -> tuple[Action, ...]:
        if not isinstance(plan, QueuePlan):
            raise DomainValidationError({"plan": "must be QueuePlan"})
        self._refuse_susceptibility(plan.steps)
        settings = settings or MeasurementSettings()
        if is_tray_run(plan.steps):
            return self.build_tray(plan, geometry, settings)
        geometry = geometry or TrackGeometry()
        actions: list[Action] = []
        # LabVIEW Build Action Array.vi: "Yes - Every Run" sits outside the
        # queue For loop (home once per execution) and "Yes - Every Que"
        # inside it (home before every queue line); operator decision
        # 2026-12-08, docs/LABVIEW_ACTION_SEQUENCE.md (branch 3f761c2).
        if plan.homing is HomingPolicy.EVERY_RUN:
            actions.append(self._move(MoveTarget.HOME, None, "run home"))
        for run_number, step in enumerate(plan.steps, start=1):
            if plan.homing is HomingPolicy.EVERY_QUEUE:
                actions.append(
                    self._move(MoveTarget.HOME, step.sample.sample_id, "queue line home")
                )
            actions.append(self._move(MoveTarget.LOAD, step.sample.sample_id, "load"))
            measurement = self._measurement(step, geometry, settings, f"line {run_number}")
            if step.treatment_order is TreatmentOrder.BEFORE_MEASUREMENT:
                actions.extend(self._treatment(step))
                actions.extend(measurement)
            else:
                actions.extend(measurement)
                actions.extend(self._treatment(step))
            actions.append(self._save(step, run_number))
            actions.append(
                self._move(MoveTarget.UNLOAD, step.sample.sample_id, "unload")
            )
        actions.append(Action(ActionOpcode.DONE, purpose="queue complete"))
        return tuple(actions)

    def build_tray(
        self, plan: QueuePlan, geometry: TrackGeometry | None = None,
        settings: MeasurementSettings | None = None,
    ) -> tuple[Action, ...]:
        """Build a tray run; see the class docstring for the order."""
        if not isinstance(plan, QueuePlan):
            raise DomainValidationError({"plan": "must be QueuePlan"})
        self._refuse_susceptibility(plan.steps)
        geometry = geometry or TrackGeometry()
        settings = settings or MeasurementSettings()
        steps = validate_tray(plan.steps, geometry)
        contents = [[step.holder, step.sample.sample_id] for step in steps]
        actions: list[Action] = []
        # One tray is one LabVIEW queue line (one load, one treatment), so
        # both homing policies home once, before it.
        if plan.homing is HomingPolicy.EVERY_QUEUE:
            actions.append(self._move(MoveTarget.HOME, None, "queue home"))
        elif plan.homing is HomingPolicy.EVERY_RUN:
            actions.append(self._move(MoveTarget.HOME, None, "run home"))
        actions.append(Action(
            ActionOpcode.MOVE, purpose="load tray", move_target=MoveTarget.LOAD,
            parameters={"tray": contents},
        ))
        shared = steps[0]
        before = shared.treatment_order is TreatmentOrder.BEFORE_MEASUREMENT
        tray_treatment = self._treatment(shared, tray=contents)
        if before:
            actions.extend(tray_treatment)
        measured = [step for step in steps if step.measurement_type is not MeasurementType.NONE]
        common = self._daq_common(shared, settings, "tray", subject=SUBJECT_SAMPLE, geometry=geometry)
        common["sample_metadata"] = None
        if measured:
            actions.append(self._background(None, common, 1))
        for run_number, step in enumerate(steps, start=1):
            actions.extend(self._holder_measurement(step, geometry, settings))
            actions.append(self._save(step, run_number, holder=step.holder))
        if measured:
            actions.append(self._background(None, common, 2))
        if not before:
            actions.extend(tray_treatment)
        actions.append(Action(
            ActionOpcode.MOVE, purpose="unload tray", move_target=MoveTarget.UNLOAD,
            parameters={"tray": contents},
        ))
        actions.append(Action(ActionOpcode.DONE, purpose="queue complete"))
        return tuple(actions)

    def build_tray_scan(
        self, geometry: TrackGeometry, settings: MeasurementSettings, tray_name: str,
        homing: HomingPolicy = HomingPolicy.EVERY_RUN,
    ) -> tuple[Action, ...]:
        """An empty-tray scan in LabVIEW Tray mode (Tray Information.vi).

        A continuous (u-channel) tray is scanned like a core whose length is
        the tray's full length, with the track's leader and trailer and Sample
        interval; a discrete tray is read at every holder centre. Bkgnd #1 and
        #2 bracket the scan so it can be drift corrected. The result is stored
        for ``tray_name`` (Update Tray Data.vi) and later subtracted from
        sample runs on the same tray when Tray Corrected is on.
        """
        if not isinstance(tray_name, str) or not tray_name.strip():
            raise DomainValidationError({"tray_name": "is required"})
        discrete = geometry.tray_kind == "discrete"
        mode = MeasurementMode.DISCRETE if discrete else MeasurementMode.CONTINUOUS
        common = {
            "subject": SUBJECT_TRAY, "measurement_mode": mode.value, "mode": mode.value,
            "measurement_id": "tray scan", "tray_name": tray_name, "sample_metadata": None,
            "daqs_to_average": settings.daqs_to_average,
            "delay_after_move_s": geometry.delay_after_move_s,
        }
        actions: list[Action] = []
        if homing is not HomingPolicy.NEVER:
            actions.append(self._move(MoveTarget.HOME, None, "run home"))
        actions.append(Action(
            ActionOpcode.MOVE, purpose="load empty tray", move_target=MoveTarget.LOAD,
            parameters={"tray": [], "tray_name": tray_name},
        ))
        actions.append(self._background(None, common, 1))
        if discrete:
            points = [self._point(geometry, geometry.holder_center_cm(holder), holder)
                      for holder in range(1, geometry.holder_count + 1)]
            actions.append(self._daq(None, DAQType.SAMPLE, common, points))
        else:
            core_length = geometry.full_tray_length_cm
            for daq_type, points in self._scan_points(geometry, core_length):
                actions.append(self._daq(None, daq_type, {**common, "core_length_cm": core_length}, points))
        actions.append(self._background(None, common, 2))
        actions.append(Action(
            ActionOpcode.SAVE, purpose="save tray scan",
            parameters={"run_number": 1, "subject": SUBJECT_TRAY, "tray_name": tray_name,
                        "measurement_type": MeasurementType.MAGNETIC_MOMENT.value,
                        "treatment_type": TreatmentType.NONE.value,
                        "treatment_order": TreatmentOrder.AFTER_MEASUREMENT.value},
        ))
        actions.append(Action(
            ActionOpcode.MOVE, purpose="unload empty tray", move_target=MoveTarget.UNLOAD,
            parameters={"tray": [], "tray_name": tray_name},
        ))
        actions.append(Action(ActionOpcode.DONE, purpose="tray scan complete"))
        return tuple(actions)

    @staticmethod
    def _refuse_susceptibility(steps) -> None:
        names = [step.sample.sample_id for step in steps
                 if step.measurement_type is MeasurementType.MAGNETIC_SUSCEPTIBILITY]
        if names:
            raise DomainValidationError({"measurement_type": (
                f"this instrument has no magnetic susceptibility meter; measure {', '.join(names)} "
                "with Magnetic Moment or None"
            )})

    def _holder_measurement(
        self, step: QueueStep, geometry: TrackGeometry, settings: MeasurementSettings,
    ) -> list[Action]:
        sample_id = step.sample.sample_id
        holder = step.holder
        point = self._point(geometry, geometry.holder_center_cm(holder), holder)
        actions = [Action(
            ActionOpcode.MOVE, sample_id=sample_id, purpose=f"holder {holder} to SQUID",
            move_target=MoveTarget.MEASURE,
            parameters={"holder": holder, "reference_cm": point["reference_cm"],
                        "position_mm": round(point["position_cm"] * 10.0, 6)},
        )]
        if step.measurement_type is MeasurementType.NONE:
            return actions
        common = self._daq_common(step, settings, "tray", subject=SUBJECT_SAMPLE, geometry=geometry)
        common["holder"] = holder
        actions.append(self._daq(sample_id, DAQType.SAMPLE, common, [point]))
        return actions

    @staticmethod
    def _save(step: QueueStep, run_number: int, holder: int | None = None) -> Action:
        parameters = {
            "run_number": run_number,
            "measurement_type": step.measurement_type.value,
            "treatment_type": step.treatment_type.value,
            "treatment_order": step.treatment_order.value,
        }
        if holder is not None:
            parameters["holder"] = holder
        return Action(ActionOpcode.SAVE, sample_id=step.sample.sample_id, purpose="save run", parameters=parameters)

    @staticmethod
    def _move(target: MoveTarget, sample_id: str | None, purpose: str) -> Action:
        return Action(
            ActionOpcode.MOVE,
            sample_id=sample_id,
            purpose=purpose,
            move_target=target,
        )

    def _measurement(
        self, step: QueueStep, geometry: TrackGeometry, settings: MeasurementSettings, measurement_id: str,
    ) -> list[Action]:
        """Bkgnd #1, the leader/sample/trailer (or holder) positions, Bkgnd #2.

        LabVIEW Build Measurement Array.vi (docs/LABVIEW_ACTION_SEQUENCE.md,
        "Magnetic moment"): MOVE TO Bkgnd #1, SQUID DAQ Bkgnd #1, then for
        each position MOVE / MOVE DONE? (Delay after move) / SQUID DAQ, then
        MOVE TO Bkgnd #2, SQUID DAQ Bkgnd #2. Continuous positions come from
        ``scan_positions`` (-leader to core length + trailer every Sample
        interval). A discrete sample off the tray sits in holder 1, as in
        the IRM database's single-sample discrete runs (holder 1 at 5 cm);
        discrete runs skip leader and trailer (``Ignore Leader/Trailer``).
        """
        if step.measurement_type is MeasurementType.NONE:
            return []
        sample_id = step.sample.sample_id
        common = self._daq_common(step, settings, measurement_id, subject=SUBJECT_SAMPLE, geometry=geometry)
        actions = [self._background(sample_id, common, 1)]
        if step.measurement_mode is MeasurementMode.CONTINUOUS:
            length = step.sample.length_cm
            source = "specimen"
            if length is None or length <= 0:
                length, source = geometry.sample_length_cm, "track default"
            common.update(core_length_cm=length, core_length_from=source)
            for daq_type, points in self._scan_points(geometry, length):
                actions.append(self._daq(sample_id, daq_type, common, points))
        else:
            common["holder"] = 1
            point = self._point(geometry, geometry.holder_center_cm(1), 1)
            actions.append(self._daq(sample_id, DAQType.SAMPLE, common, [point]))
        actions.append(self._background(sample_id, common, 2))
        return actions

    @staticmethod
    def _point(geometry: TrackGeometry, position_cm: float, holder: int | None = None) -> dict[str, Any]:
        """A position on the tray (tray frame, cm) and the tray reference that puts it under the SQUID."""
        squid = geometry.station(StationKind.SQUID).position_cm
        return {
            "position_cm": round(position_cm, 6),
            "reference_cm": round(squid - geometry.away_sign * position_cm, 6),
            "holder": holder,
        }

    def _scan_points(self, geometry: TrackGeometry, core_length_cm: float):
        points = scan_positions(
            core_length_cm, geometry.leader_length_cm, geometry.trailer_length_cm, geometry.sample_interval_cm,
        )
        for daq_type in (DAQType.LEADER, DAQType.SAMPLE, DAQType.TRAILER):
            chosen = [self._point(geometry, p.position_cm) for p in points if p.role is daq_type]
            if chosen:
                yield daq_type, chosen

    @staticmethod
    def _daq_common(
        step: QueueStep, settings: MeasurementSettings, measurement_id: str, *, subject: str,
        geometry: TrackGeometry,
    ) -> dict[str, Any]:
        mode = step.measurement_mode or MeasurementMode.DISCRETE
        return {
            "subject": subject, "measurement_mode": mode.value, "mode": mode.value,
            "measurement_id": measurement_id, "sample_metadata": step.sample.to_dict(),
            "daqs_to_average": settings.daqs_to_average,
            "delay_after_move_s": geometry.delay_after_move_s,
        }

    @staticmethod
    def _daq(sample_id: str | None, daq_type: DAQType, common: Mapping[str, Any], points) -> Action:
        return Action(
            ActionOpcode.SQUID_DAQ, sample_id=sample_id, purpose=f"SQUID {daq_type.value.lower()}",
            axis=Axis.XYZ, daq_type=daq_type, parameters={**common, "points": list(points)},
        )

    @staticmethod
    def _background(sample_id: str | None, common: Mapping[str, Any], index: int) -> Action:
        parameters = {key: value for key, value in common.items() if key not in ("points", "holder")}
        parameters["background_index"] = index
        return Action(
            ActionOpcode.SQUID_DAQ, sample_id=sample_id, purpose=f"SQUID background #{index}",
            axis=Axis.XYZ, daq_type=DAQType.BACKGROUND, parameters=parameters,
        )

    @staticmethod
    def _treatment(step: QueueStep, tray: list | None = None) -> list[Action]:
        """Treatment actions for one step, or for the whole tray when ``tray`` lists its holders."""
        treatment = step.treatment_type
        sample_id = None if tray is not None else step.sample.sample_id
        extra = {} if tray is None else {"tray": tray}
        value = step.treatment_value
        if treatment is TreatmentType.NONE:
            return []
        if treatment in (TreatmentType.PAUSE, TreatmentType.IRM):
            # LabVIEW User's Pause.vi waits for the operator's RESUME and
            # records the offline treatment and a comment. IRM is applied
            # offline on this instrument (operator decision 2026-12-10).
            offline = "IRM" if treatment is TreatmentType.IRM else "Pause"
            return [
                Action(
                    ActionOpcode.PAUSE,
                    sample_id=sample_id,
                    purpose="offline IRM" if offline == "IRM" else "operator pause",
                    value=step.pause_seconds,
                    parameters={"seconds": step.pause_seconds, "offline": offline,
                                "treatment_type": treatment.value, "treatment_value": value, **extra},
                )
            ]
        specs: dict[TreatmentType, tuple[tuple[ActionOpcode, Axis | None], ...]] = {
            TreatmentType.DEGAUSS_XYZ: ((ActionOpcode.DG, Axis.XYZ),),
            TreatmentType.DEGAUSS_XY: ((ActionOpcode.DG, Axis.XY),),
            TreatmentType.DEGAUSS_Z: ((ActionOpcode.DG, Axis.Z),),
            TreatmentType.DEGAUSS_ARM_AXIAL: (
                (ActionOpcode.DG, Axis.XYZ),
                (ActionOpcode.ARM, Axis.AXIAL),
            ),
            TreatmentType.DEGAUSS_ARM_TRANSVERSE: (
                (ActionOpcode.DG, Axis.XYZ),
                (ActionOpcode.ARM, Axis.TRANSVERSE),
            ),
            TreatmentType.ARM_AXIAL: ((ActionOpcode.ARM, Axis.AXIAL),),
            TreatmentType.ARM_TRANSVERSE: ((ActionOpcode.ARM, Axis.TRANSVERSE),),
            TreatmentType.FURNACE: ((ActionOpcode.FURNACE, None),),
        }
        return [
            Action(
                opcode,
                sample_id=sample_id,
                purpose=treatment.value,
                axis=axis,
                value=value,
                parameters={"treatment_type": treatment.value, **extra},
            )
            for opcode, axis in specs[treatment]
        ]
