"""Threaded simulation executor with interruptible waits and safe teardown."""
from __future__ import annotations

from hashlib import sha256
from math import erf, isfinite, sin
from statistics import fmean, pstdev
import random
import threading
import time
from uuid import uuid4
from datetime import datetime, timezone

from PySide6.QtCore import QObject, QThread, Qt, Signal, Slot
from ..domain import (Action, ActionOpcode, DAQType, MoveTarget, SampleMetadata, VectorMeasurementResult, calculate_coordinate_results, vector_properties)
from ..domain.twin import Provenance, QueueProgress
from .simulated_instrument import SimulatedInstrument
from .twin_feed import InstrumentStateStore


def _line_start(action: Action) -> bool:
    """A queue line starts at each Load, or at each holder of a tray run."""
    if action.opcode is not ActionOpcode.MOVE:
        return False
    if action.move_target is MoveTarget.LOAD:
        return "tray" not in action.parameters
    return action.move_target is MoveTarget.MEASURE and "holder" in action.parameters and action.sample_id is not None


def _queue_lines(actions: tuple[Action, ...]) -> tuple[tuple[int, ...], int]:
    """ActionBuilder emits one Load per line (one holder move per line on a tray)."""
    total = sum(_line_start(action) for action in actions)
    indices = []
    line = 0
    previous_sample = None
    for action in actions:
        if total:
            if _line_start(action):
                line += 1
            index = line + 1 if action.move_target is MoveTarget.HOME and action.sample_id is not None else line
            indices.append(min(total, index))
        else:
            if action.sample_id is not None and previous_sample != action.sample_id:
                line += 1
                previous_sample = action.sample_id
            indices.append(line)
    return tuple(indices), total or line


