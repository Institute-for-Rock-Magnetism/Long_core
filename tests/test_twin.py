"""Digital twin coordinates, state publication, and passive feed boundaries."""

import ast
from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError, replace
from pathlib import Path
from threading import Barrier

import pytest

from long_core_gui.domain.twin import (
    CoilState, InstrumentState, Provenance, QueueProgress, SquidAxisState,
    SquidState, StationKind, TrackGeometry, TrackSample, TrackState,
    calibrate_scale, cm_to_steps, derive_alarms, interpolate_track, steps_to_cm, track_readout,
)
from long_core_gui.infrastructure.config import ApplicationConfig, ConfigValidationError, TrackCommissioningLimits
from long_core_gui.infrastructure.probe import ProbeCapture, ProbeStepResult, squid_probe_state
from long_core_gui.services.twin_feed import InstrumentStateStore


@pytest.mark.parametrize(("side", "coordinate"), [("left", 14.0), ("right", 156.0)])
def test_geometry_round_trip_and_home_side(side, coordinate):
    geometry = TrackGeometry(home_side=side, home_offset_cm=1, tray_offset_cm=3)
    assert cm_to_steps(coordinate, geometry) == 10000
    assert steps_to_cm(10000, geometry) == coordinate
    assert cm_to_steps(geometry.reference_cm, geometry) == 0
    distances = [abs(geometry.reference_cm - station.position_cm) for station in geometry.stations]
    assert distances[1:] == sorted(distances[1:])
    assert not geometry.calibrated
    assert not any(station.calibrated for station in geometry.stations)
    assert all(getattr(geometry, name) * geometry.steps_per_cm <= TrackCommissioningLimits().max_speed
               for name in geometry.VELOCITIES)
    geometry = geometry.with_scale(calibrate_scale(-11000, 10)).with_station("SQUID", 83)
    assert geometry.steps_per_cm == 1100
    assert geometry.station(StationKind.SQUID).calibrated
    assert geometry.station(StationKind.SQUID).position_cm == 83
    assert TrackGeometry.from_dict(geometry.to_dict()) == geometry


@pytest.mark.parametrize("values", [
    {"track_length_cm": 0}, {"steps_per_cm": float("nan")}, {"home_side": "top"},
    {"home_switch_bit": 8}, {"calibrated": {"home_switch_bit"}}, {"leader_length_cm": 1000},
    {"sensor_velocity_cm_s": -1}, {"tray_offset_cm": float("inf")}, {"vp_sign": "+"},
])
def test_invalid_geometry(values):
    with pytest.raises(ValueError):
        TrackGeometry(**values)


def test_config_twin_defaults_and_persistence():
    defaults = ApplicationConfig()
    legacy = defaults.to_dict()
    del legacy["track_geometry"]["vp_sign"]
    assert ApplicationConfig.from_dict(legacy).track_geometry.vp_sign == "negative"
    del legacy["track_geometry"], legacy["simulation_speed"]
    assert ApplicationConfig.from_dict(legacy) == defaults
    calibrated = replace(defaults, track_geometry=defaults.track_geometry.with_scale(1050), simulation_speed=1000)
    assert ApplicationConfig.from_dict(calibrated.to_dict()) == calibrated
    with pytest.raises(ConfigValidationError):
        ApplicationConfig.from_dict(dict(legacy, track_geometry={"steps_per_cm": 0}))
    for speed in (0, -1, True, float("inf")):
        with pytest.raises(ConfigValidationError):
            ApplicationConfig.from_dict(dict(legacy, simulation_speed=speed))
    with pytest.raises(ValueError):
        calibrate_scale(75, 0)


