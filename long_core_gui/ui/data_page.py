"""Run history, record inspection, filtering, and CSV export."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .dock_layout import LAYOUT_VERSION, DockArea, settings_for
from .widgets import (
    DockPanelBody,
    PageHeader,
    button,
    chip,
    configure_table,
    divider,
    mono_table_item,
    panels_button,
    polish_dock_tabs,
    set_chip,
    set_status_pill,
    status_pill,
)

_RUN_STATE_TONES = {
    "Completed": "success",
    "Aborted": "danger",
    "Failed": "danger",
    "Interrupted": "warning",
    "Running": "accent",
    "Paused": "warning",
}

_DETAIL_FIELDS: tuple[tuple[str, str], ...] = (
    ("sample_id", "Sample"),
    ("daq_type", "DAQ"),
    ("instrument", "Instrument"),
    ("position_mm", "Position (mm)"),
    ("x", "X (a.u.)"),
    ("y", "Y (a.u.)"),
    ("z", "Z (a.u.)"),
    ("intensity", "Intensity (a.u.)"),
    ("inclination", "Inclination (°)"),
    ("declination", "Declination (°)"),
    ("geographic_inclination", "Geo incl. (°)"),
    ("geographic_declination", "Geo decl. (°)"),
    ("tilt_corrected_inclination", "Tilt incl. (°)"),
    ("tilt_corrected_declination", "Tilt decl. (°)"),
    ("run_id", "Run ID"),
    ("timestamp", "Timestamp"),
)


def _run_label(record: dict) -> str:
    started = str(record.get("started_at", ""))[:19].replace("T", " ")
    state = record.get("state", "")
    short_id = str(record.get("run_id", ""))[:8]
    return f"{started}, {state}, run {short_id}" if started else f"{state}, run {short_id}"


def _format_value(value) -> str:
    if isinstance(value, float):
        return f"{value:.6g}"
    if value is None:
        return ""
    return str(value)


class DataPage(QWidget):
    FIELDS = (
        "sample_id", "daq_type", "instrument", "position_mm",
        "x", "y", "z", "intensity", "inclination", "declination",
        "run_id", "timestamp",
        "geographic_inclination", "geographic_declination",
        "tilt_corrected_inclination", "tilt_corrected_declination",
    )
    _NUMERIC_FIELDS = frozenset({
        "position_mm", "x", "y", "z", "intensity",
        "inclination", "declination",
        "geographic_inclination", "geographic_declination",
        "tilt_corrected_inclination", "tilt_corrected_declination",
    })
    _MONO_TEXT_FIELDS = frozenset({"run_id", "timestamp"})
    COMPACT_WINDOW_WIDTH = 1240
    COMPACT_WINDOW_HEIGHT = 780

    def __init__(self, window) -> None:
        super().__init__()
        self.window = window
        self.records = []
        self.runs = []
        self._compact_docks: bool | None = None
        self._custom_layout = False

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        ui_settings = settings_for(window)
        has_saved_layout = ui_settings is not None and ui_settings.value("layouts/run_data/state") is not None
        self.dock_area = DockArea("run_data", ui_settings, self)
        self.filters_panel = self._build_filters_panel()
        self.measurements_panel = self._build_measurements_panel()
        self.details_panel = self._build_details_panel()

        self.dock_area.add_panel("filters", "Runs and filters", self.filters_panel, area="left")
        self.dock_area.add_panel("measurements", "Measurements", self.measurements_panel, area="left")
        self.dock_area.add_panel("details", "Measurement details", self.details_panel, area="left")
        self.dock_area.split("filters", "measurements", "horizontal")
        self.dock_area.split("filters", "details", "vertical")
        self.dock_area.set_sizes(["filters", "measurements"], [290, 870], "horizontal")
        self.dock_area.set_sizes(["filters", "details"], [265, 455], "vertical")
        self._wide_state = self.dock_area.saveState(LAYOUT_VERSION)
        self.dock_area.finish()

        self._custom_layout = has_saved_layout
        self.dock_area.tabifiedDockWidgetActivated.connect(lambda _dock: polish_dock_tabs(self.dock_area))
        for dock in self.dock_area.panels.values():
            dock.dockLocationChanged.connect(self._mark_custom_layout)
            dock.topLevelChanged.connect(self._mark_custom_layout)
            dock.toggleViewAction().triggered.connect(self._mark_custom_layout)

        self.header = PageHeader(
            "Run data",
            "Recorded runs and their measurements. Filter by run or sample and export to CSV.",
        )
        self.panels_button = panels_button(self.dock_area)
        self.export_button = button("Export CSV", "primary", tooltip="Save the measurements shown below as CSV")
        self.export_button.clicked.connect(self.export)
        self.header.add_action(self.panels_button)
        self.header.add_action(self.export_button)
        self.status_pill = self.header.add_chip(status_pill("No data", "none"))
        self.summary = self.header.add_chip(chip("0 measurements"))
        self.run_state_chip = self.header.add_chip(chip(""))
        self.run_state_chip.setVisible(False)
        root.addWidget(self.header)
        root.addWidget(self.dock_area, 1)

        self.setTabOrder(self.panels_button, self.export_button)
        self.setTabOrder(self.export_button, self.run)
        self.setTabOrder(self.run, self.sample)
        self.setTabOrder(self.sample, self.table)

    # -------------------------------------------------------------- builders

    def _build_filters_panel(self) -> DockPanelBody:
        panel = DockPanelBody(margins=10, spacing=8)
        panel.setMinimumWidth(220)

        run_lbl = QLabel("Run")
        run_lbl.setObjectName("fieldLabel")
        self.run = QComboBox()
        self.run.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.run.setMinimumContentsLength(14)
        self.run.currentIndexChanged.connect(self.filter_records)

        sample_lbl = QLabel("Sample")
        sample_lbl.setObjectName("fieldLabel")
        self.sample = QComboBox()
        self.sample.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.sample.setMinimumContentsLength(10)
        self.sample.currentIndexChanged.connect(self.filter_records)

        panel.body.addWidget(run_lbl)
        panel.body.addWidget(self.run)
        panel.body.addWidget(sample_lbl)
        panel.body.addWidget(self.sample)
        panel.body.addWidget(divider())

        summary_grid = QGridLayout()
        summary_grid.setContentsMargins(0, 0, 0, 0)
        summary_grid.setHorizontalSpacing(10)
        summary_grid.setVerticalSpacing(4)
        summary_grid.setColumnStretch(1, 1)
        self.run_summary_fields: dict[str, QLabel] = {}
        for row, (key, title) in enumerate((
            ("state", "State"),
            ("started", "Started"),
            ("mode", "Mode"),
            ("samples", "Samples"),
            ("rows", "Shown rows"),
        )):
            k_label = QLabel(title)
            k_label.setObjectName("detailKey")
            v_label = QLabel("—")
            v_label.setObjectName("detailValue")
            v_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            summary_grid.addWidget(k_label, row, 0, Qt.AlignmentFlag.AlignTop)
            summary_grid.addWidget(v_label, row, 1, Qt.AlignmentFlag.AlignTop)
            self.run_summary_fields[key] = v_label
        panel.body.addLayout(summary_grid)
        panel.body.addStretch(1)
        return panel

    def _build_measurements_panel(self) -> DockPanelBody:
        panel = DockPanelBody(margins=8, spacing=6)
        self.table = QTableWidget(0, len(self.FIELDS))
        self.table.setHorizontalHeaderLabels([
            "Sample", "DAQ", "Instrument", "Position (mm)",
            "X (a.u.)", "Y (a.u.)", "Z (a.u.)", "Intensity (a.u.)",
            "Inclination (°)", "Declination (°)",
            "Run ID", "Timestamp",
            "Geo incl. (°)", "Geo decl. (°)",
            "Tilt incl. (°)", "Tilt decl. (°)",
        ])
        configure_table(
            self.table,
            row_height=30,
            stretch=False,
            empty_text="No recorded measurements yet. Complete a run or choose another filter.",
        )
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.itemSelectionChanged.connect(self._update_record_details)
        panel.body.addWidget(self.table, 1)
        return panel

    def _build_details_panel(self) -> DockPanelBody:
        panel = DockPanelBody(margins=10, spacing=6)
        panel.setMinimumWidth(220)

        self.detail_empty = QLabel("Select a measurement row to inspect all recorded fields.")
        self.detail_empty.setObjectName("mutedNote")
        self.detail_empty.setWordWrap(True)
        panel.body.addWidget(self.detail_empty)

        self.detail_content = QWidget()
        grid = QGridLayout(self.detail_content)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(4)
        grid.setColumnStretch(1, 1)
        self.detail_fields: dict[str, QLabel] = {}
        for row, (key, title) in enumerate(_DETAIL_FIELDS):
            k_label = QLabel(title)
            k_label.setObjectName("detailKey")
            v_label = QLabel("—")
            v_label.setObjectName("monoValue" if key in self._NUMERIC_FIELDS or key in self._MONO_TEXT_FIELDS else "detailValue")
            v_label.setWordWrap(key in ("run_id", "timestamp"))
            v_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            grid.addWidget(k_label, row, 0, Qt.AlignmentFlag.AlignTop)
            grid.addWidget(v_label, row, 1, Qt.AlignmentFlag.AlignTop)
            self.detail_fields[key] = v_label
        grid.setRowStretch(len(_DETAIL_FIELDS), 1)

        self._detail_scroll = QScrollArea()
        self._detail_scroll.setWidgetResizable(True)
        self._detail_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._detail_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._detail_scroll.setWidget(self.detail_content)
        panel.body.addWidget(self._detail_scroll, 1)
        self._detail_scroll.setVisible(False)
        return panel

    # -------------------------------------------------------- responsiveness

    def _mark_custom_layout(self, *_args) -> None:
        self._custom_layout = True
        polish_dock_tabs(self.dock_area)

    def _is_compact_viewport(self) -> bool:
        win = self.window
        if win is not None and win.width() > 0 and win.height() > 0:
            return win.width() < self.COMPACT_WINDOW_WIDTH or win.height() < self.COMPACT_WINDOW_HEIGHT
        return self.width() < 980 or self.height() < 680

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._apply_default_arrangement(self._is_compact_viewport())
        polish_dock_tabs(self.dock_area)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self.isVisible():
            self._apply_default_arrangement(self._is_compact_viewport())
            polish_dock_tabs(self.dock_area)

    def _apply_default_arrangement(self, compact: bool) -> None:
        if self._custom_layout or compact == self._compact_docks:
            return
        self._compact_docks = compact
        docks = list(self.dock_area.panels.values())
        for dock in docks:
            dock.blockSignals(True)
        try:
            if compact:
                self.dock_area.tabify("filters", "details")
                self.dock_area.panels["filters"].raise_()
                self.dock_area.set_sizes(["filters", "measurements"], [250, 550], "horizontal")
            else:
                self.dock_area.restoreState(self._wide_state, LAYOUT_VERSION)
                self.dock_area.set_sizes(["filters", "measurements"], [290, 870], "horizontal")
                self.dock_area.set_sizes(["filters", "details"], [265, 455], "vertical")
        finally:
            for dock in docks:
                dock.blockSignals(False)
        polish_dock_tabs(self.dock_area)

    # --------------------------------------------------------------- data

    def refresh(self) -> None:
        run_id = self.run.currentData()
        sample = self.sample.currentData()
        self.runs = self.window.repository.list_runs()
        self.run.blockSignals(True)
        self.sample.blockSignals(True)
        self.run.clear()
        self.run.addItem("All measurements", None)
        for record in self.runs:
            self.run.addItem(_run_label(record), record["run_id"])
        self.run.setCurrentIndex(max(0, self.run.findData(run_id)))
        self.sample.clear()
        self.sample.addItem("All samples", None)
        for name in sorted({str(r.get("sample_id", "")) for r in self.window.results}):
            self.sample.addItem(name, name)
        self.sample.setCurrentIndex(max(0, self.sample.findData(sample)))
        self.run.blockSignals(False)
        self.sample.blockSignals(False)
        self.filter_records()

    def filter_records(self, *args) -> None:
        run_id, sample = self.run.currentData(), self.sample.currentData()
        rows = self.window.results
        selected = next((r for r in self.runs if r["run_id"] == run_id), None)
        if selected:
            # A recovered workspace can be older than the durable run snapshot.
            rows = selected.get("results", [])
        self.records = [r for r in rows if (sample is None or r.get("sample_id") == sample)]
        count = len(self.records)
        self.export_button.setEnabled(count > 0)
        if count > 0:
            set_status_pill(self.status_pill, "Simulated", "simulated")
        else:
            set_status_pill(self.status_pill, "No data", "none")
        set_chip(self.summary, f"{count} measurement{'s' if count != 1 else ''}")
        run_state = str(selected.get("state", "")) if selected else ""
        if run_state:
            set_chip(self.run_state_chip, f"Run {run_state.lower()}", _RUN_STATE_TONES.get(run_state, "neutral"))
        self.run_state_chip.setVisible(bool(run_state))

        distinct_samples = len({str(r.get("sample_id", "")) for r in self.records if r.get("sample_id")})
        if selected is not None:
            started = str(selected.get("started_at", ""))[:19].replace("T", " ") or "—"
            mode = "Simulated" if selected.get("mode") == "simulation" else str(selected.get("mode") or "—")
            self.run_summary_fields["state"].setText(run_state or "—")
            self.run_summary_fields["started"].setText(started)
            self.run_summary_fields["mode"].setText(mode)
        else:
            self.run_summary_fields["state"].setText(f"{len(self.runs)} run{'s' if len(self.runs) != 1 else ''}")
            self.run_summary_fields["started"].setText("All runs")
            self.run_summary_fields["mode"].setText("Simulated" if count else "—")
        self.run_summary_fields["samples"].setText(str(distinct_samples))
        self.run_summary_fields["rows"].setText(str(count))

        self.table.blockSignals(True)
        self.table.setRowCount(count)
        for row, record in enumerate(self.records):
            for col, key in enumerate(self.FIELDS):
                text = _format_value(record.get(key))
                if key in self._NUMERIC_FIELDS:
                    self.table.setItem(row, col, mono_table_item(text, align_right=True))
                elif key in self._MONO_TEXT_FIELDS:
                    self.table.setItem(row, col, mono_table_item(text))
                else:
                    self.table.setItem(row, col, QTableWidgetItem(text))
        self.table.blockSignals(False)
        if count > 0 and self.table.currentRow() < 0:
            self.table.selectRow(0)
        self._update_record_details()

    def _update_record_details(self) -> None:
        row = self.table.currentRow()
        if not (0 <= row < len(self.records)):
            self.detail_empty.setVisible(True)
            self._detail_scroll.setVisible(False)
            return
        record = self.records[row]
        for key, label in self.detail_fields.items():
            text = _format_value(record.get(key))
            label.setText(text or "—")
        self.detail_empty.setVisible(False)
        self._detail_scroll.setVisible(True)

    def export(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Export measurements", "long-core-measurements.csv", "CSV (*.csv)")
        if path:
            try:
                self.window.repository.export_results(path, self.records)
            except OSError as exc:
                QMessageBox.critical(self, "Export failed", str(exc))
                return
            self.window.log_event(f"Exported {len(self.records)} measurements to {path}")
