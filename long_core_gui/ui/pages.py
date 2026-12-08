"""Navigable pages for queue preparation, execution, plots, and diagnostics."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Callable

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QTextCursor, QTextFormat
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QDoubleSpinBox, QFileDialog,
    QFrame, QGridLayout, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QScrollArea,
    QSplitter, QTableWidget, QTableWidgetItem, QTextEdit, QVBoxLayout, QWidget,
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
    button,
    configure_table,
    mono_table_item,
    page_title,
    set_dynamic_property,
    set_status_pill,
    status_pill,
)

if TYPE_CHECKING:
    from .main_window import MainWindow


def _heading(layout: QVBoxLayout, title: str, subtitle: str) -> None:
    heading, caption = page_title(title, subtitle)
    layout.addWidget(heading)
    layout.addWidget(caption)
    layout.addSpacing(8)


def _format_elapsed(seconds: float | None) -> str:
    if seconds is None:
        return "—"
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
        return "—"
    unit = _treatment_unit(step.treatment_type)
    formatted = f"{value:g}"
    return f"{formatted} {unit}" if unit else formatted


class OverviewPage(QWidget):
    def __init__(self, window: "MainWindow") -> None:
        super().__init__()
        self.window = window
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(12)
        _heading(root, "Control center", "A calm view of the queue, run state, instruments, and recent events.")

        row = QHBoxLayout()
        row.setSpacing(12)
        self.cards = {
            "queued": MetricCard("Queued steps", "0", tone="rust", mono=True),
            "results": MetricCard("Measurements", "0", tone="gold", mono=True),
            "state": MetricCard("Run state", "Idle", tone="teal"),
            "mode": MetricCard("Operating mode", "SIM", tone="slate"),
        }
        for card in self.cards.values():
            row.addWidget(card)
        root.addLayout(row)

        actions = QHBoxLayout()
        actions.setSpacing(10)
        action_buttons = []
        for text, page, kind in (
            ("Open run console", "Run", "primary"),
            ("Prepare queue", "Queue", "secondary"),
            ("Inspect plots", "Plots", "secondary"),
        ):
            control = button(text, kind)
            control.clicked.connect(lambda checked=False, name=page: window.show_page(name))
            actions.addWidget(control)
            action_buttons.append(control)
        actions.addStretch()
        root.addLayout(actions)

        group = QGroupBox("Recent activity")
        box = QVBoxLayout(group)
        box.setContentsMargins(10, 8, 10, 10)
        self.activity = QPlainTextEdit()
        self.activity.setReadOnly(True)
        self.activity.setProperty("console", True)
        self.activity.setPlaceholderText("No operator activity yet. Queue changes, runs, and hardware events will appear here.")
        box.addWidget(self.activity)
        root.addWidget(group, 1)

        for first, second in zip(action_buttons, action_buttons[1:]):
            self.setTabOrder(first, second)
        self.setTabOrder(action_buttons[-1], self.activity)

    def refresh(self) -> None:
        self.cards["queued"].value.setText(str(len(self.window.queue_steps)))
        self.cards["results"].value.setText(str(len(self.window.results)))
        self.cards["state"].value.setText(self.window.engine.state)
        if not self.window.config.simulation_mode:
            mode_text = "LOCKED"
        elif self.window.config.hardware_enabled:
            mode_text = "SIM + PROBES"
        else:
            mode_text = "SIM ONLY"
        self.cards["mode"].value.setText(mode_text)
        self.activity.setPlainText("\n".join(self.window.events[-12:][::-1]))


class QueuePage(QWidget):
    def __init__(self, window: "MainWindow") -> None:
        super().__init__()
        self.window = window
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)
        _heading(root, "Measurement queue", "Build validated recipes from the recovered LabVIEW queue and action clusters.")

        form_box = QGroupBox("Add queue step")
        form = QGridLayout(form_box)
        form.setContentsMargins(12, 10, 12, 10)
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(6)
        for column in range(3):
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
        self.value = QDoubleSpinBox()
        self.value.setRange(0, 100000)
        self.value.setDecimals(3)
        self.positions = QLineEdit("0, 10, 20")
        self.positions.setPlaceholderText("Discrete positions in mm (e.g. 0, 10, 20)")
        fields = [
            ("Sample ID", self.sample_id),
            ("Measurement", self.measurement),
            ("Mode", self.mode),
            ("Treatment", self.treatment),
            ("Treatment order", self.order),
            ("Amplitude / temp / pause", self.value),
        ]
        for index, (label, control) in enumerate(fields):
            column, row = index % 3, (index // 3) * 2
            lbl = QLabel(label)
            lbl.setObjectName("fieldLabel")
            form.addWidget(lbl, row, column)
            form.addWidget(control, row + 1, column)
        pos_lbl = QLabel("Discrete positions (mm)")
        pos_lbl.setObjectName("fieldLabel")
        form.addWidget(pos_lbl, 4, 0)
        form.addWidget(self.positions, 5, 0, 1, 2)
        self.add_button = button("Add step", "primary")
        self.add_button.clicked.connect(self.add_step)
        form.addWidget(self.add_button, 5, 2)
        root.addWidget(form_box)

        toolbar = QGridLayout()
        toolbar.setHorizontalSpacing(8)
        toolbar.setVerticalSpacing(6)
        self._toolbar_buttons: dict[str, QPushButton] = {}
        for index, (label, callback, kind) in enumerate((
            ("Edit recipe", self.edit_selected, "secondary"),
            ("Duplicate", self.duplicate_selected, "secondary"),
            ("Move up", lambda: self.move_selected(-1), "secondary"),
            ("Move down", lambda: self.move_selected(1), "secondary"),
            ("Remove selected", self.remove_selected, "secondary"),
            ("Clear", self.clear, "danger"),
            ("Import queue", self.import_plan, "secondary"),
            ("Export queue", self.export_plan, "secondary"),
        )):
            control = button(label, kind)
            control.clicked.connect(callback)
            toolbar.addWidget(control, index // 4, index % 4)
            self._toolbar_buttons[label] = control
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
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        root.addWidget(self.table, 1)

        self.table.doubleClicked.connect(self.edit_selected)
        self.table.itemSelectionChanged.connect(self._update_toolbar_state)
        self.mode.currentTextChanged.connect(self.update_fields)
        self.measurement.currentTextChanged.connect(self.update_fields)
        self.treatment.currentTextChanged.connect(self.update_fields)
        self.update_fields()

        tab_chain = [
            self.sample_id, self.measurement, self.mode, self.treatment,
            self.order, self.value, self.positions, self.add_button,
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
            step = QueueStep(
                sample=SampleMetadata(sample_id=self.sample_id.text().strip()),
                measurement_type=measurement,
                treatment_type=treatment,
                treatment_order=TreatmentOrder(self.order.currentText()),
                measurement_mode=mode,
                treatment_value=treatment_value,
                pause_seconds=pause_seconds,
                continuous=continuous,
                discrete=discrete,
            )
        except (DomainValidationError, ValueError) as exc:
            QMessageBox.warning(self, "Invalid queue step", str(exc))
            return
        self.window.queue_steps.append(step)
        self.sample_id.clear()
        self.window.changed(f"Added {step.sample.sample_id} to the queue")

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
        self.table.setRowCount(len(self.window.queue_steps))
        for row, step in enumerate(self.window.queue_steps):
            self.table.setItem(row, 0, mono_table_item(str(row + 1), align_right=True))
            self.table.setItem(row, 1, QTableWidgetItem(step.sample.sample_id))
            self.table.setItem(row, 2, QTableWidgetItem(step.measurement_type.value))
            self.table.setItem(row, 3, QTableWidgetItem(step.measurement_mode.value if step.measurement_mode else "None"))
            self.table.setItem(row, 4, QTableWidgetItem(step.treatment_type.value))
            self.table.setItem(row, 5, QTableWidgetItem(step.treatment_order.value))
            self.table.setItem(row, 6, mono_table_item(_format_step_value(step), align_right=True))
        self._update_toolbar_state()


class RunPage(QWidget):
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
        root.setSpacing(6)

        # Compact single-row header so the twin retains height at 1080x700.
        controls = QHBoxLayout()
        controls.setContentsMargins(0, 0, 0, 0)
        controls.setSpacing(8)
        title = QLabel("Run console")
        title.setObjectName("runPageTitle")
        title.setToolTip("Review the generated action sequence before execution begins.")
        homing_lbl = QLabel("Homing")
        homing_lbl.setObjectName("fieldLabel")
        self.homing = QComboBox()
        self.homing.addItems([item.value for item in HomingPolicy])
        self.homing.currentTextChanged.connect(self.set_homing)
        self.start = button("Start simulation", "primary")
        self.start.clicked.connect(window.start_run)
        self.pause = button("Pause", "secondary")
        self.pause.clicked.connect(window.toggle_pause)
        self.abort = button("Abort", "danger")
        self.abort.clicked.connect(window.abort_run)
        controls.addWidget(title)
        controls.addSpacing(8)
        controls.addWidget(homing_lbl)
        controls.addWidget(self.homing)
        controls.addStretch(1)
        controls.addWidget(self.start)
        controls.addWidget(self.pause)
        controls.addWidget(self.abort)
        root.addLayout(controls)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setFormat("%p%")
        root.addWidget(self.progress)

        # The live twin sits above the run state and the action plan. Both
        # dividers are draggable so the operator can trade twin height for plan rows.
        self.twin = RunTwinPanel(window)

        state_box = QGroupBox("Current state")
        state_layout = QVBoxLayout(state_box)
        state_layout.setContentsMargins(10, 8, 10, 8)
        state_layout.setSpacing(6)

        state_top = QHBoxLayout()
        state_top.setSpacing(8)
        self.state = QLabel("Idle")
        self.state.setObjectName("runStateValue")
        self.state.setProperty("stateKind", "idle")
        self.mode_pill = status_pill("NO DATA", "none")
        state_top.addWidget(self.state)
        state_top.addStretch(1)
        state_top.addWidget(self.mode_pill)
        state_layout.addLayout(state_top)

        self.detail = QLabel("Ready to build a plan")
        self.detail.setObjectName("mutedNote")
        self.detail.setWordWrap(True)
        state_layout.addWidget(self.detail)

        meta = QGridLayout()
        meta.setContentsMargins(0, 2, 0, 0)
        meta.setHorizontalSpacing(10)
        meta.setVerticalSpacing(4)
        meta.setColumnStretch(1, 1)

        elapsed_key = QLabel("Elapsed")
        elapsed_key.setObjectName("twinKey")
        self.elapsed = QLabel("—")
        self.elapsed.setObjectName("monoValue")
        meta.addWidget(elapsed_key, 0, 0, Qt.AlignmentFlag.AlignTop)
        meta.addWidget(self.elapsed, 0, 1, Qt.AlignmentFlag.AlignTop)

        steps_key = QLabel("Actions")
        steps_key.setObjectName("twinKey")
        self.step_count = QLabel("0 / 0")
        self.step_count.setObjectName("monoValue")
        meta.addWidget(steps_key, 1, 0, Qt.AlignmentFlag.AlignTop)
        meta.addWidget(self.step_count, 1, 1, Qt.AlignmentFlag.AlignTop)

        action_key = QLabel("Current")
        action_key.setObjectName("twinKey")
        self.current_action = QLabel("No active action")
        self.current_action.setObjectName("twinVal")
        self.current_action.setWordWrap(True)
        meta.addWidget(action_key, 2, 0, Qt.AlignmentFlag.AlignTop)
        meta.addWidget(self.current_action, 2, 1, Qt.AlignmentFlag.AlignTop)

        state_layout.addLayout(meta)
        state_layout.addStretch(1)

        action_box = QGroupBox("Auditable action plan")
        action_layout = QVBoxLayout(action_box)
        action_layout.setContentsMargins(10, 8, 10, 8)
        self.actions = QPlainTextEdit()
        self.actions.setReadOnly(True)
        self.actions.setProperty("console", True)
        self.actions.setPlaceholderText("The validated action sequence will appear here before execution.")
        action_layout.addWidget(self.actions)

        self.lower_split = QSplitter(Qt.Orientation.Horizontal)
        self.lower_split.setChildrenCollapsible(False)
        self.lower_split.addWidget(state_box)
        self.lower_split.addWidget(action_box)
        self.lower_split.setStretchFactor(0, 1)
        self.lower_split.setStretchFactor(1, 3)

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
            self.current_action.setText("—")
            return
        selection = QTextEdit.ExtraSelection()
        # Amber band: visible on the dark console in both themes.
        selection.format.setBackground(QColor(242, 166, 64, 110))
        selection.format.setForeground(QColor(255, 255, 255))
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
        total = self._total_actions()
        self.current_action.setText(summary or "—")
        self.step_count.setText(f"{index} / {total}")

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
            self.step_count.setText("0 / 0")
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
            set_status_pill(self.mode_pill, "SIMULATED", "simulated")
            self.step_count.setText(f"{self._active_action_index} / {total}")
        else:
            if self._elapsed_timer.isActive():
                self._elapsed_timer.stop()
            if self._run_started_at is not None and state in {"Completed", "Aborted", "Failed"}:
                self._elapsed_seconds = max(0.0, self._clock() - self._run_started_at)
                self._run_started_at = None
            self.elapsed.setText(_format_elapsed(self._elapsed_seconds))
            if state == "Idle":
                self.current_action.setText("No active action")
                self.step_count.setText(f"0 / {total}")
                if self.window.queue_steps:
                    set_status_pill(self.mode_pill, "SIMULATED", "simulated")
                else:
                    set_status_pill(self.mode_pill, "NO DATA", "none")
            elif state == "Completed":
                self.current_action.setText("All actions completed")
                self.step_count.setText(f"{total} / {total}")
                set_status_pill(self.mode_pill, "SIMULATED", "simulated")
            else:
                self.step_count.setText(f"{self._active_action_index} / {total}")
                set_status_pill(self.mode_pill, "SIMULATED", "simulated")


class PlotsPage(QWidget):
    def __init__(self, window: "MainWindow") -> None:
        super().__init__()
        self.window = window
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)
        _heading(root, "Measurement plots", "Sample readings only: simulated XYZ and intensity in arbitrary units (a.u.); inclination and declination in degrees (°).")

        controls = QHBoxLayout()
        controls.setSpacing(8)
        inst_lbl = QLabel("Instrument")
        inst_lbl.setObjectName("fieldLabel")
        sample_lbl = QLabel("Sample")
        sample_lbl.setObjectName("fieldLabel")
        self.instrument = QComboBox()
        self.instrument.addItems(["SQUID", "MS"])
        self.sample_filter = QComboBox()
        self.sample_filter.addItem("All samples", None)
        self.status_pill = status_pill("NO DATA", "none")
        self.count_label = QLabel("0 readings shown")
        self.count_label.setObjectName("monoValue")
        controls.addWidget(inst_lbl)
        controls.addWidget(self.instrument)
        controls.addSpacing(6)
        controls.addWidget(sample_lbl)
        controls.addWidget(self.sample_filter)
        controls.addStretch(1)
        controls.addWidget(self.status_pill)
        controls.addWidget(self.count_label)
        root.addLayout(controls)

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
        self.count_label.setText(f"{plotted} sample reading{'s' if plotted != 1 else ''} (latest 400)")
        if plotted > 0:
            set_status_pill(self.status_pill, "SIMULATED", "simulated")
        else:
            set_status_pill(self.status_pill, "NO DATA", "none")


class InstrumentsPage(QWidget):
    """Recovered instrument topology; scrolls so every table stays reachable."""

    def __init__(self, window: "MainWindow") -> None:
        super().__init__()
        self.window = window
        shell = QVBoxLayout(self)
        shell.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        root = QVBoxLayout(content)
        root.setContentsMargins(0, 0, 6, 0)
        root.setSpacing(10)
        shell.addWidget(scroll)
        scroll.setWidget(content)

        _heading(root, "Instruments", "Recovered serial topology with intentionally unassigned physical ports.")
        warning = QFrame()
        warning.setObjectName("safetyCard")
        warning_layout = QVBoxLayout(warning)
        warning_layout.setContentsMargins(18, 14, 18, 14)
        warning_layout.setSpacing(4)
        title = QLabel("HARDWARE COMMISSIONING LOCK")
        title.setObjectName("safetyTitle")
        copy = QLabel("Real I/O is disabled until exact ports, framing, calibration, limits, interlocks, and expected replies are independently verified. Simulation never opens a serial port.")
        copy.setWordWrap(True)
        warning_layout.addWidget(title)
        warning_layout.addWidget(copy)
        root.addWidget(warning)

        self.table = QTableWidget(len(Subsystem), 6)
        self.table.setHorizontalHeaderLabels(["Subsystem", "Port", "Baud (bps)", "Data bits", "Parity", "Terminator"])
        configure_table(self.table, row_height=34, stretch=True)
        self.table.setMinimumHeight(len(Subsystem) * 34 + 42)
        self._populate_active_table()
        root.addWidget(self.table)

        recovered = QLabel("Recovered LabVIEW defaults (historical software values - not commissioned)")
        recovered.setObjectName("sectionTitle")
        root.addWidget(recovered)
        settings = LegacySettings()
        self.recovered_table = QTableWidget(8, 4)
        self.recovered_table.setHorizontalHeaderLabels(["Subsystem", "Recovered port", "Baud (bps)", "Recovered source"])
        configure_table(self.recovered_table, row_height=32, stretch=True)
        self.recovered_table.setMinimumHeight(8 * 32 + 42)
        rows = [
            ("ARM", settings.serial.arm_port, settings.serial.baudrate, "Initializer2.vi diagram constant"),
            ("SQUID", "COM1-COM4 set", settings.serial.baudrate, "Initializer2.vi diagram constants"),
            ("MS", "COM1-COM4 set", settings.serial.baudrate, "Initializer2.vi diagram constants"),
            ("DG", "COM1-COM4 set", settings.serial.baudrate, "Initializer2.vi diagram constants"),
            ("IRM", "COM1-COM4 set", settings.serial.baudrate, "Initializer2.vi diagram constants"),
            ("FURNACE", "COM1-COM4 set", settings.serial.baudrate, "Initializer2.vi diagram constants"),
            ("TRACK", "COM1-COM4 set", settings.serial.baudrate, "Initializer2.vi diagram constants"),
            ("all", "0=COM1 ... 8=COM9", "setup help text", "Full Initialize System.vi help text"),
        ]
        for row, values in enumerate(rows):
            self.recovered_table.setItem(row, 0, QTableWidgetItem(str(values[0])))
            self.recovered_table.setItem(row, 1, mono_table_item(str(values[1])))
            self.recovered_table.setItem(row, 2, mono_table_item(str(values[2]), align_right=isinstance(values[2], int)))
            self.recovered_table.setItem(row, 3, QTableWidgetItem(str(values[3])))
        root.addWidget(self.recovered_table)

        errors_label = QLabel("Recovered legacy error catalog")
        errors_label.setObjectName("sectionTitle")
        root.addWidget(errors_label)
        catalog = LegacyErrorCatalog.all()
        self.errors_table = QTableWidget(len(catalog), 3)
        self.errors_table.setHorizontalHeaderLabels(["Code", "Subsystem", "Description"])
        configure_table(self.errors_table, row_height=32, stretch=True)
        self.errors_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.errors_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.errors_table.setMinimumHeight(200)
        self.errors_table.setMaximumHeight(300)
        for row, entry in enumerate(catalog):
            self.errors_table.setItem(row, 0, mono_table_item(str(entry.code), align_right=True))
            self.errors_table.setItem(row, 1, QTableWidgetItem(entry.subsystem.value))
            self.errors_table.setItem(row, 2, QTableWidgetItem(entry.short))
        root.addWidget(self.errors_table)
        root.addStretch()

    def _populate_active_table(self) -> None:
        for row, subsystem in enumerate(Subsystem):
            profile = self.window.config.instruments.profile(subsystem)
            self.table.setItem(row, 0, QTableWidgetItem(subsystem.value))
            self.table.setItem(row, 1, mono_table_item(profile.port or "UNASSIGNED"))
            self.table.setItem(row, 2, mono_table_item(str(profile.baudrate), align_right=True))
            self.table.setItem(row, 3, mono_table_item(str(profile.bytesize), align_right=True))
            self.table.setItem(row, 4, mono_table_item(str(profile.parity)))
            self.table.setItem(row, 5, mono_table_item(repr(profile.write_terminator)))

    def refresh(self) -> None:
        self._populate_active_table()


class LogsPage(QWidget):
    def __init__(self, window: "MainWindow") -> None:
        super().__init__()
        self.window = window
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)
        _heading(root, "Diagnostics", "Operator-visible events are mirrored to rotating structured JSON logs.")
        bar = QHBoxLayout()
        self.count_label = QLabel("0 events")
        self.count_label.setObjectName("monoValue")
        bar.addWidget(self.count_label)
        bar.addStretch(1)
        root.addLayout(bar)
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.setProperty("console", True)
        self.text.setPlaceholderText("No diagnostic events recorded yet. Activity and errors are mirrored to rotating JSON logs.")
        root.addWidget(self.text, 1)

    def refresh(self) -> None:
        count = len(self.window.events)
        self.count_label.setText(f"{count} event{'s' if count != 1 else ''}")
        self.text.setPlainText("\n".join(self.window.events))