class _RunWorker(QObject):
    action_started = Signal(int, int, object)
    measurement_ready = Signal(object)
    progress_changed = Signal(int, int)
    state_changed = Signal(str, str)
    checkpoint = Signal()
    failed = Signal(str)
    finished = Signal(str)

    def __init__(
        self, actions: tuple[Action, ...], run_id: str = "",
        state_store: InstrumentStateStore | None = None, simulation_speed: float = 10.0,
    ) -> None:
        super().__init__()
        self.actions = actions
        self.run_id = run_id
        self._abort = threading.Event()
        self._pause = threading.Event()
        self._pause.set()
        self.state_store = state_store
        self.simulation_speed = simulation_speed if state_store is not None else 1.0
        self.instrument: SimulatedInstrument | None = None
        self._started = time.monotonic()

    def _wait(self, seconds: float = 0.0) -> bool:
        """Count only unpaused time; recheck abort after every blocking wait."""
        remaining = seconds
        while True:
            if self._abort.is_set():
                return False
            if self.instrument is not None and not self._pause.is_set():
                self.instrument.hold_motion()
            if not self._pause.wait(0.025):
                continue
            if self._abort.is_set():
                return False
            if self.instrument is not None:
                self.instrument.resume_motion()
            if remaining <= 0:
                return True
            start = time.monotonic()
            if self._abort.wait(min(remaining, 0.025)):
                return False
            if self._pause.is_set():
                remaining -= time.monotonic() - start

    @Slot()
    def run(self) -> None:
        terminal = "Failed"
        self._started = time.monotonic()
        try:
            if self.state_store is not None:
                self.instrument = SimulatedInstrument(self.state_store, self._wait, self.simulation_speed)
                self.instrument.begin()
            terminal = "Completed" if self._run_actions() else "Aborted"
        except Exception as exc:
            self.failed.emit(str(exc))
        finally:
            if self.instrument is not None:
                self.instrument.finish()
            self.finished.emit(terminal)

    def _run_actions(self) -> bool:
        total = len(self.actions)
        lines, line_total = _queue_lines(self.actions) if self.instrument else ((), 0)
        for index, action in enumerate(self.actions, start=1):
            if not self._wait():
                return False
            if self.instrument:
                self.state_store.publish_queue(
                    queue_line_index=lines[index - 1], queue_line_total=line_total,
                    sample_id=action.sample_id, action_index=index, action_total=total,
                    axis=action.axis.value if action.axis else None, daq_type=None, daq_index=0, daq_total=0,
                    action_name="", program_state="",
                )
            self.action_started.emit(index, total, action)
            if action.opcode in (ActionOpcode.SQUID_DAQ, ActionOpcode.MS_DAQ):
                if not self._measure(action, index):
                    return False
            elif self.instrument:
                next_action = self.actions[index] if index < total else None
                previous_action = self.actions[index - 2] if index > 1 else None
                if not self.instrument.execute(action, next_action, previous_action=previous_action):
                    return False
            if action.opcode is ActionOpcode.SAVE:
                self.checkpoint.emit()
            duration = float(action.value or 0) if action.opcode is ActionOpcode.PAUSE else 0.09
            if not self._wait(duration / self.simulation_speed):
                return False
            if self.instrument:
                self.state_store.publish_queue(completed_actions=index)
            self.progress_changed.emit(index, total)
        return True

    def _measure(self, action: Action, index: int) -> bool:
        params = action.parameters
        if "points" in params or "background_index" in params:
            return self._measure_points(action, index)
        positions = params.get("positions_mm") or (None,)
        role = action.daq_type.value.lower()
        count = (params.get("readings_per_position") or 1) if params.get("mode") == "Discrete" else (params.get(f"{role}_samples") or 1)
        # The commissioning capture documented in AGENTS.md takes about 2.8 s
        # per SQUID vector. Keep the legacy fast worker timing without a twin.
        reading_seconds = 2.8 if self.instrument and action.opcode is ActionOpcode.SQUID_DAQ else 0.015
        for position_index, position in enumerate(positions):
            for reading in range(count):
                if self.instrument and not self.instrument.daq_position(
                    action, position, position_index * count + reading + 1, len(positions) * count,
                ):
                    return False
                if not self._wait(reading_seconds / self.simulation_speed):
                    return False
                record = self._simulate(action, index, position, reading)
                record.update(run_id=self.run_id, timestamp=datetime.now(timezone.utc).isoformat())
                if self.instrument:
                    self.instrument.daq_reading(action, record)
                self.measurement_ready.emit(record)
        if self.instrument:
            self.instrument.daq_done(action)
        return True

    def _elapsed_s(self) -> float:
        """Seconds of (simulated) run time since the run started."""
        return (time.monotonic() - self._started) * self.simulation_speed

    def _measure_points(self, action: Action, index: int) -> bool:
        """Contract DAQ (domain/measurement.py): one averaged record per point.

        SQUID Measure.vi averages ``# DAQs`` readings at a position into a mean
        and a standard deviation; the move and the Delay after move happen
        first (Long Core Engine page 26).
        """
        params = action.parameters
        background = action.daq_type is DAQType.BACKGROUND
        points = [None] if background else list(params.get("points") or ())
        count = int(params.get("daqs_to_average") or 1)
        reading_seconds = 2.8 if self.instrument else 0.015
        for position_index, point in enumerate(points, start=1):
            if self.instrument and not self.instrument.daq_point(action, point, position_index, len(points)):
                return False
            vectors = []
            times = []
            for reading in range(count):
                if not self._wait(reading_seconds / self.simulation_speed):
                    return False
                times.append(self._elapsed_s())
                vectors.append(_simulated_moment(action, index, point, reading, times[-1]))
            record = _averaged_record(action, index, point, vectors, sum(times) / len(times))
            record.update(run_id=self.run_id, timestamp=datetime.now(timezone.utc).isoformat())
            if self.instrument:
                self.instrument.daq_reading(action, record)
            self.measurement_ready.emit(record)
        if self.instrument:
            self.instrument.daq_done(action)
        return True

    def pause(self) -> None:
        self._pause.clear()

    def resume(self) -> None:
        self._pause.set()

    def abort(self) -> None:
        self._abort.set()
        self._pause.set()

    @staticmethod
    def _simulate(action: Action, sequence: int, position=None, reading=0) -> dict[str, object]:
        identity = f"{action.sample_id}:{action.daq_type}:{sequence}:{position}:{reading}".encode()
        rng = random.Random(int.from_bytes(sha256(identity).digest()[:8], "big"))
        scale = 1.0 if action.opcode is ActionOpcode.SQUID_DAQ else 0.08
        x, y, z = (rng.gauss(mean, noise)*scale for mean, noise in ((18, .7), (8, .5), (27, .9)))
        vector = vector_properties(x, y, z)
        record = dict(sample_id=action.sample_id or "background", daq_type=action.daq_type.value,
                    instrument="SQUID" if action.opcode is ActionOpcode.SQUID_DAQ else "MS",
                    x=x, y=y, z=z, intensity=vector.intensity, inclination=vector.inclination_deg,
                    declination=vector.declination_deg, sequence=sequence, position_mm=position, reading=reading+1)
        if action.parameters.get("holder") is not None:
            record["holder"] = action.parameters["holder"]
        metadata = action.parameters.get("sample_metadata")
        if metadata and action.opcode is ActionOpcode.SQUID_DAQ:
            coordinates = calculate_coordinate_results(VectorMeasurementResult(x, y, z), SampleMetadata.from_dict(metadata))
            for name in ("geographic", "tilt_corrected"):
                vector = getattr(coordinates, name)
                record[f"{name}_inclination"] = vector.inclination_deg if vector else None
                record[f"{name}_declination"] = vector.declination_deg if vector else None
        return record


