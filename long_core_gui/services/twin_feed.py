"""Thread-safe, passive publication of instrument snapshots."""

from dataclasses import replace
import logging
from threading import Lock
from time import monotonic, time
from typing import Callable

from ..domain.twin import (
    CoilState, InstrumentState, Provenance, QueueProgress, SquidState,
    TrackGeometry, TrackSample, TrackState, derive_alarms,
)

_LOG = logging.getLogger(__name__)
_UNCHANGED = object()


class InstrumentStateStore:
    def __init__(self, geometry: TrackGeometry | None = None):
        self._lock = Lock()
        self._state = InstrumentState(geometry=geometry or TrackGeometry())
        self._subscribers: list[Callable[[InstrumentState], None]] = []
        self._tracks: dict[tuple[Provenance, str], TrackState] = {}
        self._track_sessions: dict[tuple[Provenance, str], object] = {}

    def _update(self, update: Callable[[InstrumentState], InstrumentState]) -> None:
        with self._lock:
            state = update(self._state)
            if state == self._state:
                return
            self._state = state = replace(state, version=self._state.version + 1)
            subscribers = tuple(self._subscribers)
        if subscribers:
            snapshot = self._with_alarms(state, monotonic())
            for callback in subscribers:
                try:
                    callback(snapshot)
                except Exception:
                    _LOG.exception("Instrument state subscriber failed")

    def _select_tracks(self, state: InstrumentState) -> InstrumentState:
        def latest(provenance):
            return max(
                (track for (kind, _), track in self._tracks.items() if kind is provenance),
                default=TrackState(), key=lambda track: track.last.t if track.last else float("-inf"),
            )

        live = latest(Provenance.LIVE)
        simulated = latest(Provenance.SIMULATED)
        commissioning = self._tracks.get((Provenance.SIMULATED, "commissioning"))
        run = self._tracks.get((Provenance.SIMULATED, "run-sim"), simulated)
        primary = live if live.provenance is Provenance.LIVE else commissioning or simulated
        return replace(state, track=primary, simulated_track=run)

    def open_track_source(self, source: str, provenance: Provenance, session: object) -> None:
        """Register an open session before its first observation."""
        key = provenance, source

        def update(state):
            if self._track_sessions.get(key) is session:
                return state
            self._track_sessions[key] = session
            self._tracks[key] = TrackState(provenance=provenance, source=source)
            return self._select_tracks(state)
        self._update(update)

    def close_track_source(self, source: str, provenance: Provenance, session: object) -> None:
        """Take the session offline and reject observations still in flight."""
        key = provenance, source

        def update(state):
            if self._track_sessions.get(key) is not session:
                return state
            del self._track_sessions[key]
            self._tracks.pop(key, None)
            return self._select_tracks(state)
        self._update(update)

    def publish_track_sample(
        self, sample: TrackSample, provenance: Provenance, *, source: str = "",
        session: object | None = None, reset: bool = False,
    ) -> None:
        key = provenance, source

        def update(state):
            if self._track_sessions.get(key) is not session:
                return state
            previous = self._tracks.get(key, TrackState()).last
            if not reset and previous is not None and sample.t < previous.t:
                return state
            self._tracks[key] = TrackState(
                provenance, sample, None if reset else previous,
                sample.message if sample.event == "fault" else "", source,
            )
            if sample.event == "home" and sample.homed and not sample.moving:
                state = replace(state, homed_at=time(), homed_provenance=provenance)
            return self._select_tracks(state)
        self._update(update)

    def publish_coil(self, coil: CoilState) -> None:
        self._update(lambda state: replace(state, coils={**state.coils, coil.kind: coil}))

    def publish_squid(self, squid: SquidState) -> None:
        self._update(lambda state: replace(state, squid=squid))

    def publish_queue(
        self, queue: QueueProgress | None = None, *, expected_action: int | None = None, **changes,
    ) -> None:
        """Publish a queue snapshot or atomically update selected fields.

        A queued UI notification can supply its action index to skip updates
        after the worker has advanced.
        """
        def update(state):
            if expected_action is not None and state.queue.action_index != expected_action:
                return state
            current = replace(queue or state.queue, **changes)
            if current == state.queue:
                return state
            return replace(state, queue=replace(current, t=monotonic()))
        self._update(update)

    def publish_tray(self, contents=_UNCHANGED, active_holder=_UNCHANGED) -> None:
        """Publish the loaded holders ((holder, sample_id), ...) and/or the active holder."""
        changes = {}
        if contents is not _UNCHANGED:
            changes["tray_contents"] = tuple((int(h), str(s)) for h, s in contents)
        if active_holder is not _UNCHANGED:
            changes["active_holder"] = active_holder
        if changes:
            self._update(lambda state: replace(state, **changes))

    def set_geometry(self, geometry: TrackGeometry) -> None:
        self._update(lambda state: replace(state, geometry=geometry))

    def clear(self, subsystem: str) -> None:
        name = subsystem.upper()
        if name == "TRACK":
            def clear_tracks(state):
                self._tracks.clear()
                self._track_sessions.clear()
                return self._select_tracks(state)
            self._update(clear_tracks)
        elif name == "TRAY":
            self.publish_tray((), None)
        elif name in {"SQUID", "QUEUE", "COILS"}:
            field = name.lower()
            empty = {"SQUID": SquidState(), "QUEUE": QueueProgress(), "COILS": {}}[name]
            self._update(lambda state: replace(state, **{field: empty}))
        elif name in {"AF", "DG", "ARM", "IRM"}:
            kind = "AF" if name == "DG" else name
            self._update(lambda state: replace(state, coils={k: v for k, v in state.coils.items() if k != kind}))
        else:
            raise ValueError(f"unknown twin subsystem: {subsystem}")

    @staticmethod
    def _with_alarms(state: InstrumentState, now: float) -> InstrumentState:
        return replace(state, generated_at=now, alarms=derive_alarms(state, now))

    def snapshot(self, now: float | None = None) -> InstrumentState:
        with self._lock:
            state = self._state
        return self._with_alarms(state, monotonic() if now is None else now)

    def subscribe(self, callback: Callable[[InstrumentState], None]) -> Callable[[], None]:
        """Return an unsubscribe function. Callbacks run on publishing threads.

        Concurrent publishers can deliver callbacks out of order. Use snapshot()
        for the latest state and compare versions when retaining callback data.
        """
        with self._lock:
            self._subscribers.append(callback)

        def unsubscribe():
            with self._lock:
                if callback in self._subscribers:
                    self._subscribers.remove(callback)

        return unsubscribe
