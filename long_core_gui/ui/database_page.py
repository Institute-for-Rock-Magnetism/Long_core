"""IRM database page: specimens into the queue, results back to the database.

Brings together what LabVIEW spread over get_usernames.vi (user list at
start-up), Discrete Sample Selection_DB.vi and Section Information_DB.vi (Get
Spec, Limit Specimen, Limit Batch ID, Add2Batch, Update len/area), and
Save Yes-No.vi with assemble_and_write_DB.vi (DB Yes / DB No after a run).
"""

from __future__ import annotations

import csv
import os
from dataclasses import replace
from typing import TYPE_CHECKING, Any, Callable

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout,
    QHeaderView, QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QSplitter,
    QStackedWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from ..domain import QueueStep
from ..domain.models import DomainValidationError
from ..infrastructure.config import IrmDatabaseSettings
from ..infrastructure.irm_database import (
    PASSWORD_ENV, REM_PROP_COLUMNS, IrmDatabase, IrmDatabaseError, Specimen, open_odbc, open_simulated,
)
from ..services.irm_database import (
    DatabaseLog, RemPropRow, fill_from_specimen, rem_prop_rows, specimen_matches, specimen_to_sample,
)
from .widgets import PageHeader, SegmentedControl, WorkPanel, button, chip, configure_table, mono_table_item, notice, set_chip

if TYPE_CHECKING:
    from .main_window import MainWindow

SIMULATED, LIVE = "simulated", "live"