# --- simulated physics for contract DAQs (emu) --------------------------------
# A uniformly magnetised core seen through a Gaussian SQUID response
# (sigma 2 cm), a faint tray signature, and a slow linear SQUID drift, so the
# drift and tray corrections have something real to remove in simulation.
_SIM_MOMENT = (1.8e-6, 0.8e-6, 2.7e-6)   # emu with the whole response inside the core, or one discrete sample
_SIM_TRAY = (2.0e-9, -1.5e-9, 3.0e-9)    # emu, amplitude of the tray signature
_SIM_DRIFT = (4.0e-12, -2.0e-12, 6.0e-12)  # emu per second
_SIM_NOISE = 2.0e-10                     # emu, one standard deviation per DAQ
_SIM_SIGMA_CM = 2.0


def _sim_tray(position_cm: float | None) -> tuple[float, float, float]:
    if position_cm is None:
        return (0.0, 0.0, 0.0)
    shape = sin(position_cm / 7.0)
    return tuple(a * shape for a in _SIM_TRAY)


def _simulated_moment(action: Action, sequence: int, point, reading: int, elapsed_s: float) -> tuple[float, float, float]:
    params = action.parameters
    position = None if point is None else float(point["position_cm"])
    identity = f"{action.sample_id}:{params.get('measurement_id')}:{action.daq_type}:{sequence}:{position}:{reading}".encode()
    rng = random.Random(int.from_bytes(sha256(identity).digest()[:8], "big"))
    signal = (0.0, 0.0, 0.0)
    if position is not None and params.get("subject") != "TRAY":
        if params.get("measurement_mode") == "Continuous":
            length = float(params.get("core_length_cm") or 0.0)
            scale = 2 ** -0.5 / _SIM_SIGMA_CM
            # Fraction of the SQUID response that sees the core: 1 mid-core, 0.5 at an end.
            weight = 0.5 * (erf((length - position) * scale) - erf(-position * scale))
        else:
            weight = 1.0
        signal = tuple(m * weight for m in _SIM_MOMENT)
    tray = _sim_tray(position)
    return tuple(
        signal[i] + tray[i] + _SIM_DRIFT[i] * elapsed_s + rng.gauss(0.0, _SIM_NOISE) for i in range(3)
    )


def _averaged_record(action: Action, sequence: int, point, vectors, elapsed_s: float) -> dict[str, object]:
    params = action.parameters
    columns = list(zip(*vectors))
    x, y, z = (fmean(column) for column in columns)
    stds = [pstdev(column) if len(column) > 1 else 0.0 for column in columns]
    position = None if point is None else float(point["position_cm"])
    holder = None if point is None else point.get("holder")
    record: dict[str, object] = dict(
        sample_id=action.sample_id, subject=params.get("subject", "SAMPLE"),
        measurement_mode=params.get("measurement_mode"), measurement_id=params.get("measurement_id"),
        tray_name=params.get("tray_name"), daq_type=action.daq_type.value,
        background_index=params.get("background_index") if point is None else None,
        position_cm=position, holder=holder, n_averaged=len(vectors),
        x=x, y=y, z=z, x_std=stds[0], y_std=stds[1], z_std=stds[2], elapsed_s=elapsed_s,
        source="simulated", instrument="SQUID",
    )
    return add_display_fields(record, sequence, params.get("sample_metadata"))


def add_display_fields(record: dict[str, object], sequence: int, metadata=None) -> dict[str, object]:
    """Earlier record keys, still read by the Data and Results pages (simulated and hardware runs)."""
    x, y, z = float(record["x"]), float(record["y"]), float(record["z"])
    vector = vector_properties(x, y, z)
    position = record.get("position_cm")
    record.update(
        intensity=vector.intensity, inclination=vector.inclination_deg, declination=vector.declination_deg,
        sequence=sequence, position_mm=None if position is None else round(float(position) * 10.0, 6),
        reading=record.get("n_averaged"),
    )
    record.setdefault("instrument", "SQUID")
    if metadata:
        coordinates = calculate_coordinate_results(VectorMeasurementResult(x, y, z), SampleMetadata.from_dict(metadata))
        for name in ("geographic", "tilt_corrected"):
            rotated = getattr(coordinates, name)
            record[f"{name}_inclination"] = rotated.inclination_deg if rotated else None
            record[f"{name}_declination"] = rotated.declination_deg if rotated else None
    return record


