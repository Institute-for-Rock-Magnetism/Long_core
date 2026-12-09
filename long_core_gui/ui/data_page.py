"""Run history, record inspection, filtering, and CSV export."""

from __future__ import annotations

from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .widgets import (
    PageHeader,
    button,
    chip,
    configure_table,
    mono_table_item,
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


def _run_label(record: dict) -> str:
    started = str(record.get("started_at", ""))[:19].replace("T", " ")
    state = record.get("state", "")
    short_id = str(record.get("run_id", ""))[:8]
    return f"{started}, {state}, run {short_id}" if started else f"{state}, run {short_id}"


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

    def __init__(self, window) -> None:
        super().__init__()
        self.window = window
        self.records = []
        self.runs = []

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)
        self.header = PageHeader(
            "Run data",
            "Recorded runs and their measurements. Filter by run or sample and export to CSV.",
        )
        self.export_button = button("Export CSV", "primary", tooltip="Save the measurements shown below as CSV")
        self.export_button.clicked.connect(self.export)
        self.header.add_action(self.export_button)
        self.status_pill = self.header.add_chip(status_pill("No data", "none"))
        self.summary = self.header.add_chip(chip("0 measurements"))
        self.run_state_chip = self.header.add_chip(chip(""))
        self.run_state_chip.setVisible(False)
        root.addWidget(self.header)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        run_lbl = QLabel("Run")
        run_lbl.setObjectName("fieldLabel")
        sample_lbl = QLabel("Sample")
        sample_lbl.setObjectName("fieldLabel")
        self.run = QComboBox()
        self.run.setMinimumWidth(240)
        self.sample = QComboBox()
        self.sample.setMinimumWidth(140)
        self.run.currentIndexChanged.connect(self.filter_records)
        self.sample.currentIndexChanged.connect(self.filter_records)
        toolbar.addWidget(run_lbl)
        toolbar.addWidget(self.run, 2)
        toolbar.addSpacing(6)
        toolbar.addWidget(sample_lbl)
        toolbar.addWidget(self.sample, 1)
        root.addLayout(toolbar)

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
            row_height=34,
            stretch=False,
            empty_text="No recorded measurements yet. Complete a run or choose another filter above.",
        )
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        root.addWidget(self.table, 1)

        self.setTabOrder(self.export_button, self.run)
        self.setTabOrder(self.run, self.sample)
        self.setTabOrder(self.sample, self.table)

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
        self.table.setRowCount(count)
        for row, record in enumerate(self.records):
            for col, key in enumerate(self.FIELDS):
                value = record.get(key)
                if isinstance(value, float):
                    text = f"{value:.6g}"
                elif value is None:
                    text = ""
                else:
                    text = str(value)
                if key in self._NUMERIC_FIELDS:
                    self.table.setItem(row, col, mono_table_item(text, align_right=True))
                elif key in self._MONO_TEXT_FIELDS:
                    self.table.setItem(row, col, mono_table_item(text))
                else:
                    self.table.setItem(row, col, QTableWidgetItem(text))

    def export(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Export measurements", "long-core-measurements.csv", "CSV (*.csv)")
        if path:
            try:
                self.window.repository.export_results(path, self.records)
            except OSError as exc:
                QMessageBox.critical(self, "Export failed", str(exc))
                return
            self.window.log_event(f"Exported {len(self.records)} measurements to {path}")
