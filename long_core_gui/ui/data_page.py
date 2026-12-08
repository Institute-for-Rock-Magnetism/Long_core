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
    button,
    configure_table,
    mono_table_item,
    page_title,
    set_status_pill,
    status_pill,
)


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
        heading, caption = page_title(
            "Run data",
            "Inspect recorded simulations, recover interrupted runs, and export the selected measurements.",
        )
        root.addWidget(heading)
        root.addWidget(caption)
        root.addSpacing(8)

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
        self.export_button = button("Export CSV", "primary")
        self.export_button.clicked.connect(self.export)
        toolbar.addWidget(run_lbl)
        toolbar.addWidget(self.run, 2)
        toolbar.addWidget(sample_lbl)
        toolbar.addWidget(self.sample, 1)
        toolbar.addWidget(self.export_button)
        root.addLayout(toolbar)

        summary_row = QHBoxLayout()
        summary_row.setSpacing(8)
        self.status_pill = status_pill("NO DATA", "none")
        self.summary = QLabel("0 measurements")
        self.summary.setObjectName("monoValue")
        self.summary.setWordWrap(True)
        summary_row.addWidget(self.status_pill)
        summary_row.addWidget(self.summary, 1)
        root.addLayout(summary_row)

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

        self.setTabOrder(self.run, self.sample)
        self.setTabOrder(self.sample, self.export_button)
        self.setTabOrder(self.export_button, self.table)

    def refresh(self) -> None:
        run_id = self.run.currentData()
        sample = self.sample.currentData()
        self.runs = self.window.repository.list_runs()
        self.run.blockSignals(True)
        self.sample.blockSignals(True)
        self.run.clear()
        self.run.addItem("All measurements", None)
        for record in self.runs:
            self.run.addItem(
                f"{record.get('started_at', '')[:19]} · {record.get('state', '')} · {record['run_id'][:8]}",
                record["run_id"],
            )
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
            set_status_pill(self.status_pill, "SIMULATED", "simulated")
        else:
            set_status_pill(self.status_pill, "NO DATA", "none")
        state_suffix = f" · {selected.get('state', '')}" if selected else ""
        self.summary.setText(f"{count} measurement{'s' if count != 1 else ''}{state_suffix}")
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
