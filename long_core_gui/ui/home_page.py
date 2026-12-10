"""Home: the start of the workflow.

1 Instrument check (status, Home track, the twin with click-to-select targets
and an explicit Move, cup calibration), then short rows for 2 Database,
3 Queue, 4 Run and 5 Results, each with a button to go there.

Nothing here moves the tray by itself. Clicking the twin only selects a
target; Home track and Move call the window (``home_track``,
``move_tray_to``), which animates in simulation and on hardware opens the
operator-confirmed Motor page.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Callable

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDoubleSpinBox, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QLabel,
    QMessageBox, QScrollArea, QSizePolicy, QSpinBox, QStackedWidget, QTableWidget, QVBoxLayout,
    QWidget,
)

from ..domain.measurement import MeasurementSettings
from ..domain.twin import MAX_TRAY_HOLDERS, TrackGeometry, track_readout
from .database_login import ask_credentials
from .tray import (
    DEFAULT_SPEED, TRAY_SPEEDS, TrayTargetChoice, backend_target, cup_capacity, holder_offsets_cm,
    homed_at, homed_time_text, track_positions, tray_count,
)
from .theme import active_palette, style_token
from .twin.formatting import format_cm
from .twin.schematic import TrackSchematic
from .widgets import (
    PageHeader, SegmentedControl, WorkPanel, button, chip, configure_table, mono_table_item, set_chip,
    set_dynamic_property, table_item,
)

if TYPE_CHECKING:
    from .main_window import MainWindow


def _plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def _set_text(label: QLabel, text: str) -> None:
    if label.text() != text:
        label.setText(text)


def _field(text: str, widget: QWidget) -> QWidget:
    box = QWidget()
    layout = QVBoxLayout(box)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(2)
    label = QLabel(text)
    label.setObjectName("fieldLabel")
    layout.addWidget(label)
    layout.addWidget(widget)
    return box


class HolderDiagram(QWidget):
    """The LabVIEW Discrete set-up picture: tray end, Center offset, Center separation."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(58)
        self.setMaximumHeight(64)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setToolTip(
            "Center offset: from the tray reference point to the centre of holder 1.\n"
            "Center separation: from one holder centre to the next. Both in cm."
        )

    def paintEvent(self, event) -> None:
        pal = active_palette()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = float(self.width()), float(self.height())
        left, right = 10.0, w - 10.0
        tray_y, tray_h = h - 24.0, 14.0
        painter.setPen(QPen(QColor(pal.tray_outline), 1.2))
        painter.setBrush(QColor(pal.tray_base))
        painter.drawRoundedRect(QRectF(left, tray_y, right - left, tray_h), 4.0, 4.0)
        # Tray reference line at the home end.
        accent = QColor(style_token("accent"))
        painter.setPen(QPen(accent, 1.6))
        painter.drawLine(QPointF(left + 2.0, 6.0), QPointF(left + 2.0, tray_y + tray_h + 4.0))
        step = max(26.0, (right - left - 30.0) / 3.6)
        centers = [left + 2.0 + step * 0.9 + i * step for i in range(3)]
        radius = min(5.5, tray_h / 2.0 - 1.0)
        for index, cx in enumerate(centers, start=1):
            painter.setPen(QPen(QColor(pal.tray_outline), 1.1))
            painter.setBrush(QColor(pal.sample_fill_sim))
            painter.drawEllipse(QPointF(cx, tray_y + tray_h / 2.0), radius, radius)
            painter.setPen(QPen(QColor(pal.faint), 1.0, Qt.PenStyle.DotLine))
            painter.drawLine(QPointF(cx, tray_y - 2.0), QPointF(cx, 26.0))
        painter.setPen(QColor(pal.muted))
        painter.setFont(QFont("Segoe UI", 7))
        painter.drawText(QRectF(centers[-1] + 8.0, tray_y, right - centers[-1] - 8.0, tray_h),
                         Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, "...")

        def arrow(x0: float, x1: float, y: float, text: str) -> None:
            painter.setPen(QPen(accent, 1.2))
            painter.drawLine(QPointF(x0, y), QPointF(x1, y))
            for tip, sign in ((x0, 1.0), (x1, -1.0)):
                painter.drawLine(QPointF(tip, y), QPointF(tip + sign * 4.0, y - 3.0))
                painter.drawLine(QPointF(tip, y), QPointF(tip + sign * 4.0, y + 3.0))
            painter.setPen(QColor(pal.ink_soft))
            painter.setFont(QFont("Segoe UI", 7, QFont.Weight.DemiBold))
            painter.drawText(QRectF(x0 - 20.0, y - 15.0, x1 - x0 + 40.0, 12.0), Qt.AlignmentFlag.AlignCenter, text)

        arrow(left + 2.0, centers[0], 26.0, "Center offset")
        arrow(centers[0], centers[1], 26.0 if step > 90 else 40.0, "Center separation")