class RunEngine(QObject):
    """A run remains active until its worker thread has actually stopped."""
    action_started = Signal(int, int, object)
    measurement_ready = Signal(object)
    progress_changed = Signal(int, int)
    state_changed = Signal(str, str)
    checkpoint = Signal()
    failed = Signal(str)
    finished = Signal(str)

    def __init__(
        self, parent: QObject | None = None, state_store: InstrumentStateStore | None = None,
        simulation_speed: float = 10.0,
    ) -> None:
        super().__init__(parent)
        if state_store is not None and (
            type(simulation_speed) not in (int, float) or not isfinite(simulation_speed) or simulation_speed <= 0
        ):
            raise ValueError("simulation_speed must be finite and positive")
        self._state_store = state_store
        self._simulation_speed = simulation_speed
        self.state = "Idle"
        self.run_id = ""
        self._thread = None
        self._worker = None
        self._terminal_state = "Failed"

    @property
    def active(self) -> bool:
        return self._thread is not None

    def start(self, actions: tuple[Action, ...]) -> None:
        if self.active:
            raise RuntimeError("a run is already active")
        if not actions:
            raise ValueError("action plan is empty")
        self.run_id = uuid4().hex
        worker = _RunWorker(actions, self.run_id, self._state_store, self._simulation_speed)
        self._launch(worker, len(actions), Provenance.SIMULATED, "Executing simulated action plan")

    def start_worker(self, worker: QObject, run_id: str, total: int, detail: str) -> None:
        """Run another worker (the hardware run) with the same signals, thread and cleanup.

        The worker needs the _RunWorker signals, a ``run`` slot that ends by
        emitting ``finished(state)``, and ``pause``, ``resume`` and ``abort``.
        """
        if self.active:
            raise RuntimeError("a run is already active")
        self.run_id = run_id
        self._launch(worker, total, Provenance.LIVE, detail)

    def _launch(self, worker: QObject, total: int, provenance: Provenance, detail: str) -> None:
        self._terminal_state = "Failed"
        thread = QThread(self)
        self._thread, self._worker = thread, worker
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.action_started.connect(self.action_started)
        worker.measurement_ready.connect(self.measurement_ready)
        worker.progress_changed.connect(self.progress_changed)
        worker.checkpoint.connect(self.checkpoint)
        # The simulated worker never emits this; the hardware worker reports the
        # operator pauses (User's Pause.vi) through it.
        worker.state_changed.connect(self._set_state)
        worker.failed.connect(self.failed)
        worker.finished.connect(self._record_completion)
        worker.finished.connect(thread.quit, Qt.ConnectionType.DirectConnection)
        # The worker has no Qt parent, so Python owns it: _cleanup drops it after
        # the thread has stopped. A deleteLater here as well raced that drop and
        # could delete the worker twice (access violation in the test suite).
        thread.finished.connect(self._cleanup)
        thread.finished.connect(thread.deleteLater)
        if self._state_store is not None:
            self._state_store.publish_queue(QueueProgress(
                run_state="Running", action_total=total, provenance=provenance,
            ))
        self._set_state("Running", detail)
        thread.start()

    @property
    def can_pause(self) -> bool:
        return getattr(self._worker, "can_pause", True)

    def pause(self) -> None:
        if self.state == "Running" and self._worker and self.can_pause:
            self._worker.pause()
            self._set_state("Paused", "Run paused by operator")

    def resume(self) -> None:
        if self.state == "Paused" and self._worker and self.can_pause:
            self._worker.resume()
            self._set_state("Running", "Run resumed")

    def abort(self) -> None:
        if self.active and self._worker:
            self._worker.abort()
            self._set_state("Stopping", getattr(
                self._worker, "abort_detail", "Stopping simulation at the next action boundary"))

    @Slot(str, str)
    def _set_state(self, state: str, message: str) -> None:
        self.state = state
        if self._state_store is not None:
            self._state_store.publish_queue(run_state=state)
        self.state_changed.emit(state, message)

    @Slot(str)
    def _record_completion(self, state: str) -> None:
        self._terminal_state = state

    @Slot()
    def _cleanup(self) -> None:
        if self._thread is not None:
            # finished is emitted from the worker thread just before it exits.
            self._thread.wait(2000)
        self._worker = None
        self._thread = None
        self.state = self._terminal_state
        if self._state_store is not None:
            program = {"Completed": "Done", "Aborted": "ABORT", "Failed": "Failed"}[self.state]
            self._state_store.publish_queue(run_state=self.state, program_state=program)
        self.finished.emit(self.state)
