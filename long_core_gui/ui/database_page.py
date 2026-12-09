"""IRM database page: connection settings, result logging and write history.

Specimens are chosen directly on the Queue page through the shared
``MainWindow.database_session``. This page owns connection settings,
``Save Yes-No.vi`` / ``assemble_and_write_DB.vi`` result logging, and the
per-workspace write history.
"""

from __future__ import annotations

import csv
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
    QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMessageBox,
    QTableWidget, QVBoxLayout, QWidget,
)

from ..infrastructure.config import IrmDatabaseSettings
from ..infrastructure.irm_database import REM_PROP_COLUMNS, IrmDatabase, Specimen
from ..services.irm_database import DatabaseLog, RemPropRow, rem_prop_rows
from .database_login import ask_credentials
from .dock_layout import LAYOUT_VERSION, DockArea, settings_for
from .widgets import (
    DockPanelBody,
    PageHeader,
    button,
    chip,
    TableFill,
    configure_table,
    make_table_adjustable,
    mono_table_item,
    table_item,
    notice,
    panels_button,
    polish_dock_tabs,
    set_chip,
    set_dynamic_property,
)

if TYPE_CHECKING:
    from .main_window import MainWindow


def _muted(text: str = "") -> QLabel:
    label = QLabel(text)
    label.setObjectName("mutedNote")
    label.setWordWrap(True)
    return label


def _number(value: Any, digits: int = 1) -> str:
    if value is None:
        return ""
    if isinstance(value, float):
        return f"{value:.{digits}f}" if abs(value) >= 1e-3 or value == 0 else f"{value:.3e}"
    return str(value)


