"""Where each action sends the tray reference, and refusal of targets beyond the limit switches.

The simulated instrument and the pre-run check use the same targets, so a run
that would drive the tray past a limit switch is refused before it starts
with a plain message, instead of being clamped at the end of the track.
"""

from __future__ import annotations

from typing import Iterable

from .actions import Action
from .models import ActionOpcode, DAQType, DomainValidationError, MoveTarget
from .twin import StationKind, TrackGeometry


class TravelError(ValueError):
    """A target lies outside the calibrated travel between the limit switches."""


_EXTENT_TYPES = (DAQType.LEADER, DAQType.SAMPLE, DAQType.TRAILER)


def daq_coordinate_cm(
    geometry: TrackGeometry, daq_type: DAQType, position_mm: float | None, index: int, total: int,
) -> float:
    """Position on the tray (cm from the tray reference) for one DAQ reading."""
    if position_mm is not None:
        return position_mm / 10.0
    start, end = geometry.tray_extents_cm[_EXTENT_TYPES.index(daq_type)]
    return start + (end - start) * ((index - 0.5) / total)


def daq_target_cm(
    geometry: TrackGeometry, squid: bool, daq_type: DAQType, position_mm: float | None = None,
    index: int = 1, total: int = 1,
) -> float:
    """Track position of the tray reference for one DAQ reading."""
    if daq_type is DAQType.BACKGROUND:
        return geometry.station(StationKind.BACKGROUND_1).position_cm
    sensor = geometry.station(StationKind.SQUID if squid else StationKind.MS).position_cm
    return sensor - geometry.away_sign * daq_coordinate_cm(geometry, daq_type, position_mm, index, total)


def background_target_cm(geometry: TrackGeometry, index: int = 1) -> float:
    """Track position of the tray reference for SQUID Bkgnd #1 or #2 (Set Up Sample Handler Positions)."""
    kind = StationKind.BACKGROUND_2 if index == 2 else StationKind.BACKGROUND_1
    return geometry.station(kind).position_cm


def check_target(geometry: TrackGeometry, position_cm: float, what: str) -> float:
    problem = geometry.travel_problem(position_cm, what)
    if problem:
        raise TravelError(problem)
    return position_cm


def _move_targets(action: Action, next_action: Action | None, geometry: TrackGeometry):
    parameters = action.parameters
    target = action.move_target
    if target is MoveTarget.HOME:
        yield geometry.reference_cm, "Home"
    elif "reference_cm" in parameters:
        holder = parameters.get("holder")
        label = f"Holder {holder} at the SQUID" if holder is not None else (action.purpose or "Move")
        yield float(parameters["reference_cm"]), label
    elif target is MoveTarget.MEASURE:
        kind = StationKind.MS if next_action and next_action.opcode is ActionOpcode.MS_DAQ else StationKind.SQUID
        yield geometry.station(kind).position_cm, kind.value
    else:
        yield geometry.station(StationKind.LOAD_UNLOAD).position_cm, StationKind.LOAD_UNLOAD.value


def action_targets(actions: Iterable[Action], geometry: TrackGeometry):
    """(track position, label) for every place the run sends the tray reference."""
    actions = tuple(actions)
    for index, action in enumerate(actions):
        next_action = actions[index + 1] if index + 1 < len(actions) else None
        if action.opcode is ActionOpcode.MOVE:
            yield from _move_targets(action, next_action, geometry)
        elif action.opcode in (ActionOpcode.DG, ActionOpcode.ARM):
            for kind in (StationKind.DEGAUSS_STAGE_1, StationKind.DEGAUSS_STAGE_2):
                yield geometry.station(kind).position_cm, kind.value
        elif action.opcode is ActionOpcode.IRM:
            yield geometry.station(StationKind.IRM_STAGE).position_cm, StationKind.IRM_STAGE.value
        elif action.opcode in (ActionOpcode.SQUID_DAQ, ActionOpcode.MS_DAQ):
            squid = action.opcode is ActionOpcode.SQUID_DAQ
            daq_type = action.daq_type
            who = f"{action.sample_id} " if action.sample_id else ""
            parameters = action.parameters
            positions = parameters.get("positions_mm")
            if daq_type is DAQType.BACKGROUND:
                yield background_target_cm(geometry, parameters.get("background_index", 1)), f"{who}background"
            elif parameters.get("points"):
                for point in parameters["points"]:
                    yield float(point["reference_cm"]), f"{who}{daq_type.value.lower()} at {point['position_cm']:g} cm"
            elif positions:
                for position in positions:
                    yield daq_target_cm(geometry, squid, daq_type, position), f"{who}{daq_type.value.lower()} at {position:g} mm"
            else:
                # Both ends of the leader, sample or trailer extent.
                start, end = geometry.tray_extents_cm[_EXTENT_TYPES.index(daq_type)]
                sensor = geometry.station(StationKind.SQUID if squid else StationKind.MS).position_cm
                for coordinate in (start, end):
                    yield sensor - geometry.away_sign * coordinate, f"{who}{daq_type.value.lower()}"


def run_travel_problems(actions: Iterable[Action], geometry: TrackGeometry) -> tuple[str, ...]:
    problems = []
    for position, label in action_targets(actions, geometry):
        problem = geometry.travel_problem(position, label)
        if problem and problem not in problems:
            problems.append(problem)
    return tuple(problems)


def check_run_travel(actions: Iterable[Action], geometry: TrackGeometry) -> None:
    """Refuse a run with a target beyond a limit switch (DomainValidationError, plain message)."""
    problems = run_travel_problems(actions, geometry)
    if problems:
        raise DomainValidationError({"travel": list(problems)})
