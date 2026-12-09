"""Results: live paleomagnetic view per sample (equal-area, orthogonal, decay, steps).

The RAPID control's result views as movable panels: an equal-area net, an
orthogonal (Zijderveld) plot, the decay plot and the step table. Panels can
be dragged, tabbed, floated, resized and hidden (Panels menu, Reset layout).
One step selection is shared by every plot and the table.

While a run is active the page can follow it (Follow run: On), switching to
the sample being measured; with follow Off the chosen sample stays, its
plots still update, and other samples show a count of new readings.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QComboBox, QHBoxLayout, QHeaderView, QLabel, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from ..services.demag_series import (
    FRAME_HELP, FRAME_LABELS, FRAMES, GEOGRAPHIC, SPECIMEN, TILT_CORRECTED, ZIJDERVELD_AXES, DemagStep,
    PositionSeries, SampleSeries, SeriesBuilder, zijderveld_points,
)
from .dock_layout import DockArea, settings_for
from .paleomag_plots import DecayPlot, DecayPoint, DirectionPoint, EqualAreaPlot, OrthoPoint, ZijderveldPlot
from .widgets import (
    PageHeader, SegmentedControl, WorkPanel, button, chip, configure_table, mono_table_item, set_chip,
    set_status_pill, status_pill,
)

if TYPE_CHECKING:
    from .main_window import MainWindow

UNIT = "a.u."
_RUN_STATE_TEXT = {"Completed": "DONE", "Aborted": "ABORTED", "Failed": "FAILED", "Interrupted": "INTERRUPTED"}
_DOCK_STYLE = """
QMainWindow#dockArea_results { background: transparent; }
QDockWidget { font-weight: 600; }
QDockWidget::title { padding: 6px 10px 2px 10px; background: transparent; }
"""


def _field_label(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("fieldLabel")
    return label


def _angle(value: float | None) -> str:
    return "" if value is None else f"{value:.1f}"


def _run_label(record: dict[str, Any], live_run: str) -> str:
    started = str(record.get("started_at", ""))[:16].replace("T", " ")
    short = str(record.get("run_id", ""))[:8]
    state = "Live" if record.get("run_id") == live_run else str(record.get("state", ""))
    return f"{started}  {state}, run {short}" if started else f"{state}, run {short}"


def _step_tooltip(step: DemagStep, frame: str) -> str:
    vector = step.vector(frame)
    lines = [f"Step {step.number}: {step.treatment.label}"]
    if vector is not None and vector.declination_deg is not None:
        lines.append(f"Dec {vector.declination_deg:.1f}°   Inc {vector.inclination_deg:.1f}°")
    ratio = f"   M/M0 {step.m_over_m0:.3f}" if step.m_over_m0 is not None else ""
    lines.append(f"M {step.intensity:.4g} {UNIT}{ratio}")
    lines.append(f"{step.n} reading{'s' if step.n != 1 else ''}")
    return "\n".join(lines)


def _step_row(step: DemagStep, frame: str) -> dict[str, Any]:
    """The CSV export columns of one plotted step."""
    vector = step.vector(frame)
    return {
        "Step": step.number, "Treatment": step.treatment.label, "Frame": FRAME_LABELS[frame],
        "Dec": vector.declination_deg if vector else None, "Inc": vector.inclination_deg if vector else None,
        "M": step.intensity, "M/M0": step.m_over_m0,
    }


def _set_items(combo: QComboBox, items: list[tuple[Any, str]], selected: Any) -> None:
    """Replace a combo's items only when they changed, and select ``selected`` without signals."""
    combo.blockSignals(True)
    current = [(combo.itemData(i), combo.itemText(i)) for i in range(combo.count())]
    if current != items:
        combo.clear()
        for data, text in items:
            combo.addItem(text, data)
    index = next((i for i, (data, _) in enumerate(items) if data == selected), 0 if items else -1)
    combo.setCurrentIndex(index)
    combo.blockSignals(False)


class _TableKeys(QObject):
    """Esc in the step table clears the selection."""

    def __init__(self, page: "ResultsPage") -> None:
        super().__init__(page)
        self.page = page

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
            self.page.select_step(None)
            return True
        return False


