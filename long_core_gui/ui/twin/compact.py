"""Compact, display-only twin panel embedded in the Run page."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Callable

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout

from ...domain.twin import Provenance, track_readout
from ..widgets import glass_shadow, set_status_pill, status_pill
from .formatting import format_cm
from .schematic import TrackSchematic

if TYPE_CHECKING:
    from ..main_window import MainWindow


class RunTwinPanel(QFrame):
    """Animated track schematic plus a compact one-line run summary.

    It reads the shared InstrumentStateStore only and never sends commands. The
    animation timer runs only while the panel is visible, like the Twin page.
    """

    TICK_MS = 33
    LABEL_PERIOD_S = 0.25

    def __init__(self, window: "MainWindow", now_provider: Callable[[], float] = time.monotonic) -> None:
        super().__init__()
        self.setObjectName("twinSchematicCard")
        glass_shadow(self)
        self.window = window
        self._store = window.instrument_state
        self._now_provider = now_provider
        self._last_label_at: float | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 6, 10, 6)
        root.setSpacing(3)

        head = QHBoxLayout()
        head.setSpacing(8)
        title = QLabel("Instrument twin")
        title.setObjectName("twinCompactTitle")
        self.prov_pill = status_pill("NO DATA", "none")
        head.addWidget(title)
        head.addWidget(self.prov_pill)
        # Let the tabular summary take the free width instead of pushing buttons off.
        self.summary = QLabel("No active queue")
        self.summary.setObjectName("twinMonoSummary")
        self.summary.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.summary.setWordWrap(False)
        self.summary.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.summary.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        head.addWidget(self.summary, 1)
        self.full_view = QPushButton("Full twin view")
        self.full_view.setObjectName("compactButton")
        self.full_view.setProperty("kind", "secondary")
        self.full_view.setCursor(Qt.CursorShape.PointingHandCursor)
        self.full_view.setToolTip("Open the Twin page with track, coil, SQUID and queue detail")
        self.full_view.clicked.connect(lambda: window.show_page("Twin"))
        head.addWidget(self.full_view)
        root.addLayout(head)

        self.schematic = TrackSchematic(self._store, now_provider=self._now_provider)
        root.addWidget(self.schematic, 1)

        self._timer = QTimer(self)
        self._timer.setInterval(self.TICK_MS)
        self._timer.timeout.connect(self._on_tick)
        self.refresh()

    def set_now_provider(self, provider: Callable[[], float]) -> None:
        self._now_provider = provider
        self.schematic.set_now_provider(provider)
        self.refresh()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh()
        if not self._timer.isActive():
            self._timer.start()

    def hideEvent(self, event) -> None:
        if self._timer.isActive():
            self._timer.stop()
        super().hideEvent(event)

    def _on_tick(self) -> None:
        self.schematic.update()
        now = self._now_provider()
        if self._last_label_at is None or abs(now - self._last_label_at) >= self.LABEL_PERIOD_S:
            self._update_summary(now)

    def refresh(self) -> None:
        self._update_summary(self._now_provider())
        self.schematic.update()

    def _update_summary(self, now: float) -> None:
        self._last_label_at = now
        snap = self._store.snapshot(now)
        q = snap.queue
        parts: list[str] = []
        if q.run_state and q.run_state != "Idle":
            parts.append(q.run_state)
        if q.queue_line_total > 0:
            parts.append(f"Line {q.queue_line_index}/{q.queue_line_total}")
        if q.sample_id:
            parts.append(q.sample_id)
        if q.action_total > 0:
            action = f"Action {q.action_index}/{q.action_total}"
            if q.action_name:
                action = f"{action} {q.action_name}"
            parts.append(action)
        track = snap.track if snap.track.last is not None else snap.simulated_track
        readout = track_readout(track, snap.geometry, now)
        if readout.position_cm is not None:
            parts.append(f"Tray {format_cm(readout.position_cm, readout.units_calibrated)}")

        if readout.stale:
            set_status_pill(self.prov_pill, "STALE", "stale")
        elif snap.track.provenance is Provenance.LIVE:
            set_status_pill(self.prov_pill, "LIVE", "live")
        elif (
            snap.track.provenance is Provenance.SIMULATED
            or snap.queue.provenance is Provenance.SIMULATED
        ):
            set_status_pill(self.prov_pill, "SIMULATED", "simulated")
        else:
            set_status_pill(self.prov_pill, "NO DATA", "none")

        text = "  ·  ".join(parts) if parts else "No active queue"
        if self.summary.text() != text:
            self.summary.setText(text)
            self.summary.setToolTip(text)
