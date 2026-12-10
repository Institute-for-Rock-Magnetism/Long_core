"""Navigable pages for queue preparation, execution, plots, and diagnostics."""

from __future__ import annotations

from dataclasses import replace
import time
from typing import TYPE_CHECKING, Callable

from PySide6.QtCore import QEvent, QItemSelectionModel, QModelIndex, QStringListModel, Qt, QTimer
from PySide6.QtGui import (
    QBrush, QColor, QFont, QGuiApplication, QStandardItem, QStandardItemModel, QTextCursor, QTextFormat,
)
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QCompleter, QDialog, QDoubleSpinBox, QFileDialog,
    QFrame, QGridLayout, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMenu, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton,
    QScrollArea, QSizePolicy, QSplitter, QStackedWidget, QTableWidget, QTableWidgetItem,
    QTextEdit, QVBoxLayout, QWidget,
)

from ..domain import (
    ContinuousMeasurementParameters, DiscreteMeasurementParameters,
    DomainValidationError, HomingPolicy, MeasurementMode, MeasurementType,
    QueuePlan, QueueStep, SampleMetadata, TreatmentOrder, TreatmentType,
)
from ..infrastructure import Subsystem
from ..infrastructure.error_codes import LegacyErrorCatalog
from ..infrastructure.irm_database import Specimen
from ..infrastructure.legacy_settings import LegacySettings
from ..services.irm_database import fill_from_specimen, specimen_to_sample
from .database_login import ask_credentials
from .database_session import (
    format_length,
    format_mass,
    format_orientation,
    format_sample_tooltip,
    format_specimen_tooltip,
    format_volume,
    sample_issues,
    specimen_field_warning,
    specimen_issues,
)
from .dock_layout import LAYOUT_VERSION, DockArea, settings_for
from .home_page import HomePage
from .icons import small_icon
from .recipe_dialog import RecipeDialog, measurement_choices
from .specimen_search import (
    exact_specimen, matching_specimens, specimen_choice_text, specimen_search_matches,
)
from .tray import can_hold_cup, cup_capacity, cups_in_use, free_cups, plain_message, tray_count, tray_problem
from .theme import palette_for, style_token
from .twin.compact import RunTwinPanel
from .widgets import (
    DockPanelBody,
    SORT_ROLE,
    PageHeader,
    SegmentedControl,
    TableFill,
    WorkPanel,
    button,
    chip,
    configure_table,
    mono_table_item,
    notice,
    panels_button,
    polish_dock_tabs,
    set_chip,
    set_dynamic_property,
    set_status_pill,
    status_pill,
    make_table_adjustable,
    table_item,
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


def _format_treatment_short(treatment: TreatmentType, value: float | None, pause_seconds: float | None = None) -> str:
    if treatment is TreatmentType.NONE:
        return ""
    if treatment is TreatmentType.PAUSE:
        secs = pause_seconds if pause_seconds is not None else (value or 0.0)
        return f"Pause {secs:g} s"
    val = 0.0 if value is None else value
    short_names = {
        TreatmentType.DEGAUSS_XYZ: "AF XYZ",
        TreatmentType.DEGAUSS_XY: "AF XY",
        TreatmentType.DEGAUSS_Z: "AF Z",
        TreatmentType.DEGAUSS_ARM_AXIAL: "AF+ARM axial",
        TreatmentType.DEGAUSS_ARM_TRANSVERSE: "AF+ARM trans.",
        TreatmentType.ARM_AXIAL: "ARM axial",
        TreatmentType.ARM_TRANSVERSE: "ARM trans.",
        TreatmentType.IRM: "IRM",
        TreatmentType.FURNACE: "Furnace",
    }
    name = short_names.get(treatment, treatment.value)
    unit = _treatment_unit(treatment)
    return f"{name} {val:g} {unit}".strip()


def _format_positions_compact(positions: tuple[float, ...]) -> str:
    if not positions:
        return "discrete"
    if len(positions) == 1:
        return f"discrete {positions[0]:g} mm"
    if len(positions) <= 3:
        joined = ", ".join(f"{p:g}" for p in positions)
        return f"discrete {joined} mm"
    return f"discrete {min(positions):g}–{max(positions):g} mm ({len(positions)} pos)"


def _format_step_compact(step: QueueStep) -> str:
    """Compact single-line summary of a queue row's measurement and treatment."""
    parts: list[str] = []
    if step.measurement_type is MeasurementType.MAGNETIC_MOMENT:
        m_label = "Moment"
    elif step.measurement_type is MeasurementType.MAGNETIC_SUSCEPTIBILITY:
        m_label = "Susceptibility"
    else:
        m_label = ""
    if m_label:
        if step.measurement_mode is MeasurementMode.DISCRETE and step.discrete is not None:
            positions = step.discrete.positions_mm
            if step.holder is not None or positions in ((), (0.0,)):
                parts.append(f"{m_label}, cup centre")
            else:
                parts.append(f"{m_label}, {_format_positions_compact(positions)}")
        elif step.measurement_mode is MeasurementMode.CONTINUOUS:
            parts.append(f"{m_label}, continuous")
        else:
            parts.append(m_label)
    treat = _format_treatment_short(step.treatment_type, step.treatment_value, step.pause_seconds)
    if treat:
        if m_label:
            suffix = "before" if step.treatment_order is TreatmentOrder.BEFORE_MEASUREMENT else "after"
            parts.append(f"{treat} ({suffix})")
        else:
            parts.append(treat)
    return ", ".join(parts) if parts else "No action"


def _set_status_line(label: QLabel, text: str, level: str = "neutral") -> None:
    if label.text() != text:
        label.setText(text)
    set_dynamic_property(label, "level", level)


_TERMINATOR_NAMES = {"\r": "CR", "\n": "LF"}
_PARITY_NAMES = {"N": "None", "E": "Even", "O": "Odd", "M": "Mark", "S": "Space"}


def _terminator_text(value: str) -> str:
    """Show serial framing characters by name ("CR LF"), display only."""
    if not value:
        return "None"
    return " ".join(_TERMINATOR_NAMES.get(ch, repr(ch).strip("'")) for ch in value)


# Home is the start of the workflow; the window still knows it as "Overview".
OverviewPage = HomePage


class QueuePage(QWidget):
    """Queue preparation: pick specimens from the database, configure steps, review queue."""

    SPECIMEN_COLUMNS = ("Specimen ID", "Description", "Batch", "Length (cm)", "Mass", "Az / Pl (°)")
    QUEUE_COLUMNS = ("#", "Cup", "Sample", "Source", "Owner", "Step")
    MATCH_CASE_SETTING = "queue/match_case"
    SPECIMEN_INDEX_ROLE = int(Qt.ItemDataRole.UserRole) + 1
    # QStandardItem keeps DisplayRole and EditRole in one slot, so the ID the
    # type-ahead inserts lives in its own role.
    COMPLETION_ID_ROLE = int(Qt.ItemDataRole.UserRole) + 2
    COMPACT_WINDOW_WIDTH = 1240
    COMPACT_WINDOW_HEIGHT = 780

    def __init__(self, window: "MainWindow") -> None:
        super().__init__()
        self.window = window
        self.session = window.database_session
        self.shown: list[Specimen] = []
        self._compact_docks: bool | None = None
        self._custom_layout = False
        self._last_action_status: tuple[str, str] | None = None
        self._detail_mode: str = "none"  # "specimen" | "queue" | "manual" | "none"
        self._detail_specimen: Specimen | None = None
        self._detail_sample: SampleMetadata | None = None
        self._user_completer_model = QStringListModel(self)
        self._ui_settings = settings_for(window)
        saved_case = self._ui_settings.value(self.MATCH_CASE_SETTING) if self._ui_settings is not None else None
        self._match_case = str(saved_case).lower() in {"true", "1"}
        self._manual_matches: list[Specimen] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)

        # ---- Header + Database strip ---------------------------------------
        self.header = PageHeader(
            "Queue",
            "Pick specimens from the database, set step defaults, and review the queue.",
        )
        self.user_label = _field_label("User")
        self.user_picker = QComboBox()
        self.user_picker.setEditable(True)
        self.user_picker.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.user_picker.setMinimumWidth(145)
        self.user_picker.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.user_picker.setMinimumContentsLength(10)
        self.user_picker.setToolTip("Whose specimens to list. Type a few letters to jump to a user.")
        self.user_picker.setObjectName("userPicker")
        if self.user_picker.lineEdit() is not None:
            self.user_picker.lineEdit().setPlaceholderText("Choose a user")
            self.user_picker.lineEdit().returnPressed.connect(self._commit_user_text)
        completer = QCompleter(self._user_completer_model, self.user_picker)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        completer.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        completer.activated.connect(self.choose_user)
        self.user_picker.setCompleter(completer)
        self.user_picker.activated.connect(self._on_user_activated)

        self.connect_button = button("Sign in...", "secondary", tooltip="Sign in to the IRM lab database with your own user name and password")
        self.connect_button.clicked.connect(self.connect_database)
        self.disconnect_button = button("Sign out", "tertiary")
        self.disconnect_button.clicked.connect(self.disconnect_database)
        self.database_settings_button = button(
            "Database...",
            "tertiary",
            tooltip="Open the Database page for connection settings, logging results and history",
        )
        self.database_settings_button.clicked.connect(lambda: self.window.show_page("Database"))

        # ---- Dockable panels -----------------------------------------------
        ui_settings = settings_for(window)
        has_saved_layout = ui_settings is not None and ui_settings.value("layouts/queue/state") is not None
        self.dock_area = DockArea("queue", ui_settings, self)
        self.samples_panel = self._build_samples_panel()
        self.steps_panel = self._build_steps_panel()
        self.review_panel = self._build_review_panel()
        self.detail_panel = self._build_detail_panel()

        self.dock_area.add_panel("samples", "1 Samples", self.samples_panel, area="top")
        self.dock_area.add_panel("steps", "2 Steps", self.steps_panel, area="top")
        self.dock_area.add_panel("review", "3 Review", self.review_panel, area="top")
        self.dock_area.add_panel("details", "Sample details", self.detail_panel, area="top")
        self.dock_area.split("samples", "review", "vertical")
        self.dock_area.split("samples", "steps", "horizontal")
        self.dock_area.split("steps", "details", "vertical")
        self.dock_area.set_sizes(["samples", "steps"], [715, 445], "horizontal")
        self.dock_area.set_sizes(["samples", "review"], [446, 274], "vertical")
        self.dock_area.set_sizes(["steps", "details"], [262, 196], "vertical")
        self._wide_state = self.dock_area.saveState(LAYOUT_VERSION)
        self.dock_area.finish()

        self._custom_layout = has_saved_layout
        self.dock_area.tabifiedDockWidgetActivated.connect(lambda _dock: polish_dock_tabs(self.dock_area))
        for dock in self.dock_area.panels.values():
            dock.dockLocationChanged.connect(self._mark_custom_layout)
            dock.topLevelChanged.connect(self._mark_custom_layout)
            dock.toggleViewAction().triggered.connect(self._mark_custom_layout)

        self.panels_button = panels_button(self.dock_area)
        # The queue is set up here, so the run starts here too; the window then
        # switches to the Run page to watch it live.
        self.start_run_button = button(
            "Start run", "primary", tooltip="Start the queue in simulation and watch it live on the Run page",
        )
        self.start_run_button.clicked.connect(self.window.start_run)
        for control in (
            self.user_label,
            self.user_picker,
            self.disconnect_button,
            self.connect_button,
            self.database_settings_button,
            self.panels_button,
            self.start_run_button,
        ):
            self.header.add_action(control)

        self.db_chip = self.header.add_chip(chip("Not connected"))
        self.user_chip = self.header.add_chip(chip("No user chosen"))
        self.specimen_count_chip = self.header.add_chip(chip("0 specimens"))
        self.steps_chip = self.header.add_chip(chip("0 steps"))
        self.samples_chip = self.header.add_chip(chip("0 samples"))
        self.tray_header_chip = self.header.add_chip(chip("Tray 0 of 8"))
        root.addWidget(self.header)
        root.addWidget(self.dock_area, 1)

        # ---- Wiring --------------------------------------------------------
        self.mode.currentTextChanged.connect(self.update_fields)
        self.measurement.currentTextChanged.connect(self.update_fields)
        self.treatment.currentTextChanged.connect(self.update_fields)
        self.order.currentTextChanged.connect(self._update_step_preview)
        self.value.valueChanged.connect(self._update_step_preview)

        self.session.changed.connect(self._on_session_changed)
        self.session.connection_changed.connect(self._on_connection_changed)
        self.session.users_changed.connect(self._sync_users)
        self.session.specimens_changed.connect(self._on_specimens_changed)

        self.update_fields()
        self._sync_users()
        self._sync_batches()
        self._fill_specimens()
        self._update_manual_match()
        self._update_detail_pane()

        tab_chain = [
            self.user_picker, self.specimen_filter, self.match_case_button, self.batch, self.specimen_table,
            self.select_all_button, self.add_specimens_button,
            self.sample_id, self.add_button, self.manual_match_list, self.add_matches_button,
            self.measurement, self.mode,
            self.treatment, self.order, self.value,
            *self._tray_buttons.values(),
            *self._toolbar_buttons.values(), self.table,
        ]
        for first, second in zip(tab_chain, tab_chain[1:]):
            self.setTabOrder(first, second)

    # -------------------------------------------------------------- builders

    def _match_case_toggle(self) -> QPushButton:
        control = button("Aa", "tertiary", tooltip="Match case: off finds 'ax' in AX10-3r; on compares letters exactly")
        control.setObjectName("matchCaseButton")
        control.setCheckable(True)
        control.setChecked(self._match_case)
        control.setAccessibleName("Match case")
        control.toggled.connect(self.set_match_case)
        return control

    def _build_samples_panel(self) -> DockPanelBody:
        panel = DockPanelBody(margins=6, spacing=5)
        top_row = QHBoxLayout()
        top_row.setSpacing(6)
        self.sample_source = SegmentedControl(
            [("database", "From database"), ("manual", "Type an ID")],
            "database",
        )
        self.sample_source.on_change(self._show_sample_source)
        self.shown_chip = chip("0 of 0 shown")
        self.selection_chip = chip("0 selected of 0 shown")
        top_row.addWidget(self.sample_source)
        top_row.addStretch(1)
        top_row.addWidget(self.shown_chip)
        top_row.addWidget(self.selection_chip)
        panel.body.addLayout(top_row)

        self.sample_views = QStackedWidget()

        # Page 0: From database
        db_page = QWidget()
        db_layout = QVBoxLayout(db_page)
        db_layout.setContentsMargins(0, 0, 0, 0)
        db_layout.setSpacing(6)

        filters = QHBoxLayout()
        filters.setSpacing(6)
        search_label = _field_label("Search specimens")
        self.specimen_filter = QLineEdit()
        self.specimen_filter.setObjectName("specimenSearch")
        self.specimen_filter.setPlaceholderText("ID, description or batch, e.g. ax10 3r")
        self.specimen_filter.setClearButtonEnabled(True)
        self.specimen_filter.setToolTip(
            "Finds specimens whose ID, description or batch contains every word typed. "
            "Spaces, hyphens, dots and underscores count as the same separator."
        )
        search_label.setBuddy(self.specimen_filter)
        self.specimen_filter.textChanged.connect(lambda _text: self._fill_specimens())
        self.match_case_button = self._match_case_toggle()
        self.batch = QComboBox()
        self.batch.setMinimumWidth(125)
        self.batch.addItem("All batches", "")
        self.batch.setToolTip("Show one batch only")
        self.batch.currentIndexChanged.connect(lambda _index: self._fill_specimens())
        filters.addWidget(search_label)
        filters.addWidget(self.specimen_filter, 1)
        filters.addWidget(self.match_case_button)
        filters.addWidget(self.batch)
        db_layout.addLayout(filters)

        self.specimen_table = QTableWidget(0, len(self.SPECIMEN_COLUMNS))
        self.specimen_table.setHorizontalHeaderLabels(list(self.SPECIMEN_COLUMNS))
        configure_table(
            self.specimen_table,
            row_height=24,
            selection_mode=QAbstractItemView.SelectionMode.ExtendedSelection,
            stretch=False,
            empty_text="Not signed in. Sign in above to browse specimens, or switch to Type an ID.",
        )
        make_table_adjustable(
            self.specimen_table, "queue_specimens", self._ui_settings,
            widths={0: 110, 1: 220, 2: 80, 3: 90, 4: 80, 5: 96}, sortable=True,
        )
        self.specimen_table.setMinimumHeight(88)
        self.specimen_table.itemSelectionChanged.connect(self._on_specimen_selection_changed)
        self.specimen_table.doubleClicked.connect(self._on_specimen_double_clicked)
        db_layout.addWidget(self.specimen_table, 1)

        footer = QHBoxLayout()
        footer.setSpacing(6)
        self.db_status = QLabel("OFFLINE - Sign in to the IRM database to browse specimens.")
        self.db_status.setObjectName("statusLine")
        self.db_status.setWordWrap(True)
        self.select_all_button = button("Select all shown", "tertiary", tooltip="Select every row shown (Ctrl+A)")
        self.select_all_button.clicked.connect(self.specimen_table.selectAll)
        self.add_specimens_button = button("Add to queue", "primary")
        self.add_specimens_button.clicked.connect(self.add_selected_to_queue)
        footer.addWidget(self.db_status, 1)
        footer.addWidget(self.select_all_button)
        footer.addWidget(self.add_specimens_button)
        db_layout.addLayout(footer)
        self.sample_views.addWidget(db_page)

        # Page 1: Type an ID (type-ahead from the signed-in user's specimens)
        manual_page = QWidget()
        manual_layout = QVBoxLayout(manual_page)
        manual_layout.setContentsMargins(0, 4, 0, 0)
        manual_layout.setSpacing(6)
        manual_row = QHBoxLayout()
        manual_row.setSpacing(8)
        self.sample_id = QLineEdit()
        self.sample_id.setPlaceholderText("e.g. CORE-01, or the start of a specimen ID")
        self.sample_id.setClearButtonEnabled(True)
        self.sample_id.textChanged.connect(self._update_manual_match)
        self.sample_id.returnPressed.connect(self.add_step)
        self._id_completer_model = QStandardItemModel(self)
        self._id_completer = QCompleter(self._id_completer_model, self.sample_id)
        self._id_completer.setCompletionMode(QCompleter.CompletionMode.UnfilteredPopupCompletion)
        self._id_completer.setCompletionRole(self.COMPLETION_ID_ROLE)
        self._id_completer.setMaxVisibleItems(12)
        self._id_completer.activated[QModelIndex].connect(self._on_completion_picked)
        self.sample_id.setCompleter(self._id_completer)
        self.manual_match_case_button = self._match_case_toggle()
        self.add_button = button("Add step", "primary")
        self.add_button.clicked.connect(self.add_step)
        manual_row.addWidget(_field_label("Sample ID"))
        manual_row.addWidget(self.sample_id, 1)
        manual_row.addWidget(self.manual_match_case_button)
        manual_row.addWidget(self.add_button)
        manual_layout.addLayout(manual_row)

        self.manual_match_label = QLabel("Enter a sample or specimen ID to add with the current step settings.")
        self.manual_match_label.setObjectName("statusLine")
        self.manual_match_label.setWordWrap(True)
        manual_layout.addWidget(self.manual_match_label)

        self.manual_match_list = QListWidget()
        self.manual_match_list.setObjectName("manualMatches")
        self.manual_match_list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.manual_match_list.setToolTip("Matching specimens. Ctrl- or Shift-click to pick several; double-click adds one.")
        self.manual_match_list.itemDoubleClicked.connect(self._add_match_item)
        self.manual_match_list.itemSelectionChanged.connect(self._update_match_actions)
        matches_row = QHBoxLayout()
        matches_row.setSpacing(6)
        self.matches_hint = QLabel("")
        self.matches_hint.setObjectName("mutedNote")
        self.add_matches_button = button("Add selected matches", "secondary")
        self.add_matches_button.clicked.connect(self.add_selected_matches)
        matches_row.addWidget(self.matches_hint, 1)
        matches_row.addWidget(self.add_matches_button)
        self._matches_box = QWidget()
        box_layout = QVBoxLayout(self._matches_box)
        box_layout.setContentsMargins(0, 0, 0, 0)
        box_layout.setSpacing(4)
        box_layout.addWidget(self.manual_match_list, 1)
        box_layout.addLayout(matches_row)
        self._matches_box.setVisible(False)
        manual_layout.addWidget(self._matches_box, 1)
        manual_layout.addStretch(0)
        self.sample_views.addWidget(manual_page)

        panel.body.addWidget(self.sample_views, 1)
        return panel

    def _build_steps_panel(self) -> DockPanelBody:
        panel = DockPanelBody(margins=8, spacing=6)

        self.measurement = QComboBox()
        # This instrument has no susceptibility (MS) module.
        self.measurement.addItems(measurement_choices())
        self.mode = QComboBox()
        self.mode.addItems([item.value for item in MeasurementMode])
        self.treatment = QComboBox()
        self.treatment.addItems([item.value for item in TreatmentType])
        self.order = QComboBox()
        self.order.addItems([item.value for item in TreatmentOrder])
        for combo in (self.measurement, self.mode, self.treatment, self.order):
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(8)
        self.value = QDoubleSpinBox()
        self.value.setRange(0, 100000)
        self.value.setDecimals(3)
        self.value.setToolTip("Field amplitude, furnace temperature or pause length, depending on the treatment.")
        # Discrete samples sit in tray cups and are measured at their cup's centre,
        # so there is no position list to type; Continuous scans the whole core.
        self.position_info = QLabel("")
        self.position_info.setObjectName("positionInfo")
        self.position_info.setWordWrap(True)
        self.position_info.setMinimumHeight(30)
        self.position_info.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        self._step_field_pairs: tuple[tuple[QLabel, QWidget], ...] = (
            (_field_label("Measurement"), self.measurement),
            (_field_label("Mode"), self.mode),
            (_field_label("Position"), self.position_info),
            (_field_label("Treatment"), self.treatment),
            (_field_label("Treatment order"), self.order),
            (_field_label("Treatment value"), self.value),
        )

        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(4)

        self._steps_grid = QGridLayout()
        self._steps_grid.setContentsMargins(0, 0, 0, 0)
        self._steps_grid.setHorizontalSpacing(10)
        self._steps_grid.setVerticalSpacing(2)
        for col in range(2):
            self._steps_grid.setColumnStretch(col, 1)
        for index, (label, widget) in enumerate(self._step_field_pairs):
            block, col = divmod(index, 2)
            label.setContentsMargins(0, 2 if block else 0, 0, 0)
            self._steps_grid.addWidget(label, block * 2, col)
            self._steps_grid.addWidget(widget, block * 2 + 1, col)
        content_layout.addLayout(self._steps_grid)

        self.step_preview = QLabel("")
        self.step_preview.setObjectName("stepPreview")
        self.step_preview.setWordWrap(True)
        content_layout.addWidget(self.step_preview)
        content_layout.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(content)
        panel.body.addWidget(scroll, 1)
        return panel

    def _build_review_panel(self) -> DockPanelBody:
        panel = DockPanelBody(margins=6, spacing=5)
        self._toolbar_buttons: dict[str, QPushButton] = {}
        self._tray_buttons: dict[str, QPushButton] = {}

        tray_row = QHBoxLayout()
        tray_row.setSpacing(4)
        self.tray_chip = chip("Tray 0 of 8")
        self.tray_chip.setToolTip("Samples on the tray for the next run (one per cup, at most 8)")
        tray_row.addWidget(self.tray_chip)
        for key, label, callback, tip in (
            ("Put on tray", "Put on tray", self.put_selected_on_tray, "Give the selected rows the next free cups (1 to 8)"),
            ("Take off tray", "Take off tray", self.take_selected_off_tray, "Free the selected rows' cups; they stay in the list"),
        ):
            control = button(label, "secondary", tooltip=tip)
            control.setObjectName("compactButton")
            control.clicked.connect(callback)
            self._tray_buttons[key] = control
            tray_row.addWidget(control)
        self.cup_button = button("Cup", "secondary", tooltip="Put the selected row in a chosen cup (swaps if the cup is taken)")
        self.cup_button.setObjectName("compactButton")
        self.cup_menu = QMenu(self.cup_button)
        self.cup_menu.aboutToShow.connect(lambda: self._fill_cup_menu(self.cup_menu))
        self.cup_button.setMenu(self.cup_menu)
        self._tray_buttons["Cup"] = self.cup_button
        tray_row.addWidget(self.cup_button)
        tray_row.addSpacing(10)
        for key, label, callback, tip in (
            (
                "Apply step settings", "Apply steps", self.apply_step_settings_to_selected,
                "Apply the current Step settings to the selected rows, keeping each row's sample and cup",
            ),
            ("Move up", "↑", lambda: self.move_selected(-1), "Move the selected rows up (earlier in the run)"),
            ("Move down", "↓", lambda: self.move_selected(1), "Move the selected rows down (later in the run)"),
            ("Remove selected", "Remove", self.remove_selected, "Remove the selected rows"),
        ):
            control = button(label, "secondary", tooltip=tip)
            control.setObjectName("compactButton")
            control.clicked.connect(callback)
            if key.startswith("Move"):
                control.setAccessibleName(key)
                control.setFixedWidth(30)
            self._toolbar_buttons[key] = control
            tray_row.addWidget(control)
        tray_row.addStretch(1)
        self.more_button = button(
            "More", "tertiary",
            tooltip="Edit, duplicate, fill details, import or export. Ctrl- or Shift-click picks several rows.",
        )
        self.more_button.setObjectName("compactButton")
        more = QMenu(self.more_button)
        self._toolbar_actions = {
            "Edit recipe": more.addAction("Edit recipe...", self.edit_selected),
            "Duplicate": more.addAction("Duplicate (off the tray)", self.duplicate_selected),
        }
        more.addSeparator()
        self._toolbar_actions.update({
            "Fill from database": more.addAction("Fill details from database", self.fill_queue_details),
            "Import queue": more.addAction("Import queue...", self.import_plan),
            "Export queue": more.addAction("Export queue...", self.export_plan),
        })
        self._toolbar_actions["Fill from database"].setToolTip(
            "Copy orientation, mass, volume and length into queued steps whose sample ID matches the chosen user's specimens"
        )
        more.setToolTipsVisible(True)
        self.more_button.setMenu(more)
        tray_row.addWidget(self.more_button)
        clear = button("Clear queue", "dangerOutline", tooltip="Remove every step (asks first)")
        clear.setObjectName("compactButton")
        clear.clicked.connect(self.clear)
        self._toolbar_buttons["Clear"] = clear
        tray_row.addWidget(clear)
        panel.body.addLayout(tray_row)
        self.tray_notice = QLabel("")
        self.tray_notice.setObjectName("statusLine")
        self.tray_notice.setWordWrap(True)
        set_dynamic_property(self.tray_notice, "level", "warning")
        self.tray_notice.setVisible(False)
        panel.body.addWidget(self.tray_notice)

        self.table = QTableWidget(0, len(self.QUEUE_COLUMNS))
        self.table.setHorizontalHeaderLabels(list(self.QUEUE_COLUMNS))
        configure_table(
            self.table,
            row_height=24,
            selection_mode=QAbstractItemView.SelectionMode.ExtendedSelection,
            stretch=False,
            empty_text="No queue steps yet. Select specimens above and click Add to queue, or switch to Type an ID.",
        )
        # Rows are the run order, so the Review table does not sort.
        make_table_adjustable(
            self.table, "queue_review", self._ui_settings,
            widths={0: 40, 1: 50, 2: 120, 3: 105, 4: 90}, sortable=False,
        )
        self.table.horizontalHeaderItem(1).setToolTip("Tray cup for the next run; empty when the row is off the tray")
        self.table.setMinimumHeight(88)
        self.table.doubleClicked.connect(self.edit_selected)
        self.table.itemSelectionChanged.connect(self._on_queue_selection_changed)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_review_menu)
        panel.body.addWidget(self.table, 1)
        return panel

    def _build_detail_panel(self) -> DockPanelBody:
        panel = DockPanelBody(margins=8, spacing=6)
        panel.setMinimumWidth(220)

        top_row = QHBoxLayout()
        top_row.setSpacing(6)
        self.detail_context_chip = chip("No selection")
        self.view_results_button = button("View results", "secondary")
        self.view_results_button.setObjectName("compactButton")
        self.view_results_button.clicked.connect(self.view_selected_results)
        top_row.addWidget(self.detail_context_chip)
        top_row.addStretch(1)
        top_row.addWidget(self.view_results_button)
        panel.body.addLayout(top_row)

        self.detail_empty = QLabel("Select a specimen or queue row to inspect its database record.")
        self.detail_empty.setObjectName("mutedNote")
        self.detail_empty.setWordWrap(True)
        panel.body.addWidget(self.detail_empty)

        self.detail_content = QWidget()
        content_layout = QVBoxLayout(self.detail_content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(5)

        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(3)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        self.detail_fields: dict[str, QLabel] = {}

        def _add_pair(row: int, col_pair: int, key: str, title: str, *, span_full: bool = False) -> None:
            k_label = QLabel(title)
            k_label.setObjectName("detailKey")
            v_label = QLabel("—")
            v_label.setObjectName("detailValue")
            v_label.setWordWrap(key == "description")
            v_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            c0 = col_pair * 2
            grid.addWidget(k_label, row, c0, Qt.AlignmentFlag.AlignTop)
            grid.addWidget(v_label, row, c0 + 1, 1, 3 if span_full else 1, Qt.AlignmentFlag.AlignTop)
            self.detail_fields[key] = v_label

        _add_pair(0, 0, "id", "Specimen")
        _add_pair(0, 1, "owner", "Owner")
        _add_pair(1, 0, "batch", "Batch")
        _add_pair(1, 1, "length", "Length")
        _add_pair(2, 0, "mass", "Mass")
        _add_pair(2, 1, "volume", "Volume")
        _add_pair(3, 0, "orientation", "Az / Pl", span_full=True)
        _add_pair(4, 0, "description", "Description", span_full=True)
        content_layout.addLayout(grid)

        self.detail_issues_box = QWidget()
        self.detail_issues_layout = QVBoxLayout(self.detail_issues_box)
        self.detail_issues_layout.setContentsMargins(0, 2, 0, 0)
        self.detail_issues_layout.setSpacing(4)
        content_layout.addWidget(self.detail_issues_box)
        content_layout.addStretch(1)

        self._detail_scroll = QScrollArea()
        self._detail_scroll.setWidgetResizable(True)
        self._detail_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._detail_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._detail_scroll.setWidget(self.detail_content)
        panel.body.addWidget(self._detail_scroll, 1)
        self.detail_content.setVisible(False)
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

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.StyleChange:
            self._fill_specimens(preserve_selection=True)
            self._refresh_queue_table()

    def _apply_default_arrangement(self, compact: bool) -> None:
        if self._custom_layout or compact == self._compact_docks:
            return
        self._compact_docks = compact
        docks = list(self.dock_area.panels.values())
        for dock in docks:
            dock.blockSignals(True)
        try:
            if compact:
                self.dock_area.tabify("steps", "details")
                self.dock_area.panels["steps"].raise_()
                self.dock_area.set_sizes(["samples", "steps"], [465, 340], "horizontal")
                self.dock_area.set_sizes(["samples", "review"], [310, 208], "vertical")
            else:
                self.dock_area.restoreState(self._wide_state, LAYOUT_VERSION)
                self.dock_area.set_sizes(["samples", "steps"], [715, 445], "horizontal")
                self.dock_area.set_sizes(["samples", "review"], [446, 274], "vertical")
                self.dock_area.set_sizes(["steps", "details"], [262, 196], "vertical")
        finally:
            for dock in docks:
                dock.blockSignals(False)
        polish_dock_tabs(self.dock_area)

    # ------------------------------------------------------- database strip

    def connect_database(self) -> None:
        self._last_action_status = None
        self.session.connect(credentials_prompt=ask_credentials(self))

    def disconnect_database(self) -> None:
        self._last_action_status = None
        self.session.disconnect()

    def choose_user(self, name: str) -> None:
        self._last_action_status = None
        self.session.choose_user(name)

    def _on_user_activated(self, index: int) -> None:
        if index < 0:
            return
        name = self.user_picker.itemText(index).strip()
        if name and name != self.session.user:
            self.choose_user(name)

    def _commit_user_text(self) -> None:
        typed = self.user_picker.currentText().strip()
        if not typed:
            return
        lowered = typed.casefold()
        exact = next((u for u in self.session.users if u.casefold() == lowered), None)
        if exact is None:
            matches = [u for u in self.session.users if lowered in u.casefold()]
            exact = matches[0] if len(matches) == 1 else None
        if exact and exact != self.session.user:
            self.choose_user(exact)

    def _on_connection_changed(self, connected: bool) -> None:
        self._last_action_status = None
        if connected:
            self.sample_source.set_value("database")
            self._show_sample_source("database")
        self._sync_users()
        self._sync_batches()
        self._fill_specimens()
        self._update_manual_match()

    def _on_session_changed(self) -> None:
        self._sync_database_controls()
        self._update_specimen_empty_state()
        self._update_specimen_actions()
        self._update_manual_match()
        self._update_toolbar_state()

    def _on_specimens_changed(self) -> None:
        self._last_action_status = None
        self._sync_users()
        self._sync_batches()
        self._fill_specimens()
        self._update_manual_match()
        self._update_detail_pane()

    def _sync_users(self) -> None:
        self.user_picker.blockSignals(True)
        self.user_picker.clear()
        self.user_picker.addItems(self.session.users)
        self._user_completer_model.setStringList(self.session.users)
        if self.session.user and self.session.user in self.session.users:
            self.user_picker.setCurrentIndex(self.session.users.index(self.session.user))
        else:
            self.user_picker.setCurrentIndex(-1)
            if self.user_picker.lineEdit() is not None:
                self.user_picker.lineEdit().clear()
        self.user_picker.blockSignals(False)
        self._sync_database_controls()

    def _sync_batches(self) -> None:
        batches = self.session.batches()
        self.batch.blockSignals(True)
        self.batch.clear()
        self.batch.addItem("All batches", "")
        for name in batches:
            self.batch.addItem(name, name)
        self.batch.blockSignals(False)

    def _sync_database_controls(self) -> None:
        connected = self.session.connected
        busy = self.session.busy
        running = self.window.engine.active

        self.connect_button.setVisible(not connected)
        self.connect_button.setEnabled(not busy and not running)
        self.disconnect_button.setVisible(connected)
        self.disconnect_button.setEnabled(not busy and not running)

        self.user_label.setVisible(connected)
        self.user_picker.setVisible(connected)
        self.user_picker.setEnabled(connected and not busy and not running and bool(self.session.users))

        chip_text, chip_tone = self.session.connection_chip_state()
        set_chip(self.db_chip, chip_text, chip_tone)
        set_chip(
            self.user_chip,
            f"User {self.session.user}" if self.session.user else "No user chosen",
            "accent" if self.session.user else "neutral",
        )
        total = len(self.session.specimens)
        set_chip(self.specimen_count_chip, _plural(total, "specimen"), "accent" if total else "neutral")

        if self._last_action_status is not None and not busy:
            text, level = self._last_action_status
        else:
            text, level = self.session.prefixed_status()
        _set_status_line(self.db_status, text, level)

    # ------------------------------------------------------- sample picking

    def set_match_case(self, on: bool) -> None:
        """Match case for the specimen search and the Sample ID type-ahead (remembered)."""
        on = bool(on)
        for control in (self.match_case_button, getattr(self, "manual_match_case_button", None)):
            if control is not None and control.isChecked() != on:
                control.blockSignals(True)
                control.setChecked(on)
                control.blockSignals(False)
        if on == self._match_case:
            return
        self._match_case = on
        if self._ui_settings is not None:
            self._ui_settings.setValue(self.MATCH_CASE_SETTING, on)
        self._fill_specimens(preserve_selection=True)
        self._update_manual_match()

    def _show_sample_source(self, key: str) -> None:
        is_db = key == "database"
        self.sample_views.setCurrentIndex(0 if is_db else 1)
        self.selection_chip.setVisible(is_db)
        self.shown_chip.setVisible(is_db)
        if not is_db:
            self._update_manual_match()

    def _search_description(self) -> str:
        text = self.specimen_filter.text().strip()
        batch = self.batch.currentData() or ""
        parts = []
        if text:
            parts.append(f'"{text}"' + (" (match case)" if self._match_case else ""))
        if batch:
            parts.append(f"batch {batch}")
        return " in ".join(parts) if parts else ""

    def _update_specimen_empty_state(self) -> None:
        overlay = getattr(self.specimen_table, "_empty_overlay", None)
        if overlay is None:
            return
        if self.session.busy:
            overlay.set_text("Loading specimens from the database...")
        elif not self.session.connected:
            overlay.set_text("Not signed in to the IRM database. Sign in above to browse specimens, or switch to Type an ID.")
        elif not self.session.user:
            overlay.set_text("Choose a user above to load their specimens.")
        elif not self.session.specimens:
            overlay.set_text(f"No specimens are registered to {self.session.user}.")
        else:
            searched = self._search_description() or "this search"
            overlay.set_text(
                f"No specimens of {self.session.user} match {searched}. "
                f"Clear the search to see all {len(self.session.specimens)}."
            )

    def _fill_specimens(self, *, preserve_selection: bool = False) -> None:
        selected_ids = {s.specimen_id for s in self._selected_specimens()} if preserve_selection else set()
        batch = self.batch.currentData() or ""
        text = self.specimen_filter.text()
        self.shown = [
            s for s in self.session.specimens
            if specimen_search_matches(s, text, batch, match_case=self._match_case)
        ]

        table = self.specimen_table
        table.blockSignals(True)
        try:
            table.clearSelection()
            pal = palette_for()
            warn_fg = QBrush(QColor(style_token("warning")))
            warn_bg = QBrush(QColor(pal.gold_bg))
            italic_font = QFont("Consolas", 9)
            italic_font.setItalic(True)
            with TableFill(table):
                table.setRowCount(len(self.shown))
                for row, specimen in enumerate(self.shown):
                    len_warn = specimen_field_warning("length_cm", specimen)
                    mass_warn = specimen_field_warning("mass_g", specimen)
                    orient_warn = specimen_field_warning("orientation", specimen)
                    length = "" if specimen.length_cm is None else format_length(specimen.length_cm).removesuffix(" cm")
                    orientation = format_orientation(specimen.azimuth_deg, specimen.plunge_deg).replace("°", "")
                    cells = (
                        (specimen.specimen_id, False, "", None),
                        (specimen.description, False, "", None),
                        (specimen.batch_id, False, "", None),
                        (length, True, len_warn, specimen.length_cm),
                        (format_mass(specimen.mass_g), True, mass_warn, specimen.mass_g),
                        (orientation, True, orient_warn, specimen.azimuth_deg),
                    )
                    for col, (cell_text, is_mono, warn, key) in enumerate(cells):
                        if is_mono:
                            item = mono_table_item(cell_text, align_right=True)
                            if key is not None:
                                item.setData(SORT_ROLE, float(key))
                        else:
                            item = table_item(cell_text or "")
                        item.setToolTip(format_specimen_tooltip(specimen, warn))
                        if warn:
                            item.setForeground(warn_fg)
                            item.setBackground(warn_bg)
                            if "will not be copied" in warn:
                                item.setFont(italic_font)
                        if col == 0:
                            item.setData(self.SPECIMEN_INDEX_ROLE, row)
                        table.setItem(row, col, item)
            if preserve_selection and selected_ids:
                model = table.model()
                for row in range(table.rowCount()):
                    specimen = self._specimen_at_row(row)
                    if specimen is not None and specimen.specimen_id in selected_ids and model is not None:
                        table.selectionModel().select(
                            model.index(row, 0),
                            QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows,
                        )
            table.scrollToTop()
        finally:
            table.blockSignals(False)
        total = len(self.session.specimens)
        set_chip(
            self.shown_chip,
            f"{len(self.shown)} of {total} shown",
            "warning" if total and not self.shown else "neutral",
        )
        self.shown_chip.setToolTip(
            f"Search: {self._search_description()}" if self._search_description() else "All specimens of the chosen user"
        )
        self._update_specimen_empty_state()
        self._update_specimen_actions()

    def _specimen_at_row(self, row: int) -> Specimen | None:
        item = self.specimen_table.item(row, 0)
        index = item.data(self.SPECIMEN_INDEX_ROLE) if item is not None else None
        if isinstance(index, int) and 0 <= index < len(self.shown):
            return self.shown[index]
        return None

    def _selected_specimens(self) -> list[Specimen]:
        rows = sorted({index.row() for index in self.specimen_table.selectedIndexes()})
        found = (self._specimen_at_row(row) for row in rows)
        return [specimen for specimen in found if specimen is not None]

    def _on_specimen_selection_changed(self) -> None:
        self._update_specimen_actions()
        selected = self._selected_specimens()
        if selected:
            self._detail_mode = "specimen"
            self._detail_specimen = selected[-1]
            self._detail_sample = None
            self._update_detail_pane()

    def _on_specimen_double_clicked(self, index) -> None:
        specimen = self._specimen_at_row(index.row())
        if specimen is not None:
            self._add_specimens([specimen])

    def _update_specimen_actions(self) -> None:
        selected = len(self._selected_specimens())
        shown = len(self.shown)
        running = self.window.engine.active
        busy = self.session.busy
        set_chip(
            self.selection_chip,
            f"{selected} selected of {shown} shown",
            "accent" if selected else "neutral",
        )
        self.add_specimens_button.setText(f"Add {selected} to queue" if selected else "Add to queue")
        self.add_specimens_button.setEnabled(bool(selected) and not running and not busy)
        self.select_all_button.setEnabled(bool(shown) and not running and not busy)

    def _place_on_tray(self, steps: list[QueueStep]) -> tuple[list[QueueStep], int]:
        """Give new Discrete steps the next free cups; the rest wait off the tray."""
        capacity = cup_capacity(self._tray_geometry())
        free = free_cups(self.window.queue_steps, capacity)
        placed: list[QueueStep] = []
        count = 0
        for step in steps:
            if free and can_hold_cup(step) and step.holder is None:
                placed.append(replace(step, holder=free.pop(0)))
                count += 1
            else:
                placed.append(step)
        return placed, count

    def _tray_note(self, added: int, placed: int) -> str:
        if not added:
            return ""
        waiting = added - placed
        if placed and not waiting:
            return f" Put on the tray: {placed} (see the Cup column)."
        if placed:
            return f" {placed} put on the tray, {waiting} waiting off the tray (the tray holds 8)."
        return f" Off the tray: {waiting} (no free cup). Use Put on tray when there is room."

    def _add_specimens(self, specimens: list[Specimen]) -> None:
        if self.window.engine.active or not specimens:
            return
        steps: list[QueueStep] = []
        notes: list[str] = []
        for specimen in specimens:
            sample, warnings = specimen_to_sample(specimen)
            notes.extend(f"{specimen.specimen_id}: {w}" for w in warnings)
            try:
                steps.append(self.step_for_sample(sample))
            except (DomainValidationError, ValueError) as exc:
                QMessageBox.warning(self, "Invalid step settings", str(exc))
                return
        steps, placed = self._place_on_tray(steps)
        self.window.queue_steps.extend(steps)
        self.specimen_table.clearSelection()
        owner_label = f" of {self.session.user}" if self.session.user else ""
        msg = f"Added {_plural(len(steps), 'specimen')}{owner_label} to the queue." + self._tray_note(len(steps), placed)
        if notes:
            msg += " Not copied: " + "; ".join(notes)
            self._last_action_status = (f"WARNING - {msg}", "warning")
        else:
            self._last_action_status = (f"READY - {msg}", "ready")
        self.window.changed(f"Queue: added {_plural(len(steps), 'specimen')}{owner_label} from database")

    def add_selected_to_queue(self) -> None:
        self._add_specimens(self._selected_specimens())

    # ------------------------------------------------- Type an ID type-ahead

    def _fill_id_completer(self, matches: list[Specimen]) -> None:
        model = self._id_completer_model
        model.clear()
        for specimen in matches[:50]:
            item = QStandardItem(specimen_choice_text(specimen))
            item.setData(specimen.specimen_id, self.COMPLETION_ID_ROLE)
            item.setToolTip(format_specimen_tooltip(specimen, ""))
            model.appendRow(item)

    def completion_ids(self) -> list[str]:
        """Specimen IDs the Sample ID type-ahead offers now."""
        model = self._id_completer_model
        return [model.item(row).data(self.COMPLETION_ID_ROLE) for row in range(model.rowCount())]

    def _on_completion_picked(self, index) -> None:
        specimen_id = index.data(self.COMPLETION_ID_ROLE) if index is not None else None
        if specimen_id:
            self.pick_sample_id(str(specimen_id))

    def pick_sample_id(self, specimen_id: str) -> None:
        """Fill the Sample ID with an exact specimen ID (from the type-ahead or the list)."""
        self.sample_id.setText(specimen_id)
        self._update_manual_match()

    def _update_match_actions(self) -> None:
        picked = len(self.manual_match_list.selectedItems())
        self.add_matches_button.setText(f"Add {picked} selected" if picked else "Add selected matches")
        self.add_matches_button.setEnabled(bool(picked) and not self.window.engine.active)

    def _add_match_item(self, item: QListWidgetItem) -> None:
        index = item.data(int(Qt.ItemDataRole.UserRole))
        if isinstance(index, int) and 0 <= index < len(self._manual_matches):
            self._add_specimens([self._manual_matches[index]])

    def add_selected_matches(self) -> None:
        rows = sorted(self.manual_match_list.row(item) for item in self.manual_match_list.selectedItems())
        picked = [self._manual_matches[r] for r in rows if 0 <= r < len(self._manual_matches)]
        if picked:
            self._add_specimens(picked)
            self.sample_id.clear()

    def _show_manual_matches(self, matches: list[Specimen]) -> None:
        self._manual_matches = matches
        self.manual_match_list.blockSignals(True)
        self.manual_match_list.clear()
        for index, specimen in enumerate(matches[:200]):
            item = QListWidgetItem(specimen_choice_text(specimen))
            item.setData(int(Qt.ItemDataRole.UserRole), index)
            item.setToolTip(format_specimen_tooltip(specimen, ""))
            self.manual_match_list.addItem(item)
        self.manual_match_list.blockSignals(False)
        self._matches_box.setVisible(bool(matches))
        shown = min(len(matches), 200)
        self.matches_hint.setText(
            f"{shown} of {len(matches)} shown. Ctrl- or Shift-click to pick several."
            if len(matches) > shown else "Ctrl- or Shift-click to pick several; double-click adds one."
        )
        self._update_match_actions()

    def _update_manual_match(self) -> None:
        raw = self.sample_id.text().strip()
        if not raw:
            self._fill_id_completer([])
            self._show_manual_matches([])
            _set_status_line(
                self.manual_match_label,
                "Enter a sample or specimen ID to add with the current step settings.",
                "neutral",
            )
            return
        if not self.session.connected or not self.session.user:
            self._fill_id_completer([])
            self._show_manual_matches([])
            _set_status_line(
                self.manual_match_label,
                "OFFLINE - Not connected to a user's specimens: will be added without database details.",
                "neutral",
            )
            return
        specimens = self.session.specimens
        specimen = exact_specimen(specimens, raw, match_case=self._match_case)
        matches = matching_specimens(specimens, raw, match_case=self._match_case)
        self._fill_id_completer(matches)
        if specimen is not None:
            self._show_manual_matches([])
            what = f": {specimen.description}" if specimen.description else ""
            _set_status_line(
                self.manual_match_label,
                f"READY - Found in {self.session.user}'s specimens{what}. Details will be filled.",
                "ready",
            )
            if self.sample_views.currentIndex() == 1:
                self._detail_mode = "manual"
                self._detail_specimen = specimen
                self._detail_sample = None
                self._update_detail_pane()
        elif matches:
            self._show_manual_matches(matches)
            _set_status_line(
                self.manual_match_label,
                f"{_plural(len(matches), 'specimen')} match '{raw}': pick one from the list, or keep typing.",
                "neutral",
            )
        else:
            self._show_manual_matches([])
            _set_status_line(
                self.manual_match_label,
                f"WARNING - Not found in {self.session.user}'s specimens: will be added without database details.",
                "warning",
            )

    # -------------------------------------------------------- step settings

    def update_fields(self) -> None:
        has_measurement = self.measurement.currentText() != MeasurementType.NONE.value
        self.mode.setEnabled(has_measurement)
        discrete = has_measurement and self.mode.currentText() == MeasurementMode.DISCRETE.value
        if not has_measurement:
            info = "No measurement"
        elif discrete:
            info = "Each sample's cup centre"
        else:
            info = "Whole core, continuous scan"
        self.position_info.setText(info)
        self.position_info.setToolTip(
            "Discrete samples sit in tray cups 1 to 8; each is measured at its cup's centre. "
            "Set the cups on the Review panel (Cup column) and the cup positions on the Home page."
            if discrete else ""
        )
        treatment = TreatmentType(self.treatment.currentText())
        self.value.setEnabled(treatment is not TreatmentType.NONE)
        unit = _treatment_unit(treatment)
        self.value.setSuffix(f" {unit}" if unit else "")
        self._update_step_preview()

    def _update_step_preview(self) -> None:
        measurement = MeasurementType(self.measurement.currentText())
        treatment = TreatmentType(self.treatment.currentText())
        order = TreatmentOrder(self.order.currentText())

        measure_phrase = ""
        note = ""
        if measurement is not MeasurementType.NONE:
            what = "moment" if measurement is MeasurementType.MAGNETIC_MOMENT else "susceptibility"
            mode = MeasurementMode(self.mode.currentText())
            if mode is MeasurementMode.CONTINUOUS:
                measure_phrase = f"measure {what} continuously along the core"
            else:
                measure_phrase = f"measure {what} at its cup centre (cups 1-8)"

        pause = max(0.1, self.value.value()) if treatment is TreatmentType.PAUSE else None
        treat_phrase = _format_treatment_short(treatment, self.value.value(), pause)

        if measure_phrase and treat_phrase:
            if order is TreatmentOrder.BEFORE_MEASUREMENT:
                preview = f"Each sample: {treat_phrase}, then {measure_phrase}."
            else:
                preview = f"Each sample: {measure_phrase}, then {treat_phrase}."
        elif measure_phrase:
            preview = f"Each sample: {measure_phrase}."
        elif treat_phrase:
            preview = f"Each sample: {treat_phrase} (no measurement)."
        else:
            preview = "Each sample: no measurement or treatment selected."
        _set_status_line(self.step_preview, preview + note, "neutral")

    def step_for_sample(self, sample: SampleMetadata, holder: int | None = None) -> QueueStep:
        """A queue step for ``sample`` with the settings in the Step settings form.

        Discrete samples are measured at their cup's centre (one position,
        0 mm from the centre). ``holder`` keeps a cup; it is dropped when the
        new settings are not Discrete. Raises DomainValidationError or
        ValueError when the form is invalid.
        """
        measurement = MeasurementType(self.measurement.currentText())
        treatment = TreatmentType(self.treatment.currentText())
        mode = None if measurement is MeasurementType.NONE else MeasurementMode(self.mode.currentText())
        continuous = ContinuousMeasurementParameters() if mode is MeasurementMode.CONTINUOUS else None
        discrete = None
        if mode is MeasurementMode.DISCRETE:
            discrete = DiscreteMeasurementParameters(positions_mm=(0.0,))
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
            holder=holder if mode is MeasurementMode.DISCRETE else None,
        )

    def step_summary(self) -> str:
        """The Step settings in words, for summaries and tooltips."""
        parts = [self.measurement.currentText()]
        if self.measurement.currentText() != MeasurementType.NONE.value:
            parts.append(self.mode.currentText().lower())
            if self.mode.currentText() == MeasurementMode.DISCRETE.value:
                parts.append("at the cup centre")
        treatment = self.treatment.currentText()
        if treatment != TreatmentType.NONE.value:
            parts.append(f"{treatment} {self.value.value():g}{self.value.suffix()}".rstrip())
        return ", ".join(parts)

    # ------------------------------------------------------- queue actions

    def _tray_geometry(self):
        state = getattr(self.window, "instrument_state", None)
        try:
            return state.snapshot().geometry if state is not None else None
        except Exception:
            return None

    def start_block_reason(self) -> str:
        """Why Start run is unavailable, in words; empty when a run can start."""
        steps = self.window.queue_steps
        if self.window.engine.active:
            return "A run is in progress."
        if getattr(getattr(self.window, "motion", None), "active", False):
            return "The track is moving; wait for it to stop."
        if not steps:
            return "Add samples to the queue first."
        capacity = cup_capacity(self._tray_geometry())
        on_tray = tray_count(steps)
        if any(can_hold_cup(step) for step in steps) or on_tray:
            if on_tray == 0:
                return "Put 1 to 8 samples on the tray (select rows, then Put on tray)."
            if on_tray > capacity:
                return f"The tray holds {capacity} samples; take {on_tray - capacity} off the tray."
            return self.tray_problem()
        return ""

    def tray_problem(self) -> str:
        """Why the rows on the tray cannot run together (e.g. mixed treatments); '' when they can."""
        geometry = self._tray_geometry()
        if geometry is None:
            return ""
        problem = tray_problem(self.window.queue_steps, geometry)
        if problem and "same treatment" in problem:
            return (
                "The samples on the tray have different treatments. The whole tray passes through the coil, "
                "so every sample on it gets the same treatment: select a tray row and press Apply steps."
            )
        return problem

    def _update_toolbar_state(self) -> None:
        has_steps = bool(self.window.queue_steps)
        has_selection = bool(self.table.selectedIndexes())
        running = self.window.engine.active
        for name in ("Apply step settings", "Move up", "Move down", "Remove selected"):
            self._toolbar_buttons[name].setEnabled(has_selection and not running)
        for name in ("Edit recipe", "Duplicate"):
            self._toolbar_actions[name].setEnabled(has_selection and not running)
        for control in self._tray_buttons.values():
            control.setEnabled(has_selection and not running)
        self._toolbar_buttons["Clear"].setEnabled(has_steps and not running)
        self._toolbar_actions["Export queue"].setEnabled(has_steps)
        self._toolbar_actions["Import queue"].setEnabled(not running)
        self._toolbar_actions["Fill from database"].setEnabled(
            bool(self.session.specimens) and has_steps and not running and not self.session.busy
        )
        reason = self.start_block_reason()
        self.start_run_button.setEnabled(not reason)
        self.start_run_button.setText("Run in progress" if running else "Start run")
        self.start_run_button.setToolTip(
            reason or "Home the track, then run the samples on the tray in simulation; watch it on the Run page"
        )

    # ----------------------------------------------------------- tray cups

    def _selected_rows(self) -> list[int]:
        return sorted({index.row() for index in self.table.selectedIndexes() if index.row() < len(self.window.queue_steps)})

    def _reselect(self, rows: list[int]) -> None:
        model = self.table.model()
        if model is None:
            return
        for row in rows:
            if row < self.table.rowCount():
                self.table.selectionModel().select(
                    model.index(row, 0),
                    QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows,
                )

    def put_selected_on_tray(self) -> int:
        """Give the selected rows without a cup the next free cups, in row order."""
        if self.window.engine.active:
            return 0
        steps = list(self.window.queue_steps)
        rows = self._selected_rows()
        wanted = [r for r in rows if steps[r].holder is None and can_hold_cup(steps[r])]
        skipped = [r for r in rows if not can_hold_cup(steps[r])]
        capacity = cup_capacity(self._tray_geometry())
        free = free_cups(steps, capacity)
        if not wanted:
            if skipped:
                QMessageBox.information(
                    self, "Not a Discrete step",
                    "Only Discrete steps go in cups. Apply a Discrete step to these rows first.",
                )
            return 0
        if len(wanted) > len(free):
            on_tray = capacity - len(free)
            room = "no more fit" if not free else f"only {len(free)} more fit"
            QMessageBox.information(
                self, "The tray is full",
                f"The tray holds {capacity} samples. {on_tray} are on it, so {room}. "
                f"Select at most {len(free)} rows without a cup, or take some off the tray first.",
            )
            return 0
        for row, cup in zip(wanted, free):
            steps[row] = replace(steps[row], holder=cup)
        self.window.queue_steps[:] = steps
        note = f" ({len(skipped)} not Discrete, left off)" if skipped else ""
        self._last_action_status = (f"READY - Put {_plural(len(wanted), 'sample')} on the tray{note}.", "ready")
        self.window.changed(f"Tray: put {_plural(len(wanted), 'sample')} in cups {', '.join(str(c) for c in free[:len(wanted)])}")
        self._reselect(rows)
        return len(wanted)

    def take_selected_off_tray(self) -> int:
        if self.window.engine.active:
            return 0
        steps = list(self.window.queue_steps)
        rows = [r for r in self._selected_rows() if steps[r].holder is not None]
        if not rows:
            return 0
        for row in rows:
            steps[row] = replace(steps[row], holder=None)
        self.window.queue_steps[:] = steps
        self.window.changed(f"Tray: took {_plural(len(rows), 'sample')} off the tray")
        self._reselect(rows)
        return len(rows)

    def set_cup(self, row: int, cup: int | None) -> bool:
        """Put row ``row`` in ``cup`` (None takes it off); a sample already there swaps cups."""
        steps = list(self.window.queue_steps)
        if self.window.engine.active or not 0 <= row < len(steps):
            return False
        step = steps[row]
        if cup is not None:
            capacity = cup_capacity(self._tray_geometry())
            if not 1 <= cup <= capacity:
                return False
            if not can_hold_cup(step):
                QMessageBox.information(
                    self, "Not a Discrete step",
                    "Only Discrete steps go in cups. Apply a Discrete step to this row first.",
                )
                return False
        if step.holder == cup:
            return True
        other = cups_in_use(steps).get(cup) if cup is not None else None
        if other is not None and other != row:
            steps[other] = replace(steps[other], holder=step.holder)
        steps[row] = replace(step, holder=cup)
        self.window.queue_steps[:] = steps
        where = f"cup {cup}" if cup is not None else "off the tray"
        swapped = f", {steps[other].sample.sample_id} moved to {'cup ' + str(step.holder) if step.holder else 'off the tray'}" \
            if other is not None and other != row else ""
        self.window.changed(f"Tray: {step.sample.sample_id} to {where}{swapped}")
        self._reselect([row])
        return True

    def _fill_cup_menu(self, menu: QMenu, row: int | None = None) -> None:
        menu.clear()
        if row is None:
            row = self.table.currentRow()
            rows = self._selected_rows()
            if row not in rows and rows:
                row = rows[0]
        steps = self.window.queue_steps
        if not 0 <= row < len(steps):
            action = menu.addAction("Select a row first")
            action.setEnabled(False)
            return
        capacity = cup_capacity(self._tray_geometry())
        used = cups_in_use(steps)
        current = steps[row].holder
        for cup in range(1, capacity + 1):
            occupant = used.get(cup)
            if occupant is None:
                label = f"Cup {cup} (empty)"
            elif occupant == row:
                label = f"Cup {cup} (this sample)"
            else:
                label = f"Cup {cup}: {steps[occupant].sample.sample_id} (swap)"
            action = menu.addAction(label, lambda c=cup, r=row: self.set_cup(r, c))
            action.setCheckable(True)
            action.setChecked(cup == current)
            action.setEnabled(can_hold_cup(steps[row]))
        menu.addSeparator()
        off = menu.addAction("Off the tray", lambda r=row: self.set_cup(r, None))
        off.setEnabled(current is not None)

    def _show_review_menu(self, pos) -> None:
        index = self.table.indexAt(pos)
        if not index.isValid() or self.window.engine.active:
            return
        if index.row() not in self._selected_rows():
            self.table.selectRow(index.row())
        menu = QMenu(self.table)
        menu.addAction("Put on tray", self.put_selected_on_tray)
        menu.addAction("Take off tray", self.take_selected_off_tray)
        cups = menu.addMenu("Cup")
        self._fill_cup_menu(cups, index.row())
        menu.addSeparator()
        menu.addAction("Apply steps", self.apply_step_settings_to_selected)
        menu.addAction("Edit recipe...", self.edit_selected)
        menu.addAction("Duplicate (off the tray)", self.duplicate_selected)
        menu.addAction("Move up", lambda: self.move_selected(-1))
        menu.addAction("Move down", lambda: self.move_selected(1))
        menu.addSeparator()
        menu.addAction("Remove", self.remove_selected)
        menu.exec(self.table.viewport().mapToGlobal(pos))

    def add_step(self) -> None:
        if self.window.engine.active:
            return
        raw_id = self.sample_id.text().strip()
        specimens = self.session.specimens if self.session.connected else []
        matched = exact_specimen(specimens, raw_id, match_case=self._match_case) if raw_id else None
        if matched is None and raw_id and specimens:
            partial = matching_specimens(specimens, raw_id, match_case=self._match_case)
            if partial:
                answer = QMessageBox.question(
                    self, "Several specimens match",
                    f"'{raw_id}' is not a specimen ID of {self.session.user}, but {_plural(len(partial), 'specimen')} "
                    "match it. Pick one from the list to add it with its database details.\n\n"
                    f"Add '{raw_id}' as a sample without database details instead?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if answer != QMessageBox.StandardButton.Yes:
                    return
        try:
            sample = SampleMetadata(sample_id=matched.specimen_id if matched is not None else raw_id)
            if matched is not None:
                sample = fill_from_specimen(sample, matched)
            step = self.step_for_sample(sample)
        except (DomainValidationError, ValueError) as exc:
            QMessageBox.warning(self, "Invalid queue step", str(exc))
            return
        (step,), placed = self._place_on_tray([step])
        self.window.queue_steps.append(step)
        self.sample_id.clear()
        where = f" in cup {step.holder}" if step.holder is not None else ""
        self.window.changed(f"Added {step.sample.sample_id} to the queue{where}")

    def fill_queue_details(self) -> None:
        if self.window.engine.active or not self.session.specimens:
            return
        by_id = {s.specimen_id: s for s in self.session.specimens}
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
            msg = f"Filled details for {_plural(updated, 'queue step')} from {self.session.user}'s specimens."
            self._last_action_status = (f"READY - {msg}", "ready")
            self.window.changed(f"Database: filled details for {updated} queue steps")
        else:
            msg = "No queued sample IDs match these specimens, or their details are already filled."
            self._last_action_status = (f"WARNING - {msg}", "warning")
            self._sync_database_controls()

    def apply_step_settings_to_selected(self) -> None:
        if self.window.engine.active:
            return
        rows = sorted({index.row() for index in self.table.selectedIndexes()})
        if not rows:
            return
        updated = list(self.window.queue_steps)
        # The whole tray passes through the coil, so a treatment set on one
        # tray row is set on every tray row.
        tray_rows = [row for row, step in enumerate(updated) if step.holder is not None]
        whole_tray = any(updated[row].holder is not None for row in rows) and set(tray_rows) - set(rows)
        if whole_tray:
            rows = sorted(set(rows) | set(tray_rows))
        dropped = 0
        for row in rows:
            try:
                old = updated[row]
                updated[row] = self.step_for_sample(old.sample, holder=old.holder)
                dropped += old.holder is not None and updated[row].holder is None
            except (DomainValidationError, ValueError) as exc:
                QMessageBox.warning(self, "Invalid step settings", str(exc))
                return
        self.window.queue_steps[:] = updated
        if dropped:
            self._last_action_status = (
                f"WARNING - {_plural(dropped, 'row')} left the tray: only Discrete steps go in cups.", "warning",
            )
        elif whole_tray:
            self._last_action_status = (
                f"READY - Applied to all {len(tray_rows)} samples on the tray: the whole tray passes through the "
                "coil, so they share one treatment.", "ready",
            )
        self.window.changed(f"Applied step settings to {_plural(len(rows), 'queue row')}, keeping samples and cups")
        model = self.table.model()
        if model is not None:
            for row in rows:
                self.table.selectionModel().select(
                    model.index(row, 0),
                    QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows,
                )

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
        # A copy cannot share the cup: it waits off the tray.
        self.window.queue_steps.insert(row + 1, replace(self.window.queue_steps[row], holder=None))
        self.window.changed("Duplicated queue step (the copy is off the tray)")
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

    # --------------------------------------------------------- detail pane

    def _on_queue_selection_changed(self) -> None:
        self._update_toolbar_state()
        rows = sorted({index.row() for index in self.table.selectedIndexes()})
        if rows and rows[-1] < len(self.window.queue_steps):
            sample = self.window.queue_steps[rows[-1]].sample
            self._detail_mode = "queue"
            self._detail_sample = sample
            self._detail_specimen = self.session.specimen_by_id(sample.sample_id)
            self._update_detail_pane()
        elif self._detail_mode == "queue":
            self._detail_mode = "none"
            self._detail_sample = None
            self._detail_specimen = None
            self._update_detail_pane()

    def _set_detail_issues(self, issues: list[tuple[str, str]]) -> None:
        while self.detail_issues_layout.count():
            item = self.detail_issues_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        if not issues:
            badge = chip("Complete record", "success")
            self.detail_issues_layout.addWidget(badge, 0, Qt.AlignmentFlag.AlignLeft)
            return
        for text, tone in issues:
            badge = chip(text, tone)
            badge.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            badge.setWordWrap(True)
            badge.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
            self.detail_issues_layout.addWidget(badge)

    def _detail_sample_id(self) -> str:
        if self._detail_mode in ("specimen", "manual") and self._detail_specimen is not None:
            return self._detail_specimen.specimen_id.strip()
        if self._detail_mode == "queue" and self._detail_sample is not None:
            return self._detail_sample.sample_id.strip()
        return ""

    def _plots_page(self):
        pages = getattr(self.window, "pages", None)
        return pages.get("Plots") if isinstance(pages, dict) else None

    def _update_view_results_button(self) -> None:
        plots_page = self._plots_page()
        can_view = plots_page is not None and hasattr(plots_page, "show_sample")
        sample_id = self._detail_sample_id()
        if not can_view:
            self.view_results_button.setEnabled(False)
            self.view_results_button.setToolTip("Results view not available")
        elif not sample_id:
            self.view_results_button.setEnabled(False)
            self.view_results_button.setToolTip("Select a specimen or queue row to view its results")
        else:
            self.view_results_button.setEnabled(True)
            self.view_results_button.setToolTip(f"Open Results page for {sample_id}")

    def view_selected_results(self) -> None:
        sample_id = self._detail_sample_id()
        plots_page = self._plots_page()
        if sample_id and plots_page is not None and hasattr(plots_page, "show_sample"):
            plots_page.show_sample(sample_id)

    def _update_detail_pane(self) -> None:
        if self._detail_mode in ("specimen", "manual") and self._detail_specimen is not None:
            spec = self._detail_specimen
            set_chip(
                self.detail_context_chip,
                "DB match" if self._detail_mode == "manual" else "Specimen",
                "accent",
            )
            values = {
                "id": spec.specimen_id or "—",
                "owner": spec.owner or "—",
                "batch": spec.batch_id or "—",
                "description": spec.description or "—",
                "length": format_length(spec.length_cm) or "Not set",
                "mass": format_mass(spec.mass_g) or "Not set",
                "volume": format_volume(spec.volume_cc) or "Not set",
                "orientation": format_orientation(spec.azimuth_deg, spec.plunge_deg) or "Not set",
            }
            for key, text in values.items():
                self.detail_fields[key].setText(text)
                self.detail_fields[key].setToolTip(text if key == "description" else "")
            self._set_detail_issues(specimen_issues(spec))
            self.detail_empty.setVisible(False)
            self.detail_content.setVisible(True)
            self._detail_scroll.setVisible(True)
            self._update_view_results_button()
            return

        if self._detail_mode == "queue" and self._detail_sample is not None:
            sample = self._detail_sample
            from_db = bool(sample.owner)
            set_chip(
                self.detail_context_chip,
                "Database" if from_db else "Manual",
                "accent" if from_db else "neutral",
            )
            values = {
                "id": sample.sample_id or "—",
                "owner": sample.owner or "—",
                "batch": sample.collection or "—",
                "description": sample.name or "—",
                "length": format_length(sample.length_cm) or "Not set",
                "mass": format_mass(sample.mass_g) or "Not set",
                "volume": format_volume(sample.volume_cc) or "Not set",
                "orientation": format_orientation(sample.azimuth_deg, sample.plunge_deg) or "Not set",
            }
            for key, text in values.items():
                self.detail_fields[key].setText(text)
                self.detail_fields[key].setToolTip(text if key == "description" else "")
            self._set_detail_issues(sample_issues(sample, self._detail_specimen))
            self.detail_empty.setVisible(False)
            self.detail_content.setVisible(True)
            self._detail_scroll.setVisible(True)
            self._update_view_results_button()
            return

        set_chip(self.detail_context_chip, "No selection", "neutral")
        self.detail_empty.setVisible(True)
        self.detail_content.setVisible(False)
        self._detail_scroll.setVisible(False)
        self._update_view_results_button()

    # -------------------------------------------------------------- refresh

    def _refresh_queue_table(self) -> None:
        steps = self.window.queue_steps
        selected_rows = {index.row() for index in self.table.selectedIndexes()}
        self.table.blockSignals(True)
        self.table.setRowCount(len(steps))
        accent_color = style_token("accent")
        muted_color = style_token("ink_secondary")
        db_icon = small_icon("Database", accent_color, size=14)
        accent_brush = QBrush(QColor(accent_color))
        muted_brush = QBrush(QColor(muted_color))

        for row, step in enumerate(steps):
            sample = step.sample
            from_db = bool(sample.owner)
            sample_tip = format_sample_tooltip(sample)

            num_item = mono_table_item(str(row + 1), align_right=True)
            if step.holder is not None:
                cup_item = mono_table_item(str(step.holder), align_right=True)
                cup_item.setForeground(accent_brush)
                cup_font = cup_item.font()
                cup_font.setBold(True)
                cup_item.setFont(cup_font)
                cup_item.setToolTip(f"On the tray in cup {step.holder}")
            elif can_hold_cup(step):
                cup_item = mono_table_item("—", align_right=True)
                cup_item.setForeground(muted_brush)
                cup_item.setToolTip("Off the tray: not in the next run. Select the row and click Put on tray.")
            else:
                cup_item = mono_table_item("", align_right=True)
                cup_item.setToolTip("Continuous and treatment-only steps do not use a cup")
            sample_item = QTableWidgetItem(sample.sample_id)
            sample_item.setToolTip(sample_tip)

            source_item = QTableWidgetItem("Database" if from_db else "Manual")
            if from_db:
                source_item.setIcon(db_icon)
                source_item.setForeground(accent_brush)
                source_item.setToolTip(f"Linked to IRM database record (owner: {sample.owner})")
            else:
                source_item.setForeground(muted_brush)
                source_item.setToolTip("Added manually without a database owner")

            owner_item = QTableWidgetItem(sample.owner or "—")
            owner_item.setToolTip(sample_tip)

            compact = _format_step_compact(step)
            step_item = QTableWidgetItem(compact)
            detail_parts = [
                f"Measurement: {step.measurement_type.value}",
                f"Mode: {step.measurement_mode.value if step.measurement_mode else 'None'}",
                f"Treatment: {step.treatment_type.value} ({_format_step_value(step) or 'none'})",
                f"Order: {step.treatment_order.value}",
            ]
            step_item.setToolTip("\n".join(detail_parts))

            self.table.setItem(row, 0, num_item)
            self.table.setItem(row, 1, cup_item)
            self.table.setItem(row, 2, sample_item)
            self.table.setItem(row, 3, source_item)
            self.table.setItem(row, 4, owner_item)
            self.table.setItem(row, 5, step_item)

        model = self.table.model()
        if model is not None:
            for row in sorted(selected_rows):
                if row < len(steps):
                    self.table.selectionModel().select(
                        model.index(row, 0),
                        QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows,
                    )
        self.table.blockSignals(False)

        # Keep detail pane fresh if a queued row was updated (e.g. Fill from database or Edit).
        rows = sorted({index.row() for index in self.table.selectedIndexes()})
        if rows and rows[-1] < len(steps) and self._detail_mode == "queue":
            sample = steps[rows[-1]].sample
            self._detail_sample = sample
            self._detail_specimen = self.session.specimen_by_id(sample.sample_id)
            self._update_detail_pane()
        elif not rows and self._detail_mode == "queue":
            self._detail_mode = "none"
            self._detail_sample = None
            self._detail_specimen = None
            self._update_detail_pane()

    def refresh(self) -> None:
        self.setEnabled(not self.window.engine.active)
        self._refresh_queue_table()
        steps = self.window.queue_steps
        samples = len({step.sample.sample_id for step in steps})
        set_chip(self.steps_chip, _plural(len(steps), "step"), "accent" if steps else "neutral")
        set_chip(self.samples_chip, _plural(samples, "sample"))
        capacity = cup_capacity(self._tray_geometry())
        on_tray = tray_count(steps)
        problem = self.tray_problem() if on_tray else ""
        tone = "accent" if 1 <= on_tray <= capacity else ("warning" if on_tray > capacity else "neutral")
        if problem:
            tone = "warning"
        for target in (self.tray_chip, self.tray_header_chip):
            set_chip(target, f"Tray {on_tray} of {capacity}", tone)
            target.setToolTip(problem or "Samples on the tray for the next run (one per cup, at most 8)")
        self.tray_notice.setText(f"WARNING - {problem}" if problem else "")
        self.tray_notice.setVisible(bool(problem))
        self._sync_database_controls()
        self._update_specimen_actions()
        self._update_toolbar_state()
        self._update_view_results_button()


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
        # Shown only with hardware access; the next dialog lists every move for one confirmation.
        self.start_hardware = button(
            "Run on instrument", "dangerOutline",
            tooltip="Run the queue on the magnetometer. You confirm every track target and speed once, at the instrument.",
        )
        self.start_hardware.clicked.connect(window.start_hardware_run)
        self.start_hardware.setVisible(window.config.hardware_enabled)
        self.pause = button("Pause", "secondary")
        self.pause.clicked.connect(window.toggle_pause)
        self.abort = button("Abort", "dangerOutline", tooltip="Stop at the next safe action boundary (asks first)")
        self.abort.clicked.connect(window.abort_run)
        self.header.add_action(_field_label("Homing"))
        self.header.add_action(self.homing)
        self.header.actions.addSpacing(8)
        for control in (self.start, self.start_hardware, self.pause, self.abort):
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

        tab_chain = [self.homing, self.start, self.start_hardware, self.pause, self.abort, self.twin.full_view, self.actions]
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
        if not self.window.queue_steps:
            self.actions.clear()
            self._set_counts(0, 0)
            return
        # The window builds exactly what Start run executes: only the samples on
        # the tray, with the pre-run homing. A refused plan is shown, not raised.
        builder = getattr(self.window, "build_run_actions", None)
        try:
            if callable(builder):
                actions = builder()
            else:
                from ..domain import ActionBuilder
                actions = ActionBuilder().build(QueuePlan(tuple(self.window.queue_steps), self.window.homing))
        except (DomainValidationError, ValueError) as exc:
            self.actions.setPlainText(f"Cannot build this run: {plain_message(exc)}")
            return
        self.actions.setPlainText("\n".join(self.window._format_action(i, a) for i, a in enumerate(actions, 1)))

    def refresh(self) -> None:
        self.homing.blockSignals(True)
        self.homing.setCurrentText(self.window.homing.value)
        self.homing.blockSignals(False)
        self.homing.setEnabled(not self.window.engine.active)
        self.preview()
        self.start.setEnabled(bool(self.window.queue_steps) and not self.window.engine.active and self.window.config.simulation_mode)
        self.start_hardware.setVisible(self.window.config.hardware_enabled)
        self.start_hardware.setEnabled(bool(self.window.queue_steps) and not self.window.engine.active)
        self.pause.setEnabled(self.window.engine.state in {"Running", "Paused"} and self.window.engine.can_pause)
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
