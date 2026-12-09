"""Instrument Twin page for the 2G long-core magnetometer.

It draws only. Clicking home, a cup or a station picks a move target, which
the Home page's Move button (and nothing here) acts on.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Callable

from PySide6.QtCore import QPoint, QRect, QSize, Qt, QTimer
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLayoutItem,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ...domain.twin import (
    Alarm,
    CoilState,
    InstrumentState,
    Provenance,
    TrackReadout,
    track_readout,
)
from ..tray import TrayTargetChoice
from ..widgets import PageHeader, button
from .formatting import (
    NOT_READ,
    SHOWN_COILS,
    coils_provenance,
    display_status,
    format_age,
    format_cm,
    format_coil_amplitude,
    format_playback,
    format_squid_lock,
    format_squid_value,
    format_track_telemetry,
    nearest_visible_station,
    station_label,
    summarize_squid_setting,
)
from .schematic import TrackSchematic

if TYPE_CHECKING:
    from ..main_window import MainWindow


class _FlowLayout(QLayout):
    """Wrapping horizontal layout so chips never clip or scroll horizontally."""

    def __init__(self, parent: QWidget | None = None, spacing: int = 6) -> None:
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self._spacing = spacing

    def addItem(self, item: QLayoutItem) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int) -> QLayoutItem | None:
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._do_layout(QRect(0, 0, width, 0), dry_run=True)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._do_layout(rect, dry_run=False)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        size = QSize()
        for item in self._items:
            if item.widget() is not None and item.widget().isHidden():
                continue
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        return size + QSize(margins.left() + margins.right(), margins.top() + margins.bottom())

    def _do_layout(self, rect: QRect, *, dry_run: bool) -> int:
        margins = self.contentsMargins()
        area = rect.adjusted(margins.left(), margins.top(), -margins.right(), -margins.bottom())
        x = area.x()
        y = area.y()
        line_h = 0
        for item in self._items:
            if item.widget() is not None and item.widget().isHidden():
                continue
            hint = item.sizeHint()
            next_x = x + hint.width() + self._spacing
            if next_x - self._spacing > area.right() and line_h > 0:
                x = area.x()
                y = y + line_h + self._spacing
                next_x = x + hint.width() + self._spacing
                line_h = 0
            if not dry_run:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x = next_x
            line_h = max(line_h, hint.height())
        return y + line_h - rect.y() + margins.bottom()


def _repolish(widget: QWidget) -> None:
    style = widget.style()
    if style is not None:
        style.unpolish(widget)
        style.polish(widget)


def _set_prop(widget: QWidget, name: str, value: str) -> None:
    if widget.property(name) != value:
        widget.setProperty(name, value)
        _repolish(widget)


def _set_text(label: QLabel, text: str) -> None:
    if label.text() != text:
        label.setText(text)


def _make_pill(text: str = "", kind: str = "neutral") -> QLabel:
    """A small state chip inside a twin card (styled by the theme's chip rules)."""
    pill = QLabel(text)
    pill.setObjectName("twinPill")
    pill.setProperty("kind", kind)
    pill.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
    return pill


def _set_pill(pill: QLabel, text: str, kind: str) -> None:
    _set_text(pill, text)
    _set_prop(pill, "kind", kind)
    pill.setVisible(bool(text))


class InstrumentTwinPage(QWidget):
    """Read-only, display-only animated digital twin of the 2G long-core instrument."""

    def __init__(
        self,
        window: "MainWindow",
        now_provider: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__()
        self.window = window
        self._store = window.instrument_state
        self._now_provider = now_provider
        self._alarm_signature: tuple[tuple[str, str, str], ...] | None = None
        self._last_synced_version: int | None = None
        self._last_synced_at: float | None = None
        self._label_sync_count: int = 0

        self._timer = QTimer(self)
        self._timer.setInterval(33)
        self._timer.timeout.connect(self._on_tick)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(12)

        # 1. Header: title, plain-language subtitle and one chip per data source.
        self.header = PageHeader(
            "Instrument twin",
            "A live picture of the track, coils and SQUID. Display only; it sends no commands.",
        )
        self._prov_chips: dict[str, QLabel] = {}
        for name in ("Track", "SQUID", "Coils", "Queue"):
            chip = QLabel(f"{name}: no data")
            chip.setObjectName("twinProvChip")
            chip.setProperty("state", "none")
            chip.setAlignment(Qt.AlignmentFlag.AlignCenter)
            chip.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
            self._prov_chips[name] = chip
            self.header.add_chip(chip)
        root.addWidget(self.header)

        # 2. Schematic of the track (takes the free height; the drawing centres itself).
        schematic_card = QFrame()
        schematic_card.setObjectName("twinSchematicCard")
        schematic_layout = QVBoxLayout(schematic_card)
        schematic_layout.setContentsMargins(8, 6, 8, 6)
        self.schematic = TrackSchematic(self._store, now_provider=self._now_provider)
        self.schematic.set_interactive(True)
        self.schematic.target_selected.connect(self._on_target_selected)
        schematic_layout.addWidget(self.schematic)
        target_row = QHBoxLayout()
        target_row.setContentsMargins(6, 0, 6, 0)
        target_row.setSpacing(8)
        self.target_note = QLabel("Click home, a cup or a station to pick a move target.")
        self.target_note.setObjectName("twinSecondary")
        self.target_note.setWordWrap(True)
        self.move_on_home = button("Move from Home...", "secondary", tooltip="Open the Home page with this target selected")
        self.move_on_home.setObjectName("compactButton")
        self.move_on_home.clicked.connect(self._open_home_with_target)
        self.move_on_home.setEnabled(False)
        target_row.addWidget(self.target_note, 1)
        target_row.addWidget(self.move_on_home)
        schematic_layout.addLayout(target_row)
        root.addWidget(schematic_card, 1)

        # 3. Four readout cards (physical units first)
        cards_row = QGridLayout()
        cards_row.setContentsMargins(0, 0, 0, 0)
        cards_row.setHorizontalSpacing(10)
        cards_row.setVerticalSpacing(8)
        self._track_card = self._build_track_card()
        self._coils_card = self._build_coils_card()
        self._squid_card = self._build_squid_card()
        self._queue_card = self._build_queue_card()
        for col, (card, stretch) in enumerate((
            (self._track_card, 11),
            (self._coils_card, 9),
            (self._squid_card, 12),
            (self._queue_card, 10),
        )):
            cards_row.addWidget(card, 0, col)
            cards_row.setColumnStretch(col, stretch)
        root.addLayout(cards_row)

        # 4. Alarm bar
        self._alarm_bar = QFrame()
        self._alarm_bar.setObjectName("twinAlarmBar")
        self._alarm_flow = _FlowLayout(self._alarm_bar, spacing=6)
        self._alarm_flow.setContentsMargins(12, 7, 12, 7)
        root.addWidget(self._alarm_bar)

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
        snap = self._store.snapshot(now)
        if (
            snap.version != self._last_synced_version
            or self._last_synced_at is None
            or abs(now - self._last_synced_at) >= 1.0
        ):
            self._sync_snapshot(snap, now)

    def refresh(self) -> None:
        self._sync_from_store()
        self._sync_selected_target()
        self.schematic.update()

    # ---------- Target selection (select only; the Home page moves) ----------

    def _home_page(self):
        pages = getattr(self.window, "pages", None)
        return pages.get("Overview") if isinstance(pages, dict) else None

    def _sync_selected_target(self) -> None:
        home = self._home_page()
        target = getattr(home, "selected_target", None)
        if target is not None and target != self.schematic.selected_target:
            self.schematic.set_selected_target(target)
        self._show_target(self.schematic.selected_target)
        steps = getattr(self.window, "queue_steps", None) or []
        self.schematic.set_planned_contents({
            step.holder: step.sample.sample_id for step in steps if getattr(step, "holder", None) is not None
        })

    def _on_target_selected(self, target: TrayTargetChoice) -> None:
        home = self._home_page()
        select = getattr(home, "select_target", None)
        if callable(select):
            select(target)
        self._show_target(target)

    def _show_target(self, target: TrayTargetChoice | None) -> None:
        if target is None:
            _set_text(self.target_note, "Click home, a cup or a station to pick a move target.")
            self.move_on_home.setEnabled(False)
            return
        _set_text(self.target_note, f"Selected: {target.label()}. {target.describe()} Nothing moves until you press Move on the Home page.")
        self.move_on_home.setEnabled(self._home_page() is not None)

    def _open_home_with_target(self) -> None:
        target = self.schematic.selected_target
        home = self._home_page()
        if target is not None and home is not None:
            home.select_target(target)
            self.window.show_page("Overview")

    # ---------- Card builders ----------

    def _make_card(self, title: str) -> tuple[QFrame, QVBoxLayout, QHBoxLayout]:
        card = QFrame()
        card.setObjectName("twinCard")
        card.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(6)
        head = QHBoxLayout()
        head.setSpacing(6)
        heading = QLabel(title)
        heading.setObjectName("panelTitle")
        head.addWidget(heading)
        head.addStretch(1)
        layout.addLayout(head)
        return card, layout, head

    def _build_track_card(self) -> QFrame:
        card, layout, _ = self._make_card("Track")
        self._track_pos = QLabel(NOT_READ)
        self._track_pos.setObjectName("twinHeroValue")
        layout.addWidget(self._track_pos)

        chips = QWidget()
        chip_flow = _FlowLayout(chips, spacing=6)
        chip_flow.setContentsMargins(0, 0, 0, 0)
        self._track_uncal_pill = _make_pill("Not calibrated", "uncal")
        self._track_uncal_pill.setToolTip("Steps per cm is not calibrated; positions are estimates")
        self._track_homed_pill = _make_pill("No data", "neutral")
        chip_flow.addWidget(self._track_uncal_pill)
        chip_flow.addWidget(self._track_homed_pill)
        layout.addWidget(chips)

        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(3)
        self._track_speed = self._add_kv(grid, 0, "Speed")
        self._track_rem = self._add_kv(grid, 1, "Remaining")
        self._track_near = self._add_kv(grid, 2, "Nearest")
        layout.addLayout(grid)

        layout.addStretch(1)
        self._track_steps = QLabel()
        self._track_steps.setObjectName("twinSecondary")
        self._track_steps.setWordWrap(True)
        self._track_steps.setToolTip("SMC25 counters: VP is the position register, VG the steps still to travel")
        layout.addWidget(self._track_steps)
        return card

    def _build_coils_card(self) -> QFrame:
        card, layout, _ = self._make_card("AF and ARM coils")
        grid = QGridLayout()
        grid.setContentsMargins(0, 2, 0, 0)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(3)
        grid.setColumnStretch(1, 1)

        self._coil_rows: dict[str, tuple[QLabel, QLabel]] = {}
        for index, kind in enumerate(SHOWN_COILS):
            row = index * 2
            name_lbl = QLabel(kind)
            name_lbl.setObjectName("twinValStrong")
            status_pill = _make_pill("No data", "neutral")
            detail_lbl = QLabel("")
            detail_lbl.setObjectName("twinVal")
            detail_lbl.setWordWrap(True)
            grid.addWidget(name_lbl, row, 0, Qt.AlignmentFlag.AlignVCenter)
            grid.addWidget(status_pill, row, 1, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            grid.addWidget(detail_lbl, row + 1, 1, Qt.AlignmentFlag.AlignTop)
            if index:
                grid.setRowMinimumHeight(row - 1, 22)
            self._coil_rows[kind] = (status_pill, detail_lbl)
        layout.addLayout(grid)

        layout.addStretch(1)
        self._coil_note = QLabel("")
        self._coil_note.setObjectName("twinNote")
        self._coil_note.setWordWrap(True)
        layout.addWidget(self._coil_note)
        return card

    def _build_squid_card(self) -> QFrame:
        card, layout, head = self._make_card("SQUID (a.u.)")
        self._squid_status_pill = _make_pill("No data", "neutral")
        head.addWidget(self._squid_status_pill)

        grid = QGridLayout()
        grid.setContentsMargins(0, 2, 0, 0)
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(4)
        grid.setColumnStretch(1, 1)

        self._squid_rows: dict[str, tuple[QLabel, QLabel]] = {}
        for row, axis in enumerate(("x", "y", "z")):
            ax_lbl = QLabel(axis.upper())
            ax_lbl.setObjectName("twinValStrong")
            val_lbl = QLabel(NOT_READ)
            val_lbl.setObjectName("twinMono")
            lock_pill = _make_pill("", "neutral")
            lock_pill.setVisible(False)
            lock_pill.setToolTip("Flux-locked loop state (2G reply LC or LO)")
            grid.addWidget(ax_lbl, row, 0)
            grid.addWidget(val_lbl, row, 1)
            grid.addWidget(lock_pill, row, 2)
            self._squid_rows[axis] = (val_lbl, lock_pill)
        layout.addLayout(grid)

        self._squid_jumps = QLabel("")
        self._squid_jumps.setObjectName("twinPill")
        self._squid_jumps.setProperty("kind", "warn")
        self._squid_jumps.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self._squid_jumps.setVisible(False)
        layout.addWidget(self._squid_jumps, 0, Qt.AlignmentFlag.AlignLeft)

        layout.addStretch(1)
        self._squid_meta = QLabel("")
        self._squid_meta.setObjectName("twinNote")
        self._squid_meta.setWordWrap(True)
        layout.addWidget(self._squid_meta)
        return card

    def _build_queue_card(self) -> QFrame:
        card, layout, head = self._make_card("Queue")
        self._queue_state_pill = _make_pill("Idle", "neutral")
        head.addWidget(self._queue_state_pill)

        self._queue_line = QLabel("No active queue")
        self._queue_line.setObjectName("twinValStrong")
        self._queue_line.setWordWrap(True)
        layout.addWidget(self._queue_line)

        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(3)
        self._queue_action = self._add_kv(grid, 0, "Action")
        self._queue_prog = self._add_kv(grid, 1, "Step")
        self._queue_daq = self._add_kv(grid, 2, "Readings")
        layout.addLayout(grid)
        layout.addStretch(1)
        return card

    @staticmethod
    def _add_kv(grid: QGridLayout, row: int, key: str) -> QLabel:
        k_lbl = QLabel(key)
        k_lbl.setObjectName("twinKey")
        v_lbl = QLabel("None")
        v_lbl.setObjectName("twinVal")
        v_lbl.setWordWrap(True)
        grid.addWidget(k_lbl, row, 0, Qt.AlignmentFlag.AlignTop)
        grid.addWidget(v_lbl, row, 1, Qt.AlignmentFlag.AlignTop)
        grid.setColumnStretch(1, 1)
        return v_lbl

    # ---------- Snapshot synchronization ----------

    def _sync_from_store(self) -> None:
        now = self._now_provider()
        snap = self._store.snapshot(now)
        self._sync_snapshot(snap, now)

    def _sync_snapshot(self, snap: InstrumentState, now: float) -> None:
        readout = track_readout(snap.track, snap.geometry, now)
        self._last_synced_version = snap.version
        self._last_synced_at = now
        self._label_sync_count += 1

        self._update_provenance(snap, readout, now)
        self._update_track_card(snap, readout)
        self._update_coils_card(snap)
        self._update_squid_card(snap)
        self._update_queue_card(snap)
        self._update_alarms(snap.alarms)

    def _update_provenance(self, snap: InstrumentState, readout: TrackReadout, now: float) -> None:
        track_prov = snap.track.provenance
        track_t = snap.track.last.t if snap.track.last else None
        if readout.stale:
            age = format_age(now, track_t)
            self._set_prov("Track", f"Track: stale, {age}" if age else "Track: stale", "stale")
        else:
            extra = format_playback(readout.playback_speed) if track_prov is Provenance.SIMULATED else ""
            self._set_prov_from("Track", track_prov, track_t, now, extra=extra)

        self._set_prov_from("SQUID", snap.squid.provenance, snap.squid.t, now)
        c_prov, c_t = coils_provenance(snap.coils)
        self._set_prov_from("Coils", c_prov, c_t, now)
        self._set_prov_from("Queue", snap.queue.provenance, snap.queue.t, now)

    def _set_prov_from(
        self,
        name: str,
        prov: Provenance,
        timestamp: float | None,
        now: float,
        *,
        extra: str = "",
    ) -> None:
        if prov is Provenance.NONE:
            self._set_prov(name, f"{name}: no data", "none")
            return
        state = "live" if prov is Provenance.LIVE else "simulated"
        parts = [prov.value.lower()]
        if extra:
            parts.append(extra)
        age = format_age(now, timestamp)
        if age:
            parts.append(age)
        self._set_prov(name, f"{name}: {', '.join(parts)}", state)

    def _set_prov(self, name: str, text: str, state: str) -> None:
        chip = self._prov_chips[name]
        _set_text(chip, text)
        _set_prop(chip, "state", state)

    def _update_track_card(self, snap: InstrumentState, readout: TrackReadout) -> None:
        sample = snap.track.last
        self._track_uncal_pill.setVisible(not readout.units_calibrated)

        if sample is None:
            _set_pill(self._track_homed_pill, "No data", "neutral")
        elif sample.homed:
            _set_pill(self._track_homed_pill, "Homed", "good")
        else:
            _set_pill(self._track_homed_pill, "Not homed", "warn")

        _set_text(self._track_pos, format_cm(readout.position_cm, readout.units_calibrated))

        if sample is None:
            speed_txt = NOT_READ
        elif sample.moving:
            direction = f" {readout.direction}" if readout.direction else ""
            speed_txt = f"{readout.speed_cm_s:.1f} cm/s{direction}"
        else:
            speed_txt = "Stopped"
        _set_text(self._track_speed, speed_txt)

        _set_text(self._track_rem, format_cm(readout.remaining_cm, readout.units_calibrated))

        if readout.position_cm is not None:
            station, offset = nearest_visible_station(readout.position_cm, snap.geometry)
            name = station_label(station)
            near_txt = f"At {name}" if abs(offset) < 0.05 else f"{offset:+.1f} cm from {name}"
        else:
            near_txt = NOT_READ
        _set_text(self._track_near, near_txt)
        _set_text(self._track_steps, format_track_telemetry(readout))

    def _update_coils_card(self, snap: InstrumentState) -> None:
        any_unverified = False
        for kind in SHOWN_COILS:
            pill, detail = self._coil_rows[kind]
            coil: CoilState | None = snap.coils.get(kind)
            if coil is None or coil.provenance is Provenance.NONE:
                _set_pill(pill, "No data", "neutral")
                _set_text(detail, "")
                continue

            status = display_status(coil.status) or "Unknown"
            _set_pill(pill, status, self._coil_pill_kind(kind, coil.status))

            parts: list[str] = []
            if coil.axis:
                parts.append(coil.axis)
            amp = format_coil_amplitude(coil, verbose=False)
            if amp:
                parts.append(amp)
                if coil.unit and not coil.unit_verified:
                    any_unverified = True
            _set_text(detail, ", ".join(parts))

        note = "(?) unit not yet verified on the hardware" if any_unverified else ""
        _set_text(self._coil_note, note)
        self._coil_note.setVisible(bool(note))

    @staticmethod
    def _coil_pill_kind(kind: str, status: str) -> str:
        if kind == "AF":
            if status in {"Ramp Up", "Tracking", "Ramp Down"}:
                return "active"
            if status == "Zero":
                return "good"
        elif kind == "ARM":
            if status in {"Axial ON", "Trans. ON"}:
                return "teal"
        return "neutral"

    def _update_squid_card(self, snap: InstrumentState) -> None:
        squid = snap.squid
        if squid.provenance is Provenance.NONE:
            _set_pill(self._squid_status_pill, "No data", "neutral")
        else:
            _set_pill(
                self._squid_status_pill,
                display_status(squid.status) or "Unknown",
                "teal" if squid.status == "DAQ On" else "neutral",
            )

        jumps: list[str] = []
        for axis_name in ("x", "y", "z"):
            axis = getattr(squid, axis_name)
            val_lbl, lock_pill = self._squid_rows[axis_name]
            _set_text(val_lbl, format_squid_value(axis))
            lock_txt, lock_kind = format_squid_lock(axis)
            _set_pill(lock_pill, lock_txt, lock_kind)
            if axis.flux_jumps:
                jumps.append(f"{axis_name.upper()} {axis.flux_jumps}")
        _set_text(self._squid_jumps, f"Flux jumps: {', '.join(jumps)}" if jumps else "")
        self._squid_jumps.setVisible(bool(jumps))

        rng = summarize_squid_setting(squid, "range")
        flt = summarize_squid_setting(squid, "filter")
        slw = summarize_squid_setting(squid, "slew")
        if rng or flt or slw:
            meta = f"Range {rng or 'not read'}; filter {flt or 'not read'}; slew {slw or 'not read'}"
        else:
            meta = "Range, filter and slew not read"
        if squid.position_cm is not None:
            meta = f"{meta}; core at {squid.position_cm:.1f} cm"
        _set_text(self._squid_meta, meta)

    def _update_queue_card(self, snap: InstrumentState) -> None:
        q = snap.queue
        state = q.run_state or "Idle"
        state_kind = {
            "Running": "teal",
            "Completed": "good",
            "Paused": "warn",
            "Stopping": "warn",
            "Failed": "danger",
            "Aborted": "danger",
        }.get(state, "neutral")
        _set_pill(self._queue_state_pill, state, state_kind)

        if q.queue_line_total > 0:
            line = f"Line {q.queue_line_index} of {q.queue_line_total}"
            if q.sample_id:
                line = f"{line}: {q.sample_id}"
        elif q.sample_id:
            line = f"Sample {q.sample_id}"
        else:
            line = "No active queue"
        _set_text(self._queue_line, line)

        if q.action_total > 0:
            action = f"{q.action_index} of {q.action_total}"
            if q.action_name:
                action = f"{action}: {q.action_name}"
        else:
            action = q.action_name or "None"
        _set_text(self._queue_action, action)
        _set_text(self._queue_prog, q.program_state or "None")

        if q.daq_total > 0:
            daq = f"{q.daq_type or 'Sample'} {q.daq_index} of {q.daq_total}"
        else:
            daq = "None"
        _set_text(self._queue_daq, daq)

    def _update_alarms(self, alarms: tuple[Alarm, ...]) -> None:
        sig = tuple((a.severity, a.code, a.message) for a in alarms)
        if sig == self._alarm_signature:
            return
        self._alarm_signature = sig

        while self._alarm_flow.count():
            item = self._alarm_flow.takeAt(0)
            if item is not None and item.widget() is not None:
                widget = item.widget()
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()

        faults = [a for a in alarms if a.severity == "fault"]
        warnings = [a for a in alarms if a.severity == "warning"]
        infos = [a for a in alarms if a.severity not in {"fault", "warning"}]

        if not faults and not warnings:
            self._add_alarm_chip("No alarms", "ok")
        for alarm in faults:
            self._add_alarm_chip(f"Fault: {alarm.message}", "fault")
        for alarm in warnings:
            self._add_alarm_chip(f"Warning: {alarm.message}", "warning")
        for alarm in infos:
            self._add_alarm_chip(alarm.message, "info")
        self._alarm_flow.invalidate()
        self._alarm_bar.updateGeometry()

    def _add_alarm_chip(self, text: str, severity: str) -> None:
        chip = QLabel(text)
        chip.setObjectName("twinAlarmChip")
        chip.setProperty("severity", severity)
        chip.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self._alarm_flow.addWidget(chip)