class ResultsPage(QWidget):
    THROTTLE_MS = 250
    HEADERS = ("#", "Treatment", "Dec", "Inc", "M", "M/M0", "N")
    HEADER_TIPS = (
        "Step: measurement number of the sample", "Treatment state when measured", "Declination (degrees)",
        "Inclination (degrees, positive down)", f"Moment ({UNIT})", "Moment relative to the first step",
        "Readings averaged",
    )
    PANELS = ("equal_area", "orthogonal", "decay", "steps")

    def __init__(self, window: "MainWindow") -> None:
        super().__init__()
        self.window = window
        self.builder = SeriesBuilder()
        self._run_builder: SeriesBuilder | None = None
        self._active_builder = self.builder
        self._runs: list[dict[str, Any]] = []
        self._runs_loaded_for: tuple | None = None
        self._live_run = ""
        self._follow = True
        self._follow_note = ""
        self._sample: str | None = None
        self._position: float | None = None
        self._seen: dict[str, int] = {}
        self._preferred_frame = SPECIMEN
        self._stale = True
        self.selected_step: int | None = None
        self.series: SampleSeries | None = None
        self.shown: PositionSeries | None = None
        self.frame = SPECIMEN
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(self.THROTTLE_MS)
        self._timer.timeout.connect(self.update_view)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)
        self.header = PageHeader(
            "Results", "Directions and demagnetization per sample. Inclination positive down; moment in a.u.",
        )
        self.panels_button = button("Panels", "secondary", tooltip="Show or hide panels, or reset their arrangement")
        self.header.add_action(self.panels_button)
        self.frame_switch = SegmentedControl([(frame, FRAME_LABELS[frame]) for frame in FRAMES], SPECIMEN)
        self.frame_switch.setToolTip("Coordinate system of every plot and the step table")
        self.frame_switch.on_change(self._frame_chosen)
        self.header.add_action(self.frame_switch)
        self.status_pill = self.header.add_chip(status_pill("No data", "none"))
        self.follow_chip = self.header.add_chip(chip("", "accent"))
        self.follow_chip.setVisible(False)
        self.summary = self.header.add_chip(chip("No sample readings"))
        self.frame_chip = self.header.add_chip(chip("", "warning"))
        self.frame_chip.setVisible(False)
        self.note_chip = self.header.add_chip(chip("", "neutral"))
        self.note_chip.setVisible(False)
        root.addWidget(self.header)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(6)
        self.run_combo = QComboBox()
        self.run_combo.setMinimumWidth(140)
        self.run_combo.setToolTip("Results of one run, or of every run in this workspace")
        self.sample_combo = QComboBox()
        self.sample_combo.setMinimumWidth(130)
        self.sample_combo.setToolTip("Samples with readings, most recently measured first; '+N new' counts readings not seen yet")
        self.previous_button = button("‹", "secondary", tooltip="Previous sample (Ctrl+Left or Page Up)")
        self.next_button = button("›", "secondary", tooltip="Next sample (Ctrl+Right or Page Down)")
        for control in (self.previous_button, self.next_button):
            control.setFixedWidth(32)
            control.setAccessibleName(control.toolTip().split(" (")[0])
        self.position_combo = QComboBox()
        self.position_combo.setMinimumWidth(110)
        self.position_combo.setToolTip("All positions: mean of the positions; the net shows one point per position")
        self.follow_switch = SegmentedControl([("on", "On"), ("off", "Off")], "on")
        self.follow_switch.setToolTip("On: during a run, show the sample being measured. Off: stay on the sample you chose.")
        self.follow_switch.on_change(lambda key: self.set_follow(key == "on"))
        toolbar.addWidget(_field_label("Run"))
        toolbar.addWidget(self.run_combo, 2)
        toolbar.addSpacing(6)
        toolbar.addWidget(_field_label("Sample"))
        toolbar.addWidget(self.previous_button)
        toolbar.addWidget(self.sample_combo, 2)
        toolbar.addWidget(self.next_button)
        toolbar.addSpacing(6)
        toolbar.addWidget(_field_label("Position"))
        toolbar.addWidget(self.position_combo, 2)
        toolbar.addSpacing(10)
        toolbar.addWidget(_field_label("Follow run"))
        toolbar.addWidget(self.follow_switch)
        root.addLayout(toolbar)

        self.equal_area = EqualAreaPlot()
        self.zijderveld = ZijderveldPlot()
        self.decay = DecayPlot()
        self.decay_switch = SegmentedControl([("normalized", "M/M0"), ("moment", "Moment")], "normalized")
        self.decay_switch.setToolTip("Moment relative to the first step (NRM), or the moment itself")
        self.decay_switch.on_change(lambda key: self.decay.set_normalized(key == "normalized"))
        self.decay.mode_changed.connect(lambda normalized: self.decay_switch.set_value("normalized" if normalized else "moment"))

        self.table = QTableWidget(0, len(self.HEADERS))
        self.table.setHorizontalHeaderLabels(list(self.HEADERS))
        configure_table(self.table, row_height=28, stretch=False, empty_text="No steps for this sample yet")
        header = self.table.horizontalHeader()
        header.setMinimumSectionSize(24)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        for column in (0, 1, 6):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        for column, tip in enumerate(self.HEADER_TIPS):
            self.table.horizontalHeaderItem(column).setToolTip(tip)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.table.setStyleSheet("QTableWidget::item { padding: 3px 5px; }")
        self.table.installEventFilter(_TableKeys(self))
        self.table_caption = QLabel("")
        self.table_caption.setObjectName("fieldLabel")

        self.dock = DockArea("results", settings_for(window))
        self.dock.setStyleSheet(_DOCK_STYLE)
        self.dock.add_panel("equal_area", "Equal area", self._card(self.equal_area))
        self.dock.add_panel("orthogonal", "Orthogonal projection", self._card(self.zijderveld))
        self.dock.add_panel("decay", "Decay", self._card(self.decay, self.decay_switch))
        self.dock.add_panel("steps", "Steps", self._card(self.table, self.table_caption, left=True))
        # Default: equal-area and orthogonal above, decay and the step table below.
        self.dock.split("equal_area", "orthogonal", "horizontal")
        self.dock.split("equal_area", "decay", "vertical")
        self.dock.split("orthogonal", "steps", "vertical")
        self.dock.set_sizes(["equal_area", "orthogonal"], [1000, 1000], "horizontal")
        self.dock.set_sizes(["equal_area", "decay"], [1000, 1000], "vertical")
        self.dock.finish()
        self.panels_button.setMenu(self.dock.panels_menu(self.panels_button))
        root.addWidget(self.dock, 1)

        self.run_combo.currentIndexChanged.connect(lambda _index: self.update_view())
        self.sample_combo.activated.connect(lambda index: self.pick_sample(self.sample_combo.itemData(index)))
        self.previous_button.clicked.connect(lambda: self.step_sample(-1))
        self.next_button.clicked.connect(lambda: self.step_sample(1))
        self.position_combo.currentIndexChanged.connect(self._position_chosen)
        for plot in (self.equal_area, self.zijderveld, self.decay):
            plot.activated.connect(self._activated)
            plot.navigate.connect(self.move_selection)
            plot.clear_requested.connect(lambda: self.select_step(None))
        self.table.currentCellChanged.connect(lambda row, *_: self._row_chosen(row))
        for keys, delta in (("Ctrl+Left", -1), ("PgUp", -1), ("Ctrl+Right", 1), ("PgDown", 1)):
            shortcut = QShortcut(QKeySequence(keys), self)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(lambda d=delta: self.step_sample(d))

    @staticmethod
    def _card(widget: QWidget, top: QWidget | None = None, *, left: bool = False) -> WorkPanel:
        card = WorkPanel("", margins=8)
        if top is not None:
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            if not left:
                row.addStretch()
            row.addWidget(top)
            if left:
                row.addStretch()
            card.body.addLayout(row)
        card.body.addWidget(widget, 1)
        return card

    # ------------------------------------------------------------ follow
    @property
    def follow_live(self) -> bool:
        return self._follow

    def set_follow(self, on: bool, *, note: str = "") -> None:
        """Follow the running sample (On) or stay on the operator's sample (Off)."""
        self._follow = bool(on)
        self._follow_note = "" if on else note
        self.follow_switch.set_value("on" if on else "off")
        if on:
            self.update_view()  # jump to the live sample
        else:
            self._update_follow_chip()

    def pick_sample(self, sample_id: str | None) -> None:
        """The operator chose a sample: follow turns off so the choice stays."""
        if not sample_id:
            return
        if self._follow:
            self.set_follow(False, note="picked")
        if sample_id != self._sample:
            self._sample = sample_id
            self.selected_step = None
        self.update_view()

    def step_sample(self, delta: int) -> None:
        """Previous (-1) or next (+1) sample in the picker's order."""
        samples = [self.sample_combo.itemData(i) for i in range(self.sample_combo.count())]
        if not samples:
            return
        index = samples.index(self._sample) if self._sample in samples else 0
        self.pick_sample(samples[max(0, min(len(samples) - 1, index + delta))])

    # ------------------------------------------------------------ refresh
    def refresh(self) -> None:
        """Called by the window on changes and on every new reading (throttled while running)."""
        if not self.isVisible():
            self._stale = True
            return
        if self.window.engine.active:
            if not self._timer.isActive():
                self._timer.start()
            return
        self._timer.stop()
        self.update_view()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._stale:
            self.update_view()

    def _load_runs(self) -> None:
        engine = self.window.engine
        key = (engine.active, engine.run_id, engine.state)
        if engine.active and key == self._runs_loaded_for:
            return
        try:
            self._runs = self.window.repository.list_runs()
        except OSError:
            self._runs = []
        self._runs_loaded_for = key

    def _plans(self) -> dict[str, Any]:
        plans = {str(record.get("run_id")): record.get("plan") for record in self._runs}
        live = getattr(self.window, "_run_record", None)
        if live:
            plans[str(live.get("run_id"))] = live.get("plan")
        return plans

    def _live(self) -> tuple[str, str] | None:
        """(sample_id, run_id) of the newest reading of the active run."""
        engine = self.window.engine
        latest = self.builder.latest
        if engine.active and latest and latest[1] == engine.run_id:
            return latest
        return None

    def update_view(self) -> None:
        self._stale = False
        engine = self.window.engine
        if engine.active and engine.run_id != self._live_run:
            self._live_run = engine.run_id
            self._follow, self._follow_note = True, ""  # every new run starts by following its sample
            self.follow_switch.set_value("on")
        self._load_runs()
        plans = self._plans()
        self.builder.set_plans(plans)
        self.builder.sync(self.window.results)
        live = self._live()
        if self._follow and live and self.run_combo.currentData():
            self.run_combo.blockSignals(True)
            self.run_combo.setCurrentIndex(0)  # following needs every run in view
            self.run_combo.blockSignals(False)
        self._fill_runs()
        run_id = self.run_combo.currentData()
        builder = self.builder
        if run_id:
            if self._run_builder is None or self._run_builder.run_id != run_id:
                self._run_builder = SeriesBuilder(run_id=run_id)
            self._run_builder.set_plans(plans)
            if run_id in self.builder.run_ids():
                self._run_builder.sync(self.window.results)
            else:
                record = next((r for r in self._runs if r.get("run_id") == run_id), {})
                self._run_builder.sync(record.get("results") or [])
            builder = self._run_builder
        self._active_builder = builder
        self._fill_samples(builder, live)
        self.series = builder.series(self._sample) if self._sample else None
        self._fill_positions()
        self._render()

    def _fill_runs(self) -> None:
        live = self.window.engine.run_id if self.window.engine.active else ""
        items = [(None, "All runs")] + [(str(r.get("run_id")), _run_label(r, live)) for r in self._runs]
        _set_items(self.run_combo, items, self.run_combo.currentData())

    def _fill_samples(self, builder: SeriesBuilder, live: tuple[str, str] | None) -> None:
        samples = builder.samples()
        active = self.window.engine.active
        for name in samples:
            # Readings already there when the page first sees a sample are not "new",
            # except during a run: then everything after the run started is new.
            self._seen.setdefault(name, 0 if active else builder.reading_count(name))
        selected = self._sample
        if self._follow and live and live[0] in samples and selected != live[0]:
            selected = live[0]
            self.selected_step = None
            self._position = None
        if selected not in samples:
            selected = samples[0] if samples else None
            self.selected_step = None
        self._sample = selected
        if selected:
            self._seen[selected] = builder.reading_count(selected)
        items = []
        for name in samples:
            new = builder.reading_count(name) - self._seen.get(name, 0)
            items.append((name, f"{name}   +{new} new" if new > 0 and name != selected else name))
        _set_items(self.sample_combo, items, selected)
        self.sample_combo.setEnabled(bool(samples))
        index = samples.index(selected) if selected in samples else -1
        self.previous_button.setEnabled(index > 0)
        self.next_button.setEnabled(0 <= index < len(samples) - 1)

    def new_readings(self, sample_id: str) -> int:
        """Readings of a sample the operator has not looked at yet."""
        return max(0, self._active_builder.reading_count(sample_id) - self._seen.get(sample_id, 0))

    def _fill_positions(self) -> None:
        series = self.series
        if series is None or series.position(self._position) is None:
            self._position = None
        items = [(None, "All positions")] + [(p.position_mm, p.label) for p in (series.positions if series else ())]
        _set_items(self.position_combo, items, self._position)
        self.position_combo.setEnabled(bool(series and len(series.positions) > 1))

    # ------------------------------------------------------------- render
    def _effective_frame(self) -> str:
        series = self.series
        if series is None or series.frame_available(self._preferred_frame):
            return self._preferred_frame
        for frame in (GEOGRAPHIC, SPECIMEN) if self._preferred_frame == TILT_CORRECTED else (SPECIMEN,):
            if series.frame_available(frame):
                return frame
        return SPECIMEN

    def _render(self) -> None:
        series = self.series
        for frame, control in self.frame_switch.buttons.items():
            reason = series.frame_reason(frame) if series else None
            control.setEnabled(series is None or reason is None)
            help_text = FRAME_HELP.get(reason or "", "")
            control.setToolTip(
                f"{FRAME_LABELS[frame]} {help_text}" if reason and help_text else f"Show the {FRAME_LABELS[frame].lower()} frame"
            )
        self.frame = self._effective_frame()
        self.frame_switch.set_value(self.frame)
        if self.frame != self._preferred_frame and series is not None:
            reason = series.frame_reason(self._preferred_frame) or ""
            preferred = FRAME_LABELS[self._preferred_frame].lower()
            set_chip(self.frame_chip, f"Showing {FRAME_LABELS[self.frame].lower()}: {preferred} {FRAME_HELP.get(reason, '')}", "warning")
            self.frame_chip.setVisible(True)
        else:
            self.frame_chip.setVisible(False)
        note = " ".join(series.notes) if series else ""
        set_chip(self.note_chip, note)
        self.note_chip.setVisible(bool(note))
        self._update_status()
        self._update_follow_chip()

        if series is None:
            self.shown = None
        elif self._position is None:
            self.shown = series.mean_series()
        else:
            self.shown = series.position(self._position)
        if self.shown is not None and self.selected_step not in {s.number for s in self.shown.steps}:
            self.selected_step = None
        empty = "No sample readings yet. Run a queue to see results here." if not self.builder.samples() else "No measurements for this sample yet"
        for plot in (self.equal_area, self.zijderveld, self.decay):
            plot.set_empty_text(empty)
        self._render_equal_area()
        self._render_zijderveld()
        self._render_decay()
        self._render_table()
        self._render_selection()

    def _update_status(self) -> None:
        series = self.series
        if series is None:
            set_status_pill(self.status_pill, "No data", "none")
            set_chip(self.summary, "No sample readings")
            return
        engine = self.window.engine
        latest_run = series.run_ids[-1] if series.run_ids else ""
        if engine.active and engine.run_id in series.run_ids:
            set_status_pill(self.status_pill, f"LIVE - run {engine.run_id[:8]}", "live")
        else:
            record = next((r for r in self._runs if r.get("run_id") == latest_run), {})
            state = str(record.get("state", ""))
            text = _RUN_STATE_TEXT.get(state, "SIMULATED" if record.get("mode") == "simulation" else "DONE")
            tone = "stale" if state in ("Aborted", "Failed", "Interrupted") else "simulated"
            set_status_pill(self.status_pill, f"{text} - run {latest_run[:8]}" if latest_run else text, tone)
        steps = len(series.step_choices())
        positions = len(series.positions)
        mode = f"{series.mode.lower()}, " if series.mode else ""
        set_chip(self.summary, f"{mode}{steps} step{'s' if steps != 1 else ''}, {positions} position{'s' if positions != 1 else ''}, {series.reading_count} readings")

    def _update_follow_chip(self) -> None:
        live = self._live()
        if self._follow:
            if not self.window.engine.active:
                self.follow_chip.setVisible(False)
                return
            if live:
                sample, run_id = live
                done = self.builder.measured_steps(sample, run_id)
                planned = self.builder.planned_steps(sample, run_id)
                progress = f"step {done} of {planned}" if planned else f"step {done}"
                set_chip(self.follow_chip, f"Following {sample}, {progress}", "accent")
            else:
                set_chip(self.follow_chip, "Following the run, waiting for readings", "accent")
        else:
            if not self._sample:
                self.follow_chip.setVisible(False)
                return
            text = f"Manual: {self._sample}"
            if self._follow_note == "picked":
                text += " (follow turned off)"
            set_chip(self.follow_chip, text, "neutral")
        self.follow_chip.setVisible(True)

    def _render_equal_area(self) -> None:
        frame, series = self.frame, self.series
        if series is not None and self._position is None and len(series.positions) > 1:
            number = self.selected_step or series.latest_step
            points = []
            treatment = ""
            for position, step in series.positions_at_step(number) if number else ():
                vector = step.vector(frame)
                if vector is None or vector.declination_deg is None:
                    continue
                treatment = step.treatment.label
                row = {**_step_row(step, frame), "Position (mm)": position.position_mm}
                points.append(DirectionPoint(("pos", position.position_mm), vector.declination_deg, vector.inclination_deg,
                                             "", f"{position.label}\n" + _step_tooltip(step, frame), row))
            self.equal_area.set_points(points, connect=False)
            self.equal_area.set_caption(f"Step {number}, {treatment}: one point per position" if points else "")
            return
        points = []
        for step in self.shown.steps if self.shown else ():
            vector = step.vector(frame)
            if vector is not None and vector.declination_deg is not None:
                points.append(DirectionPoint(("step", step.number), vector.declination_deg, vector.inclination_deg,
                                             step.treatment.value_text, _step_tooltip(step, frame), _step_row(step, frame)))
        self.equal_area.set_points(points, connect=True)
        self.equal_area.set_caption(f"Demagnetization path, {self.shown.label.lower()}" if self.shown else "")

    def _render_zijderveld(self) -> None:
        frame = self.frame
        points = []
        for step in self.shown.steps if self.shown else ():
            vector = step.vector(frame)
            if vector is None:
                continue
            horizontal, vertical = zijderveld_points(vector)
            points.append(OrthoPoint(("step", step.number), horizontal, vertical, step.treatment.value_text,
                                     _step_tooltip(step, frame), _step_row(step, frame)))
        self.zijderveld.set_points(points, ZIJDERVELD_AXES[frame], UNIT)
        self.zijderveld.set_caption(f"{FRAME_LABELS[frame]}, {self.shown.label.lower()}" if self.shown else "")

    def _render_decay(self) -> None:
        steps = list(self.shown.steps) if self.shown else []
        treated = [s.treatment for s in steps if s.treatment.kind not in ("NRM", "")]
        units = {(t.kind, t.unit) for t in treated}
        numeric = len(units) == 1 and all(t.value is not None for t in treated) and all(s.treatment.known for s in steps)
        points = []
        for index, step in enumerate(steps):
            if numeric:
                x = step.treatment.value if step.treatment.kind != "NRM" else 0.0
            else:
                x = float(index)
            points.append(DecayPoint(("step", step.number), x or 0.0, step.m_over_m0, step.intensity,
                                     step.treatment.value_text, _step_tooltip(step, self.frame), _step_row(step, self.frame)))
        if numeric:
            kind, unit = next(iter(units))
            name = {"TH": "Temperature"}.get(kind, f"{kind} field")
            self.decay.set_points(points, f"{name} ({unit})" if unit else name, unit=UNIT)
        else:
            self.decay.set_points(points, "Step (treatment)", unit=UNIT, categorical=[s.treatment.value_text for s in steps])
        self.decay.set_caption(self.shown.label if self.shown else "")

    def _render_table(self) -> None:
        steps = list(self.shown.steps) if self.shown else []
        self.table.blockSignals(True)
        self.table.setRowCount(len(steps))
        for row, step in enumerate(steps):
            vector = step.vector(self.frame)
            cells = (
                (str(step.number), True), (step.treatment.label, False),
                (_angle(vector.declination_deg if vector else None), True),
                (_angle(vector.inclination_deg if vector else None), True),
                (f"{step.intensity:.4g}", True),
                ("" if step.m_over_m0 is None else f"{step.m_over_m0:.3f}", True),
                (str(step.n), True),
            )
            for column, (text, right) in enumerate(cells):
                item = mono_table_item(text, align_right=right) if column != 1 else QTableWidgetItem(text)
                item.setData(Qt.ItemDataRole.UserRole, step.number)
                item.setToolTip(_step_tooltip(step, self.frame))
                self.table.setItem(row, column, item)
        self.table.blockSignals(False)
        self.table_caption.setText(self.shown.label if self.shown else "")

    # -------------------------------------------------------- selection
    def select_step(self, number: int | None) -> None:
        """Select one step everywhere (None clears; the net then shows the latest step)."""
        self.selected_step = number
        if self.series is not None and self._position is None and len(self.series.positions) > 1:
            self._render_equal_area()
        self._render_selection()

    def move_selection(self, delta: int) -> None:
        numbers = [step.number for step in self.shown.steps] if self.shown else []
        if not numbers:
            return
        if self.selected_step in numbers:
            index = max(0, min(len(numbers) - 1, numbers.index(self.selected_step) + delta))
        else:
            index = len(numbers) - 1 if delta < 0 else 0
        self.select_step(numbers[index])

    def _render_selection(self) -> None:
        key = ("step", self.selected_step) if self.selected_step is not None else None
        self.equal_area.set_highlight(key if self.equal_area.connect else None)
        self.zijderveld.set_highlight(key)
        self.decay.set_highlight(key)
        self.table.blockSignals(True)
        row = next((r for r in range(self.table.rowCount())
                    if self.table.item(r, 0).data(Qt.ItemDataRole.UserRole) == self.selected_step), -1)
        if row >= 0:
            self.table.setCurrentCell(row, self.table.currentColumn() if self.table.currentColumn() >= 0 else 0)
            self.table.selectRow(row)
        else:
            self.table.setCurrentItem(None)
            self.table.clearSelection()
        self.table.blockSignals(False)

    def _activated(self, key: object) -> None:
        if not isinstance(key, tuple):
            return
        if key[0] == "step":
            self.select_step(key[1])
        elif key[0] == "pos":
            index = self.position_combo.findData(key[1])
            if index >= 0:
                self.position_combo.setCurrentIndex(index)

    def _row_chosen(self, row: int) -> None:
        item = self.table.item(row, 0) if row >= 0 else None
        if item is not None and item.data(Qt.ItemDataRole.UserRole) != self.selected_step:
            self.select_step(item.data(Qt.ItemDataRole.UserRole))

    def _position_chosen(self, _index: int) -> None:
        self._position = self.position_combo.currentData()
        self._render()

    def _frame_chosen(self, frame: str) -> None:
        self._preferred_frame = frame
        self._render()

    # ---------------------------------------------------------------- API
    def show_sample(self, sample_id: str, *, navigate: bool = True) -> bool:
        """Show one sample's results (for the Queue page); follow turns off. False when it has no readings."""
        self.update_view()
        if self.run_combo.currentData() and self.sample_combo.findData(sample_id) < 0:
            self.run_combo.setCurrentIndex(0)  # the sample is in another run: show every run
        found = self.sample_combo.findData(sample_id) >= 0
        if found:
            self.pick_sample(sample_id)
        if navigate:
            self.window.show_page("Plots")
        return found
