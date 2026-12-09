"""Navigable pages for queue preparation, execution, plots, and diagnostics."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Callable

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QGuiApplication, QTextCursor, QTextFormat
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QDoubleSpinBox, QFileDialog,
    QGridLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton,
    QSplitter, QStackedWidget, QTableWidget, QTableWidgetItem, QTextEdit,
    QVBoxLayout, QWidget,
)

from ..domain import (
    ContinuousMeasurementParameters, DiscreteMeasurementParameters,
    DomainValidationError, HomingPolicy, MeasurementMode, MeasurementType,
    QueuePlan, QueueStep, SampleMetadata, TreatmentOrder, TreatmentType,
)
from ..infrastructure import Subsystem
from ..infrastructure.error_codes import LegacyErrorCatalog
from ..infrastructure.legacy_settings import LegacySettings
from .plot_widget import MeasurementPlots
from .recipe_dialog import RecipeDialog
from .twin.compact import RunTwinPanel
from .widgets import (
    MetricCard,
    PageHeader,
    SegmentedControl,
    WorkPanel,
    button,
    chip,
    configure_table,
    mono_table_item,
    notice,
    set_chip,
    set_dynamic_property,
    set_status_pill,
    status_pill,
)

if TYPE_CHECKING:
    from .main_window import MainWindow


def _plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def _field_label(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("fieldLabel")
    return label


def _format_elapsed(seconds: float | None) -> str:
    if seconds is None:
        return "Not started"
    total = max(0, int(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def _treatment_unit(treatment: TreatmentType) -> str:
    if treatment in {
        TreatmentType.DEGAUSS_XYZ,
        TreatmentType.DEGAUSS_XY,
        TreatmentType.DEGAUSS_Z,
        TreatmentType.DEGAUSS_ARM_AXIAL,
        TreatmentType.DEGAUSS_ARM_TRANSVERSE,
    }:
        return "mT"
    if treatment in {TreatmentType.ARM_AXIAL, TreatmentType.ARM_TRANSVERSE}:
        return "G"
    if treatment is TreatmentType.IRM:
        return "Oe"
    if treatment is TreatmentType.FURNACE:
        return "°C"
    if treatment is TreatmentType.PAUSE:
        return "s"
    return ""


def _format_step_value(step: QueueStep) -> str:
    value = step.pause_seconds if step.pause_seconds is not None else step.treatment_value
    if value is None:
        return ""
    unit = _treatment_unit(step.treatment_type)
    formatted = f"{value:g}"
    return f"{formatted} {unit}" if unit else formatted


_TERMINATOR_NAMES = {"\r": "CR", "\n": "LF"}
_PARITY_NAMES = {"N": "None", "E": "Even", "O": "Odd", "M": "Mark", "S": "Space"}


def _terminator_text(value: str) -> str:
    """Show serial framing characters by name ("CR LF"), display only."""
    if not value:
        return "None"
    return " ".join(_TERMINATOR_NAMES.get(ch, repr(ch).strip("'")) for ch in value)


class OverviewPage(QWidget):
    """Home: what is queued, what is running, and the one next thing to do."""

    def __init__(self, window: "MainWindow") -> None:
        super().__init__()
        self.window = window
        self._activity_cache: list[str] | None = None
        self._next_state = ""
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(14)
        self.header = PageHeader("Home", "The queue, the run and recent activity at a glance.")
        root.addWidget(self.header)

        row = QHBoxLayout()
        row.setSpacing(12)
        self.cards = {
            "queued": MetricCard("Queued steps", "0", tone="rust", mono=True),
            "results": MetricCard("Measurements", "0", tone="gold", mono=True),
            "state": MetricCard("Run state", "Idle", tone="teal"),
            "mode": MetricCard("Mode", "Simulation", tone="slate"),
        }
        for card in self.cards.values():
            row.addWidget(card, 1)
        root.addLayout(row)

        next_panel = WorkPanel("Next step")
        next_row = QHBoxLayout()
        next_row.setSpacing(8)
        self.guidance = QLabel("Add a sample to the queue to build a run.")
        self.guidance.setObjectName("secondaryText")
        self.guidance.setWordWrap(True)
        next_row.addWidget(self.guidance, 1)
        self._next_buttons: dict[str, QPushButton] = {}
        for key, text, page in (
            ("queue", "Add samples", "Queue"),
            ("run", "Open run console", "Run"),
            ("plots", "Inspect plots", "Plots"),
        ):
            control = button(text, "secondary")
            control.clicked.connect(lambda checked=False, name=page: window.show_page(name))
            self._next_buttons[key] = control
        self._next_row = next_row
        next_panel.body.addLayout(next_row)
        root.addWidget(next_panel)

        activity_panel = WorkPanel("Recent activity")
        self.activity = QListWidget()
        self.activity.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.activity.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.activity.setUniformItemSizes(True)
        self.activity.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.activity.setWordWrap(False)
        self.activity.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.activity_empty = QLabel(
            "No activity yet. Queue changes, runs and hardware events will appear here."
        )
        self.activity_empty.setObjectName("mutedNote")
        self.activity_empty.setWordWrap(True)
        activity_panel.body.addWidget(self.activity_empty)
        activity_panel.body.addWidget(self.activity, 1)
        root.addWidget(activity_panel, 1)
        self.activity.setVisible(False)

        self._apply_next_step("empty")

    def _apply_next_step(self, state: str) -> None:
        """Make one button the filled primary action for the current state."""
        if state == self._next_state:
            return
        self._next_state = state
        queue, run, plots = (self._next_buttons[k] for k in ("queue", "run", "plots"))
        if state == "active":
            primary = run
            run.setText("View run")
            queue.setText("Edit queue")
        elif state == "ready":
            primary = run
            run.setText("Open run console")
            queue.setText("Edit queue")
        else:
            primary = queue
            run.setText("Open run console")
            queue.setText("Add samples")
        for control in self._next_buttons.values():
            set_dynamic_property(control, "kind", "primary" if control is primary else "secondary")
            self._next_row.removeWidget(control)
        order = [c for c in (queue, run, plots) if c is not primary] + [primary]
        for control in order:
            self._next_row.addWidget(control)
        for first, second in zip(order, order[1:]):
            self.setTabOrder(first, second)
        self.setTabOrder(order[-1], self.activity)

    def refresh(self) -> None:
        steps = len(self.window.queue_steps)
        engine = self.window.engine
        self.cards["queued"].value.setText(str(steps))
        self.cards["results"].value.setText(str(len(self.window.results)))
        self.cards["state"].value.setText(engine.state)
        if not self.window.config.simulation_mode:
            mode_text = "Locked"
        elif self.window.config.hardware_enabled:
            mode_text = "Simulation, probes on"
        else:
            mode_text = "Simulation"
        self.cards["mode"].value.setText(mode_text)

        if engine.active:
            self._apply_next_step("active")
            guidance = "The run is paused. Open the run console to resume or abort." if engine.state == "Paused" \
                else "A simulated run is in progress. Follow it on the run console."
        elif steps:
            self._apply_next_step("ready")
            guidance = f"{_plural(steps, 'step')} queued. Review the action plan and start the simulation."
        else:
            self._apply_next_step("empty")
            guidance = "The queue is empty. Add a sample to the queue to build a run."
        if self.guidance.text() != guidance:
            self.guidance.setText(guidance)

        latest = self.window.events[-12:][::-1]
        if latest != self._activity_cache:
            self._activity_cache = list(latest)
            self.activity.clear()
            self.activity.addItems(latest)
            self.activity.setVisible(bool(latest))
            self.activity_empty.setVisible(not latest)


class QueuePage(QWidget):
    def __init__(self, window: "MainWindow") -> None:
        super().__init__()
        self.window = window
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(12)
        self.header = PageHeader("Queue", "Add samples and treatment steps, then check the order before a run.")
        self.steps_chip = self.header.add_chip(chip("0 steps"))
        self.samples_chip = self.header.add_chip(chip("0 samples"))
        root.addWidget(self.header)

        form_panel = WorkPanel("Add a step")
        form = QGridLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(4)
        for column in range(4):
            form.setColumnStretch(column, 1)
        self.sample_id = QLineEdit()
        self.sample_id.setPlaceholderText("e.g. CORE-01")
        self.measurement = QComboBox()
        self.measurement.addItems([item.value for item in MeasurementType])
        self.mode = QComboBox()
        self.mode.addItems([item.value for item in MeasurementMode])
        self.treatment = QComboBox()
        self.treatment.addItems([item.value for item in TreatmentType])
        self.order = QComboBox()
        self.order.addItems([item.value for item in TreatmentOrder])
        for combo in (self.measurement, self.mode, self.treatment, self.order):
            # Size from the column, not the longest entry, so the four columns stay even.
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(8)
        self.value = QDoubleSpinBox()
        self.value.setRange(0, 100000)
        self.value.setDecimals(3)
        self.value.setToolTip("Field amplitude, furnace temperature or pause length, depending on the treatment.")
        self.positions = QLineEdit("0, 10, 20")
        self.positions.setPlaceholderText("e.g. 0, 10, 20")
        self.positions.setToolTip("Discrete measurement positions in mm, separated by commas.")
        self.add_button = button("Add step", "primary")
        self.add_button.clicked.connect(self.add_step)
        layout_rows = (
            (("Sample ID", self.sample_id), ("Measurement", self.measurement),
             ("Mode", self.mode), ("Positions (mm)", self.positions)),
            (("Treatment", self.treatment), ("Treatment order", self.order),
             ("Treatment value", self.value), ("", self.add_button)),
        )
        for block, fields in enumerate(layout_rows):
            for column, (label, control) in enumerate(fields):
                caption = _field_label(label)
                if block:
                    caption.setContentsMargins(0, 8, 0, 0)
                form.addWidget(caption, block * 2, column)
                form.addWidget(control, block * 2 + 1, column)
        form_panel.body.addLayout(form)
        root.addWidget(form_panel)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(6)
        self._toolbar_buttons: dict[str, QPushButton] = {}
        # Keys are stable identifiers used by tests and wiring; labels are display text.
        for key, label, callback, kind, tip in (
            ("Edit recipe", "Edit", self.edit_selected, "secondary", "Edit the full recipe of the selected step"),
            ("Duplicate", "Duplicate", self.duplicate_selected, "secondary", "Insert a copy below the selected step"),
            ("Move up", "Move up", lambda: self.move_selected(-1), "secondary", ""),
            ("Move down", "Move down", lambda: self.move_selected(1), "secondary", ""),
            ("Remove selected", "Remove", self.remove_selected, "secondary", "Remove the selected steps"),
            ("Clear", "Clear queue", self.clear, "dangerOutline", "Remove every step (asks first)"),
            ("Import queue", "Import", self.import_plan, "secondary", "Load a queue from a JSON file"),
            ("Export queue", "Export", self.export_plan, "secondary", "Save the queue to a JSON file"),
        ):
            control = button(label, kind, tooltip=tip)
            control.clicked.connect(callback)
            self._toolbar_buttons[key] = control
            toolbar.addWidget(control)
            if key == "Remove selected":
                toolbar.addSpacing(6)
            elif key == "Clear":
                toolbar.addStretch(1)
        root.addLayout(toolbar)

        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(["#", "Sample", "Measurement", "Mode", "Treatment", "Order", "Value"])
        configure_table(
            self.table,
            row_height=36,
            selection_mode=QAbstractItemView.SelectionMode.ExtendedSelection,
            stretch=True,
            empty_text="No queue steps yet. Enter a sample ID above and click Add step, or import a JSON queue.",
        )
        header = self.table.horizontalHeader()
        for column in (0, 2, 4, 5):
            # Long enum names (measurement, treatment, order) get their full width.
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setMinimumHeight(150)
        root.addWidget(self.table, 1)

        self.table.doubleClicked.connect(self.edit_selected)
        self.table.itemSelectionChanged.connect(self._update_toolbar_state)
        self.mode.currentTextChanged.connect(self.update_fields)
        self.measurement.currentTextChanged.connect(self.update_fields)
        self.treatment.currentTextChanged.connect(self.update_fields)
        self.update_fields()

        tab_chain = [
            self.sample_id, self.measurement, self.mode, self.positions,
            self.treatment, self.order, self.value, self.add_button,
            *self._toolbar_buttons.values(), self.table,
        ]
        for first, second in zip(tab_chain, tab_chain[1:]):
            self.setTabOrder(first, second)

    def update_fields(self) -> None:
        has_measurement = self.measurement.currentText() != MeasurementType.NONE.value
        self.mode.setEnabled(has_measurement)
        self.positions.setEnabled(has_measurement and self.mode.currentText() == MeasurementMode.DISCRETE.value)
        treatment = TreatmentType(self.treatment.currentText())
        self.value.setEnabled(treatment is not TreatmentType.NONE)
        unit = _treatment_unit(treatment)
        self.value.setSuffix(f" {unit}" if unit else "")

    def _update_toolbar_state(self) -> None:
        has_steps = bool(self.window.queue_steps)
        has_selection = bool(self.table.selectedIndexes())
        for name in ("Edit recipe", "Duplicate", "Move up", "Move down", "Remove selected"):
            self._toolbar_buttons[name].setEnabled(has_selection)
        self._toolbar_buttons["Clear"].setEnabled(has_steps)
        self._toolbar_buttons["Export queue"].setEnabled(has_steps)

    def add_step(self) -> None:
        if self.window.engine.active:
            return
        try:
            step = self.step_for_sample(SampleMetadata(sample_id=self.sample_id.text().strip()))
        except (DomainValidationError, ValueError) as exc:
            QMessageBox.warning(self, "Invalid queue step", str(exc))
            return
        self.window.queue_steps.append(step)
        self.sample_id.clear()
        self.window.changed(f"Added {step.sample.sample_id} to the queue")

    def step_for_sample(self, sample: SampleMetadata) -> QueueStep:
        """A queue step for ``sample`` with the settings in the Add a step form.

        Raises DomainValidationError or ValueError when the form is invalid.
        """
        measurement = MeasurementType(self.measurement.currentText())
        treatment = TreatmentType(self.treatment.currentText())
        mode = None if measurement is MeasurementType.NONE else MeasurementMode(self.mode.currentText())
        continuous = ContinuousMeasurementParameters() if mode is MeasurementMode.CONTINUOUS else None
        discrete = None
        if mode is MeasurementMode.DISCRETE:
            positions = tuple(float(value.strip()) for value in self.positions.text().split(",") if value.strip())
            discrete = DiscreteMeasurementParameters(positions_mm=positions)
        treatment_value = None
        pause_seconds = None
        if treatment is TreatmentType.PAUSE:
            pause_seconds = max(0.1, self.value.value())
        elif treatment is not TreatmentType.NONE:
            treatment_value = self.value.value()
        return QueueStep(
            sample=sample,
            measurement_type=measurement,
            treatment_type=treatment,
            treatment_order=TreatmentOrder(self.order.currentText()),
            measurement_mode=mode,
            treatment_value=treatment_value,
            pause_seconds=pause_seconds,
            continuous=continuous,
            discrete=discrete,
        )

    def step_summary(self) -> str:
        """The Add a step settings in words, for other pages that add samples."""
        parts = [self.measurement.currentText()]
        if self.measurement.currentText() != MeasurementType.NONE.value:
            parts.append(self.mode.currentText().lower())
            if self.mode.currentText() == MeasurementMode.DISCRETE.value:
                parts.append(f"at {self.positions.text().strip() or 'no'} mm")
        treatment = self.treatment.currentText()
        if treatment != TreatmentType.NONE.value:
            parts.append(f"{treatment} {self.value.value():g}{self.value.suffix()}".rstrip())
        return ", ".join(parts)

    def remove_selected(self) -> None:
        if self.window.engine.active:
            return
        rows = sorted({index.row() for index in self.table.selectedIndexes()}, reverse=True)
        for row in rows:
            del self.window.queue_steps[row]
        if rows:
            self.window.changed(f"Removed {len(rows)} queue step(s)")

    def clear(self) -> None:
        if self.window.engine.active:
            return
        if self.window.queue_steps and QMessageBox.question(self, "Clear queue", "Remove all queue steps?") == QMessageBox.StandardButton.Yes:
            self.window.queue_steps.clear()
            self.window.changed("Cleared the queue")

    def import_plan(self) -> None:
        if self.window.engine.active:
            return
        path, _ = QFileDialog.getOpenFileName(self, "Import queue", "", "JSON (*.json)")
        if not path:
            return
        try:
            plan = self.window.repository.import_plan(path)
        except RuntimeError as exc:
            QMessageBox.critical(self, "Import failed", str(exc))
            return
        self.window.queue_steps = list(plan.steps)
        self.window.homing = plan.homing
        self.window.changed(f"Imported queue from {path}")

    def export_plan(self) -> None:
        if not self.window.queue_steps:
            QMessageBox.information(self, "Empty queue", "Add at least one queue step first.")
            return
        path, _ = QFileDialog.getSaveFileName(self, "Export queue", "long-core-queue.json", "JSON (*.json)")
        if path:
            self.window.repository.export_plan(path, QueuePlan(tuple(self.window.queue_steps), self.window.homing))
            self.window.log_event(f"Exported queue to {path}")

    def edit_selected(self, *args) -> None:
        if self.window.engine.active:
            return
        row = self.table.currentRow()
        if row < 0:
            return
        dialog = RecipeDialog(self.window.queue_steps[row], self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.window.queue_steps[row] = dialog.step
            self.window.changed(f"Updated recipe for {dialog.step.sample.sample_id}")
            self.table.selectRow(row)

    def duplicate_selected(self) -> None:
        if self.window.engine.active:
            return
        row = self.table.currentRow()
        if row < 0:
            return
        self.window.queue_steps.insert(row + 1, self.window.queue_steps[row])
        self.window.changed("Duplicated queue step")
        self.table.selectRow(row + 1)

    def move_selected(self, direction: int) -> None:
        if self.window.engine.active:
            return
        row = self.table.currentRow()
        target = row + direction
        if row < 0 or not 0 <= target < len(self.window.queue_steps):
            return
        steps = self.window.queue_steps
        steps[row], steps[target] = steps[target], steps[row]
        self.window.changed("Reordered queue")
        self.table.selectRow(target)

    def refresh(self) -> None:
        self.setEnabled(not self.window.engine.active)
        steps = self.window.queue_steps
        self.table.setRowCount(len(steps))
        for row, step in enumerate(steps):
            self.table.setItem(row, 0, mono_table_item(str(row + 1), align_right=True))
            self.table.setItem(row, 1, QTableWidgetItem(step.sample.sample_id))
            self.table.setItem(row, 2, QTableWidgetItem(step.measurement_type.value))
            self.table.setItem(row, 3, QTableWidgetItem(step.measurement_mode.value if step.measurement_mode else "None"))
            self.table.setItem(row, 4, QTableWidgetItem(step.treatment_type.value))
            self.table.setItem(row, 5, QTableWidgetItem(step.treatment_order.value))
            self.table.setItem(row, 6, mono_table_item(_format_step_value(step), align_right=True))
        samples = len({step.sample.sample_id for step in steps})
        set_chip(self.steps_chip, _plural(len(steps), "step"), "accent" if steps else "neutral")
        set_chip(self.samples_chip, _plural(samples, "sample"))
        self._update_toolbar_state()


class RunPage(QWidget):
    # Amber band behind the running action; reads on the light and dark plan box.
    HIGHLIGHT = QColor(242, 166, 64, 110)

    def __init__(
        self,
        window: "MainWindow",
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__()
        self.window = window
        self._clock = clock
        self._run_started_at: float | None = None
        self._elapsed_seconds: float | None = None
        self._tracked_run_id: str = ""
        self._active_action_index: int = 0

        self._elapsed_timer = QTimer(self)
        self._elapsed_timer.setInterval(500)
        self._elapsed_timer.timeout.connect(self._update_elapsed)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)

        # One compact header row so the twin keeps its height at 1080x700.
        self.header = PageHeader("Run")
        self.header.title.setToolTip("Review the generated action plan before execution begins.")
        self.homing = QComboBox()
        self.homing.addItems([item.value for item in HomingPolicy])
        self.homing.setToolTip("When the sample handler homes during the queue.")
        self.homing.currentTextChanged.connect(self.set_homing)
        self.start = button("Start simulation", "primary")
        self.start.clicked.connect(window.start_run)
        self.pause = button("Pause", "secondary")
        self.pause.clicked.connect(window.toggle_pause)
        self.abort = button("Abort", "dangerOutline", tooltip="Stop at the next safe action boundary (asks first)")
        self.abort.clicked.connect(window.abort_run)
        self.header.add_action(_field_label("Homing"))
        self.header.add_action(self.homing)
        self.header.actions.addSpacing(8)
        for control in (self.start, self.pause, self.abort):
            self.header.add_action(control)
        root.addWidget(self.header)

        progress_row = QHBoxLayout()
        progress_row.setSpacing(10)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setFormat("%p%")
        self.progress.setTextVisible(False)
        self.progress_caption = QLabel("0 of 0 actions")
        self.progress_caption.setObjectName("mutedNote")
        progress_row.addWidget(self.progress, 1)
        progress_row.addWidget(self.progress_caption)
        root.addLayout(progress_row)

        # The live twin sits above the run state and the action plan. Both
        # dividers are draggable so the operator can trade twin height for plan rows.
        self.twin = RunTwinPanel(window)

        state_box = WorkPanel("Current state")
        self.mode_pill = status_pill("No data", "none")
        state_box.add_header_widget(self.mode_pill)
        self.state = QLabel("Idle")
        self.state.setObjectName("runStateValue")
        self.state.setProperty("stateKind", "idle")
        state_box.body.addWidget(self.state)

        self.detail = QLabel("Ready to build a plan")
        self.detail.setObjectName("mutedNote")
        self.detail.setWordWrap(True)
        state_box.body.addWidget(self.detail)

        meta = QGridLayout()
        meta.setContentsMargins(0, 2, 0, 0)
        meta.setHorizontalSpacing(12)
        meta.setVerticalSpacing(4)
        meta.setColumnStretch(1, 1)
        self.elapsed = QLabel(_format_elapsed(None))
        self.elapsed.setObjectName("monoValue")
        self.step_count = QLabel("0 of 0")
        self.step_count.setObjectName("monoValue")
        self.current_action = QLabel("No active action")
        self.current_action.setObjectName("twinVal")
        self.current_action.setWordWrap(True)
        for row, (key_text, value) in enumerate((
            ("Elapsed", self.elapsed), ("Actions", self.step_count), ("Current action", self.current_action),
        )):
            key = QLabel(key_text)
            key.setObjectName("twinKey")
            meta.addWidget(key, row, 0, Qt.AlignmentFlag.AlignTop)
            meta.addWidget(value, row, 1, Qt.AlignmentFlag.AlignTop)
        state_box.body.addLayout(meta)
        state_box.body.addStretch(1)

        action_box = WorkPanel("Action plan")
        self.actions = QPlainTextEdit()
        self.actions.setReadOnly(True)
        self.actions.setProperty("console", True)
        self.actions.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.actions.setPlaceholderText("Add steps to the queue to see the action plan the run will execute.")
        action_box.body.addWidget(self.actions, 1)

        self.lower_split = QSplitter(Qt.Orientation.Horizontal)
        self.lower_split.setChildrenCollapsible(False)
        self.lower_split.addWidget(state_box)
        self.lower_split.addWidget(action_box)
        self.lower_split.setStretchFactor(0, 1)
        self.lower_split.setStretchFactor(1, 2)
        self.lower_split.setSizes([300, 600])

        self.split = QSplitter(Qt.Orientation.Vertical)
        self.split.setChildrenCollapsible(False)
        self.split.addWidget(self.twin)
        self.split.addWidget(self.lower_split)
        self.split.setStretchFactor(0, 3)
        self.split.setStretchFactor(1, 2)
        self.split.setSizes([310, 200])
        root.addWidget(self.split, 1)

        tab_chain = [self.homing, self.start, self.pause, self.abort, self.twin.full_view, self.actions]
        for first, second in zip(tab_chain, tab_chain[1:]):
            self.setTabOrder(first, second)

    def set_clock(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._update_elapsed()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self.window.engine.active and not self._elapsed_timer.isActive():
            self._elapsed_timer.start()
        self._update_elapsed()

    def hideEvent(self, event) -> None:
        if self._elapsed_timer.isActive():
            self._elapsed_timer.stop()
        super().hideEvent(event)

    def _total_actions(self) -> int:
        if not self.actions.toPlainText().strip():
            return 0
        return self.actions.document().blockCount()

    def _set_counts(self, done: int, total: int) -> None:
        self.step_count.setText(f"{done} of {total}")
        caption = f"{done} of {total} action{'' if total == 1 else 's'}"
        if self.progress_caption.text() != caption:
            self.progress_caption.setText(caption)

    def _update_elapsed(self) -> None:
        if self._run_started_at is not None and self.window.engine.active:
            self._elapsed_seconds = max(0.0, self._clock() - self._run_started_at)
        self.elapsed.setText(_format_elapsed(self._elapsed_seconds))

    def highlight_action(self, index: int) -> None:
        """Mark the running action (1-based) in the plan and keep it in view."""
        block = self.actions.document().findBlockByNumber(index - 1)
        if not block.isValid():
            self.actions.setExtraSelections([])
            self._active_action_index = 0
            self.current_action.setText("No active action")
            return
        selection = QTextEdit.ExtraSelection()
        selection.format.setBackground(self.HIGHLIGHT)
        selection.format.setProperty(QTextFormat.Property.FullWidthSelection, True)
        cursor = QTextCursor(block)
        selection.cursor = cursor
        self.actions.setExtraSelections([selection])
        self.actions.setTextCursor(cursor)
        self.actions.ensureCursorVisible()

        self._active_action_index = index
        raw = block.text().strip()
        parts = raw.split("  ", 1)
        summary = parts[1].strip() if len(parts) == 2 and parts[0].isdigit() else raw
        self.current_action.setText(summary or "No active action")
        self._set_counts(index, self._total_actions())

    def clear_highlight(self) -> None:
        self.actions.setExtraSelections([])

    def set_homing(self, value: str) -> None:
        if self.window.engine.active:
            return
        self.window.homing = HomingPolicy(value)
        self.window._persist()
        self.preview()

    def preview(self) -> None:
        if self.window.engine.active:
            return
        from ..domain import ActionBuilder
        if not self.window.queue_steps:
            self.actions.clear()
            self._set_counts(0, 0)
            return
        actions = ActionBuilder().build(QueuePlan(tuple(self.window.queue_steps), self.window.homing))
        self.actions.setPlainText("\n".join(self.window._format_action(i, a) for i, a in enumerate(actions, 1)))

    def refresh(self) -> None:
        self.homing.blockSignals(True)
        self.homing.setCurrentText(self.window.homing.value)
        self.homing.blockSignals(False)
        self.homing.setEnabled(not self.window.engine.active)
        self.preview()
        self.start.setEnabled(bool(self.window.queue_steps) and not self.window.engine.active and self.window.config.simulation_mode)
        self.pause.setEnabled(self.window.engine.state in {"Running", "Paused"})
        self.abort.setEnabled(self.window.engine.active)

        state = self.window.engine.state
        run_id = self.window.engine.run_id
        set_dynamic_property(self.state, "stateKind", state.lower())

        if run_id and run_id != self._tracked_run_id:
            self._tracked_run_id = run_id
            self._run_started_at = self._clock()
            self._elapsed_seconds = 0.0
            self._active_action_index = 0
            if self.isVisible() and not self._elapsed_timer.isActive():
                self._elapsed_timer.start()

        total = self._total_actions()
        if self.window.engine.active:
            if self.isVisible() and not self._elapsed_timer.isActive():
                self._elapsed_timer.start()
            self._update_elapsed()
            set_status_pill(self.mode_pill, "Simulated", "simulated")
            self._set_counts(self._active_action_index, total)
        else:
            if self._elapsed_timer.isActive():
                self._elapsed_timer.stop()
            if self._run_started_at is not None and state in {"Completed", "Aborted", "Failed"}:
                self._elapsed_seconds = max(0.0, self._clock() - self._run_started_at)
                self._run_started_at = None
            self.elapsed.setText(_format_elapsed(self._elapsed_seconds))
            if state == "Idle":
                self.current_action.setText("No active action")
                self._set_counts(0, total)
                if self.window.queue_steps:
                    set_status_pill(self.mode_pill, "Simulated", "simulated")
                else:
                    set_status_pill(self.mode_pill, "No data", "none")
            elif state == "Completed":
                self.current_action.setText("All actions completed")
                self._set_counts(total, total)
                set_status_pill(self.mode_pill, "Simulated", "simulated")
            else:
                self._set_counts(self._active_action_index, total)
                set_status_pill(self.mode_pill, "Simulated", "simulated")


class PlotsPage(QWidget):
    PLOT_LIMIT = 400

    def __init__(self, window: "MainWindow") -> None:
        super().__init__()
        self.window = window
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)
        self.header = PageHeader("Plots", "Sample readings. XYZ and intensity in a.u.; inclination and declination in degrees.")
        self.header.subtitle.setToolTip("a.u. = arbitrary units")
        self.instrument = QComboBox()
        self.instrument.addItems(["SQUID", "MS"])
        self.instrument.setToolTip("Instrument whose readings are plotted")
        self.sample_filter = QComboBox()
        self.sample_filter.addItem("All samples", None)
        self.sample_filter.setMinimumWidth(140)
        self.header.add_action(_field_label("Instrument"))
        self.header.add_action(self.instrument)
        self.header.actions.addSpacing(6)
        self.header.add_action(_field_label("Sample"))
        self.header.add_action(self.sample_filter)
        self.status_pill = self.header.add_chip(status_pill("No data", "none"))
        self.count_label = self.header.add_chip(chip("0 sample readings"))
        self.count_label.setToolTip(f"The plots show at most the latest {self.PLOT_LIMIT} sample readings.")
        root.addWidget(self.header)

        self.plots = MeasurementPlots()
        root.addWidget(self.plots, 1)

        self.instrument.currentIndexChanged.connect(self.filter_records)
        self.sample_filter.currentIndexChanged.connect(self.filter_records)
        self.setTabOrder(self.instrument, self.sample_filter)

    def refresh(self) -> None:
        current = self.sample_filter.currentData()
        self.sample_filter.blockSignals(True)
        self.sample_filter.clear()
        self.sample_filter.addItem("All samples", None)
        for sample in sorted({str(r.get("sample_id", "")) for r in self.window.results}):
            self.sample_filter.addItem(sample, sample)
        self.sample_filter.setCurrentIndex(max(0, self.sample_filter.findData(current)))
        self.sample_filter.blockSignals(False)
        self.filter_records()

    def filter_records(self, *args) -> None:
        sample = self.sample_filter.currentData()
        filtered = [
            r for r in self.window.results
            if r.get("instrument") == self.instrument.currentText()
            and (sample is None or r.get("sample_id") == sample)
        ]
        self.plots.set_records(filtered)
        plotted = len(self.plots.records)
        text = _plural(plotted, "sample reading")
        if plotted >= self.PLOT_LIMIT:
            text = f"Latest {self.PLOT_LIMIT} sample readings"
        set_chip(self.count_label, text)
        if plotted > 0:
            set_status_pill(self.status_pill, "Simulated", "simulated")
        else:
            set_status_pill(self.status_pill, "No data", "none")


class InstrumentsPage(QWidget):
    """Serial ports per subsystem; recovered LabVIEW values behind a view switch."""

    def __init__(self, window: "MainWindow") -> None:
        super().__init__()
        self.window = window
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(12)

        self.header = PageHeader("Instruments", "Serial port and framing for each subsystem.")
        self.view = SegmentedControl([
            ("current", "Current ports"),
            ("labview", "LabVIEW defaults"),
            ("errors", "Error codes"),
        ])
        self.view.on_change(self._show_view)
        self.header.add_action(self.view)
        root.addWidget(self.header)

        self.lock_notice = notice(
            "Hardware commissioning lock: real I/O stays disabled until ports, framing, calibration, "
            "limits, interlocks and expected replies are independently verified. "
            "Simulation never opens a serial port.",
            "warning",
        )
        root.addWidget(self.lock_notice)

        self.stack = QStackedWidget()
        root.addWidget(self.stack, 1)

        # Current ports: the configuration the app actually uses.
        self.table = QTableWidget(len(Subsystem), 6)
        self.table.setHorizontalHeaderLabels(
            ["Subsystem", "Port", "Baud rate", "Format", "Command sent as", "Reply ends with"]
        )
        configure_table(self.table, row_height=34, stretch=True)
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self._populate_active_table()
        self.stack.addWidget(self._view_page(
            self.table,
            "Format is data bits, parity and stop bits; CR and LF are carriage return and line feed. "
            "Ports are edited on the Commissioning page.",
            fit=True,
        ))

        # Historical values recovered from the LabVIEW software, for reference.
        settings = LegacySettings()
        rows = [
            ("ARM", settings.serial.arm_port, settings.serial.baudrate, "Initializer2.vi diagram constant"),
            ("SQUID", "COM1-COM4 set", settings.serial.baudrate, "Initializer2.vi diagram constants"),
            ("MS", "COM1-COM4 set", settings.serial.baudrate, "Initializer2.vi diagram constants"),
            ("DG", "COM1-COM4 set", settings.serial.baudrate, "Initializer2.vi diagram constants"),
            ("IRM", "COM1-COM4 set", settings.serial.baudrate, "Initializer2.vi diagram constants"),
            ("FURNACE", "COM1-COM4 set", settings.serial.baudrate, "Initializer2.vi diagram constants"),
            ("TRACK", "COM1-COM4 set", settings.serial.baudrate, "Initializer2.vi diagram constants"),
            ("All", "0=COM1 ... 8=COM9", "Setup help text", "Full Initialize System.vi help text"),
        ]
        self.recovered_table = QTableWidget(len(rows), 4)
        self.recovered_table.setHorizontalHeaderLabels(["Subsystem", "Recovered port", "Baud rate", "Source"])
        configure_table(self.recovered_table, row_height=32, stretch=True)
        self.recovered_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        for row, values in enumerate(rows):
            self.recovered_table.setItem(row, 0, QTableWidgetItem(str(values[0])))
            self.recovered_table.setItem(row, 1, mono_table_item(str(values[1])))
            self.recovered_table.setItem(row, 2, mono_table_item(str(values[2]), align_right=isinstance(values[2], int)))
            self.recovered_table.setItem(row, 3, QTableWidgetItem(str(values[3])))
        self.stack.addWidget(self._view_page(
            self.recovered_table,
            "Historical: defaults recovered from the original LabVIEW software. "
            "They were never commissioned on this instrument and are shown for reference only.",
            fit=True,
        ))

        catalog = LegacyErrorCatalog.all()
        self.errors_table = QTableWidget(len(catalog), 3)
        self.errors_table.setHorizontalHeaderLabels(["Code", "Subsystem", "Description"])
        configure_table(self.errors_table, row_height=32, stretch=True)
        self.errors_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.errors_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        for row, entry in enumerate(catalog):
            self.errors_table.setItem(row, 0, mono_table_item(str(entry.code), align_right=True))
            self.errors_table.setItem(row, 1, QTableWidgetItem(entry.subsystem.value))
            self.errors_table.setItem(row, 2, QTableWidgetItem(entry.short))
        self.stack.addWidget(self._view_page(
            self.errors_table,
            "Historical: error codes recovered from the LabVIEW software, kept to read old logs.",
        ))

    @staticmethod
    def _view_page(table: QTableWidget, note: str, *, fit: bool = False) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        caption = QLabel(note)
        caption.setObjectName("mutedNote")
        caption.setWordWrap(True)
        layout.addWidget(caption)
        if fit:
            # Short tables end after their last row instead of leaving an empty box.
            rows = table.rowCount() * table.verticalHeader().defaultSectionSize()
            # The styled header is ~34 px; its sizeHint before polish is smaller.
            header_height = max(table.horizontalHeader().sizeHint().height(), 36)
            table.setFixedHeight(rows + header_height + 6)
            layout.addWidget(table)
            layout.addStretch(1)
        else:
            layout.addWidget(table, 1)
        return page

    def _show_view(self, key: str) -> None:
        index = {"current": 0, "labview": 1, "errors": 2}.get(key, 0)
        self.stack.setCurrentIndex(index)

    def _populate_active_table(self) -> None:
        for row, subsystem in enumerate(Subsystem):
            profile = self.window.config.instruments.profile(subsystem)
            framing = f"{profile.bytesize}{profile.parity.upper()}{profile.stopbits:g}"
            parity = _PARITY_NAMES.get(profile.parity.upper(), profile.parity)
            framing_parts = [_terminator_text(profile.write_prefix)] if profile.write_prefix else []
            framing_parts += ["command", _terminator_text(profile.write_terminator)] if profile.write_terminator \
                else ["command"]
            command_end = " + ".join(framing_parts)
            self.table.setItem(row, 0, QTableWidgetItem(subsystem.value))
            self.table.setItem(row, 1, mono_table_item(profile.port or "Not assigned"))
            self.table.setItem(row, 2, mono_table_item(str(profile.baudrate), align_right=True))
            framing_item = mono_table_item(framing)
            framing_item.setToolTip(f"{profile.bytesize} data bits, parity {parity.lower()}, {profile.stopbits:g} stop bit(s)")
            self.table.setItem(row, 3, framing_item)
            self.table.setItem(row, 4, QTableWidgetItem(command_end))
            self.table.setItem(row, 5, QTableWidgetItem(_terminator_text(profile.read_terminator)))

    def refresh(self) -> None:
        self._populate_active_table()


class LogsPage(QWidget):
    MAX_ROWS = 500

    def __init__(self, window: "MainWindow") -> None:
        super().__init__()
        self.window = window
        self._last_event: str | None = None
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)
        self.header = PageHeader("Logs", "Events from this session. Every event is also kept in rotating JSON log files.")
        self.filter = QLineEdit()
        self.filter.setPlaceholderText("Filter events")
        self.filter.setClearButtonEnabled(True)
        self.filter.setMinimumWidth(200)
        self.filter.textChanged.connect(self._apply_filter)
        self.copy_button = button("Copy", "secondary", tooltip="Copy the selected events, or all shown events")
        self.copy_button.clicked.connect(self.copy_visible)
        self.clear_button = button("Clear view", "tertiary", tooltip="Hide the events shown so far; the log files keep them")
        self.clear_button.clicked.connect(self.clear_view)
        self.header.add_action(self.filter)
        self.header.add_action(self.copy_button)
        self.header.add_action(self.clear_button)
        self.count_label = self.header.add_chip(chip("0 events"))
        root.addWidget(self.header)

        self.text = QListWidget()
        self.text.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.text.setUniformItemSizes(True)
        self.text.setWordWrap(False)
        self.text.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.empty = QLabel("No events recorded yet. Activity and errors are also written to rotating JSON logs.")
        self.empty.setObjectName("mutedNote")
        self.empty.setWordWrap(True)
        root.addWidget(self.empty)
        root.addWidget(self.text, 1)

    def _matches(self, line: str) -> bool:
        needle = self.filter.text().strip().lower()
        return not needle or needle in line.lower()

    def _apply_filter(self, *_args) -> None:
        for row in range(self.text.count()):
            item = self.text.item(row)
            item.setHidden(not self._matches(item.text()))

    def _new_events(self) -> list[str] | None:
        """Events added since the last refresh, or None when a full rebuild is needed."""
        events = self.window.events
        if self._last_event is None:
            return None
        for index in range(len(events) - 1, -1, -1):
            # Identity, not equality: two events can carry identical text.
            if events[index] is self._last_event:
                return events[index + 1:]
        return None

    def refresh(self) -> None:
        events = self.window.events
        count = len(events)
        set_chip(self.count_label, _plural(count, "event"))
        new = self._new_events()
        at_bottom = self.text.verticalScrollBar().value() >= self.text.verticalScrollBar().maximum() - 2
        if new is None:
            self.text.clear()
            new = events
        for line in new:
            item = QListWidgetItem(line)
            self.text.addItem(item)
            if not self._matches(line):
                item.setHidden(True)  # only takes effect once the item is in the list
        overflow = self.text.count() - self.MAX_ROWS
        for _ in range(max(0, overflow)):
            self.text.takeItem(0)
        if events:
            self._last_event = events[-1]
        self.empty.setVisible(self.text.count() == 0)
        self.text.setVisible(self.text.count() > 0)
        if new and at_bottom:
            self.text.scrollToBottom()

    def clear_view(self) -> None:
        """Clear the list only; the in-memory events and log files are untouched."""
        self.text.clear()
        if self.window.events:
            self._last_event = self.window.events[-1]
        self.empty.setText("View cleared. New events will appear here.")
        self.empty.setVisible(True)
        self.text.setVisible(False)

    def copy_visible(self) -> None:
        selected = [item for item in self.text.selectedItems() if not item.isHidden()]
        if selected:
            rows = sorted(selected, key=self.text.row)
        else:
            rows = [self.text.item(i) for i in range(self.text.count()) if not self.text.item(i).isHidden()]
        QGuiApplication.clipboard().setText("\n".join(item.text() for item in rows))