def test_extrapolation_target_horizon_track_ends_stale_and_idle():
    previous = TrackSample(10.0, 1000)
    last = TrackSample(10.25, 1250, target_steps=1400, moving=True)
    assert interpolate_track((previous, last), 10.5) == (1400.0, 1000.0, False)
    assert interpolate_track((previous, replace(last, target_steps=None)), 11.0) == (1625.0, 1000.0, False)
    assert interpolate_track((previous, last), 12.25)[2] is False
    assert interpolate_track((previous, last), 12.251) == (1400.0, 1000.0, True)
    assert interpolate_track((previous, replace(last, moving=False)), 20) == (1250.0, 0.0, False)
    assert interpolate_track((previous, last), 10.1) == (1250.0, 1000.0, False)
    previous = replace(previous, position_steps=169600)
    last = replace(last, position_steps=169900, target_steps=None)
    assert interpolate_track((previous, last), 10.5)[0] == 170000.0
    previous = replace(previous, position_steps=500)
    last = replace(last, position_steps=250, target_steps=100, direction=-1)
    assert interpolate_track((previous, last), 10.5) == (100.0, -1000.0, False)
    assert interpolate_track((previous, replace(last, target_steps=None)), 10.75)[0] == 0.0
    assert interpolate_track(TrackState(), 10) == (None, 0.0, False)


def test_physical_readout_preserves_secondary_raw_observations():
    geometry = TrackGeometry(home_side="right").with_scale(1000)
    previous = TrackSample(10, 1000)
    last = TrackSample(10.25, 1250, 2000, target_steps=3250, direction=1, moving=True)
    state = TrackState(Provenance.LIVE, last, previous)
    readout = track_readout(state, geometry, 10.5)
    assert readout.position_cm == 168.5
    assert (readout.velocity_cm_s, readout.speed_cm_s) == (-1, 1)
    assert (readout.remaining_cm, readout.target_cm) == (2, 166.75)
    assert readout.nearest_station.name == "Load/Unload"
    assert readout.nearest_station.offset_cm == pytest.approx(1.9)
    assert readout.direction == "away from home"
    assert (readout.position_steps, readout.remaining_steps, readout.velocity_steps_s) == (1250, 2000, 1000)
    assert readout.units_calibrated
    assert not track_readout(state, TrackGeometry(), 10.5).units_calibrated


def test_derive_alarms_preserves_fault_message_and_unknown_squid_axes():
    state = InstrumentState(
        track=TrackState(Provenance.LIVE, TrackSample(5, 900, poll_code="HARD_LIMIT",
                         moving=True, refresh_required=True, stop_failed=True, event="fault", message="6507")),
        squid=SquidState(x=SquidAxisState(locked=False), z=SquidAxisState(flux_jumps=2)),
        queue=QueueProgress(run_state="Failed"),
    )
    alarms = {alarm.code: alarm for alarm in derive_alarms(state, 8)}
    assert set(alarms) == {
        "HARD_LIMIT", "REFRESH_REQUIRED", "STOP_FAILED", "NOT_HOMED", "TRACK_STALE",
        "GEOMETRY_UNCALIBRATED", "HOLDERS_UNCALIBRATED", "INPUT_MAPPING_UNVERIFIED", "SQUID_LOOP_OPEN", "SQUID_FLUX_JUMPS",
        "RUN_FAILED", "TRACK_FAULT",
    }
    assert alarms["TRACK_FAULT"].message == "6507"
    assert alarms["SQUID_LOOP_OPEN"].severity == "warning"