class _Task(QThread):
    done = Signal(object, str)

    def __init__(self, work: Callable[[], Any], parent: QWidget) -> None:
        super().__init__(parent)
        self.work = work

    def run(self) -> None:
        try:
            self.done.emit(self.work(), "")
        except Exception as exc:  # reported on the page, never raised into Qt
            self.done.emit(None, str(exc) or type(exc).__name__)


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
        self.table.setToolTip("Table for result rows (rem_prop_table.vi). The LabVIEW name is not recovered; check it with the database administrator.")
        self.instrument = QLineEdit(settings.instrument_code)
        self.writes = QCheckBox("Allow writing results to the IRM database")
        self.writes.setChecked(settings.writes_enabled)
        self.ask = QCheckBox("Offer to log results when a run finishes")
        self.ask.setChecked(settings.ask_after_run)
        form.addRow("Connection", self.connection)
        form.addRow("Login", self.user)
        form.addRow("Results table", self.table)
        form.addRow("Instrument code", self.instrument)
        layout.addLayout(form)
        layout.addWidget(self.writes)
        layout.addWidget(self.ask)
        layout.addWidget(_muted(
            f"The password is asked for when you connect and is kept only for this session. "
            f"To skip typing it, set the {PASSWORD_ENV} environment variable. Simulated runs are never "
            "written to the IRM database."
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
    """Specimens from the IRM database into the queue; results back after a run."""

    SPECIMEN_COLUMNS = ("Specimen", "Description", "Batch", "Length (cm)", "Azimuth", "Plunge", "Mass (g)", "Volume (cc)")
    RESULT_COLUMNS = ("Status", "Specimen", "Owner", "Date", "Time", "Type", "Treatment", "Moment", "Dec", "Inc", "J", "N", "Position (mm)")

    def __init__(self, window: "MainWindow") -> None:
        super().__init__()
        self.window = window
        self.database: IrmDatabase | None = None
        self.users: list[str] = []
        self.specimens: list[Specimen] = []
        self.shown: list[Specimen] = []
        self.user = ""
        self.rows: list[RemPropRow] = []
        self.runs: list[dict[str, Any]] = []
        self.log = DatabaseLog(window.repository.directory)
        self._task: _Task | None = None
        self._password = ""

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(10)
        self.header = PageHeader(
            "IRM database",
            "Bring specimens from the IRM database into the queue, and log results back after a run.",
        )
        self.source = SegmentedControl([(SIMULATED, "Simulated"), (LIVE, "IRM database")], SIMULATED)
        self.source.setToolTip("Simulated: a built-in practice database. IRM database: the lab database over ODBC.")
        self.settings_button = button("Connection settings...", "tertiary")
        self.settings_button.clicked.connect(self.edit_settings)
        self.connect_button = button("Connect", "primary")
        self.connect_button.clicked.connect(self.connect_database)
        self.disconnect_button = button("Disconnect")
        self.disconnect_button.clicked.connect(self.disconnect_database)
        for control in (self.settings_button, self.source, self.disconnect_button, self.connect_button):
            self.header.add_action(control)
        self.connection_chip = self.header.add_chip(chip("Not connected"))
        self.user_chip = self.header.add_chip(chip("No user chosen"))
        self.writes_chip = self.header.add_chip(chip())
        outer.addWidget(self.header)

        self.message = _muted("Connect to load the list of users.")
        outer.addWidget(self.message)

        self.view = SegmentedControl([("specimens", "Specimens"), ("results", "Log results"), ("history", "History")], "specimens")
        self.view.on_change(self._show_view)
        view_row = QHBoxLayout()
        view_row.addWidget(self.view)
        view_row.addStretch()
        outer.addLayout(view_row)
        self.views = QStackedWidget()
        self.views.addWidget(self._specimens_view())
        self.views.addWidget(self._results_view())
        self.views.addWidget(self._history_view())
        outer.addWidget(self.views, 1)
        self.refresh()

    # ------------------------------------------------------------------ views

    def _specimens_view(self) -> QWidget:
        split = QSplitter(Qt.Orientation.Horizontal)
        split.setChildrenCollapsible(False)
        users = WorkPanel("Users")
        self.user_filter = QLineEdit()
        self.user_filter.setPlaceholderText("Find a user")
        self.user_filter.setClearButtonEnabled(True)
        self.user_filter.textChanged.connect(self._fill_users)
        self.user_list = QListWidget()
        self.user_list.itemSelectionChanged.connect(self._user_chosen)
        users.body.addWidget(self.user_filter)
        users.body.addWidget(self.user_list, 1)
        users.setMinimumWidth(200)
        split.addWidget(users)

        panel = WorkPanel("Specimens")
        self.specimens_panel = panel
        filters = QHBoxLayout()
        self.specimen_filter = QLineEdit()
        self.specimen_filter.setPlaceholderText("Filter by specimen ID or description")
        self.specimen_filter.setClearButtonEnabled(True)
        self.specimen_filter.textChanged.connect(self._fill_specimens)
        self.batch = QComboBox()
        self.batch.setMinimumWidth(150)
        self.batch.addItem("All batches", "")
        self.batch.currentIndexChanged.connect(self._fill_specimens)
        self.count_chip = chip("0 specimens")
        filters.addWidget(self.specimen_filter, 1)
        filters.addWidget(self.batch)
        filters.addWidget(self.count_chip)
        panel.body.addLayout(filters)
        self.specimen_table = QTableWidget(0, len(self.SPECIMEN_COLUMNS))
        self.specimen_table.setHorizontalHeaderLabels(list(self.SPECIMEN_COLUMNS))
        configure_table(
            self.specimen_table, row_height=32, selection_mode=QAbstractItemView.SelectionMode.ExtendedSelection,
            empty_text="Choose a user to see their specimens.",
        )
        header = self.specimen_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.specimen_table.itemSelectionChanged.connect(self._update_specimen_actions)
        panel.body.addWidget(self.specimen_table, 1)
        self.template_note = _muted()
        panel.body.addWidget(self.template_note)
        actions = QHBoxLayout()
        self.select_all = button("Select all shown", "tertiary")
        self.select_all.clicked.connect(self.specimen_table.selectAll)
        self.fill_button = button("Fill details for queued samples", tooltip=(
            "Copy orientation, mass, volume and length into queue steps whose sample ID matches (LabVIEW Update len/area)"
        ))
        self.fill_button.clicked.connect(self.fill_queue_details)
        self.add_button = button("Add to queue", "primary")
        self.add_button.clicked.connect(self.add_selected_to_queue)
        actions.addWidget(self.select_all)
        actions.addStretch()
        actions.addWidget(self.fill_button)
        actions.addWidget(self.add_button)
        panel.body.addLayout(actions)
        split.addWidget(panel)
        split.setStretchFactor(1, 1)
        split.setSizes([230, 900])
        return split

    def _results_view(self) -> QWidget:
        panel = WorkPanel("Results for the IRM database")
        top = QHBoxLayout()
        self.run_choice = QComboBox()
        self.run_choice.setMinimumWidth(320)
        self.run_choice.currentIndexChanged.connect(self._build_rows)
        self.rows_chip = chip("0 rows")
        self.target_chip = chip()
        top.addWidget(QLabel("Run"))
        top.addWidget(self.run_choice)
        top.addWidget(self.rows_chip)
        top.addWidget(self.target_chip)
        top.addStretch()
        panel.body.addLayout(top)
        self.block_notice = notice("", "warning")
        panel.body.addWidget(self.block_notice)
        self.result_table = QTableWidget(0, len(self.RESULT_COLUMNS))
        self.result_table.setHorizontalHeaderLabels(list(self.RESULT_COLUMNS))
        configure_table(self.result_table, row_height=30, empty_text="Choose a run with sample measurements.")
        header = self.result_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setStretchLastSection(True)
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
        panel = WorkPanel("Writes from this workspace")
        self.history_table = QTableWidget(0, 5)
        self.history_table.setHorizontalHeaderLabels(["Time", "Run", "Rows", "Target", "Result"])
        configure_table(self.history_table, row_height=30, empty_text="Nothing has been written yet.")
        header = self.history_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setStretchLastSection(True)
        panel.body.addWidget(self.history_table, 1)
        return panel

    def _show_view(self, key: str) -> None:
        self.views.setCurrentIndex({"specimens": 0, "results": 1, "history": 2}[key])
        if key == "results":
            self._load_runs()
        elif key == "history":
            self._fill_history()

    # ------------------------------------------------------------------ state

    @property
    def settings(self) -> IrmDatabaseSettings:
        return self.window.config.irm_database

    @property
    def busy(self) -> bool:
        return self._task is not None

    @property
    def connected(self) -> bool:
        return self.database is not None and self.database.is_open

    def _target(self) -> str:
        if self.database is None:
            return ""
        return "simulated database" if self.database.simulated else f"IRM database ({self.database.description})"

    def refresh(self) -> None:
        connected = self.connected
        self.connect_button.setVisible(not connected)
        self.connect_button.setEnabled(not self.busy)
        self.disconnect_button.setVisible(connected)
        self.disconnect_button.setEnabled(not self.busy)
        self.source.setEnabled(not connected and not self.busy)
        self.settings_button.setEnabled(not self.busy)
        if self.busy:
            set_chip(self.connection_chip, "Working", "accent")
        elif connected:
            set_chip(self.connection_chip, "Simulated database" if self.database.simulated else "Connected to IRM database",
                     "accent" if self.database.simulated else "success")
        else:
            set_chip(self.connection_chip, "Not connected", "neutral")
        set_chip(self.user_chip, f"User {self.user}" if self.user else "No user chosen", "accent" if self.user else "neutral")
        if self.database is not None and self.database.simulated:
            set_chip(self.writes_chip, "Practice writes", "neutral")
        elif self.settings.writes_enabled:
            set_chip(self.writes_chip, "Writing results allowed", "warning")
        else:
            set_chip(self.writes_chip, "Writing results off", "neutral")
        self.ask_after_run.blockSignals(True)
        self.ask_after_run.setChecked(self.settings.ask_after_run)
        self.ask_after_run.blockSignals(False)
        queue = self.window.pages.get("Queue") if hasattr(self.window, "pages") else None
        summary = queue.step_summary() if queue is not None and hasattr(queue, "step_summary") else ""
        self.template_note.setText(
            f"New queue steps use the settings in the Queue page's Add a step form: {summary}." if summary else ""
        )
        self._update_specimen_actions()
        self._update_write_actions()
        if self.views.currentIndex() == 1:
            self._load_runs()

    def _update_specimen_actions(self) -> None:
        selected = len(self._selected_specimens())
        running = self.window.engine.active
        self.add_button.setText(f"Add {selected} to queue" if selected else "Add to queue")
        self.add_button.setEnabled(bool(selected) and not running and not self.busy)
        self.fill_button.setEnabled(bool(self.specimens) and bool(self.window.queue_steps) and not running)
        self.select_all.setEnabled(bool(self.shown))

    def _start(self, work: Callable[[], Any], done: Callable[[Any, str], None], message: str) -> None:
        if self._task is not None:
            return
        task = _Task(work, self)
        self._task = task
        self.message.setText(message)

        def finished(result, error):
            self._task = None
            done(result, error)
            self.refresh()

        task.done.connect(finished)
        task.finished.connect(task.deleteLater)
        self.refresh()
        task.start()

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
        if self.connected or self.busy:
            return
        if self.source.value() == LIVE:
            settings = self.settings
            password = self._password or os.environ.get(PASSWORD_ENV, "")
            if not password:
                password, ok = QInputDialog.getText(
                    self, "IRM database", f"Password for {settings.user or 'the database'} on {settings.connection_string}",
                    QLineEdit.EchoMode.Password,
                )
                if not ok:
                    return
            self._password = password

            def work():
                database = open_odbc(settings, password)
                return database, database.users()
        else:
            practice = str(self.window.repository.directory / "practice_database.sqlite")

            def work():
                database = open_simulated(practice)
                return database, database.users()

        self._start(work, self._connected, "Connecting...")

    def _connected(self, result, error: str) -> None:
        if error:
            self._password = ""
            self.message.setText(f"Could not connect: {error}")
            self.window.log_event(f"Database: could not connect: {error}", 30)
            return
        self.database, self.users = result
        self.message.setText(f"Connected to the {self._target()}. {len(self.users)} users. Choose one to see their specimens.")
        self.window.log_event(f"Database: connected to the {self._target()}")
        self._fill_users()

    def disconnect_database(self) -> None:
        if self.busy:
            return
        if self.database is not None:
            self.database.close()
        self.database = None
        self.users, self.specimens, self.shown, self.user = [], [], [], ""
        self.user_list.clear()
        self._fill_specimens()
        self.message.setText("Disconnected.")
        self.refresh()

    # ------------------------------------------------------------- specimens

    def _fill_users(self) -> None:
        text = self.user_filter.text().strip().casefold()
        self.user_list.blockSignals(True)
        self.user_list.clear()
        for name in self.users:
            if not text or text in name.casefold():
                item = QListWidgetItem(name)
                self.user_list.addItem(item)
                if name == self.user:
                    item.setSelected(True)
        self.user_list.blockSignals(False)

    def _user_chosen(self) -> None:
        items = self.user_list.selectedItems()
        if items:
            self.choose_user(items[0].text())

    def choose_user(self, name: str) -> None:
        if not self.connected or self.busy or not name:
            return
        database = self.database
        self._start(lambda: (name, database.specimens(name)), self._specimens_loaded, f"Loading specimens for {name}...")

    def _specimens_loaded(self, result, error: str) -> None:
        if error:
            self.message.setText(f"Could not load specimens: {error}")
            return
        self.user, self.specimens = result
        batches = sorted({s.batch_id for s in self.specimens if s.batch_id}, key=str.casefold)
        self.batch.blockSignals(True)
        self.batch.clear()
        self.batch.addItem("All batches", "")
        for name in batches:
            self.batch.addItem(name, name)
        self.batch.blockSignals(False)
        self.specimens_panel.title.setText(f"Specimens of {self.user}")
        self.message.setText(
            f"{len(self.specimens)} specimens for {self.user}. Select the ones to measure, then Add to queue."
            if self.specimens else f"No specimens are registered to {self.user}."
        )
        self._fill_specimens()

    def _fill_specimens(self) -> None:
        batch = self.batch.currentData() or ""
        self.shown = [s for s in self.specimens if specimen_matches(s, self.specimen_filter.text(), batch)]
        table = self.specimen_table
        table.setRowCount(len(self.shown))
        for row, specimen in enumerate(self.shown):
            values = (
                specimen.specimen_id, specimen.description, specimen.batch_id, _number(specimen.length_cm),
                _number(specimen.azimuth_deg), _number(specimen.plunge_deg), _number(specimen.mass_g, 2),
                _number(specimen.volume_cc, 2),
            )
            tip = "\n".join(f"{key}: {'' if value is None else value}" for key, value in specimen.raw.items())
            for col, text in enumerate(values):
                item = mono_table_item(text, align_right=True) if col >= 3 else QTableWidgetItem(text)
                item.setToolTip(tip)
                table.setItem(row, col, item)
        total = len(self.specimens)
        set_chip(self.count_chip, f"{len(self.shown)} of {total} specimens" if len(self.shown) != total else f"{total} specimens")
        self._update_specimen_actions()

    def _selected_specimens(self) -> list[Specimen]:
        rows = sorted({index.row() for index in self.specimen_table.selectedIndexes()})
        return [self.shown[row] for row in rows if row < len(self.shown)]

    def add_selected_to_queue(self) -> None:
        if self.window.engine.active:
            return
        queue = self.window.pages["Queue"]
        steps: list[QueueStep] = []
        notes: list[str] = []
        for specimen in self._selected_specimens():
            sample, warnings = specimen_to_sample(specimen)
            notes += [f"{specimen.specimen_id}: {w}" for w in warnings]
            try:
                steps.append(queue.step_for_sample(sample))
            except (DomainValidationError, ValueError) as exc:
                QMessageBox.warning(self, "Check the Queue form", f"The Add a step settings on the Queue page are not valid: {exc}")
                return
        if not steps:
            return
        self.window.queue_steps.extend(steps)
        self.specimen_table.clearSelection()
        text = f"Added {len(steps)} specimen{'s' if len(steps) != 1 else ''} of {self.user} to the queue."
        if notes:
            text += " Not copied: " + "; ".join(notes)
        self.message.setText(text)
        self.window.changed(f"Database: added {len(steps)} specimen{'s' if len(steps) != 1 else ''} of {self.user} to the queue")

    def fill_queue_details(self) -> None:
        by_id = {s.specimen_id: s for s in self.specimens}
        updated = 0
        steps = list(self.window.queue_steps)
        for index, step in enumerate(steps):
            specimen = by_id.get(step.sample.sample_id)
            if specimen is None:
                continue
            sample = fill_from_specimen(step.sample, specimen)
            if sample != step.sample:
                steps[index] = replace(step, sample=sample)
                updated += 1
        if updated:
            self.window.queue_steps[:] = steps
            self.window.changed(f"Database: filled details for {updated} queue steps")
        self.message.setText(
            f"Filled details for {updated} queue step{'s' if updated != 1 else ''} from {self.user}'s specimens."
            if updated else "No queued sample IDs match these specimens, or their details are already filled."
        )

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
            self.run_choice.addItem(f"{started}, {str(record.get('state', '')).lower()}, {mode}, run {str(record['run_id'])[:8]}", record["run_id"])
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
                self.message.setText(f"Could not prepare rows for this run: {exc}")
        written = self.log.written_keys(self._target())
        table = self.result_table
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
                cell = mono_table_item(text, align_right=True) if col >= 6 else QTableWidgetItem(text)
                table.setItem(row, col, cell)
        self._update_write_actions()

    def _new_rows(self) -> list[RemPropRow]:
        written = self.log.written_keys(self._target())
        return [row for row in self.rows if row.key not in written]

    def write_block_reason(self) -> str:
        """Why the Write button is unavailable, in words; empty when writing is possible."""
        run = self._run()
        if not self.connected:
            return "Connect to a database to write results."
        if run is None or not self.rows:
            return "Choose a run with sample measurements."
        if not self._new_rows():
            return "Every row of this run is already in the database."
        if not self.database.simulated:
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
        box = QMessageBox(QMessageBox.Icon.Question, title, text, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, self)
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
        database = self.database
        self._start(lambda: database.insert_rows(table, [row.values for row in rows]),
                    lambda result, error: self._written(run, rows, table, target, result, error),
                    f"Writing {len(rows)} rows...")

    def _written(self, run, rows, table, target, result, error: str) -> None:
        self.log.record(run_id=str(run.get("run_id")), table=table, target=target,
                        keys=[row.key for row in rows], ok=not error, error=error)
        if error:
            self.message.setText(f"Nothing was written: {error}")
            self.window.log_event(f"Database: write failed: {error}", 40)
        else:
            self.message.setText(f"Wrote {result} rows to the {target}, table {table}.")
            self.window.log_event(f"Database: wrote {result} rows for run {str(run.get('run_id'))[:8]} to the {target}")
        self._build_rows()
        self._fill_history()

    def export_rows(self) -> None:
        if not self.rows:
            return
        run = self._run() or {}
        path, _ = QFileDialog.getSaveFileName(self, "Export rows", f"rem_prop_{str(run.get('run_id', 'run'))[:8]}.csv", "CSV files (*.csv)")
        if path:
            self.export_rows_to(path)

    def export_rows_to(self, path: str) -> None:
        with open(path, "w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(REM_PROP_COLUMNS))
            writer.writeheader()
            writer.writerows(row.values for row in self.rows)
        self.message.setText(f"Exported {len(self.rows)} rows to {path}.")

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
        self.view.set_value("results")
        self.views.setCurrentIndex(1)
        self.write_rows()

    # --------------------------------------------------------------- history

    def _fill_history(self) -> None:
        entries = list(reversed(self.log.entries))
        table = self.history_table
        table.setRowCount(len(entries))
        for row, entry in enumerate(entries):
            cells = (
                str(entry.get("time", ""))[:19].replace("T", " "), str(entry.get("run_id", ""))[:8],
                str(entry.get("rows", "")), f"{entry.get('target', '')}, table {entry.get('table', '')}",
                "Written" if entry.get("ok") else f"Failed: {entry.get('error', '')}",
            )
            for col, text in enumerate(cells):
                table.setItem(row, col, QTableWidgetItem(text))
