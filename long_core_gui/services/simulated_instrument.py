"""Display-only expansion of semantic actions into simulated physical phases."""

from dataclasses import replace
from math import isfinite
from time import monotonic
from typing import Callable

from ..domain import Action, ActionOpcode, Axis, DAQType, MoveTarget
from ..domain.travel import background_target_cm, check_target, daq_coordinate_cm, daq_target_cm
from ..domain.twin import (
    TRACK_POLL_INTERVAL, CoilState, Provenance, SquidAxisState, SquidState,
    StationKind, TrackSample, cm_to_steps, steps_to_cm,
)
from .twin_feed import InstrumentStateStore

_SIM = Provenance.SIMULATED
_STANDBY = {"AF": "Stand By", "ARM": "Stand By", "IRM": "Stand-By"}
# Section 5 of DIGITAL_TWIN_LABVIEW_EVIDENCE.md records conflicting units.
_COIL_UNITS = {"AF": "mT", "ARM": "G", "IRM": "Oe"}


class SimulatedInstrument:
    """Driven by one worker; wait(seconds) must be pausable and abortable."""

    def __init__(
        self, store: InstrumentStateStore, wait: Callable[[float], bool],
        simulation_speed: float = 10.0,
    ):
        if (type(simulation_speed) not in (int, float)
                or not isfinite(simulation_speed) or simulation_speed <= 0):
            raise ValueError("simulation_speed must be finite and positive")
        self.store = store
        self.geometry = store.snapshot().geometry
        self.speed = simulation_speed
        self.wait = wait
        self.position_cm = self.geometry.reference_cm
        self.track = TrackSample(
            monotonic(), position_steps=0, remaining_steps=0, poll_code="NORMAL", time_scale=self.speed,
        )
        axis = SquidAxisState(locked=True, range="1x range", filter="1 Hz", slew="Enable fast slew", flux_jumps=0)
        self.squid = SquidState(x=axis, y=axis, z=axis, provenance=_SIM)
        self._holding = False
        self._coils: dict[str, CoilState] = {}
        self._tray_loaded = False
        # The simulated tray stays where the previous simulated run, homing or
        # click-to-move left it, and keeps its home reference.
        previous = store.snapshot().simulated_track
        if previous.source == "run-sim" and previous.last is not None and previous.last.position_steps is not None:
            steps = previous.last.position_steps
            self.position_cm = steps_to_cm(steps, self.geometry)
            self.track = replace(self.track, position_steps=steps, homed=previous.last.homed)

    def begin(self) -> None:
        self._publish_track(reset=True)
        self._set_squid()
        for kind, status in _STANDBY.items():
            self._coil(kind, status, None, 0)

    def phase(self, action_name: str, program_state: str, **detail) -> None:
        self.store.publish_queue(action_name=action_name, program_state=program_state, **detail)

    def _publish_track(self, *, reset: bool = False, **changes) -> None:
        self.track = replace(self.track, t=monotonic(), **changes)
        self.store.publish_track_sample(self.track, _SIM, source="run-sim", reset=reset)

    def hold_motion(self) -> None:
        if self.track.moving and not self._holding:
            self._holding = True
            self.store.publish_track_sample(
                replace(self.track, t=monotonic(), moving=False, direction=0), _SIM, source="run-sim",
            )

    def resume_motion(self) -> None:
        if self._holding:
            self._holding = False
            self._publish_track()

    def finish(self) -> None:
        if self._tray_loaded:
            self._tray_loaded = False
            self.store.publish_tray((), None)
        if self.track.moving:
            self._publish_track(
                event="stopped", moving=False, direction=0, target_steps=None, remaining_steps=0,
                poll_code="NORMAL",
            )
        if self.squid.status == "DAQ On":
            self._set_squid(status="Stand By")
        for kind, coil in self._coils.items():
            if coil.status in {"Ramp Up", "Tracking", "Ramp Down", "Axial ON", "Trans. ON", "Firing"}:
                self._coil(kind, _STANDBY[kind], coil.axis, 0)

    def _move(self, target_cm: float, velocity: float, *, home: bool = False, what: str = "Move") -> bool:
        geometry = self.geometry
        # Refuse, never clamp: a target beyond a limit switch means the setup
        # (stations, holders, Track Length) is wrong, and the run must say so.
        check_target(geometry, target_cm, what)
        start = self.position_cm
        start_steps = cm_to_steps(start, geometry)
        target_steps = cm_to_steps(target_cm, geometry)
        delta = target_steps - start_steps
        if delta:
            max_speed = round(velocity * geometry.steps_per_cm)
            self._publish_track(
                moving=True, direction=1 if delta > 0 else -1, target_steps=target_steps,
                remaining_steps=abs(delta), poll_code="INDEXING", max_speed_steps_s=max_speed,
                event="monitor",
            )
            duration = abs(target_cm - start) / velocity / self.speed
            tick = min(TRACK_POLL_INTERVAL, duration / 2)
            elapsed = 0.0
            while elapsed < duration:
                interval = min(tick, duration - elapsed)
                if not self.wait(interval):
                    return False
                elapsed += interval
                fraction = elapsed / duration
                self.position_cm = start + (target_cm - start) * fraction
                position = cm_to_steps(self.position_cm, geometry)
                if elapsed < duration:
                    self._publish_track(position_steps=position, remaining_steps=abs(target_steps - position))
        self.position_cm = target_cm
        self._publish_track(
            position_steps=target_steps, remaining_steps=0, target_steps=target_steps,
            moving=False, direction=0, homed=home or self.track.homed,
            poll_code="MOVE_COMPLETE", event="home" if home else "monitor",
        )
        return True

    def _move_done(self, target: float, velocity: float, *, home: bool = False, what: str = "Move") -> bool:
        if not self._move(target, velocity, home=home, what=what):
            return False
        self.phase("MOVE DONE?", "Motion Stopped")
        return self.wait(0.09 / self.speed)

    def _station(self, kind: StationKind) -> float:
        return self.geometry.station(kind).position_cm

    @staticmethod
    def _arm_follows(degauss: Action | None, arm: Action | None) -> bool:
        return (degauss is not None and degauss.opcode is ActionOpcode.DG
                and arm is not None and arm.opcode is ActionOpcode.ARM
                and degauss.sample_id == arm.sample_id)

    def execute(
        self, action: Action, next_action: Action | None = None, *, previous_action: Action | None = None,
    ) -> bool:
        """Expand the non-DAQ portion of an action before the worker resumes."""
        if action.opcode is ActionOpcode.MOVE:
            return self._execute_move(action, next_action)
        if action.opcode is ActionOpcode.DG:
            bias = next_action if self._arm_follows(action, next_action) else None
            return self._degauss(action.axis, action.value, bias)
        if action.opcode is ActionOpcode.ARM:
            if self._arm_follows(previous_action, action):
                self.phase("ARM OFF", "ARM OFF")
                return True
            # A standalone recipe gives the DC bias amplitude only.
            af_axis = Axis.X if action.axis is Axis.TRANSVERSE else Axis.Z
            return self._degauss(af_axis, None, action)
        if action.opcode is ActionOpcode.IRM:
            return self._irm(action.value)
        if action.opcode is ActionOpcode.SAVE and self._tray_loaded:
            self.store.publish_tray(active_holder=None)
        labels = {
            ActionOpcode.FURNACE: ("FURNANCE", "Furnace"),
            ActionOpcode.PAUSE: ("Pause", "Pause"),
            ActionOpcode.SAVE: ("SAVE DATA", "Saving Data"),
            ActionOpcode.DONE: ("DONE", "Done"),
        }
        self.phase(*labels[action.opcode])
        return True

    def _execute_move(self, action: Action, next_action: Action | None) -> bool:
        geometry = self.geometry
        target = action.move_target
        parameters = action.parameters
        velocity = parameters.get("velocity_cm_s")
        if "tray" in parameters and target is MoveTarget.LOAD:
            self._tray_loaded = True
            self.store.publish_tray(parameters["tray"], None)
        if target is MoveTarget.HOME:
            self.phase("MOVE TO HOME", "Looking for Home Switch")
            return self._move_done(geometry.reference_cm, velocity or geometry.load_unload_velocity_cm_s, home=True,
                                   what="Home")
        if "reference_cm" in parameters:
            # Click-to-move or a tray holder: the tray reference goes to a fixed track position.
            holder = parameters.get("holder")
            if holder is not None and self._tray_loaded:
                self.store.publish_tray(active_holder=holder)
            # LabVIEW's status text; the twin shows the holder from active_holder.
            self.phase("MOVE TO POS x", "Moving to next sample position")
            default = geometry.sensor_velocity_cm_s if target is MoveTarget.MEASURE else geometry.load_unload_velocity_cm_s
            what = f"Holder {holder} at the SQUID" if holder is not None else (action.purpose or "Move")
            return self._move_done(float(parameters["reference_cm"]), velocity or default, what=what)
        if target is MoveTarget.MEASURE:
            self.phase("MOVE TO POS x", "Moving to next sample position")
            sensor = StationKind.MS if next_action and next_action.opcode is ActionOpcode.MS_DAQ else StationKind.SQUID
            return self._move_done(self._station(sensor), velocity or geometry.sensor_velocity_cm_s)
        self.phase("MOVE TO UNLOAD" if target is MoveTarget.UNLOAD else "MOVE TO POS x",
                   "Moving to the Load/Unload position")
        return self._move_done(self._station(StationKind.LOAD_UNLOAD), velocity or geometry.load_unload_velocity_cm_s)

    def _set_squid(self, **changes) -> None:
        self.squid = replace(self.squid, t=monotonic(), **changes)
        self.store.publish_squid(self.squid)

    def daq_position(
        self, action: Action, position_mm: float | None, index: int, total: int,
    ) -> bool:
        geometry = self.geometry
        squid = action.opcode is ActionOpcode.SQUID_DAQ
        daq_type = action.daq_type
        coordinate = None
        target = daq_target_cm(geometry, squid, daq_type, position_mm, index, total)
        if daq_type is DAQType.BACKGROUND:
            velocity = geometry.background_velocity_cm_s
            role = "Bkgnd #1" if squid else "Zero MS"
            program = "SQUID Background #1" if squid else "MS Zero"
        else:
            role = daq_type.value
            program = f"{'SQUID' if squid else 'MS'} {role}"
            coordinate = daq_coordinate_cm(geometry, daq_type, position_mm, index, total)
            velocity = geometry.sensor_velocity_cm_s
        detail = dict(daq_type=role, daq_index=index, daq_total=total)
        if self.track.position_steps != cm_to_steps(target, geometry):
            if squid and self.squid.status == "DAQ On":
                self._set_squid(status="Stand By")
            self.phase("MOVE TO POS x", "Moving to next sample position", **detail)
            label = f"{action.sample_id or ''} {role.lower()}".strip()
            if not self._move_done(target, velocity, what=label):
                return False
        self.phase(action.opcode.value, program, **detail)
        if squid:
            self._set_squid(status="DAQ On", position_cm=coordinate)
        return True

    def daq_point(self, action: Action, point: dict | None, index: int, total: int) -> bool:
        """Move for one contract DAQ point (or a background station) and wait Delay after move."""
        geometry = self.geometry
        parameters = action.parameters
        daq_type = action.daq_type
        coordinate = None
        if daq_type is DAQType.BACKGROUND:
            background = int(parameters.get("background_index", 1))
            target = background_target_cm(geometry, background)
            velocity = geometry.background_velocity_cm_s
            role = f"Bkgnd #{background}"
            program = f"SQUID Background #{background}"
            what = f"{action.sample_id or 'tray'} background #{background}"
        else:
            target = float(point["reference_cm"])
            coordinate = float(point["position_cm"])
            velocity = geometry.sensor_velocity_cm_s
            role = daq_type.value
            program = f"SQUID {role}"
            holder = point.get("holder")
            if holder is not None and self._tray_loaded:
                self.store.publish_tray(active_holder=holder)
            what = f"Holder {holder} at the SQUID" if holder is not None else f"{action.sample_id or 'tray'} {role.lower()} at {coordinate:g} cm"
        detail = dict(daq_type=role, daq_index=index, daq_total=total)
        if self.track.position_steps != cm_to_steps(target, geometry):
            if self.squid.status == "DAQ On":
                self._set_squid(status="Stand By")
            self.phase("MOVE TO POS x", "Moving to next sample position", **detail)
            if not self._move(target, velocity, what=what):
                return False
            # Long Core Engine page 26: MOVE DONE? then Delay after move (sec) x 1000 ms.
            self.phase("MOVE DONE?", "Motion Stopped", **detail)
            delay = float(parameters.get("delay_after_move_s", geometry.delay_after_move_s) or 0.0)
            if not self.wait(delay / self.speed):
                return False
        self.phase(action.opcode.value, program, **detail)
        self._set_squid(status="DAQ On", position_cm=coordinate)
        return True

    def daq_reading(self, action: Action, record: dict) -> None:
        if action.opcode is ActionOpcode.SQUID_DAQ:
            self._set_squid(
                x=replace(self.squid.x, value=record["x"]),
                y=replace(self.squid.y, value=record["y"]),
                z=replace(self.squid.z, value=record["z"]),
            )

    def daq_done(self, action: Action) -> None:
        if action.opcode is ActionOpcode.SQUID_DAQ:
            self._set_squid(status="Stand By")

    def _coil(self, kind: str, status: str, axis: str | None, amplitude: float | None) -> None:
        coil = CoilState(kind, status, axis, amplitude, _COIL_UNITS[kind], False, _SIM, monotonic())
        self._coils[kind] = coil
        self.store.publish_coil(coil)

    def _stage(self, stage: int) -> bool:
        self.phase(f"MOVE TO STAGE {stage}", f"Moving to Stage #{stage}")
        kind = StationKind.DEGAUSS_STAGE_1 if stage == 1 else StationKind.DEGAUSS_STAGE_2
        return self._move_done(self._station(kind), self.geometry.degauss_velocity_cm_s)

    def _degauss(self, axis: Axis | None, amplitude: float | None, bias: Action | None = None) -> bool:
        axes = {Axis.XYZ: ("X", "Y", "Z"), Axis.XY: ("X", "Y")}.get(axis, ((axis or Axis.Z).value,))
        stage = 2 if axis is Axis.XY else 1
        for index, coil_axis in enumerate(axes, start=1):
            # Bias on the final AF pass is inferred from the LabVIEW treatment
            # sequence (DIGITAL_TWIN_LABVIEW_EVIDENCE.md, section 3).
            arm = bias if index == len(axes) else None
            if not self._stage(stage):
                return False
            self.phase("DG SET AXIS", "Setup Degausser", axis=coil_axis)
            self._coil("AF", "Stand By", coil_axis, 0)
            if not self.wait(0.09 / self.speed):
                return False
            bias_axis = (arm.axis or Axis.AXIAL) if arm is not None else None
            if arm is not None and not self._arm_on(bias_axis, arm.value):
                return False
            self.phase("DG RAMP UP", "Degausser ramping up to", axis=coil_axis)
            self._coil("AF", "Ramp Up", coil_axis, amplitude)
            if not self.wait(0.75 / self.speed):
                return False
            self.phase("DG TRACKING?", "Waiting On Tracking State @")
            self._coil("AF", "Tracking", coil_axis, amplitude)
            stage = 3 - stage
            other = StationKind.DEGAUSS_STAGE_1 if stage == 1 else StationKind.DEGAUSS_STAGE_2
            if not self._move(self._station(other), self.geometry.degauss_velocity_cm_s):
                return False
            self.phase("DG RAMP DOWN", "Degausser ramping down")
            self._coil("AF", "Ramp Down", coil_axis, amplitude)
            if not self.wait(0.75 / self.speed):
                return False
            self.phase("DG ZERO?", "Waiting On Zero State")
            self._coil("AF", "Zero", coil_axis, 0)
            if not self.wait(0.09 / self.speed):
                return False
            if bias_axis is not None:
                self.phase("ARM OFF", "ARM OFF", axis=bias_axis.value)
                self._coil("ARM", "Stand By", bias_axis.value, 0)
        return True

    def _arm_on(self, axis: Axis, amplitude: float | None) -> bool:
        self.phase("ARM SET AXIS", "Setup ARM", axis=axis.value)
        self._coil("ARM", "Stand By", axis.value, 0)
        if not self.wait(0.09 / self.speed):
            return False
        self.phase("ARM ON", "ARM ON")
        self._coil("ARM", "Trans. ON" if axis is Axis.TRANSVERSE else "Axial ON", axis.value, amplitude)
        return True

    def _irm(self, amplitude: float | None) -> bool:
        self.phase("MOVE TO POS x", "Moving to IRM position")
        if not self._move_done(self._station(StationKind.IRM_STAGE), self.geometry.load_unload_velocity_cm_s):
            return False
        self.phase("IRM SET AMP", "Setup IRM")
        self._coil("IRM", "Stand-By", None, amplitude)
        if not self.wait(0.09 / self.speed):
            return False
        self.phase("IRM TRIGGER", "Trigger IRM")
        self._coil("IRM", "Firing", None, amplitude)
        self.phase("IRM DONE?", "Waiting for IRM to fire")
        if not self.wait(0.75 / self.speed):
            return False
        self._coil("IRM", "Done", None, amplitude)
        return True