@pytest.mark.parametrize(("side", "inward"), [("left", 1), ("right", -1)])
@pytest.mark.parametrize(("vp_sign", "away"), [("negative", 1), ("positive", -1)])
def test_vp_sign_and_home_side_are_independent(side, inward, vp_sign, away):
    geometry = TrackGeometry(home_side=side, vp_sign=vp_sign, home_offset_cm=2, tray_offset_cm=1)
    end = 0 if side == "left" else geometry.track_length_cm
    assert geometry.reference_cm == end + inward * 3
    assert cm_to_steps(end + inward * 5, geometry) == away * 2000
    assert steps_to_cm(away * 2000, geometry) == end + inward * 5
    assert "vp_sign" not in geometry.calibrated
    assert TrackGeometry.from_dict(geometry.to_dict()) == geometry
    home = TrackSample(1, position_steps=0)
    outbound = TrackSample(2, position_steps=away * 1000, direction=away, moving=True)
    readout = track_readout(TrackState(last=outbound, previous=home), geometry, 2)
    assert readout.velocity_cm_s == inward
    assert readout.direction == "away from home"
    inbound = replace(home, t=3, direction=-away, moving=True)
    readout = track_readout(TrackState(last=inbound, previous=outbound), geometry, 3)
    assert readout.velocity_cm_s == -inward
    assert readout.direction == "toward home"


def test_playback_scales_readout_speed_only():
    previous = TrackSample(1, position_steps=0, time_scale=10)
    last = TrackSample(1.25, position_steps=2500, time_scale=10, moving=True, max_speed_steps_s=1000)
    state = TrackState(last=last, previous=previous)
    position, animation_rate, _ = interpolate_track(state, 1.35)
    assert position == pytest.approx(3500)
    assert animation_rate == 10000
    readout = track_readout(state, TrackGeometry(), 1.35)
    assert readout.playback_speed == 10
    assert readout.speed_cm_s == readout.velocity_cm_s == readout.max_speed_cm_s == 1
    assert readout.velocity_steps_s == 1000
    with pytest.raises(ValueError, match="time_scale"):
        TrackSample(1, time_scale=0)


def test_track_interleaving_and_session_close_preserve_source_history():
    store = InstrumentStateStore()
    first_session = object()
    commissioning = dict(source="commissioning", session=first_session)
    store.publish_track_sample(TrackSample(1, 55000), Provenance.SIMULATED, source="run-sim")
    store.open_track_source("commissioning", Provenance.LIVE, first_session)
    opened = store.snapshot()
    assert opened.track.provenance is Provenance.LIVE
    assert opened.track.last is None
    store.publish_track_sample(TrackSample(2, -1), Provenance.LIVE, **commissioning)
    store.publish_track_sample(TrackSample(3, 56000), Provenance.SIMULATED, source="run-sim")
    store.publish_track_sample(TrackSample(4, 0), Provenance.LIVE, **commissioning)
    store.publish_track_sample(TrackSample(5, 57000), Provenance.SIMULATED, source="run-sim")
    snapshot = store.snapshot()
    assert snapshot.track.source == "commissioning"
    assert (snapshot.track.previous.position_steps, snapshot.track.last.position_steps) == (-1, 0)
    assert snapshot.simulated_track.source == "run-sim"
    assert (snapshot.simulated_track.previous.position_steps, snapshot.simulated_track.last.position_steps) == (56000, 57000)

    store.close_track_source("commissioning", Provenance.LIVE, first_session)
    store.publish_track_sample(TrackSample(6, -1), Provenance.LIVE, **commissioning)
    assert store.snapshot().track == snapshot.simulated_track
    second_session = object()
    store.open_track_source("commissioning", Provenance.LIVE, second_session)
    store.publish_track_sample(TrackSample(7, 1), Provenance.LIVE, source="commissioning", session=second_session)
    store.publish_track_sample(TrackSample(8, -99), Provenance.LIVE, **commissioning)
    assert store.snapshot().track.last.position_steps == 1
    assert store.snapshot().track.previous is None