class _StepRow(QFrame):
    """One short workflow step: number and title, a status line, a chip and a button."""

    def __init__(self, number: int, title: str, action: str) -> None:
        super().__init__()
        self.setObjectName("workPanel")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(4)
        head = QHBoxLayout()
        head.setSpacing(6)
        self.title = QLabel(f"{number}  {title}")
        self.title.setObjectName("panelTitle")
        self.chip = chip("")
        head.addWidget(self.title)
        head.addStretch(1)
        head.addWidget(self.chip)
        layout.addLayout(head)
        self.status = QLabel("")
        self.status.setObjectName("secondaryText")
        self.status.setWordWrap(True)
        self.status.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        layout.addWidget(self.status, 1)
        self.buttons = QHBoxLayout()
        self.buttons.setSpacing(6)
        self.buttons.addStretch(1)
        self.action = button(action, "secondary")
        self.action.setObjectName("compactButton")
        self.buttons.addWidget(self.action)
        layout.addLayout(self.buttons)

    def show_state(self, status: str, chip_text: str, tone: str = "neutral") -> None:
        _set_text(self.status, status)
        set_chip(self.chip, chip_text, tone)
        self.chip.setVisible(bool(chip_text))


class HomePage(QWidget):
    """Home: instrument check, then database, queue, run and results at a glance."""

    TICK_MS = 33
    LABEL_PERIOD_S = 0.25
    CUP_COLUMNS = ("Holder", "Centre (cm)", "At SQUID (cm)", "Sample")
    NARROW_WIDTH = 720  # below this page width the four step rows form a 2 x 2 grid

    def __init__(self, window: "MainWindow", now_provider: Callable[[], float] = time.monotonic) -> None:
        super().__init__()
        self.window = window
        self._store = window.instrument_state
        self._now_provider = now_provider
        self._selected: TrayTargetChoice | None = None
        self._candidate: TrackGeometry | None = None
        self._last_label_at: float | None = None
        self._loading_editor = True  # until every editor field exists

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)
        self.header = PageHeader(
            "Home",
            "Start here: check the instrument, sign in, build the queue, run it, and log the results.",
        )
        self.mode_chip = self.header.add_chip(chip("Simulation only"))
        self.homed_chip = self.header.add_chip(chip("Not homed yet", "warning"))
        self.run_chip = self.header.add_chip(chip("Run idle"))
        root.addWidget(self.header)

        body = QWidget()
        body.setObjectName("homeBody")
        grid = QGridLayout(body)
        grid.setContentsMargins(0, 0, 4, 0)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(10)
        grid.addWidget(self._build_instrument_panel(), 0, 0)
        grid.addWidget(self._build_cups_panel(), 0, 1)
        grid.addWidget(self._build_measurement_panel(), 1, 0, 1, 2)
        grid.setColumnStretch(0, 13)
        grid.setColumnStretch(1, 7)
        grid.setRowStretch(0, 1)

        self._steps_grid = QGridLayout()
        self._steps_grid.setHorizontalSpacing(12)
        self._steps_grid.setVerticalSpacing(12)
        self._steps_columns = 0
        self.database_row = _StepRow(2, "Database", "Sign in...")
        self.database_row.action.clicked.connect(self._database_action)
        self.queue_row = _StepRow(3, "Queue", "Open queue")
        self.queue_row.action.clicked.connect(lambda: window.show_page("Queue"))
        self.run_row = _StepRow(4, "Run", "Open run")
        self.run_row.action.clicked.connect(lambda: window.show_page("Run"))
        self.results_row = _StepRow(5, "Results", "Open results")
        self.results_row.action.clicked.connect(lambda: window.show_page("Plots"))
        self._step_rows = (self.database_row, self.queue_row, self.run_row, self.results_row)
        self._arrange_steps(4)
        grid.addLayout(self._steps_grid, 2, 0, 1, 2)

        scroll = QScrollArea()
        scroll.setObjectName("homeScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(body)
        scroll.viewport().setAutoFillBackground(False)
        body.setAutoFillBackground(False)
        root.addWidget(scroll, 1)

        self._timer = QTimer(self)
        self._timer.setInterval(self.TICK_MS)
        self._timer.timeout.connect(self._on_tick)

        session = window.database_session
        session.changed.connect(self._refresh_database)
        session.connection_changed.connect(lambda _c: self._refresh_database())
        self._loading_editor = False
        self._load_editor_from_geometry()
        self.show_cups_view("cups" if self._measured() else "calibrate")
        self.refresh()

    def _arrange_steps(self, columns: int) -> None:
        if columns == self._steps_columns:
            return
        self._steps_columns = columns
        for row in self._step_rows:
            self._steps_grid.removeWidget(row)
        for index, row in enumerate(self._step_rows):
            self._steps_grid.addWidget(row, index // columns, index % columns)
        for col in range(4):
            self._steps_grid.setColumnStretch(col, 1 if col < columns else 0)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._arrange_steps(2 if self.width() < self.NARROW_WIDTH else 4)

    # ------------------------------------------------------------- builders

    def _build_instrument_panel(self) -> WorkPanel:
        panel = WorkPanel("1  Instrument check")
        self.instrument_panel = panel
        self.position_chip = panel.add_header_widget(chip("Tray position not read"))

        status_row = QHBoxLayout()
        status_row.setSpacing(8)
        self.setup_status = QLabel("")
        self.setup_status.setObjectName("statusLine")
        self.setup_status.setWordWrap(True)
        self.home_button = button("Home track", "secondary", tooltip="Find the home switch; positions are measured from it")
        self.home_button.clicked.connect(self.home_track)
        status_row.addWidget(self.setup_status, 1)
        status_row.addWidget(self.home_button)
        panel.body.addLayout(status_row)

        self.twin = TrackSchematic(self._store, now_provider=self._now_provider)
        self.twin.setObjectName("homeTwin")
        self.twin.set_interactive(True)
        self.twin.setMinimumHeight(206)
        self.twin.target_selected.connect(self.select_target)
        twin_card = QFrame()
        twin_card.setObjectName("twinSchematicCard")
        twin_layout = QVBoxLayout(twin_card)
        twin_layout.setContentsMargins(6, 4, 6, 4)
        twin_layout.addWidget(self.twin)
        panel.body.addWidget(twin_card, 1)

        move_row = QHBoxLayout()
        move_row.setSpacing(8)
        target_label = QLabel("Target")
        target_label.setObjectName("fieldLabel")
        self.target_chip = chip("None selected")
        speed_label = QLabel("Speed")
        speed_label.setObjectName("fieldLabel")
        speeds = tuple(getattr(self.window, "TRAY_SPEEDS", TRAY_SPEEDS))
        self.speed = SegmentedControl([(name, name) for name in speeds], DEFAULT_SPEED if DEFAULT_SPEED in speeds else speeds[0])
        self.speed.setToolTip("Slow 500, Normal 2000, Fast 6000 steps/s (the Motor page presets)")
        self.speed.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.move_button = button("Move", "primary")
        self.move_button.clicked.connect(self.move_to_target)
        self.stop_button = button("Stop", "dangerOutline", tooltip="Stop the homing or move now")
        self.stop_button.clicked.connect(self.stop_motion)
        move_row.addWidget(target_label)
        move_row.addWidget(self.target_chip)
        move_row.addStretch(1)
        move_row.addWidget(speed_label)
        move_row.addWidget(self.speed)
        move_row.addWidget(self.move_button)
        move_row.addWidget(self.stop_button)
        panel.body.addLayout(move_row)
        self.target_note = QLabel("Click home, a cup or a station on the drawing to choose where to move.")
        self.target_note.setObjectName("mutedNote")
        self.target_note.setWordWrap(True)
        panel.body.addWidget(self.target_note)
        return panel

    def _build_measurement_panel(self) -> WorkPanel:
        """LabVIEW Measurement Parameters switches and the empty-tray scan (Tray Information.vi)."""
        panel = WorkPanel("Measurement and tray scan")
        self.tray_scan_chip = panel.add_header_widget(chip(""))
        row = QHBoxLayout()
        row.setSpacing(16)
        self.daqs = QSpinBox()
        self.daqs.setRange(1, 100)
        self.daqs.setToolTip("# DAQs to Average: SQUID readings averaged at each position (LabVIEW default 1).")
        self.drift_corrected = QCheckBox("Drift corrected")
        self.drift_corrected.setToolTip(
            "Subtract the SQUID drift, interpolated in time between Background #1 and #2 of each measurement.")
        self.tray_corrected = QCheckBox("Tray corrected")
        self.tray_corrected.setToolTip(
            "Subtract the active tray's empty-tray scan at each position. Needs a scan of this tray.")
        self.strip_ends = QCheckBox("Strip leader and trailer")
        self.strip_ends.setToolTip(
            "Leave the empty track before and after a core out of the .DAT file and the database export.")
        row.addWidget(_field("# DAQs to average", self.daqs))
        for box in (self.drift_corrected, self.tray_corrected, self.strip_ends):
            row.addWidget(box, 0, Qt.AlignmentFlag.AlignBottom)
        # SQUID reading sign: the two sources disagree, so a hardware run waits for the operator's choice.
        self.reading_sign = QComboBox()
        self.reading_sign.addItem("Not set", 0)
        self.reading_sign.addItem("+1 (SQUID DAQ.vi)", 1)
        self.reading_sign.addItem("-1 (live probe note)", -1)
        self.reading_sign.setToolTip(
            "Sign of counter + analog for runs on the instrument. The recovered SQUID DAQ.vi gives +1, the "
            "2026-12-08 probe note gives -(data + count). Settle it on a sample of known direction; runs on the "
            "instrument are refused until it is set.")
        row.addWidget(_field("SQUID reading sign", self.reading_sign))
        row.addStretch(1)
        self.tray_scan_button = button(
            "Scan empty tray", "secondary",
            tooltip="Clean the tray, put it on the track empty, then scan it. The scan corrects later runs on "
                    "this tray when Tray corrected is on.",
        )
        self.tray_scan_button.clicked.connect(self.scan_empty_tray)
        row.addWidget(self.tray_scan_button, 0, Qt.AlignmentFlag.AlignBottom)
        panel.body.addLayout(row)
        self.tray_scan_note = QLabel("")
        self.tray_scan_note.setObjectName("statusLine")
        self.tray_scan_note.setWordWrap(True)
        panel.body.addWidget(self.tray_scan_note)
        self.daqs.valueChanged.connect(self._on_measurement_changed)
        for box in (self.drift_corrected, self.tray_corrected, self.strip_ends):
            box.toggled.connect(self._on_measurement_changed)
        self.reading_sign.currentIndexChanged.connect(self._on_reading_sign_changed)
        self._load_measurement()
        return panel

    def _load_measurement(self) -> None:
        settings = self.window.config.measurement
        self._loading_measurement = True
        try:
            self.daqs.setValue(settings.daqs_to_average)
            self.drift_corrected.setChecked(settings.drift_corrected)
            self.tray_corrected.setChecked(settings.tray_corrected)
            self.strip_ends.setChecked(settings.strip_leader_trailer)
            self.reading_sign.setCurrentIndex(self.reading_sign.findData(self.window.config.squid_run.reading_sign))
        finally:
            self._loading_measurement = False

    def measurement_settings(self) -> MeasurementSettings:
        return MeasurementSettings(
            daqs_to_average=self.daqs.value(), drift_corrected=self.drift_corrected.isChecked(),
            tray_corrected=self.tray_corrected.isChecked(), strip_leader_trailer=self.strip_ends.isChecked(),
        )

    def _on_measurement_changed(self, *_args) -> None:
        if getattr(self, "_loading_measurement", False):
            return
        self.window.set_measurement_settings(self.measurement_settings())
        self._refresh_tray_scan()

    def _on_reading_sign_changed(self, *_args) -> None:
        if getattr(self, "_loading_measurement", False):
            return
        self.window.set_squid_reading_sign(int(self.reading_sign.currentData()))

    def scan_empty_tray(self) -> bool:
        tray = self.window.config.active_tray
        text = (f"Scan the {tray} with nothing on it?\n\nLabVIEW: \"Clean tray and then click GO\". AF-clean the "
                "tray first, put it on the track empty, then continue. The scan replaces this tray's previous scan.")
        if not self.window.config.hardware_enabled:
            answer = QMessageBox.question(self, "Scan the empty tray", text)
            return answer == QMessageBox.StandardButton.Yes and self.window.start_tray_scan()
        box = QMessageBox(QMessageBox.Icon.Question, "Scan the empty tray", text, parent=self)
        on_instrument = box.addButton("Scan on the instrument", QMessageBox.ButtonRole.AcceptRole)
        simulate = box.addButton("Simulate", QMessageBox.ButtonRole.ActionRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        if box.clickedButton() is on_instrument:
            # The motion list is confirmed once in the next dialog, at the instrument.
            return self.window.start_tray_scan(on_instrument=True)
        if box.clickedButton() is simulate:
            return self.window.start_tray_scan()
        return False

    def _refresh_tray_scan(self) -> None:
        busy = self.window.engine.active or self.window.motion.active
        for widget in (self.daqs, self.drift_corrected, self.tray_corrected, self.strip_ends, self.reading_sign,
                       self.tray_scan_button):
            widget.setEnabled(not busy)
        tray = self.window.config.active_tray
        scan = self.window.tray_scan()
        if scan is None:
            text = f"No empty-tray scan of the {tray} yet."
            chip_text, tone = "No tray scan", "warning" if self.tray_corrected.isChecked() else "neutral"
        else:
            when = scan.taken_at[:16].replace("T", " ")
            where = "simulated" if scan.source == "simulated" else "on the instrument"
            text = (f"Tray scan of the {tray}: {when} UTC, {where}, {_plural(len(scan.points), 'position')}"
                    f"{', drift corrected' if scan.drift_corrected else ''}.")
            if scan.source == "simulated" and self.window.config.hardware_enabled:
                text += " A simulated scan never corrects readings from the instrument."
            chip_text, tone = "Tray scanned", "accent"
        if self.tray_corrected.isChecked() and scan is None:
            text += " Tray corrected runs are refused until the tray is scanned."
        _set_text(self.tray_scan_note, text)
        set_chip(self.tray_scan_chip, chip_text, tone)

    def _build_cups_panel(self) -> WorkPanel:
        panel = WorkPanel("Tray holders (cups)")
        self.cups_panel = panel
        self.cups_chip = panel.add_header_widget(chip(""))

        self.measured_note = QLabel("")
        self.measured_note.setObjectName("statusLine")
        self.measured_note.setWordWrap(True)
        panel.body.addWidget(self.measured_note)

        self.cups_view = SegmentedControl([("cups", "Cups"), ("calibrate", "Calibrate")], "cups")
        self.cups_view.on_change(self.show_cups_view)
        view_row = QHBoxLayout()
        # Tray type: each physical tray has its own length and holder layout (Track setup page).
        self.tray_choice = QComboBox()
        self.tray_choice.setToolTip("The tray on the track. Runs, the cup positions and the twin use its values; "
                                    "add or edit tray types on the Track setup page.")
        self.tray_choice.currentIndexChanged.connect(self._on_tray_chosen)
        view_row.addWidget(self.tray_choice)
        view_row.addWidget(self.cups_view)
        view_row.addStretch(1)
        panel.body.addLayout(view_row)
        self.cups_stack = QStackedWidget()
        panel.body.addWidget(self.cups_stack, 1)

        # Cups view: where each holder is and what is in it.
        self.cups_table = QTableWidget(0, len(self.CUP_COLUMNS))
        self.cups_table.setHorizontalHeaderLabels(list(self.CUP_COLUMNS))
        configure_table(self.cups_table, row_height=22, selection_mode=QAbstractItemView.SelectionMode.NoSelection, stretch=False)
        header = self.cups_table.horizontalHeader()
        for col in range(3):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.cups_table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.cups_table.setMinimumHeight(90)
        self.cups_table.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        for col, tip in enumerate((
            "Holder (cup) number",
            "Holder centre from the tray reference point: Center offset + (n - 1) x Center separation",
            "Track position of the tray reference that puts this holder under the SQUID",
            "Sample in the holder for the next run",
        )):
            self.cups_table.horizontalHeaderItem(col).setToolTip(tip)
        self.cups_stack.addWidget(self.cups_table)

        # Calibrate view: the LabVIEW Discrete set-up fields and picture.
        editor = QWidget()
        editor_layout = QVBoxLayout(editor)
        editor_layout.setContentsMargins(0, 0, 0, 0)
        editor_layout.setSpacing(5)
        self.holder_diagram = HolderDiagram()
        editor_layout.addWidget(self.holder_diagram)
        fields = QGridLayout()
        fields.setHorizontalSpacing(8)
        fields.setVerticalSpacing(4)
        self.holder_offset = QDoubleSpinBox()
        self.holder_spacing = QDoubleSpinBox()
        for spin in (self.holder_offset, self.holder_spacing):
            spin.setDecimals(2)
            spin.setSingleStep(0.1)
            spin.setSuffix(" cm")
            spin.setAccelerated(True)
            spin.setRange(0.0, 200.0)
            spin.setKeyboardTracking(False)
            spin.valueChanged.connect(self._on_editor_changed)
        self.holder_spacing.setMinimum(0.1)
        self.holder_offset.setToolTip("LabVIEW Center Offset: from the tray reference point to the centre of holder 1, in cm")
        self.holder_spacing.setToolTip("LabVIEW Center Separation: from one holder centre to the next, in cm")
        self.holder_count = QSpinBox()
        self.holder_count.setRange(1, MAX_TRAY_HOLDERS)
        self.holder_count.setToolTip(f"Holders on the tray, at most {MAX_TRAY_HOLDERS} (LabVIEW Max # of Discrete Samples)")
        self.holder_count.valueChanged.connect(self._on_editor_changed)
        for row, (text, spin) in enumerate((
            ("Center offset (tray reference to holder 1 centre, cm)", self.holder_offset),
            ("Center separation (holder to holder, cm)", self.holder_spacing),
            (f"Holders on the tray (at most {MAX_TRAY_HOLDERS})", self.holder_count),
        )):
            label = QLabel(text)
            label.setObjectName("fieldLabel")
            label.setWordWrap(True)
            label.setBuddy(spin)
            label.setToolTip(spin.toolTip())
            spin.setFixedWidth(96)
            fields.addWidget(label, row, 0)
            fields.addWidget(spin, row, 1)
        fields.setColumnStretch(0, 1)
        editor_layout.addLayout(fields)
        self.cups_status = QLabel("")
        self.cups_status.setObjectName("statusLine")
        self.cups_status.setWordWrap(True)
        editor_layout.addWidget(self.cups_status)
        actions = QHBoxLayout()
        actions.setSpacing(6)
        self.calibrated_note = QLabel("")
        self.calibrated_note.setObjectName("mutedNote")
        self.calibrated_note.setWordWrap(True)
        self.revert_button = button("Revert", "tertiary", tooltip="Discard the unsaved holder settings")
        self.revert_button.setObjectName("compactButton")
        self.revert_button.clicked.connect(self._load_editor_from_geometry)
        self.save_cups_button = button("Save", "secondary", tooltip="Save the holder positions for runs and the twin")
        self.save_cups_button.setObjectName("compactButton")
        self.save_cups_button.clicked.connect(self.save_tray_geometry)
        actions.addWidget(self.calibrated_note, 1)
        actions.addWidget(self.revert_button)
        actions.addWidget(self.save_cups_button)
        editor_layout.addLayout(actions)
        editor_layout.addStretch(1)
        self.cups_stack.addWidget(editor)
        return panel

    def _load_tray_choice(self) -> None:
        config = getattr(self.window, "config", None)
        trays = getattr(config, "trays", ())
        names = [tray.name for tray in trays]
        if [self.tray_choice.itemText(i) for i in range(self.tray_choice.count())] != names:
            self.tray_choice.blockSignals(True)
            self.tray_choice.clear()
            self.tray_choice.addItems(names)
            self.tray_choice.blockSignals(False)
        active = getattr(config, "active_tray", "")
        if active in names and self.tray_choice.currentText() != active:
            self.tray_choice.blockSignals(True)
            self.tray_choice.setCurrentIndex(names.index(active))
            self.tray_choice.blockSignals(False)
        self.tray_choice.setEnabled(bool(names) and not self.window.engine.active)

    def _on_tray_chosen(self, index: int) -> None:
        name = self.tray_choice.itemText(index)
        select = getattr(self.window, "select_tray", None)
        if name and callable(select) and not select(name):
            self._load_tray_choice()
            return
        self._load_editor_from_geometry()

    def show_cups_view(self, key: str) -> None:
        """'cups' shows the holder table; 'calibrate' the Center offset / separation editor."""
        self.cups_view.set_value(key)
        self.cups_stack.setCurrentIndex(1 if key == "calibrate" else 0)

    # ------------------------------------------------------------ lifecycle

    def set_now_provider(self, provider: Callable[[], float]) -> None:
        self._now_provider = provider
        self.twin.set_now_provider(provider)
        self.refresh()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh()
        if not self._timer.isActive():
            self._timer.start()

    def hideEvent(self, event) -> None:
        if self._timer.isActive():
            self._timer.stop()
        super().hideEvent(event)

    def _on_tick(self) -> None:
        self.twin.update()
        now = self._now_provider()
        if self._last_label_at is None or abs(now - self._last_label_at) >= self.LABEL_PERIOD_S:
            self._refresh_instrument(now)

    # -------------------------------------------------------------- targets

    @property
    def selected_target(self) -> TrayTargetChoice | None:
        return self._selected

    def select_target(self, target: TrayTargetChoice | None) -> None:
        """Select a move target (clicking the twin does this). Nothing moves."""
        self._selected = target
        self.twin.set_selected_target(target)
        if target is None:
            set_chip(self.target_chip, "None selected")
            _set_text(self.target_note, "Click home, a cup or a station on the drawing to choose where to move.")
        else:
            set_chip(self.target_chip, target.label(), "accent")
            _set_text(self.target_note, target.describe())
        self._update_actions()

    def _hardware(self) -> bool:
        return bool(getattr(self.window.config, "hardware_enabled", False))

    def _motion_active(self) -> bool:
        motion = getattr(self.window, "motion", None)
        return bool(getattr(motion, "active", False))

    def _blocked_reason(self) -> str:
        if self.window.engine.active:
            return "A run is in progress."
        if self._motion_active():
            return "The track is moving; wait for it or press Stop."
        motor = self.window.pages.get("Motor test") if isinstance(getattr(self.window, "pages", None), dict) else None
        if motor is not None and getattr(motor, "busy", False):
            return "The Motor page is busy."
        return ""

    def move_to_target(self) -> bool:
        """Move to the selected target at the chosen speed, through the window."""
        target = self._selected
        if target is None or self._blocked_reason():
            return False
        mover = getattr(self.window, "move_tray_to", None)
        if not callable(mover):
            QMessageBox.information(self, "Move not available", "Moving the tray from Home is not available in this build.")
            return False
        speed = self.speed.value() or DEFAULT_SPEED
        result = bool(mover(backend_target(target), speed))
        self.refresh()
        return result

    def stop_motion(self) -> None:
        """Stop a homing or move started from Home (the window's motion engine)."""
        stopper = getattr(self.window, "stop_tray_motion", None)
        if callable(stopper):
            stopper()
        self.refresh()

    def home_track(self) -> bool:
        if self._blocked_reason():
            return False
        homer = getattr(self.window, "home_track", None)
        if not callable(homer):
            QMessageBox.information(self, "Homing not available", "Homing from Home is not available in this build.")
            return False
        result = bool(homer())
        self.refresh()
        return result

    # ----------------------------------------------------- cup calibration

    def _geometry(self) -> TrackGeometry:
        return self._store.snapshot(self._now_provider()).geometry

    def _load_editor_from_geometry(self) -> None:
        geometry = self._geometry()
        self._loading_editor = True
        try:
            self.holder_offset.setMaximum(geometry.full_tray_length_cm)
            self.holder_spacing.setMaximum(geometry.full_tray_length_cm)
            self.holder_offset.setValue(geometry.holder_offset_cm)
            self.holder_spacing.setValue(geometry.holder_spacing_cm)
            self.holder_count.setValue(geometry.holder_count)
        finally:
            self._loading_editor = False
        self._on_editor_changed()

    def _editor_values(self) -> tuple[float, float, int]:
        return (
            round(self.holder_offset.value(), 4), round(self.holder_spacing.value(), 4), self.holder_count.value(),
        )

    def _on_editor_changed(self, *_args) -> None:
        if self._loading_editor:
            return
        geometry = self._geometry()
        offset, spacing, count = self._editor_values()
        try:
            candidate = geometry.with_holders(offset, spacing, count)
        except ValueError as exc:
            self._candidate = None
            last = offset + (count - 1) * spacing
            if last > geometry.full_tray_length_cm:
                message = (
                    f"Cup {count} would sit {last:g} cm from the tray reference, beyond the "
                    f"{geometry.full_tray_length_cm:g} cm tray. Reduce the spacing, the offset or the number of cups."
                )
            else:
                message = str(exc)[:1].upper() + str(exc)[1:] + "."
            set_dynamic_property(self.cups_status, "level", "error")
            _set_text(self.cups_status, f"ERROR - {message}")
            self.twin.set_preview_geometry(None)
        else:
            self._candidate = candidate
            changed = self._is_unsaved()
            if changed:
                set_dynamic_property(self.cups_status, "level", "warning")
                _set_text(self.cups_status, "UNSAVED - The drawing shows the new cup positions. Save to use them in runs.")
                self.twin.set_preview_geometry(candidate)
            else:
                set_dynamic_property(self.cups_status, "level", "neutral")
                _set_text(self.cups_status, "Cup positions in use for runs and the twin.")
                self.twin.set_preview_geometry(None)
        self._show_measured_state()
        self._fill_cups_table()
        self._update_actions()

    def _measured(self) -> bool:
        geometry = self._geometry()
        calibrated = getattr(geometry, "holders_calibrated", None)
        if isinstance(calibrated, bool):
            return calibrated
        return set(geometry.HOLDERS) <= set(geometry.calibrated)

    def _show_measured_state(self) -> None:
        geometry = self._geometry()
        if getattr(geometry, "tray_kind", "discrete") == "continuous":
            set_dynamic_property(self.measured_note, "level", "warning")
            _set_text(self.measured_note, "The u-channel tray has no holders: choose a discrete tray for a cup run.")
            return
        source = geometry.source("holder_spacing_cm") if hasattr(geometry, "source") else ""
        if not self._measured() and source.startswith("site record"):
            set_dynamic_property(self.measured_note, "level", "warning")
            _set_text(
                self.measured_note,
                "From the IRM database records (every discrete run used 5, 25, ..., 145 cm): verify with a ruler "
                "from the tray reference point to each holder centre, then Save.",
            )
            return
        if self._measured():
            set_dynamic_property(self.measured_note, "level", "ready")
            _set_text(self.measured_note, "Measured values saved for this instrument.")
        else:
            set_dynamic_property(self.measured_note, "level", "warning")
            _set_text(
                self.measured_note,
                "Not measured yet: enter the values from the old Long Core setup (LONG CORE.SET UP) "
                "or measure the tray, then Save.",
            )

    def _is_unsaved(self) -> bool:
        geometry = self._geometry()
        offset, spacing, count = self._editor_values()
        return (
            abs(offset - geometry.holder_offset_cm) > 1e-6
            or abs(spacing - geometry.holder_spacing_cm) > 1e-6
            or count != geometry.holder_count
        )

    def save_tray_geometry(self) -> bool:
        candidate = self._candidate
        if candidate is None or self.window.engine.active or not (self._is_unsaved() or not self._measured()):
            return False
        setter = getattr(self.window, "set_tray_geometry", None)
        if not callable(setter):
            QMessageBox.information(self, "Cannot save cups", "Saving cup positions is not available in this build.")
            return False
        entered = candidate.with_holders(
            candidate.holder_offset_cm, candidate.holder_spacing_cm, candidate.holder_count, calibrated=True,
        )
        if hasattr(entered, "with_sources"):
            stamp = time.strftime("%Y-%m-%d %H:%M")
            entered = entered.with_sources(**{name: f"entered on the Home page {stamp}" for name in entered.HOLDERS})
        saved = setter(
            entered,
            message=(
                f"Tray holders saved: centre offset {candidate.holder_offset_cm:g} cm, separation "
                f"{candidate.holder_spacing_cm:g} cm, {candidate.holder_count} holders"
            ),
        )
        if saved is False:
            set_dynamic_property(self.cups_status, "level", "warning")
            _set_text(self.cups_status, "NOT SAVED - Wait for the track to stop, then Save again.")
            return False
        self.twin.set_preview_geometry(None)
        self._load_editor_from_geometry()
        return True

    def _fill_cups_table(self) -> None:
        geometry = self._candidate or self._geometry()
        offsets = holder_offsets_cm(geometry)
        contents = self._cup_contents()
        on_track = track_positions(self.window) if not self._is_unsaved() else {}
        table = self.cups_table
        table.setRowCount(len(offsets))
        for row, offset in enumerate(offsets):
            cup = row + 1
            sample = contents.get(cup, "")
            track = on_track.get(cup)
            cells = (
                mono_table_item(str(cup), align_right=True),
                mono_table_item(f"{offset:.2f}", align_right=True),
                mono_table_item(f"{track:.2f}" if track is not None else "—", align_right=True),
                table_item(sample or "empty"),
            )
            if not sample:
                cells[3].setForeground(table.palette().placeholderText())
            for col, item in enumerate(cells):
                table.setItem(row, col, item)
        set_chip(self.cups_chip, _plural(len(offsets), "cup"))

    def _cup_contents(self) -> dict[int, str]:
        snap = self._store.snapshot(self._now_provider())
        contents = {holder: sample for holder, sample in snap.tray_contents}
        if not contents:
            contents = {
                step.holder: step.sample.sample_id
                for step in self.window.queue_steps if step.holder is not None
            }
        return contents

    # -------------------------------------------------------------- refresh

    def _update_actions(self) -> None:
        blocked = self._blocked_reason()
        hardware = self._hardware()
        self.move_button.setText("Move..." if hardware else "Move")
        if hardware:
            self.move_button.setToolTip(
                "Opens the Motor page, which shows the move and asks you to confirm it before anything moves."
            )
            self.home_button.setToolTip("Opens the Motor page to confirm homing on the instrument.")
            self.home_button.setText("Home track...")
        else:
            self.move_button.setToolTip("Move the simulated tray to the selected target.")
            self.home_button.setToolTip("Find the home switch in the simulation; positions are measured from it.")
            self.home_button.setText("Home track")
        if blocked:
            self.move_button.setToolTip(blocked)
        self.move_button.setEnabled(self._selected is not None and not blocked)
        # On hardware the Motor page moves the track and has its own Stop.
        self.stop_button.setVisible(not hardware)
        self.stop_button.setEnabled(self._motion_active())
        self.home_button.setEnabled(not blocked)
        savable = self._candidate is not None and (self._is_unsaved() or not self._measured())
        self.save_cups_button.setEnabled(savable and not self.window.engine.active)
        self.revert_button.setEnabled(self._is_unsaved())
        for spin in (self.holder_offset, self.holder_spacing, self.holder_count):
            spin.setEnabled(not self.window.engine.active)

    def _refresh_instrument(self, now: float | None = None) -> None:
        now = self._now_provider() if now is None else now
        self._last_label_at = now
        snap = self._store.snapshot(now)
        track = snap.track if snap.track.last is not None else snap.simulated_track
        readout = track_readout(track, snap.geometry, now)
        if readout.position_cm is not None:
            set_chip(self.position_chip, f"Tray at {format_cm(readout.position_cm, readout.units_calibrated)}", "accent")
        else:
            set_chip(self.position_chip, "Tray position not read")

        # The homing time is never cleared, so it counts only while the track
        # still reports homed.
        homed_text = homed_time_text(homed_at(self.window, snap))
        sample = track.last
        is_homed = sample is not None and sample.homed
        if is_homed and homed_text:
            set_chip(self.homed_chip, f"Homed at {homed_text}", "success")
            _set_text(self.calibrated_note, f"Calibrated from home at {homed_text}.")
        elif is_homed:
            set_chip(self.homed_chip, "Homed", "success")
            _set_text(self.calibrated_note, "Calibrated from home.")
        elif homed_text:
            set_chip(self.homed_chip, "Not homed now", "warning")
            _set_text(self.calibrated_note, f"Last homed at {homed_text}; home again before trusting positions.")
        else:
            set_chip(self.homed_chip, "Not homed yet", "warning")
            _set_text(self.calibrated_note, "Not homed yet: track positions are estimates until the track is homed.")

        if self._hardware():
            status = "Hardware: Home and Move open the Motor page to confirm."
            level = "warning"
            set_chip(self.mode_chip, "Hardware probes enabled", "warning")
        else:
            status = "Simulation: nothing is sent to the instrument."
            level = "neutral"
            set_chip(self.mode_chip, "Simulation only")
        if not is_homed:
            status = f"{status} Home the track first."
        _set_text(self.setup_status, status)
        set_dynamic_property(self.setup_status, "level", level)

    def _start_problem(self) -> str:
        """The Queue page's reason a run cannot start (mixed treatments, too many cups...)."""
        queue = self.window.pages.get("Queue") if isinstance(getattr(self.window, "pages", None), dict) else None
        reason = getattr(queue, "start_block_reason", None)
        return reason() if callable(reason) else ""

    def _refresh_database(self) -> None:
        session = self.window.database_session
        text, tone = session.connection_chip_state()
        connected = session.connected
        if session.busy:
            status = "Working with the database..."
        elif connected and session.user:
            status = f"Signed in; {len(session.specimens)} specimens of {session.user}."
        elif connected:
            status = "Signed in. Choose a user on the Queue page."
        else:
            status = "Sign in with your own login to pick specimens and log results."
        self.database_row.show_state(status, text, tone)
        self.database_row.action.setText("Database page" if connected else "Sign in...")
        self.database_row.action.setEnabled(not session.busy and not self.window.engine.active)

    def _database_action(self) -> None:
        session = self.window.database_session
        if session.connected:
            self.window.show_page("Database")
        else:
            session.connect(credentials_prompt=ask_credentials(self))

    def refresh(self) -> None:
        engine = self.window.engine
        steps = self.window.queue_steps
        capacity = cup_capacity(self._geometry())
        on_tray = tray_count(steps)

        self._refresh_instrument()
        self._refresh_database()
        self._load_tray_choice()
        self._load_measurement()
        self._refresh_tray_scan()

        if steps:
            queue_status = f"{_plural(len(steps), 'row')}; {on_tray} on the tray for the next run."
            tone = "accent" if 1 <= on_tray <= capacity else "warning"
        else:
            queue_status = "Empty. Add specimens and put up to 8 on the tray."
            tone = "neutral"
        self.queue_row.show_state(queue_status, f"Tray {on_tray} of {capacity}", tone)

        state = engine.state
        if engine.active:
            run_status = "The run is paused." if state == "Paused" else "A run is in progress."
            run_tone = "warning" if state == "Paused" else "accent"
        elif on_tray and self._start_problem():
            run_status = self._start_problem()
            run_tone = "warning"
        elif on_tray:
            run_status = f"Ready: {_plural(on_tray, 'cup')}. The run homes first."
            run_tone = "neutral"
        else:
            run_status = "Nothing on the tray to run yet."
            run_tone = "neutral"
        self.run_row.show_state(run_status, state, run_tone)
        set_chip(self.run_chip, f"Run {state.lower()}", run_tone)
        self.run_row.action.setText("View run" if engine.active else "Open run")

        measured = len(self.window.results)
        results_status = (
            f"{_plural(measured, 'measurement')}. Review, then log to the database."
            if measured else "No measurements yet."
        )
        self.results_row.show_state(results_status, f"{measured}" if measured else "", "neutral")

        if not self._is_unsaved():
            self._load_editor_from_geometry()
        else:
            self._fill_cups_table()
        self.twin.set_planned_contents({
            step.holder: step.sample.sample_id for step in steps if step.holder is not None
        })
        self._update_actions()
        self.twin.update()


__all__ = ["HomePage"]
