"""Results: live paleomagnetic view per sample (equal-area, orthogonal, decay, downcore).

The RAPID control's result views, laid out side by side: an equal-area net
and an orthogonal (Zijderveld) plot above, the decay and downcore profile
below, and the step table on the right. The view follows the running sample
while a run is active and repaints a few times a second.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QHBoxLayout, QHeaderView, QLabel, QSplitter, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from ..services.demag_series import (
    FRAME_HELP, FRAME_LABELS, FRAMES, GEOGRAPHIC, SPECIMEN, TILT_CORRECTED, ZIJDERVELD_AXES, DemagStep,
    PositionSeries, SampleSeries, SeriesBuilder, zijderveld_points,
)
from .paleomag_plots import (
    DecayPlot, DecayPoint, DirectionPoint, DowncorePlot, EqualAreaPlot, OrthoPoint, ProfileValue, ZijderveldPlot,
)
from .widgets import (
    PageHeader, SegmentedControl, WorkPanel, chip, configure_table, mono_table_item, set_chip,
    set_status_pill, status_pill,
)

if TYPE_CHECKING:
    from .main_window import MainWindow

UNIT = "a.u."
_RUN_STATE_TEXT = {"Completed": "DONE", "Aborted": "ABORTED", "Failed": "FAILED", "Interrupted": "INTERRUPTED"}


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


class ResultsPage(QWidget):
    THROTTLE_MS = 250
    HEADERS = ("#", "Treatment", "Dec", "Inc", "M", "M/M0", "N")
    HEADER_TIPS = (
        "Step: measurement number of the sample", "Treatment state when measured", "Declination (degrees)",
        "Inclination (degrees, positive down)", f"Moment ({UNIT})", "Moment relative to the first step",
        "Readings averaged",
    )

    def __init__(self, window: "MainWindow") -> None:
        super().__init__()
        self.window = window
        self.builder = SeriesBuilder()
        self._run_builder: SeriesBuilder | None = None
        self._runs: list[dict[str, Any]] = []
        self._runs_loaded_for: tuple | None = None
        self._live_run = ""
        self._preferred_frame = SPECIMEN
        self._step_key: tuple | None = None
        self._pos_key: tuple | None = None
        self._stale = True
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
            "Results",
            "Directions and demagnetization per sample. Inclination positive down; moment in a.u.",
        )
        self.frame_switch = SegmentedControl([(frame, FRAME_LABELS[frame]) for frame in FRAMES], SPECIMEN)
        self.frame_switch.setToolTip("Coordinate system of every plot and the step table")
        self.frame_switch.on_change(self._frame_chosen)
        self.header.add_action(self.frame_switch)
        self.status_pill = self.header.add_chip(status_pill("No data", "none"))
        self.summary = self.header.add_chip(chip("No sample readings"))
        self.frame_chip = self.header.add_chip(chip("", "warning"))
        self.frame_chip.setVisible(False)
        self.note_chip = self.header.add_chip(chip("", "neutral"))
        self.note_chip.setVisible(False)
        root.addWidget(self.header)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        self.run_combo = QComboBox()
        self.run_combo.setMinimumWidth(150)
        self.run_combo.setToolTip("Results of one run, or of every run in this workspace")
        self.sample_combo = QComboBox()
        self.sample_combo.setMinimumWidth(110)
        self.sample_combo.setToolTip("Samples with readings, most recently measured first")
        self.position_combo = QComboBox()
        self.position_combo.setMinimumWidth(110)
        self.position_combo.setToolTip("All positions: mean of the positions, and the net shows one point per position")
        self.step_combo = QComboBox()
        self.step_combo.setMinimumWidth(130)
        self.step_combo.setToolTip("Step shown downcore (and on the net when all positions are shown)")
        self.follow = QCheckBox("Follow live sample")
        self.follow.setToolTip("During a run, show the sample being measured")
        self.follow.setChecked(True)
        for text, control, stretch in (
            ("Run", self.run_combo, 3), ("Sample", self.sample_combo, 2),
            ("Position", self.position_combo, 2), ("Step", self.step_combo, 2),
        ):
            toolbar.addWidget(_field_label(text))
            toolbar.addWidget(control, stretch)
            toolbar.addSpacing(4)
        toolbar.addWidget(self.follow)
        root.addLayout(toolbar)

        self.equal_area = EqualAreaPlot()
        self.zijderveld = ZijderveldPlot()
        self.decay = DecayPlot()
        self.downcore = DowncorePlot()
        self.ea_panel = self._panel("Equal area", self.equal_area)
        self.zij_panel = self._panel("Orthogonal projection", self.zijderveld)
        self.decay_panel = self._panel("Decay", self.decay)
        self.decay_switch = SegmentedControl([("normalized", "M/M0"), ("moment", "Moment")], "normalized")
        self.decay_switch.setToolTip("Moment relative to the first step (NRM), or the moment itself")
        self.decay_switch.on_change(lambda key: self.decay.set_normalized(key == "normalized"))
        self.decay_panel.add_header_widget(self.decay_switch)
        self.down_panel = self._panel("Downcore", self.downcore)

        self.table = QTableWidget(0, len(self.HEADERS))
        self.table.setHorizontalHeaderLabels(list(self.HEADERS))
        configure_table(self.table, row_height=28, stretch=False, empty_text="No steps for this sample yet")
        # Number and treatment fit their text; the numeric columns share the rest, so
        # the table never needs a horizontal scroll bar at the smallest window size.
        header = self.table.horizontalHeader()
        header.setMinimumSectionSize(24)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.table.setStyleSheet("QTableWidget::item { padding: 3px 5px; }")
        for column, tip in enumerate(self.HEADER_TIPS):
            self.table.horizontalHeaderItem(column).setToolTip(tip)
        self.table_panel = self._panel("Steps", self.table)
        self.table_chip = self.table_panel.add_header_widget(chip(""))
        self.table_chip.setVisible(False)

        # Equal-area, orthogonal and decay side by side; downcore and the step table below.
        top = QSplitter(Qt.Orientation.Horizontal)
        for panel in (self.ea_panel, self.zij_panel, self.decay_panel):
            top.addWidget(panel)
        bottom = QSplitter(Qt.Orientation.Horizontal)
        bottom.addWidget(self.down_panel)
        bottom.addWidget(self.table_panel)
        bottom.setStretchFactor(0, 3)
        bottom.setStretchFactor(1, 2)
        self.body = QSplitter(Qt.Orientation.Vertical)
        self.body.addWidget(top)
        self.body.addWidget(bottom)
        self.body.setStretchFactor(0, 1)
        self.body.setStretchFactor(1, 1)
        for splitter in (top, bottom, self.body):
            splitter.setChildrenCollapsible(False)
        self.table_panel.setMinimumWidth(400)
        root.addWidget(self.body, 1)

        self.run_combo.currentIndexChanged.connect(self._run_chosen)
        self.sample_combo.activated.connect(lambda _index: self._sample_chosen())
        self.position_combo.currentIndexChanged.connect(lambda _index: self._render())
        self.step_combo.currentIndexChanged.connect(lambda _index: self._render())
        self.follow.toggled.connect(lambda on: on and self.update_view())
        for plot in (self.equal_area, self.zijderveld, self.decay, self.downcore):
            plot.hovered.connect(self._hovered)
            plot.activated.connect(self._activated)
        self.table.currentCellChanged.connect(lambda row, *_: self._row_chosen(row))

    @staticmethod
    def _panel(title: str, widget: QWidget) -> WorkPanel:
        panel = WorkPanel(title, margins=10)
        panel.body.addWidget(widget, 1)
        return panel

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

    def update_view(self) -> None:
        self._stale = False
        engine = self.window.engine
        if engine.active and engine.run_id != self._live_run:
            self._live_run = engine.run_id
            self.follow.blockSignals(True)
            self.follow.setChecked(True)  # every new run starts by following its sample
            self.follow.blockSignals(False)
        self._load_runs()
        plans = self._plans()
        self.builder.set_plans(plans)
        self.builder.sync(self.window.results)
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
        self._fill_samples(builder)
        sample = self.sample_combo.currentData()
        self.series = builder.series(sample) if sample else None
        self._fill_positions_and_steps()
        self._render()

    def _fill_runs(self) -> None:
        live = self.window.engine.run_id if self.window.engine.active else ""
        wanted = [(None, "All runs")] + [(str(r.get("run_id")), _run_label(r, live)) for r in self._runs]
        current = [(self.run_combo.itemData(i), self.run_combo.itemText(i)) for i in range(self.run_combo.count())]
        if wanted == current:
            return
        selected = self.run_combo.currentData()
        self.run_combo.blockSignals(True)
        self.run_combo.clear()
        for data, text in wanted:
            self.run_combo.addItem(text, data)
        self.run_combo.setCurrentIndex(max(0, self.run_combo.findData(selected)))
        self.run_combo.blockSignals(False)

    def _fill_samples(self, builder: SeriesBuilder) -> None:
        samples = builder.samples()
        selected = self.sample_combo.currentData()
        engine = self.window.engine
        if self.follow.isChecked() and engine.active and builder.latest and builder.latest[1] == engine.run_id:
            selected = builder.latest[0]
        if selected not in samples:
            selected = samples[0] if samples else None
        current = [self.sample_combo.itemData(i) for i in range(self.sample_combo.count())]
        self.sample_combo.blockSignals(True)
        if current != samples:
            self.sample_combo.clear()
            for name in samples:
                self.sample_combo.addItem(name, name)
        self.sample_combo.setCurrentIndex(max(0, self.sample_combo.findData(selected)) if samples else -1)
        self.sample_combo.setEnabled(bool(samples))
        self.sample_combo.blockSignals(False)
        self.follow.setVisible(engine.active)

    def _fill_positions_and_steps(self) -> None:
        series = self.series
        positions = [(None, "All positions")] + [(p.position_mm, p.label) for p in (series.positions if series else ())]
        self._refill(self.position_combo, positions)
        steps = [(None, "Latest step")] + [
            (number, f"{number}: {treatment.label}") for number, treatment in (series.step_choices() if series else ())
        ]
        self._refill(self.step_combo, steps)
        self.position_combo.setEnabled(bool(series and len(series.positions) > 1))
        self.step_combo.setEnabled(bool(series))

    @staticmethod
    def _refill(combo: QComboBox, items: list[tuple[Any, str]]) -> None:
        current = [(combo.itemData(i), combo.itemText(i)) for i in range(combo.count())]
        if current == items:
            return
        selected = combo.currentData()
        combo.blockSignals(True)
        combo.clear()
        for data, text in items:
            combo.addItem(text, data)
        index = next((i for i, (data, _) in enumerate(items) if data == selected and data is not None), 0)
        combo.setCurrentIndex(index)
        combo.blockSignals(False)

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
            set_chip(self.frame_chip, f"Showing {FRAME_LABELS[self.frame].lower()}: {FRAME_LABELS[self._preferred_frame].lower()} {FRAME_HELP.get(reason, '')}", "warning")
            self.frame_chip.setVisible(True)
        else:
            self.frame_chip.setVisible(False)
        note = " ".join(series.notes) if series else ""
        set_chip(self.note_chip, note)
        self.note_chip.setVisible(bool(note))
        self._update_status()

        position = self.position_combo.currentData()
        all_positions = position is None
        if series is None:
            self.shown = None
        elif all_positions:
            self.shown = series.mean_series()
        else:
            self.shown = series.position(position)
        step_number = self.step_combo.currentData()
        if step_number is None and series is not None:
            step_number = series.latest_step
        self._pos_key = None if all_positions else ("pos", position)

        empty = "No sample readings yet. Run a queue to see results here." if not self.builder.samples() else "No measurements for this sample yet"
        for plot in (self.equal_area, self.zijderveld, self.decay, self.downcore):
            plot.set_empty_text(empty)
        self._render_equal_area(series, all_positions, step_number)
        self._render_zijderveld()
        self._render_decay()
        self._render_downcore(series, step_number)
        self._render_table()
        self._apply_highlight(self._step_key, self._pos_key)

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

    def _render_equal_area(self, series: SampleSeries | None, all_positions: bool, step_number: int | None) -> None:
        frame = self.frame
        if series is not None and all_positions and len(series.positions) > 1:
            profile = series.downcore(step_number, frame) if step_number is not None else []
            points = [
                DirectionPoint(("pos", p.position_mm), p.declination, p.inclination, "",
                               f"{p.label}\n" + _step_tooltip(p.step, frame))
                for p in profile if p.declination is not None
            ]
            self.equal_area.set_points(points, connect=False)
            treatment = profile[0].step.treatment.label if profile else ""
            self.equal_area.set_caption(f"Step {step_number}, {treatment}: one point per position" if step_number else "")
            return
        steps = self.shown.steps if self.shown else ()
        points = []
        for step in steps:
            vector = step.vector(frame)
            if vector is not None and vector.declination_deg is not None:
                points.append(DirectionPoint(("step", step.number), vector.declination_deg, vector.inclination_deg,
                                             step.treatment.value_text, _step_tooltip(step, frame)))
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
                                     _step_tooltip(step, frame)))
        self.zijderveld.set_points(points, ZIJDERVELD_AXES[frame], UNIT)
        self.zijderveld.set_caption(f"{FRAME_LABELS[frame]}, {self.shown.label.lower()}" if self.shown else "")

    def _render_decay(self) -> None:
        steps = list(self.shown.steps) if self.shown else []
        treated = [s.treatment for s in steps if s.treatment.kind not in ("NRM", "")]
        units = {(t.kind, t.unit) for t in treated}
        numeric = len(units) == 1 and all(t.value is not None for t in treated) and all(s.treatment.known for s in steps)
        points = []
        if numeric:
            kind, unit = next(iter(units))
            name = {"TH": "Temperature"}.get(kind, f"{kind} field")
            x_label = f"{name} ({unit})" if unit else name
            for step in steps:
                value = step.treatment.value if step.treatment.kind != "NRM" else 0.0
                points.append(DecayPoint(("step", step.number), value or 0.0, step.m_over_m0, step.intensity,
                                         step.treatment.value_text, _step_tooltip(step, self.frame)))
            self.decay.set_points(points, x_label, unit=UNIT)
        else:
            for index, step in enumerate(steps):
                points.append(DecayPoint(("step", step.number), float(index), step.m_over_m0, step.intensity,
                                         step.treatment.value_text, _step_tooltip(step, self.frame)))
            self.decay.set_points(points, "Step (treatment)", unit=UNIT, categorical=[s.treatment.value_text for s in steps])
        self.decay.set_caption(self.shown.label if self.shown else "")

    def _render_downcore(self, series: SampleSeries | None, step_number: int | None) -> None:
        frame = self.frame
        profile = series.downcore(step_number, frame) if series is not None and step_number is not None else []
        values = [
            ProfileValue(("pos", p.position_mm), p.position_mm, p.declination, p.inclination, p.intensity,
                         f"{p.label}\n" + _step_tooltip(p.step, frame))
            for p in profile
        ]
        unit = "Reading" if series is not None and series.position_unit == "reading" else "Position (mm)"
        self.downcore.set_values(values, unit, UNIT)
        if series is not None and step_number is not None and not values:
            self.downcore.set_empty_text("No positions with this step yet")
        treatment = profile[0].step.treatment.label if profile else ""
        self.downcore.set_caption(f"Step {step_number}, {treatment}, {FRAME_LABELS[frame].lower()}" if profile else "")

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
        self._tag(self.table_chip, self.shown.label if self.shown else "")

    @staticmethod
    def _tag(label: QLabel, text: str) -> None:
        set_chip(label, text)
        label.setVisible(bool(text))

    # -------------------------------------------------------- interaction
    def _apply_highlight(self, step_key: tuple | None, pos_key: tuple | None) -> None:
        self.equal_area.set_highlight(pos_key if not self.equal_area.connect else step_key)
        self.zijderveld.set_highlight(step_key)
        self.decay.set_highlight(step_key)
        self.downcore.set_highlight(pos_key)
        number = step_key[1] if step_key else None
        self.table.blockSignals(True)
        row = next((r for r in range(self.table.rowCount())
                    if self.table.item(r, 0).data(Qt.ItemDataRole.UserRole) == number), -1)
        if row >= 0:
            self.table.selectRow(row)
        else:
            self.table.clearSelection()
        self.table.blockSignals(False)

    def _hovered(self, key: object) -> None:
        if isinstance(key, tuple) and key[0] == "step":
            self._apply_highlight(key, self._pos_key)
        elif isinstance(key, tuple) and key[0] == "pos":
            self._apply_highlight(self._step_key, key)
        else:
            self._apply_highlight(self._step_key, self._pos_key)

    def _activated(self, key: object) -> None:
        if not isinstance(key, tuple):
            return
        if key[0] == "step":
            self._select_step(key[1])
        elif key[0] == "pos":
            index = self.position_combo.findData(key[1])
            if index >= 0:
                self.position_combo.setCurrentIndex(index)

    def _row_chosen(self, row: int) -> None:
        item = self.table.item(row, 0) if row >= 0 else None
        if item is not None:
            self._select_step(item.data(Qt.ItemDataRole.UserRole))

    def _select_step(self, number: int) -> None:
        self._step_key = ("step", number)
        index = self.step_combo.findData(number)
        if index >= 0 and index != self.step_combo.currentIndex():
            self.step_combo.setCurrentIndex(index)  # re-renders
        else:
            self._apply_highlight(self._step_key, self._pos_key)

    def _frame_chosen(self, frame: str) -> None:
        self._preferred_frame = frame
        self._render()

    def _run_chosen(self, _index: int) -> None:
        self.update_view()

    def _sample_chosen(self) -> None:
        if self.window.engine.active:
            self.follow.setChecked(False)
        self._step_key = None
        self.update_view()

    # ---------------------------------------------------------------- API
    def show_sample(self, sample_id: str, *, navigate: bool = True) -> bool:
        """Show one sample's results (for the Queue page). False when it has no readings."""
        self.follow.setChecked(False)
        self.update_view()
        if self.run_combo.currentData() and self.sample_combo.findData(sample_id) < 0:
            self.run_combo.setCurrentIndex(0)  # the sample is in another run: show every run
        index = self.sample_combo.findData(sample_id)
        if index >= 0:
            self.sample_combo.setCurrentIndex(index)
            self._step_key = None
            self.update_view()
        if navigate:
            self.window.show_page("Plots")
        return index >= 0