def test_simulated_commissioning_and_run_never_share_velocity_samples():
    store = InstrumentStateStore()
    session = object()
    commissioning = dict(source="commissioning", session=session)
    store.open_track_source("commissioning", Provenance.SIMULATED, session)
    store.publish_track_sample(TrackSample(1, 1), Provenance.SIMULATED, **commissioning)
    store.publish_track_sample(TrackSample(2, 55000), Provenance.SIMULATED, source="run-sim")
    store.publish_track_sample(TrackSample(3, 2), Provenance.SIMULATED, **commissioning)
    snapshot = store.snapshot()
    assert snapshot.track.previous.position_steps == 1
    assert snapshot.track.last.position_steps == 2
    assert snapshot.simulated_track.previous is None
    store.publish_track_sample(TrackSample(4, 0), Provenance.SIMULATED, source="run-sim", reset=True)
    store.close_track_source("commissioning", Provenance.SIMULATED, session)
    assert store.snapshot().track.last.position_steps == 0
    assert store.snapshot().track.previous is None


def test_store_concurrent_publication_and_immutable_snapshots():
    store = InstrumentStateStore()
    start = Barrier(4)

    def publish(update):
        start.wait()
        for index in range(1, 101):
            update(index)

    with ThreadPoolExecutor(max_workers=3) as pool:
        writers = [
            pool.submit(publish, lambda i: store.publish_track_sample(TrackSample(i, i), Provenance.SIMULATED)),
            pool.submit(publish, lambda i: store.publish_coil(CoilState("AF", "Tracking", amplitude=i))),
            pool.submit(publish, lambda i: store.publish_queue(action_index=i)),
        ]
        start.wait()
        version = 0
        while not all(writer.done() for writer in writers):
            snapshot = store.snapshot()
            assert snapshot.version >= version
            version = snapshot.version
            if snapshot.track.previous is not None:
                assert snapshot.track.last.position_steps == snapshot.track.previous.position_steps + 1
        for writer in writers:
            writer.result()
    latest = store.snapshot(now=150)
    assert latest.version == 300
    assert latest.generated_at == 150
    assert latest.queue.action_index == latest.coils["AF"].amplitude == latest.track.last.position_steps == 100
    with pytest.raises(TypeError):
        latest.coils["ARM"] = CoilState("ARM", "Stand By")
    with pytest.raises(FrozenInstanceError):
        latest.queue.action_index = 0
    store.publish_track_sample(TrackSample(101, 17), Provenance.LIVE)
    assert store.snapshot().track.previous is None
    store.clear("TRACK")
    store.clear("DG")
    assert store.snapshot().track == TrackState()
    assert not store.snapshot().coils
    assert latest.coils["AF"].amplitude == 100


def test_subscriber_can_snapshot_unsubscribe_and_raise(caplog):
    store = InstrumentStateStore()
    observed = []

    def callback(state):
        observed.append(store.snapshot().version)
        assert observed[-1] == state.version
        unsubscribe()
        raise RuntimeError("observer failure")

    unsubscribe = store.subscribe(callback)
    store.publish_queue(run_state="Running")
    store.publish_queue(run_state="Completed")
    assert observed == [1]
    assert "observer failure" in caplog.text


def test_squid_probe_uses_only_queried_axes():
    probe = ProbeStepResult("all-status", "ZSSA", "", 12, "", "F1 R1 SE LC\r", 0, True)
    capture = ProbeCapture("SQUID", {}, "", (probe,))
    squid = squid_probe_state(capture)
    assert squid.provenance is Provenance.LIVE
    assert squid.x == squid.y == SquidAxisState()
    assert squid.z == SquidAxisState(locked=True, range="1x range", filter="1 Hz", slew="Enable fast slew")
    bad = replace(capture, steps=(replace(probe, rx_text="invalid"),))
    assert squid_probe_state(bad) is None


@pytest.mark.parametrize("module", ["services/twin_feed.py", "domain/twin.py", "services/simulated_instrument.py"])
def test_twin_modules_are_passive(module):
    path = Path(__file__).resolve().parents[1] / "long_core_gui" / module
    source = path.read_text(encoding="utf-8")
    assert ".write(" not in source
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            imports = [item.name for item in node.names]
            if isinstance(node, ast.ImportFrom):
                imports.append(node.module or "")
            assert all("serial_transport" not in name and "PySide" not in name for name in imports)
