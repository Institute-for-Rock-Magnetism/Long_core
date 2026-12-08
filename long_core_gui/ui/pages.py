"""Navigable pages for queue preparation, execution, plots, and diagnostics."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QTextCursor, QTextFormat
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout,
    QFrame, QGridLayout, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QScrollArea,
    QSpinBox, QSplitter, QTableWidget, QTableWidgetItem, QTextEdit, QVBoxLayout, QWidget,
)

from ..domain import (
    ContinuousMeasurementParameters, DiscreteMeasurementParameters,
    DomainValidationError, HomingPolicy, MeasurementMode, MeasurementType,
    QueuePlan, QueueStep, SampleMetadata, TreatmentOrder, TreatmentType,
)
from ..infrastructure import Subsystem
from ..infrastructure.error_codes import LegacyErrorCatalog
from ..infrastructure.legacy_settings import LegacySettings
from .recipe_dialog import RecipeDialog
from .twin.compact import RunTwinPanel
from .plot_widget import MeasurementPlots
from .widgets import MetricCard, button, page_title

if TYPE_CHECKING:
    from .main_window import MainWindow


def _heading(layout: QVBoxLayout, title: str, subtitle: str) -> None:
    heading, caption = page_title(title, subtitle)
    layout.addWidget(heading)
    layout.addWidget(caption)
    layout.addSpacing(10)


class OverviewPage(QWidget):
    def __init__(self, window: "MainWindow") -> None:
        super().__init__()
        self.window = window
        root = QVBoxLayout(self)
        _heading(root, "Control center", "A calm view of the queue, run state, instruments, and recent events.")
        row = QHBoxLayout()
        self.cards = {
            "queued": MetricCard("Queued", tone="rust"),
            "results": MetricCard("Measurements", tone="gold"),
            "state": MetricCard("Run state", "Idle", tone="teal"),
            "mode": MetricCard("Operating mode", "SIM", tone="slate"),
        }
        for card in self.cards.values():
            row.addWidget(card)
        root.addLayout(row)
        actions = QHBoxLayout()
        for text, page, kind in (
            ("Prepare queue", "Queue", "secondary"),
            ("Open run console", "Run", "primary"),
            ("Inspect plots", "Plots", "secondary"),
        ):
            control = button(text, kind)
            control.clicked.connect(lambda checked=False, name=page: window.show_page(name))
            actions.addWidget(control)
        actions.addStretch()
        root.addLayout(actions)
        group = QGroupBox("Recent activity")
        box = QVBoxLayout(group)
        self.activity = QPlainTextEdit()
        self.activity.setReadOnly(True)
        self.activity.setProperty("console", True)
        self.activity.setPlaceholderText("Operator activity will appear here.")
        box.addWidget(self.activity)
        root.addWidget(group, 1)

    def refresh(self) -> None:
        self.cards["queued"].value.setText(str(len(self.window.queue_steps)))
        self.cards["results"].value.setText(str(len(self.window.results)))
        self.cards["state"].value.setText(self.window.engine.state)
        self.cards["mode"].value.setText("SIM" if self.window.config.simulation_mode else "LOCKED")
        self.activity.setPlainText("\n".join(self.window.events[-12:][::-1]))


class QueuePage(QWidget):
    def __init__(self, window: "MainWindow") -> None:
        super().__init__()
        self.window = window
        root = QVBoxLayout(self)
        _heading(root, "Measurement queue", "Build validated recipes from the recovered LabVIEW queue and action clusters.")
        form_box = QGroupBox("Add queue step")
        form = QGridLayout(form_box)
        for column in range(3): form.setColumnStretch(column, 1)
        self.sample_id = QLineEdit(); self.sample_id.setPlaceholderText("Sample ID")
        self.measurement = QComboBox(); self.measurement.addItems([item.value for item in MeasurementType])
        self.mode = QComboBox(); self.mode.addItems([item.value for item in MeasurementMode])
        self.treatment = QComboBox(); self.treatment.addItems([item.value for item in TreatmentType])
        self.order = QComboBox(); self.order.addItems([item.value for item in TreatmentOrder])
        self.value = QDoubleSpinBox(); self.value.setRange(0, 100000); self.value.setDecimals(3)
        self.positions = QLineEdit("0, 10, 20"); self.positions.setPlaceholderText("Discrete positions in mm")
        fields = [
            ("Sample ID", self.sample_id), ("Measurement", self.measurement),
            ("Mode", self.mode), ("Treatment", self.treatment),
            ("Treatment order", self.order), ("Amplitude / temperature / pause", self.value),
        ]
        for index, (label, control) in enumerate(fields):
            column, row = index % 3, (index // 3) * 2
            form.addWidget(QLabel(label), row, column)
            form.addWidget(control, row + 1, column)
        form.addWidget(QLabel("Discrete positions"), 4, 0)
        form.addWidget(self.positions, 5, 0, 1, 2)
        add = button("Add step", "primary"); add.clicked.connect(self.add_step)
        form.addWidget(add, 5, 2)
        root.addWidget(form_box)
        toolbar = QGridLayout()
        for index, (label, callback) in enumerate((
            ("Edit recipe", self.edit_selected), ("Duplicate", self.duplicate_selected),
            ("Move up", lambda: self.move_selected(-1)), ("Move down", lambda: self.move_selected(1)),
            ("Remove selected", self.remove_selected), ("Clear", self.clear),
            ("Import queue", self.import_plan), ("Export queue", self.export_plan),
        )):
            control = button(label); control.clicked.connect(callback); toolbar.addWidget(control, index // 4, index % 4)
        root.addLayout(toolbar)
        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(["#", "Sample", "Measurement", "Mode", "Treatment", "Order", "Value"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setDefaultSectionSize(38)
        root.addWidget(self.table, 1)
        self.table.doubleClicked.connect(self.edit_selected)
        self.mode.currentTextChanged.connect(self.update_fields)
        self.measurement.currentTextChanged.connect(self.update_fields)
        self.treatment.currentTextChanged.connect(self.update_fields)
        self.update_fields()

    def update_fields(self) -> None:
        has_measurement = self.measurement.currentText() != MeasurementType.NONE.value
        self.mode.setEnabled(has_measurement)
        self.positions.setEnabled(has_measurement and self.mode.currentText() == MeasurementMode.DISCRETE.value)
        self.value.setEnabled(self.treatment.currentText() != TreatmentType.NONE.value)

    def add_step(self) -> None:
        if self.window.engine.active: return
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
        if self.window.engine.active: return
        rows = sorted({index.row() for index in self.table.selectedIndexes()}, reverse=True)
        for row in rows:
            del self.window.queue_steps[row]
        if rows:
            self.window.changed(f"Removed {len(rows)} queue step(s)")

    def clear(self) -> None:
        if self.window.engine.active: return
        if self.window.queue_steps and QMessageBox.question(self, "Clear queue", "Remove all queue steps?") == QMessageBox.StandardButton.Yes:
            self.window.queue_steps.clear(); self.window.changed("Cleared the queue")

    def import_plan(self) -> None:
        if self.window.engine.active: return
        path, _ = QFileDialog.getOpenFileName(self, "Import queue", "", "JSON (*.json)")
        if not path: return
        try:
            plan = self.window.repository.import_plan(path)
        except RuntimeError as exc:
            QMessageBox.critical(self, "Import failed", str(exc)); return
        self.window.queue_steps = list(plan.steps)
        self.window.homing = plan.homing
        self.window.changed(f"Imported queue from {path}")

    def export_plan(self) -> None:
        if not self.window.queue_steps:
            QMessageBox.information(self, "Empty queue", "Add at least one queue step first."); return
        path, _ = QFileDialog.getSaveFileName(self, "Export queue", "long-core-queue.json", "JSON (*.json)")
        if path:
            self.window.repository.export_plan(path, QueuePlan(tuple(self.window.queue_steps), self.window.homing))
            self.window.log_event(f"Exported queue to {path}")

    def edit_selected(self, *args) -> None:
        if self.window.engine.active: return
        row = self.table.currentRow()
        if row < 0: return
        dialog = RecipeDialog(self.window.queue_steps[row], self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.window.queue_steps[row] = dialog.step
            self.window.changed(f"Updated recipe for {dialog.step.sample.sample_id}")
            self.table.selectRow(row)

    def duplicate_selected(self) -> None:
        if self.window.engine.active: return
        row = self.table.currentRow()
        if row < 0: return
        self.window.queue_steps.insert(row+1, self.window.queue_steps[row])
        self.window.changed("Duplicated queue step")
        self.table.selectRow(row+1)

    def move_selected(self, direction: int) -> None:
        if self.window.engine.active: return
        row = self.table.currentRow(); target = row + direction
        if row < 0 or not 0 <= target < len(self.window.queue_steps): return
        steps = self.window.queue_steps
        steps[row], steps[target] = steps[target], steps[row]
        self.window.changed("Reordered queue")
        self.table.selectRow(target)

    def refresh(self) -> None:
        self.setEnabled(not self.window.engine.active)
        self.table.setRowCount(len(self.window.queue_steps))
        for row, step in enumerate(self.window.queue_steps):
            values = [row + 1, step.sample.sample_id, step.measurement_type.value,
                      step.measurement_mode.value if step.measurement_mode else "None",
                      step.treatment_type.value, step.treatment_order.value,
                      step.pause_seconds if step.pause_seconds is not None else step.treatment_value]
            for column, value in enumerate(values):
                self.table.setItem(row, column, QTableWidgetItem("" if value is None else str(value)))


class RunPage(QWidget):
    def __init__(self, window: "MainWindow") -> None:
        super().__init__(); self.window = window
        root = QVBoxLayout(self)
        _heading(root, "Run console", "Review the generated action sequence before any execution begins.")
        controls = QHBoxLayout()
        self.homing = QComboBox(); self.homing.addItems([item.value for item in HomingPolicy])
        self.homing.currentTextChanged.connect(self.set_homing)
        self.start = button("Start simulation", "primary"); self.start.clicked.connect(window.start_run)
        self.pause = button("Pause"); self.pause.clicked.connect(window.toggle_pause)
        self.abort = button("Abort", "danger"); self.abort.clicked.connect(window.abort_run)
        controls.addWidget(QLabel("Homing policy")); controls.addWidget(self.homing)
        controls.addStretch(); controls.addWidget(self.start); controls.addWidget(self.pause); controls.addWidget(self.abort)
        root.addLayout(controls)
        self.progress = QProgressBar(); self.progress.setRange(0, 100); root.addWidget(self.progress)

        # The live twin sits above the run state and the action plan. Both
        # dividers are draggable so the operator can trade twin height for plan rows.
        self.twin = RunTwinPanel(window)
        state_box = QGroupBox("Current state"); state_layout = QVBoxLayout(state_box)
        self.state = QLabel("Idle"); self.state.setObjectName("metricValue")
        self.detail = QLabel("Ready to build a plan"); self.detail.setWordWrap(True)
        state_layout.addWidget(self.state); state_layout.addWidget(self.detail); state_layout.addStretch()
        action_box = QGroupBox("Auditable action plan"); action_layout = QVBoxLayout(action_box)
        self.actions = QPlainTextEdit(); self.actions.setReadOnly(True)
        self.actions.setProperty("console", True)
        self.actions.setPlaceholderText("The validated action sequence will appear here before execution.")
        action_layout.addWidget(self.actions)

        self.lower_split = QSplitter(Qt.Orientation.Horizontal)
        self.lower_split.setChildrenCollapsible(False)
        self.lower_split.addWidget(state_box); self.lower_split.addWidget(action_box)
        self.lower_split.setStretchFactor(0, 1); self.lower_split.setStretchFactor(1, 3)
        self.split = QSplitter(Qt.Orientation.Vertical)
        self.split.setChildrenCollapsible(False)
        self.split.addWidget(self.twin); self.split.addWidget(self.lower_split)
        self.split.setStretchFactor(0, 3); self.split.setStretchFactor(1, 2)
        self.split.setSizes([460, 300])
        root.addWidget(self.split, 1)

    def highlight_action(self, index: int) -> None:
        """Mark the running action (1-based) in the plan and keep it in view."""
        block = self.actions.document().findBlockByNumber(index - 1)
        if not block.isValid():
            self.actions.setExtraSelections([])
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

    def clear_highlight(self) -> None:
        self.actions.setExtraSelections([])

    def set_homing(self, value: str) -> None:
        if self.window.engine.active: return
        self.window.homing = HomingPolicy(value)
        self.window._persist()
        self.preview()

    def preview(self) -> None:
        if self.window.engine.active: return
        from ..domain import ActionBuilder
        if not self.window.queue_steps:
            self.actions.clear(); return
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


class PlotsPage(QWidget):
    def __init__(self, window: "MainWindow") -> None:
        super().__init__(); self.window = window
        root = QVBoxLayout(self)
        _heading(root, "Measurement plots", "Sample readings only: simulated XYZ and intensity in arbitrary units; inclination and declination in degrees.")
        controls = QHBoxLayout()
        self.instrument = QComboBox(); self.instrument.addItems(["SQUID", "MS"])
        self.sample_filter = QComboBox(); self.sample_filter.addItem("All samples", None)
        controls.addWidget(QLabel("Instrument")); controls.addWidget(self.instrument)
        controls.addWidget(QLabel("Sample")); controls.addWidget(self.sample_filter)
        controls.addStretch(); controls.addWidget(QLabel("Latest 400 sample readings in acquisition order"))
        root.addLayout(controls)
        self.plots = MeasurementPlots(); root.addWidget(self.plots, 1)
        self.instrument.currentIndexChanged.connect(self.filter_records)
        self.sample_filter.currentIndexChanged.connect(self.filter_records)

    def refresh(self) -> None:
        current = self.sample_filter.currentData()
        self.sample_filter.blockSignals(True)
        self.sample_filter.clear(); self.sample_filter.addItem("All samples", None)
        for sample in sorted({str(r.get("sample_id", "")) for r in self.window.results}):
            self.sample_filter.addItem(sample, sample)
        self.sample_filter.setCurrentIndex(max(0, self.sample_filter.findData(current)))
        self.sample_filter.blockSignals(False)
        self.filter_records()

    def filter_records(self, *args) -> None:
        sample = self.sample_filter.currentData()
        self.plots.set_records([r for r in self.window.results if r.get("instrument") == self.instrument.currentText() and (sample is None or r.get("sample_id") == sample)])


class InstrumentsPage(QWidget):
    """Recovered instrument topology; scrolls so every table stays reachable."""

    def __init__(self, window: "MainWindow") -> None:
        super().__init__(); self.window = window
        shell = QVBoxLayout(self); shell.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea(); scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget(); root = QVBoxLayout(content)
        shell.addWidget(scroll); scroll.setWidget(content)
        _heading(root, "Instruments", "Recovered serial topology with intentionally unassigned physical ports.")
        warning = QFrame(); warning.setObjectName("safetyCard"); warning_layout = QVBoxLayout(warning)
        warning_layout.setContentsMargins(20, 18, 20, 18)
        title = QLabel("HARDWARE COMMISSIONING LOCK"); title.setObjectName("safetyTitle")
        copy = QLabel("Real I/O is disabled until exact ports, framing, calibration, limits, interlocks, and expected replies are independently verified. Simulation never opens a serial port.")
        copy.setWordWrap(True); warning_layout.addWidget(title); warning_layout.addWidget(copy); root.addWidget(warning)

        self.table = QTableWidget(len(Subsystem), 6)
        self.table.setHorizontalHeaderLabels(["Subsystem", "Port", "Baud", "Data bits", "Parity", "Terminator"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        for row, subsystem in enumerate(Subsystem):
            profile = window.config.instruments.profile(subsystem)
            values = [subsystem.value, profile.port or "UNASSIGNED", profile.baudrate, profile.bytesize, profile.parity, repr(profile.write_terminator)]
            for column, value in enumerate(values): self.table.setItem(row, column, QTableWidgetItem(str(value)))
        root.addWidget(self.table)

        recovered = QLabel("Recovered LabVIEW defaults (historical software values - not commissioned)")
        recovered.setObjectName("sectionTitle"); root.addWidget(recovered)
        settings = LegacySettings()
        self.recovered_table = QTableWidget(8, 4)
        self.recovered_table.setHorizontalHeaderLabels(["Subsystem", "Recovered port", "Baud", "Recovered source"])
        self.recovered_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.recovered_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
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
            for column, value in enumerate(values):
                self.recovered_table.setItem(row, column, QTableWidgetItem(str(value)))
        root.addWidget(self.recovered_table)

        errors_label = QLabel("Recovered legacy error catalog")
        errors_label.setObjectName("sectionTitle"); root.addWidget(errors_label)
        catalog = LegacyErrorCatalog.all()
        self.errors_table = QTableWidget(len(catalog), 3)
        self.errors_table.setHorizontalHeaderLabels(["Code", "Subsystem", "Description"])
        self.errors_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.errors_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.errors_table.setMaximumHeight(300)
        for row, entry in enumerate(catalog):
            self.errors_table.setItem(row, 0, QTableWidgetItem(str(entry.code)))
            self.errors_table.setItem(row, 1, QTableWidgetItem(entry.subsystem.value))
            self.errors_table.setItem(row, 2, QTableWidgetItem(entry.short))
        root.addWidget(self.errors_table)
        root.addStretch()


    def refresh(self) -> None:
        for row, subsystem in enumerate(Subsystem):
            profile = self.window.config.instruments.profile(subsystem)
            values = [subsystem.value, profile.port or "UNASSIGNED", profile.baudrate, profile.bytesize, profile.parity, repr(profile.write_terminator)]
            for column, value in enumerate(values):
                self.table.setItem(row, column, QTableWidgetItem(str(value)))


class LogsPage(QWidget):
    def __init__(self, window: "MainWindow") -> None:
        super().__init__(); self.window = window
        root = QVBoxLayout(self)
        _heading(root, "Diagnostics", "Operator-visible events are mirrored to rotating structured JSON logs.")
        self.text = QPlainTextEdit(); self.text.setReadOnly(True)
        self.text.setProperty("console", True)
        self.text.setPlaceholderText("Application diagnostics will appear here.")
        root.addWidget(self.text, 1)

    def refresh(self) -> None:
        self.text.setPlainText("\n".join(self.window.events))
