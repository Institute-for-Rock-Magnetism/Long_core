"""Qt worker that runs a confirmed hardware run on the RunEngine's thread.

The run itself is ``HardwareRunExecutor`` (services/hardware_run.py), which is
Qt-free. This worker gives it the RunEngine signals, so the window shows a
hardware run the way it shows a simulated one:

* ``action_started(current, total, action)`` and ``progress_changed`` from the
  executor's action events (1-based, like the simulated worker);
* ``measurement_ready(record)`` for every background and position, with the
  display keys the Data and Results pages read (``add_display_fields``);
* ``checkpoint`` at each SAVE action;
* ``failed(message)`` and ``finished(state)`` with the RunEngine states
  Completed, Aborted and Failed.

Two things need the operator while the run waits: an offline pause (IRM, a
user pause) and the confirmation of each AF/ARM treatment. The worker emits
``operator_request`` with an :class:`OperatorRequest`; the window answers it
on the GUI thread and the run thread waits, returning early if the run is
stopped. Nothing here grants motion: the executor checks every track frame
against the run authorization the operator confirmed before the run.
"""

from __future__ import annotations

import logging
from threading import Event
from typing import Any, Callable

from PySide6.QtCore import QObject, Signal, Slot

from .hardware_run import HardwareRunExecutor
from .run_engine import add_display_fields

_LOG = logging.getLogger(__name__)

_STATES = {"finished": "Completed", "aborted": "Aborted", "failed": "Failed"}

#: How often a waiting run thread checks for STOP while the operator decides.
_POLL_S = 0.2


class OperatorRequest:
    """One question from the run thread to the operator; the run waits for ``reply``.

    ``kind`` is ``"pause"`` (payload: the PAUSE action; reply a PauseResume to
    continue, None to stop) or ``"treatment"`` (payload: what the operator
    confirms, a TreatmentPlan or the DG/ARM action; reply the operator's name
    to go ahead, None or "" to decline, which stops the run).
    """

    def __init__(self, kind: str, payload: Any) -> None:
        self.kind = kind
        self.payload = payload
        self.answer: Any = None
        self._done = Event()

    @property
    def answered(self) -> bool:
        return self._done.is_set()

    def reply(self, answer: Any) -> None:
        if not self._done.is_set():
            self.answer = answer
            self._done.set()

    def wait(self, stopped: Callable[[], bool]) -> Any:
        while not self._done.wait(_POLL_S):
            if stopped():
                return None
        return self.answer


class HardwareRunWorker(QObject):
    """Runs one HardwareRunExecutor; ``executor_factory(**callbacks)`` builds it with the worker's hooks."""

    action_started = Signal(int, int, object)
    measurement_ready = Signal(object)
    progress_changed = Signal(int, int)
    state_changed = Signal(str, str)
    checkpoint = Signal()
    failed = Signal(str)
    finished = Signal(str)
    operator_request = Signal(object)

    #: LabVIEW pauses a hardware run only at a queue pause (User's Pause.vi).
    can_pause = False
    abort_detail = "Stopping the instrument: track abort, then the coils' safe state"

    def __init__(
        self, executor_factory: Callable[..., HardwareRunExecutor], total: int, *,
        on_close: Callable[[], None] | None = None,
    ) -> None:
        super().__init__()
        self._total = max(1, int(total))
        self._sequence = 0
        self._on_close = on_close
        self._pending: OperatorRequest | None = None
        self.executor = executor_factory(
            on_reading=self._reading, on_action=self._action, on_state=self._state,
            on_save=self._save, on_pause=self._pause, confirm_treatment=self._confirm_treatment,
        )
        self.result = None

    # -- RunEngine worker interface -------------------------------------------------

    @Slot()
    def run(self) -> None:
        state = "Failed"
        try:
            self.result = self.executor.run()
            state = _STATES.get(self.result.state, "Failed")
            if self.result.safe_state_errors:
                self.failed.emit(
                    "The instrument did not confirm its safe state; check it by hand:\n- "
                    + "\n- ".join(self.result.safe_state_errors)
                )
            if state == "Failed":
                self.failed.emit(self.result.error or "The hardware run failed")
        except Exception as exc:  # the executor reports its own failures; this is a bug guard
            _LOG.exception("Hardware run worker failed")
            self.executor.abort(f"{type(exc).__name__}: {exc}")
            self.failed.emit(f"{type(exc).__name__}: {exc}")
        finally:
            self._close()
            self.finished.emit(state)

    def pause(self) -> None:
        # LabVIEW pauses a hardware run only at a queue pause (User's Pause.vi);
        # a pause mid-measurement would break the drift timing.
        _LOG.info("Pause is not available during a hardware run; use STOP to halt it")

    def resume(self) -> None:
        return None

    def abort(self) -> None:
        self.executor.abort("Stopped by the operator")
        pending = self._pending
        if pending is not None:
            pending.reply(None)

    # -- executor callbacks (run thread) ------------------------------------------

    def _reading(self, record: dict[str, Any]) -> None:
        self._sequence += 1
        metadata = None
        for action in self.executor.plan.actions:
            if action.sample_id == record.get("sample_id") and action.parameters.get("sample_metadata"):
                metadata = action.parameters["sample_metadata"]
                break
        try:
            add_display_fields(record, self._sequence, metadata)
        except Exception:
            _LOG.exception("Cannot compute display fields for a hardware reading")
        self.measurement_ready.emit(record)

    def _action(self, event: dict[str, Any]) -> None:
        current = int(event["index"]) + 1
        if event["status"] == "start":
            self.action_started.emit(current, self._total, event["action"])
        elif event["status"] == "done":
            self.progress_changed.emit(current, self._total)

    def _state(self, state: str, detail: str) -> None:
        if state == "paused":
            self.state_changed.emit("Paused", detail or "Paused for the operator")
        elif state == "running":
            self.state_changed.emit("Running", detail or "Running on the instrument")

    def _save(self, _action, _records) -> None:
        self.checkpoint.emit()

    def _ask(self, kind: str, payload: Any) -> Any:
        request = OperatorRequest(kind, payload)
        self._pending = request
        try:
            self.operator_request.emit(request)
            return request.wait(lambda: self.executor.aborted)
        finally:
            self._pending = None

    def _pause(self, action):
        return self._ask("pause", action)

    def _confirm_treatment(self, what):
        return self._ask("treatment", what)

    def _close(self) -> None:
        if self._on_close is not None:
            try:
                self._on_close()
            except Exception:
                _LOG.exception("Closing the hardware run's ports failed")


__all__ = ["HardwareRunWorker", "OperatorRequest"]