class ConnectionDialog(QDialog):
    """Connection settings; the password is never saved."""

    def __init__(self, settings: IrmDatabaseSettings, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("IRM database connection")
        self.setMinimumWidth(460)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.connection = QLineEdit(settings.connection_string)
        self.connection.setToolTip("ODBC connection string. LabVIEW used the data source irmdb.")
        self.user = QLineEdit(settings.user)
        self.table = QLineEdit(settings.results_table)
        self.table.setToolTip(
            "Table for result rows (rem_prop_table.vi). The LabVIEW name is not recovered; "
            "check it with the database administrator."
        )
        self.instrument = QLineEdit(settings.instrument_code)
        self.writes = QCheckBox("Allow writing results to the IRM database")
        self.writes.setChecked(settings.writes_enabled)
        self.ask = QCheckBox("Offer to log results when a run finishes")
        self.ask.setChecked(settings.ask_after_run)
        form.addRow("Connection", self.connection)
        self.user.setToolTip("User name suggested when someone signs in; each person can type their own.")
        form.addRow("Suggested user name", self.user)
        form.addRow("Results table", self.table)
        form.addRow("Instrument code", self.instrument)
        layout.addLayout(form)
        layout.addWidget(self.writes)
        layout.addWidget(self.ask)
        layout.addWidget(_muted(
            "Each person signs in with their own database user name and password when they connect. "
            "The password is never saved. Simulated runs are never written to the IRM database."
        ))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def settings(self) -> IrmDatabaseSettings:
        return IrmDatabaseSettings(
            connection_string=self.connection.text().strip(),
            user=self.user.text().strip(),
            results_table=self.table.text().strip(),
            writes_enabled=self.writes.isChecked(),
            instrument_code=self.instrument.text().strip(),
            ask_after_run=self.ask.isChecked(),
        )


class DatabasePage(QWidget):
    """Connection settings, result logging and write history (shared session)."""

    RESULT_COLUMNS = (
        "Status", "Specimen", "Owner", "Date", "Time", "Type", "Treatment",
        "Moment (Am²)", "Dec (°)", "Inc (°)", "J", "N", "Position (mm)",
    )
    RESULT_TOOLTIPS = {
        6: "Treatment: peak AF in mT or furnace temperature in °C",
        7: "Moment in Am²",
        10: "Moment normalised by mass (Am²/kg) or by volume (A/m)",
        11: "Number of readings averaged",
    }
    COMPACT_WINDOW_WIDTH = 1240

    def __init__(self, window: "MainWindow") -> None:
        super().__init__()
        self.window = window
        self.session = window.database_session
        self.rows: list[RemPropRow] = []
        self.runs: list[dict[str, Any]] = []
        self.log = DatabaseLog(window.repository.directory)
        self._local_status: tuple[str, str] | None = None
        self._compact_docks: bool | None = None
        self._custom_layout = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(10)

        ui_settings = self._ui_settings = settings_for(window)
        has_saved_layout = ui_settings is not None and ui_settings.value("layouts/database/state") is not None
        self.dock_area = DockArea("database", ui_settings, self)
        self.results_panel = self._results_view()
        self.history_panel = self._history_view()
        self.dock_area.add_panel("results", "Log results", self.results_panel, area="left")
        self.dock_area.add_panel("history", "History", self.history_panel, area="left")
        self.dock_area.split("results", "history", "horizontal")
        self.dock_area.set_sizes(["results", "history"], [810, 350], "horizontal")
        self._wide_state = self.dock_area.saveState(LAYOUT_VERSION)
        self.dock_area.finish()

        self._custom_layout = has_saved_layout
        self.dock_area.tabifiedDockWidgetActivated.connect(lambda _dock: polish_dock_tabs(self.dock_area))
        for dock in self.dock_area.panels.values():
            dock.dockLocationChanged.connect(self._mark_custom_layout)
            dock.topLevelChanged.connect(self._mark_custom_layout)
            dock.toggleViewAction().triggered.connect(self._mark_custom_layout)

        self.header = PageHeader(
            "IRM database",
            "Connection settings, result logging and write history. Pick specimens on the Queue page.",
        )
        self.settings_button = button("Connection settings...", "tertiary")
        self.settings_button.clicked.connect(self.edit_settings)
        self.panels_button = panels_button(self.dock_area)
        self.connect_button = button("Sign in...", "primary", tooltip="Sign in to the IRM lab database with your own user name and password")
        self.connect_button.clicked.connect(self.connect_database)
        self.disconnect_button = button("Sign out")
        self.disconnect_button.clicked.connect(self.disconnect_database)
        for control in (
            self.settings_button,
            self.panels_button,
            self.disconnect_button,
            self.connect_button,
        ):
            self.header.add_action(control)
        self.connection_chip = self.header.add_chip(chip("Not connected"))
        self.user_chip = self.header.add_chip(chip("No user chosen"))
        self.writes_chip = self.header.add_chip(chip())
        outer.addWidget(self.header)

        status_row = QHBoxLayout()
        status_row.setSpacing(8)
        self.message = QLabel("OFFLINE - Sign in to the IRM database to log results.")
        self.message.setObjectName("statusLine")
        self.message.setWordWrap(True)
        self.open_queue_button = button("Pick specimens on Queue page", "tertiary")
        self.open_queue_button.clicked.connect(lambda: self.window.show_page("Queue"))
        status_row.addWidget(self.message, 1)
        status_row.addWidget(self.open_queue_button)
        outer.addLayout(status_row)

        outer.addWidget(self.dock_area, 1)

        self.session.changed.connect(self._on_session_changed)
        self.session.connection_changed.connect(self._on_connection_changed)
        self.refresh()

    # ------------------------------------------------------------------ views

    def _results_view(self) -> QWidget:
        panel = DockPanelBody(margins=10, spacing=8)
        top = QHBoxLayout()
        self.run_choice = QComboBox()
        self.run_choice.setMinimumWidth(260)
        self.run_choice.currentIndexChanged.connect(self._build_rows)
        self.rows_chip = chip("0 rows")
        self.target_chip = chip()
        top.addWidget(QLabel("Run"))
        top.addWidget(self.run_choice, 1)
        top.addWidget(self.rows_chip)
        top.addWidget(self.target_chip)
        panel.body.addLayout(top)
        self.block_notice = notice("", "warning")
        panel.body.addWidget(self.block_notice)
        self.result_table = QTableWidget(0, len(self.RESULT_COLUMNS))
        self.result_table.setHorizontalHeaderLabels(list(self.RESULT_COLUMNS))
        configure_table(self.result_table, row_height=28, empty_text="Choose a run with sample measurements.")
        make_table_adjustable(
            self.result_table, "database_results", self._ui_settings, sortable=True,
            widths={0: 70, 1: 100, 2: 80, 3: 100, 4: 82, 5: 64, 6: 84, 7: 110, 8: 70, 9: 70, 10: 100, 11: 40},
        )
        for col, tip in self.RESULT_TOOLTIPS.items():
            self.result_table.horizontalHeaderItem(col).setToolTip(tip)
        panel.body.addWidget(self.result_table, 1)
        panel.body.addWidget(_muted(
            "One row per specimen measurement and position: the readings are averaged, Dec and Inc are geographic "
            "when the specimen orientation is known, and J is normalised by mass or volume. Columns follow LabVIEW's "
            "rem_prop_table.vi."
        ))
        actions = QHBoxLayout()
        self.ask_after_run = QCheckBox("Offer to log results when a run finishes")
        self.ask_after_run.toggled.connect(self._toggle_ask)
        self.export_button = button("Export rows as CSV")
        self.export_button.clicked.connect(self.export_rows)
        self.write_button = button("Write to database", "primary")
        self.write_button.clicked.connect(self.write_rows)
        actions.addWidget(self.ask_after_run)
        actions.addStretch()
        actions.addWidget(self.export_button)
        actions.addWidget(self.write_button)
        panel.body.addLayout(actions)
        return panel

    def _history_view(self) -> QWidget:
        panel = DockPanelBody(margins=10, spacing=8)
        self.history_table = QTableWidget(0, 5)
        self.history_table.setHorizontalHeaderLabels(["Time", "Run", "Rows", "Target", "Result"])
        configure_table(self.history_table, row_height=28, empty_text="Nothing has been written yet.")
        make_table_adjustable(
            self.history_table, "database_history", self._ui_settings, sortable=True,
            widths={0: 150, 1: 90, 2: 60, 3: 220},
        )
        panel.body.addWidget(self.history_table, 1)
        return panel

    def _mark_custom_layout(self, *_args) -> None:
        self._custom_layout = True
        polish_dock_tabs(self.dock_area)

    def _is_compact_viewport(self) -> bool:
        win = self.window
        if win is not None and win.width() > 0:
            return win.width() < self.COMPACT_WINDOW_WIDTH
        return self.width() < 980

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
                self.dock_area.tabify("results", "history")
                self.dock_area.panels["results"].raise_()
            else:
                self.dock_area.restoreState(self._wide_state, LAYOUT_VERSION)
                self.dock_area.set_sizes(["results", "history"], [810, 350], "horizontal")
        finally:
            for dock in docks:
                dock.blockSignals(False)
        polish_dock_tabs(self.dock_area)

    def _show_view(self, key: str) -> None:
        panel_key = key if key in self.dock_area.panels else "results"
        dock = self.dock_area.panels[panel_key]
        dock.show()
        dock.raise_()
        if panel_key == "results":
            self._load_runs()
        else:
            self._fill_history()

    # ------------------------------------------------------------------ state

    @property
    def settings(self) -> IrmDatabaseSettings:
        return self.window.config.irm_database

    @property
    def database(self) -> IrmDatabase | None:
        return self.session.database

    @property
    def busy(self) -> bool:
        return self.session.busy

    @property
    def connected(self) -> bool:
        return self.session.connected

    @property
    def user(self) -> str:
        return self.session.user

    @property
    def users(self) -> list[str]:
        return self.session.users

    @property
    def specimens(self) -> list[Specimen]:
        return self.session.specimens

    def _target(self) -> str:
        return self.session.target_label()

    def _on_session_changed(self) -> None:
        if self.session.busy:
            self._local_status = None
        self.refresh()

    def _on_connection_changed(self, _connected: bool) -> None:
        self._local_status = None
        self._build_rows()

    def refresh(self) -> None:
        connected = self.session.connected
        busy = self.session.busy
        self.connect_button.setVisible(not connected)
        self.connect_button.setEnabled(not busy)
        self.disconnect_button.setVisible(connected)
        self.disconnect_button.setEnabled(not busy)
        self.settings_button.setEnabled(not busy)

        chip_text, chip_tone = self.session.connection_chip_state()
        set_chip(self.connection_chip, chip_text, chip_tone)
        set_chip(
            self.user_chip,
            f"User {self.session.user}" if self.session.user else "No user chosen",
            "accent" if self.session.user else "neutral",
        )
        if self.session.database is not None and self.session.database.simulated:
            set_chip(self.writes_chip, "Test writes", "neutral")
        elif self.settings.writes_enabled:
            set_chip(self.writes_chip, "Writing results allowed", "warning")
        else:
            set_chip(self.writes_chip, "Writing results off", "neutral")

        if self._local_status is not None and not busy:
            msg_text, msg_level = self._local_status
        else:
            msg_text, msg_level = self.session.prefixed_status()
        if self.message.text() != msg_text:
            self.message.setText(msg_text)
        set_dynamic_property(self.message, "level", msg_level)

        self.ask_after_run.blockSignals(True)
        self.ask_after_run.setChecked(self.settings.ask_after_run)
        self.ask_after_run.blockSignals(False)

        self._update_write_actions()
        self._load_runs()
        self._fill_history()

    # ------------------------------------------------------------ connection

    def edit_settings(self) -> None:
        dialog = ConnectionDialog(self.settings, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            settings = dialog.settings()
        except ValueError as exc:
            QMessageBox.warning(self, "Connection settings", str(exc))
            return
        self.window.config = replace(self.window.config, irm_database=settings)
        self.window.changed("Database: connection settings saved")
        self.refresh()

    def connect_database(self) -> None:
        self._local_status = None
        self.session.connect(credentials_prompt=ask_credentials(self))

    def disconnect_database(self) -> None:
        self._local_status = None
        self.session.disconnect()

    def choose_user(self, name: str) -> None:
        self._local_status = None
        self.session.choose_user(name)

    # --------------------------------------------------------------- results

    def _load_runs(self) -> None:
        current = self.run_choice.currentData()
        try:
            self.runs = [r for r in self.window.repository.list_runs() if r.get("state") in ("Completed", "Aborted")]
        except OSError:
            self.runs = []
        self.run_choice.blockSignals(True)
        self.run_choice.clear()
        for record in self.runs:
            started = str(record.get("started_at", ""))[:16].replace("T", " ")
            mode = "simulated" if record.get("mode") == "simulation" else "live"
            self.run_choice.addItem(
                f"{started}, {str(record.get('state', '')).lower()}, {mode}, run {str(record['run_id'])[:8]}",
                record["run_id"],
            )
        index = self.run_choice.findData(current) if current else 0
        self.run_choice.setCurrentIndex(max(0, index))
        self.run_choice.blockSignals(False)
        self._build_rows()

    def _run(self) -> dict[str, Any] | None:
        run_id = self.run_choice.currentData()
        return next((r for r in self.runs if r.get("run_id") == run_id), None)

    def _build_rows(self) -> None:
        run = self._run()
        if run is None:
            self.rows = []
        else:
            results = run.get("results") or [r for r in self.window.results if r.get("run_id") == run.get("run_id")]
            try:
                self.rows = rem_prop_rows(run, results, self.settings)
            except (ValueError, KeyError, TypeError) as exc:
                self.rows = []
                self._local_status = (f"ERROR - Could not prepare rows for this run: {exc}", "error")
        written = self.log.written_keys(self._target())
        table = self.result_table
        with TableFill(table):
            self._fill_result_rows(table, written)
        self._update_write_actions()

    def _fill_result_rows(self, table: QTableWidget, written) -> None:
        table.setRowCount(len(self.rows))
        for row, item in enumerate(self.rows):
            v = item.values
            status = "Written" if item.key in written else "New"
            treatment = v.get("Tmax or AF max")
            cells = (
                status, v["SpecID"], v.get("SpecOwner") or "", v.get("Date") or "", v.get("Time") or "",
                v.get("Meas Type") or "", _number(treatment, 1) if treatment is not None else "",
                _number(v.get("Moment"), 4), _number(v.get("Dec")), _number(v.get("Inc")),
                _number(v.get("J (Am2/kg or A/m)"), 4), str(v.get("N meas") or ""), _number(v.get("Meas position")),
            )
            for col, text in enumerate(cells):
                cell = mono_table_item(text, align_right=True) if col >= 6 else table_item(text, tooltip=text)
                table.setItem(row, col, cell)

    def _new_rows(self) -> list[RemPropRow]:
        written = self.log.written_keys(self._target())
        return [row for row in self.rows if row.key not in written]

    def write_block_reason(self) -> str:
        """Why the Write button is unavailable, in words; empty when writing is possible."""
        run = self._run()
        if not self.connected:
            return "Sign in to the IRM database to write results."
        if run is None or not self.rows:
            return "Choose a run with sample measurements."
        if not self._new_rows():
            return "Every row of this run is already in the database."
        if self.database is not None and not self.database.simulated:
            if not self.settings.writes_enabled:
                return "Writing to the IRM database is off. Turn it on in Connection settings."
            if run.get("mode") == "simulation":
                return "This run was simulated, so it is not written to the IRM database. Practise with the simulated database."
        return ""

    def _update_write_actions(self) -> None:
        reason = self.write_block_reason()
        new = len(self._new_rows())
        self.write_button.setText(f"Write {new} row{'s' if new != 1 else ''}" if new else "Write to database")
        self.write_button.setEnabled(not reason and not self.busy)
        self.export_button.setEnabled(bool(self.rows))
        self.block_notice.setVisible(bool(reason) and self.connected)
        self.block_notice.label.setText(reason)
        set_chip(self.rows_chip, f"{len(self.rows)} rows, {new} new" if self.rows else "0 rows")
        set_chip(self.target_chip, f"Table {self.settings.results_table}" if self.connected else "Not connected")

    def _toggle_ask(self, checked: bool) -> None:
        if checked != self.settings.ask_after_run:
            self.window.config = replace(self.window.config, irm_database=replace(self.settings, ask_after_run=checked))
            self.window.changed(f"Database: {'offer' if checked else 'do not offer'} to log results after each run")

    def _ask(self, title: str, text: str, details: str) -> bool:
        box = QMessageBox(
            QMessageBox.Icon.Question,
            title,
            text,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            self,
        )
        box.button(QMessageBox.StandardButton.Yes).setText("Write")
        box.button(QMessageBox.StandardButton.No).setText("Cancel")
        box.setDefaultButton(QMessageBox.StandardButton.No)
        box.setDetailedText(details)
        return box.exec() == QMessageBox.StandardButton.Yes

    def write_rows(self, *, confirmed: bool = False) -> None:
        if self.write_block_reason() or self.busy:
            return
        rows = self._new_rows()
        run = self._run()
        if run is None:
            return
        table = self.settings.results_table
        target = self._target()
        samples = sorted({row.sample_id for row in rows})
        if not confirmed and not self._ask(
            "Write results",
            f"Write {len(rows)} result row{'s' if len(rows) != 1 else ''} for {len(samples)} specimen"
            f"{'s' if len(samples) != 1 else ''} to the {target}, table {table}?",
            "Specimens: " + ", ".join(samples) + "\n\nColumns: " + ", ".join(REM_PROP_COLUMNS),
        ):
            return
        self.session.insert_rows(
            table,
            [row.values for row in rows],
            lambda result, error: self._written(run, rows, table, target, result, error),
            f"Writing {len(rows)} rows...",
        )

    def _written(self, run, rows, table, target, result, error: str) -> None:
        self.log.record(
            run_id=str(run.get("run_id")),
            table=table,
            target=target,
            keys=[row.key for row in rows],
            ok=not error,
            error=error,
        )
        if error:
            self._local_status = (f"ERROR - Nothing was written: {error}", "error")
            self.window.log_event(f"Database: write failed: {error}", 40)
        else:
            self._local_status = (f"READY - Wrote {result} rows to the {target}, table {table}.", "ready")
            self.window.log_event(
                f"Database: wrote {result} rows for run {str(run.get('run_id'))[:8]} to the {target}"
            )
        self._build_rows()
        self._fill_history()

    def export_rows(self) -> None:
        if not self.rows:
            return
        run = self._run() or {}
        path, _ = QFileDialog.getSaveFileName(
            self, "Export rows", f"rem_prop_{str(run.get('run_id', 'run'))[:8]}.csv", "CSV files (*.csv)"
        )
        if path:
            self.export_rows_to(path)

    def export_rows_to(self, path: str) -> None:
        with open(path, "w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(REM_PROP_COLUMNS))
            writer.writeheader()
            writer.writerows(row.values for row in self.rows)
        self._local_status = (f"READY - Exported {len(self.rows)} rows to {path}.", "ready")
        self.refresh()

    def offer_after_run(self, run_id: str) -> None:
        """Save Yes-No.vi: after a run, offer to log its results (DB Yes / DB No)."""
        if not self.settings.ask_after_run or not self.connected:
            return
        self._load_runs()
        index = self.run_choice.findData(run_id)
        if index < 0:
            return
        self.run_choice.setCurrentIndex(index)
        if self.write_block_reason():
            return
        self.window.show_page("Database")
        self._show_view("results")
        self.write_rows()

    # --------------------------------------------------------------- history

    def _fill_history(self) -> None:
        entries = list(reversed(self.log.entries))
        table = self.history_table
        with TableFill(table):
            self._fill_history_rows(table, entries)

    @staticmethod
    def _fill_history_rows(table: QTableWidget, entries: list[dict]) -> None:
        table.setRowCount(len(entries))
        for row, entry in enumerate(entries):
            cells = (
                str(entry.get("time", ""))[:19].replace("T", " "),
                str(entry.get("run_id", ""))[:8],
                str(entry.get("rows", "")),
                f"{entry.get('target', '')}, table {entry.get('table', '')}",
                "Written" if entry.get("ok") else f"Failed: {entry.get('error', '')}",
            )
            for col, text in enumerate(cells):
                cell = mono_table_item(text, align_right=True) if col == 2 else table_item(text, tooltip=text)
                table.setItem(row, col, cell)
