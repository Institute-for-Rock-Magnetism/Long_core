"""Motor page: drive the SMC25 sample handler on its own, like LabVIEW.

The everyday view speaks in centimetres, stations and three speeds: jog the
tray toward or away from home, go to a station or a position, find home, run
to a limit. Every command LabVIEW's 2G Sample Handler Driver.vi and Track
Utilities.vi could send stays available under Expert, in controller units.

Safety is unchanged from the motor test bench: motion needs an open session,
a fresh status read and the operator's "at the instrument" tick; every frame
that is not a read is listed in the confirmation (under Show Details) and
authorized for its exact bytes; Stop (Q) and Abort (.) never wait.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import TYPE_CHECKING, Callable

from PySide6.QtCore import QPointF, QRectF, Qt, QThread, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDoubleSpinBox, QFrame, QGridLayout, QHBoxLayout,
    QHeaderView, QInputDialog, QLabel, QLineEdit, QListWidget, QMessageBox, QPlainTextEdit,
    QScrollArea, QSizePolicy, QSpinBox, QStackedWidget, QTableWidget, QTableWidgetItem, QTabWidget,
    QVBoxLayout, QWidget,
)

from ..domain.track_setup import (
    LABVIEW_LAST_PROFILE, SETUP_FIELD, STATION_LABELS, LimitCalibration, ScaleRun, average_scale, changed_bits, entered,
    inches, switch_bits,
)
from ..domain.twin import Provenance, cm_to_steps, steps_to_cm
from ..infrastructure.config import TRACK_PORT, Subsystem
from ..infrastructure.protocols import Smc25PollCode
from ..infrastructure.serial_transport import MotionAuthorization, PySerialTransport, hardware_access_enabled
from ..infrastructure.simulated_smc25 import SimulatedSmc25
from ..services.motor_test import MotorSettings, MotorTestController, MotorTestStatus, SLEW_MAX_SPEED
from .theme import active_palette, style_token
from .widgets import PageHeader, SegmentedControl, WorkPanel, button, chip, configure_table, set_chip

if TYPE_CHECKING:
    from .main_window import MainWindow

SOURCE = "motor test"
TOWARD_HOME = "-"
AWAY_FROM_HOME = "+"


@dataclass(frozen=True)
class SpeedPreset:
    key: str
    label: str
    accel: int
    decel: int
    base: int
    max_speed: int
    note: str


# Ramps from the recovered LabVIEW VIs: Find Home Switch.vi uses A10 D10, Track
# Utilities Go M6000, Go To Home M5000; "Slow" is the gentle first-test profile.
SPEEDS = (
    SpeedPreset("slow", "Slow", 50, 50, 100, 500, "500 steps/s with long ramps; for first tests"),
    SpeedPreset("normal", "Normal", 10, 10, 100, 2000, "2000 steps/s; the fastest speed allowed for limit runs"),
    SpeedPreset("fast", "Fast", 10, 10, 100, 6000, "6000 steps/s, as LabVIEW's Track Utilities Go"),
)
JOG_DISTANCES = (("0.1", "1 mm"), ("1", "1 cm"), ("5", "5 cm"), ("10", "10 cm"), ("custom", "Other"))

POLL_WORDS = {
    Smc25PollCode.NORMAL: ("Idle", "neutral"),
    Smc25PollCode.MOVE_COMPLETE: ("Move complete", "success"),
    Smc25PollCode.WAIT_COMPLETE: ("Idle", "neutral"),
    Smc25PollCode.PROGRAM_COMPLETE: ("Idle", "neutral"),
    Smc25PollCode.HARD_LIMIT: ("At a limit switch", "warning"),
    Smc25PollCode.INDEXING: ("Moving", "accent"),
    Smc25PollCode.ILLEGAL_COMMAND: ("Controller refused a command", "danger"),
    Smc25PollCode.OUT_OF_RANGE: ("Value out of range", "danger"),
    Smc25PollCode.INVALID_WHILE_MOVING: ("Busy moving", "warning"),
    Smc25PollCode.PROGRAM_ONLY: ("Program-only command", "danger"),
}


class _Worker(QThread):
    result = Signal(str, bool, object)

    def __init__(self, operation: Callable[[], tuple[str, object]], parent: QWidget):
        super().__init__(parent)
        self.operation = operation

    def run(self):
        try:
            message, status = self.operation()
            self.result.emit(message, True, status)
        except Exception as exc:
            self.result.emit(str(exc), False, None)


def _spin(low, high, value, step=1, suffix=""):
    field = QSpinBox()
    field.setRange(low, high)
    field.setValue(value)
    field.setSingleStep(step)
    if suffix:
        field.setSuffix(suffix)
    return field


def _field(label: str, widget: QWidget) -> QWidget:
    box = QWidget()
    layout = QVBoxLayout(box)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(3)
    caption = QLabel(label)
    caption.setObjectName("fieldLabel")
    layout.addWidget(caption)
    layout.addWidget(widget)
    return box


def _note(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("mutedNote")
    label.setWordWrap(True)
    return label


class TrackBar(QWidget):
    """The track from home to the far end, with stations and the tray position."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(64)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.geometry_model = None
        self.position_cm: float | None = None
        self.moving = False

    def set_state(self, geometry, position_cm: float | None, moving: bool = False) -> None:
        self.geometry_model, self.position_cm, self.moving = geometry, position_cm, moving
        self._update_tooltip()
        self.update()

    def _update_tooltip(self) -> None:
        geometry = self.geometry_model
        if geometry is None:
            return
        lines = [f"{station.name}: {station.position_cm:.1f} cm" + ("" if station.calibrated else " (not calibrated)")
                 for station in geometry.stations]
        lines.insert(0, "The marker is the tray reference point: LabVIEW measures every position from it.")
        self.setToolTip("\n".join(lines))

    def paintEvent(self, event) -> None:
        geometry = self.geometry_model
        if geometry is None:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = active_palette()
        length = geometry.track_length_cm
        left, right = 14.0, self.width() - 14.0
        y = 22.0

        def x_of(cm: float) -> float:
            return left + (right - left) * max(0.0, min(length, cm)) / length

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(pal.rail_live_mid))
        painter.drawRoundedRect(QRectF(left, y - 4, right - left, 8), 4, 4)
        painter.setPen(QPen(QColor(pal.ruler_minor), 1))
        font = painter.font(); font.setPixelSize(10); painter.setFont(font)
        for cm in range(0, int(length) + 1, 10):
            x = x_of(cm)
            painter.drawLine(QPointF(x, y + 7), QPointF(x, y + 11))
        painter.setPen(QColor(pal.muted))
        home_left = getattr(geometry, "home_side", "left") == "left"
        middle = int(length // 2 // 10 * 10)
        width = right - left
        painter.drawText(QRectF(left - 6, y + 12, 140, 14),
                         Qt.AlignmentFlag.AlignLeft, "Home, 0 cm" if home_left else "0 cm")
        painter.drawText(QRectF(x_of(middle) - 30, y + 12, 60, 14), Qt.AlignmentFlag.AlignCenter, f"{middle} cm")
        painter.drawText(QRectF(right - 140 + 6, y + 12, 140, 14), Qt.AlignmentFlag.AlignRight,
                         f"{length:g} cm" if home_left else f"Home, {length:g} cm")
        del width
        for station in geometry.stations:
            x = x_of(station.position_cm)
            color = QColor(pal.teal if station.calibrated else pal.faint)
            painter.setPen(QPen(color, 2))
            painter.drawLine(QPointF(x, y - 9), QPointF(x, y - 5))
        if self.position_cm is not None:
            x = x_of(self.position_cm)
            accent = QColor(style_token("accent"))
            painter.setPen(QPen(QColor(style_token("surface_solid")), 2))
            painter.setBrush(accent)
            painter.drawEllipse(QPointF(x, y), 7, 7)
            path = QPainterPath(QPointF(x - 5, y - 15)); path.lineTo(x + 5, y - 15); path.lineTo(x, y - 9); path.closeSubpath()
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawPath(path)


@dataclass
class _Calibration:
    """Readings of one guided calibration: (VP, VI) at each switch, ruler runs."""

    baseline_vi: int | None = None
    scale_runs: list = field(default_factory=list)
    scale_start: int | None = None
    scale_move: tuple[int, int] | None = None
    home: tuple[int, int] | None = None
    near: tuple[int, int] | None = None
    far: tuple[int, int] | None = None


class MotorTestPage(QWidget):
    """Supervised controls for the sample-handler motor."""

    def __init__(self, window: "MainWindow") -> None:
        super().__init__()
        self.window = window
        self.motor: MotorTestController | None = None
        self._session: tuple[Provenance, object] | None = None
        self._workers: dict[str, _Worker] = {}
        self._status: MotorTestStatus | None = None
        self._capture_ok = True
        self._cal = _Calibration()
        self._cal_pending: str | None = None
        limits = window.config.motor_test

        outer = QVBoxLayout(self); outer.setContentsMargins(0, 0, 0, 0); outer.setSpacing(10)
        self.header = PageHeader(
            "Sample handler motor",
            "Move the sample tray for checks and calibration. Every move asks first; Stop is always live.",
        )
        self.connect_button = button("Connect", "primary"); self.connect_button.clicked.connect(self.connect_motor)
        self.refresh_button = button("Refresh", "secondary", tooltip="Read position and status again")
        self.refresh_button.clicked.connect(self.refresh_status)
        self.disconnect_button = button("Disconnect"); self.disconnect_button.clicked.connect(self.disconnect_motor)
        setup = button("Track setup", "tertiary", tooltip="All LabVIEW Set Up values for the sample handler")
        setup.clicked.connect(lambda: self.window.show_page("Track setup"))
        for control in (setup, self.refresh_button, self.disconnect_button, self.connect_button):
            self.header.add_action(control)
        self.connection_chip = self.header.add_chip(chip("Not connected"))
        self.motion_chip = self.header.add_chip(chip("Status not read"))
        self.reference_chip = self.header.add_chip(chip("Not homed", "warning"))
        self.scale_chip = self.header.add_chip(chip())
        outer.addWidget(self.header)

        scroll = QScrollArea(); scroll.setWidgetResizable(True); scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QWidget(); body.setObjectName("motorTestBody")
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)
        root = QVBoxLayout(body); root.setContentsMargins(0, 0, 6, 0); root.setSpacing(10)

        # -- position and safety ------------------------------------------
        top = QHBoxLayout(); top.setSpacing(10)
        position = WorkPanel("Position")
        hero = QHBoxLayout(); hero.setSpacing(6)
        self.position_value = QLabel("Not read"); self.position_value.setObjectName("heroValue")
        self.position_unit = QLabel(""); self.position_unit.setObjectName("heroUnit")
        self.position_detail = QLabel(""); self.position_detail.setObjectName("mutedNote")
        hero.addWidget(self.position_value, 0, Qt.AlignmentFlag.AlignBottom)
        hero.addWidget(self.position_unit, 0, Qt.AlignmentFlag.AlignBottom)
        hero.addStretch()
        hero.addWidget(self.position_detail, 0, Qt.AlignmentFlag.AlignBottom)
        position.body.addLayout(hero)
        self.track_bar = TrackBar()
        position.body.addWidget(self.track_bar)
        self.result_label = QLabel("Connect to begin. Nothing is sent until you press Connect.")
        self.result_label.setWordWrap(True)
        self.result_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        position.body.addWidget(self.result_label)
        top.addWidget(position, 3)

        safety = WorkPanel("Safety")
        self.stop_button = button("Stop", "stop")
        self.stop_button.setToolTip("Ramped stop (Q). Sent at once, even during a move.")
        self.stop_button.clicked.connect(lambda: self.stop("STOP"))
        self.abort_button = button("Abort immediately", "dangerOutline")
        self.abort_button.setToolTip("Immediate abort (.), like LabVIEW's stop button. Sent at once.")
        self.abort_button.clicked.connect(lambda: self.stop("ABORT"))
        self.ready = QCheckBox("Ready to move")
        self.ready.setToolTip("Motion controls stay locked until this is ticked.")
        self.ready.toggled.connect(self.refresh)
        ready_note = _note("Tick when you are at the instrument and the track is clear.")
        safety.body.addWidget(self.stop_button)
        safety.body.addWidget(self.abort_button)
        safety.body.addWidget(self.ready)
        safety.body.addWidget(ready_note)
        safety.body.addStretch()
        safety.setMinimumWidth(230)
        safety.setMaximumWidth(320)
        top.addWidget(safety, 1)
        root.addLayout(top)

        # -- motion controls (locked until ready) ---------------------------
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(False)
        self.tabs.addTab(self._move_tab(), "Move")
        self.tabs.addTab(self._home_tab(), "Home and limits")
        self.tabs.addTab(self._calibrate_tab(), "Calibrate track")
        self.tabs.addTab(self._stations_tab(), "Stations")
        self.tabs.addTab(self._expert_tab(limits), "Expert")
        self.tabs.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        self.lock_note = _note("")
        root.addWidget(self.lock_note)
        root.addWidget(self.tabs)

        # -- activity, serial traffic and registers (always readable) --------
        records = WorkPanel("Activity")
        self.records_view = SegmentedControl(
            [("activity", "Activity"), ("traffic", "Serial traffic"), ("registers", "Controller registers")],
        )
        records.add_header_widget(self.records_view)
        self.records = QStackedWidget()
        self.activity = QListWidget(); self.activity.setMinimumHeight(110)
        self.log = QPlainTextEdit(); self.log.setReadOnly(True); self.log.setProperty("console", True)
        self.log.setPlaceholderText("Every frame sent and every reply appears here; captures are saved under probes/ in the workspace.")
        self.records.addWidget(self.activity)
        self.records.addWidget(self.log)
        self.records.addWidget(self._registers_panel())
        self.records_view.on_change(lambda key: self.records.setCurrentIndex(
            {"activity": 0, "traffic": 1, "registers": 2}[key]))
        records.body.addWidget(self.records)
        self.records.setMinimumHeight(150)
        root.addWidget(records, 1)
        self.refresh()

    # ------------------------------------------------------------------ tabs

    def _move_tab(self) -> QWidget:
        tab = QWidget(); layout = QVBoxLayout(tab); layout.setContentsMargins(12, 12, 12, 12); layout.setSpacing(12)

        speed_row = QHBoxLayout(); speed_row.setSpacing(10)
        self.speed_choice = SegmentedControl([(s.key, s.label) for s in SPEEDS], "normal")
        self.speed_choice.on_change(lambda _key: self._update_speed_note())
        self.speed_note = _note("")
        speed_row.addWidget(_field("Speed", self.speed_choice))
        speed_row.addWidget(self.speed_note, 1, Qt.AlignmentFlag.AlignBottom)
        layout.addLayout(speed_row)

        jog_row = QHBoxLayout(); jog_row.setSpacing(10)
        self.jog_distance = SegmentedControl(list(JOG_DISTANCES), "1")
        self.jog_custom = QDoubleSpinBox(); self.jog_custom.setRange(0.1, 170.0); self.jog_custom.setDecimals(1)
        self.jog_custom.setValue(2.0); self.jog_custom.setSuffix(" cm")
        self.jog_distance.on_change(lambda key: self.jog_custom.setEnabled(key == "custom"))
        self.jog_custom.setEnabled(False)
        toward = button("Toward home", tooltip="Moves in the - direction, toward the home switch")
        away = button("Away from home", "primary", tooltip="Moves in the + direction, away from the home switch")
        toward.clicked.connect(lambda: self.jog_move(TOWARD_HOME))
        away.clicked.connect(lambda: self.jog_move(AWAY_FROM_HOME))
        jog_row.addWidget(_field("Jog distance", self.jog_distance))
        jog_row.addWidget(_field(" ", self.jog_custom))
        jog_row.addStretch()
        jog_row.addWidget(toward, 0, Qt.AlignmentFlag.AlignBottom)
        jog_row.addWidget(away, 0, Qt.AlignmentFlag.AlignBottom)
        layout.addLayout(jog_row)

        goto_row = QHBoxLayout(); goto_row.setSpacing(10)
        self.station_choice = QComboBox(); self.station_choice.setMinimumWidth(200)
        go_station = button("Go to station"); go_station.clicked.connect(self.go_to_chosen_station)
        self.goto_cm = QDoubleSpinBox(); self.goto_cm.setDecimals(1); self.goto_cm.setSuffix(" cm")
        self.goto_cm.setRange(*self.window.config.track_geometry.travel_cm)
        go_position = button("Go to position"); go_position.clicked.connect(self.go_to_position)
        goto_row.addWidget(_field("Station", self.station_choice))
        goto_row.addWidget(go_station, 0, Qt.AlignmentFlag.AlignBottom)
        goto_row.addSpacing(16)
        goto_row.addWidget(_field("Position", self.goto_cm))
        goto_row.addWidget(go_position, 0, Qt.AlignmentFlag.AlignBottom)
        goto_row.addStretch()
        layout.addLayout(goto_row)
        layout.addStretch()
        self._update_speed_note()
        return tab

    def _home_tab(self) -> QWidget:
        tab = QWidget(); layout = QVBoxLayout(tab); layout.setContentsMargins(12, 12, 12, 12); layout.setSpacing(12)
        home_row = QHBoxLayout()
        find_home = button("Find home", "primary"); find_home.clicked.connect(self.home)
        home_row.addWidget(find_home)
        home_row.addWidget(_note(
            "Travels slowly toward the home switch (Find Home Switch profile) and sets position 0 there. "
            "Do this first in every session: station and position moves use it."
        ), 1)
        layout.addLayout(home_row)
        limit_row = QHBoxLayout()
        near = button("Run to home-end limit"); near.clicked.connect(lambda: self.slew("-"))
        far = button("Run to far-end limit"); far.clicked.connect(lambda: self.slew("+"))
        limit_row.addWidget(near); limit_row.addWidget(far)
        limit_row.addWidget(_note(
            f"Runs until a hard limit switch stops the motor, as LabVIEW's limit-switch buttons. At most "
            f"{SLEW_MAX_SPEED} steps/s; refresh status afterwards. The home reference is cleared."
        ), 1)
        layout.addLayout(limit_row)
        layout.addStretch()
        return tab

    def _calibrate_tab(self) -> QWidget:
        """Guided track calibration: LabVIEW's Set Up values from switch readings, one confirmed move at a time."""
        tab = QWidget(); layout = QVBoxLayout(tab); layout.setContentsMargins(12, 12, 12, 12); layout.setSpacing(10)
        layout.addWidget(_note(
            "Measures LabVIEW's Scale (steps/cm), Track Length (\"the distance between limit switches\") and Home "
            "Offset (\"the distance between the limit and home switch\"). Press the steps in order; each move asks "
            "first and nothing runs on its own. Stop and Abort stay live. Positions are those of the tray reference "
            "point: the home-end edge of the tray, from which LabVIEW measures every station and holder."
        ))
        grid = QGridLayout(); grid.setHorizontalSpacing(10); grid.setVerticalSpacing(8)
        row = 0

        def step(title: str, *widgets: QWidget, result: QLabel | None = None) -> None:
            nonlocal row
            caption = QLabel(title); caption.setObjectName("fieldLabel"); caption.setWordWrap(True)
            grid.addWidget(caption, row, 0)
            box = QHBoxLayout(); box.setSpacing(6)
            for widget in widgets:
                box.addWidget(widget)
            box.addStretch()
            grid.addLayout(box, row, 1)
            if result is not None:
                result.setObjectName("mutedNote"); result.setWordWrap(True)
                grid.addWidget(result, row + 1, 1)
                row += 1
            row += 1

        read_inputs = button("Read inputs here", tooltip="Read-only: VP and the VI input word. Nothing moves.")
        read_inputs.clicked.connect(lambda: self._cal_action("baseline", self.refresh_status))
        self.cal_baseline = QLabel("")
        step("1. With the tray away from every switch, read the input bits (VI)", read_inputs, result=self.cal_baseline)

        limits = self.window.config.motor_test
        self.cal_scale_steps = _spin(max(1000, limits.min_relative_steps), limits.max_relative_steps,
                                     min(10_000, limits.max_relative_steps), 1000, " steps")
        away = button("Move away from home"); away.clicked.connect(lambda: self.cal_scale_move(AWAY_FROM_HOME))
        toward = button("Move toward home"); toward.clicked.connect(lambda: self.cal_scale_move(TOWARD_HOME))
        self.cal_ruler_cm = QDoubleSpinBox(); self.cal_ruler_cm.setRange(0.0, 1000.0); self.cal_ruler_cm.setDecimals(2)
        self.cal_ruler_cm.setSuffix(" cm")
        record = button("Record ruler reading"); record.clicked.connect(self.cal_record_ruler)
        self.cal_scale = QLabel("")
        step("2. Scale: move a known number of steps, read the travel off a ruler fixed beside the track; "
             "do it in both directions", self.cal_scale_steps, away, toward, self.cal_ruler_cm, record,
             result=self.cal_scale)

        find_home = button("Find home (H1)", "primary"); find_home.clicked.connect(lambda: self._cal_action("home", self.home))
        self.cal_home = QLabel("")
        step("3. Find home: the controller counts from 0 at the home switch", find_home, result=self.cal_home)
        near = button("Run to home-end limit"); near.clicked.connect(lambda: self._cal_action("near", lambda: self.slew(TOWARD_HOME)))
        self.cal_near = QLabel("")
        step("4. Run to the home-end limit switch", near, result=self.cal_near)
        far = button("Run to far-end limit"); far.clicked.connect(lambda: self._cal_action("far", lambda: self.slew(AWAY_FROM_HOME)))
        self.cal_far = QLabel("")
        step("5. Run to the far-end limit switch", far, result=self.cal_far)
        grid.setColumnStretch(1, 1)
        layout.addLayout(grid)
        layout.addWidget(_note(
            "For the most precise limit reading do as LabVIEW's Find LS.vi: after the run, jog 1 cm back, set Slow "
            "speed and run to the same limit again; the latest reading is kept. Then Find home again before "
            "teaching stations on the Stations tab."
        ))
        self.cal_result = QLabel("")
        self.cal_result.setWordWrap(True)
        self.cal_result.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.cal_result)
        actions = QHBoxLayout()
        self.cal_save = button("Save to Translation Data", "primary")
        self.cal_save.clicked.connect(self.save_calibration)
        clear = button("Clear readings"); clear.clicked.connect(self.clear_calibration)
        actions.addWidget(self.cal_save); actions.addWidget(clear); actions.addStretch()
        layout.addLayout(actions)
        layout.addStretch()
        self._update_calibration()
        return tab

    # -- calibration steps (every move goes through _confirm) -------------

    def _cal_action(self, name: str, action: Callable[[], None]) -> None:
        """Run one step's existing operator-confirmed action and record its status read when it succeeds."""
        if self.motor is None or self.busy:
            return
        self._cal_pending = name
        action()
        if not self.busy:
            # Declined or refused: nothing was started, so nothing is recorded.
            self._cal_pending = None

    def _record_calibration(self, full: MotorTestStatus) -> None:
        name, self._cal_pending = self._cal_pending, None
        if name is None:
            return
        reading = (full.status.position, full.status.inputs)
        if name == "baseline":
            self._cal.baseline_vi = full.status.inputs
        elif name == "scale":
            self._cal.scale_move = (self._cal.scale_start, full.status.position)
        elif name == "home":
            if self.motor is None or not self.motor.homed:
                return
            self._cal.home = reading
        else:
            setattr(self._cal, name, reading)
        self._update_calibration()

    def cal_scale_move(self, direction: str) -> None:
        if self._status is None or self.motor is None:
            return
        steps = self.cal_scale_steps.value() // 10 * 10
        preset = self._speed()
        try:
            settings, speed_commands = self._speed_commands(preset)
            commands = speed_commands + self.motor.relative_commands(steps, direction)
        except ValueError as exc:
            return self._fail(str(exc))
        motor = self.motor
        start = self._status.status.position
        words = "toward home" if direction == TOWARD_HOME else "away from home"

        def run(auth):
            if settings is not None:
                motor.apply_settings(settings, authorization=auth)
            result = motor.move_relative(steps, direction, authorization=auth)
            return (f"Moved {result.position - start:+d} steps {words} (VP {start:+d} to {result.position:+d}). "
                    "Read the ruler and record it.")

        self._cal.scale_start = start
        self._cal_pending = "scale"
        self._confirm(
            f"Scale move {words}", commands,
            f"Move {steps} steps {words} at {preset.label.lower()} speed from VP {start:+d}, for a ruler reading.", run,
        )
        if not self.busy:
            self._cal_pending = None

    def cal_record_ruler(self) -> None:
        move = self._cal.scale_move
        if move is None:
            return self._fail("Make a scale move first, then enter the travel read off the ruler.")
        try:
            run = ScaleRun(move[0], move[1], self.cal_ruler_cm.value())
        except ValueError as exc:
            return self._fail(str(exc))
        self._cal.scale_runs.append(run)
        self._cal.scale_move = None
        self.cal_ruler_cm.setValue(0.0)
        self._update_calibration()

    def clear_calibration(self) -> None:
        self._cal = _Calibration()
        self._cal_pending = None
        self._update_calibration()

    def _calibration_scale(self) -> tuple[float | None, str]:
        geometry = self.window.config.track_geometry
        if self._cal.scale_runs:
            scale, both = average_scale(self._cal.scale_runs)
            runs = len(self._cal.scale_runs)
            return scale, f"ruler, {runs} move{'s' if runs > 1 else ''}" + ("" if both else ", one direction only")
        if "steps_per_cm" in geometry.calibrated:
            return geometry.steps_per_cm, "Scale already saved"
        return None, ""

    def _calibration_result(self) -> LimitCalibration | None:
        scale, _ = self._calibration_scale()
        cal = self._cal
        if scale is None or cal.near is None or cal.far is None:
            return None
        home = cal.home[0] if cal.home is not None else 0
        return LimitCalibration(scale, cal.near[0], cal.far[0], home)

    def _bits_text(self, reading: tuple[int, int] | None) -> str:
        if reading is None:
            return "not read yet"
        vp, vi = reading
        text = f"VP {vp:+d}, VI {vi:08b}"
        if self._cal.baseline_vi is not None:
            bits = changed_bits(self._cal.baseline_vi, vi)
            text += "; changed bit " + ", ".join(map(str, bits)) if bits else "; no input bit changed"
        return text

    def _update_calibration(self) -> None:
        if not hasattr(self, "cal_result"):
            return
        cal = self._cal
        self.cal_baseline.setText(
            "not read yet" if cal.baseline_vi is None else f"VI {cal.baseline_vi:08b} away from the switches")
        lines = [f"VP {run.vp_start:+d} to {run.vp_end:+d} ({run.steps:+d} steps) over {run.measured_cm:g} cm "
                 f"= {run.scale:.3f} steps/cm" for run in cal.scale_runs]
        scale, how = self._calibration_scale()
        if cal.scale_move is not None:
            lines.append(f"Moved VP {cal.scale_move[0]:+d} to {cal.scale_move[1]:+d}: enter the ruler travel and record it.")
        if cal.scale_runs:
            lines.append(f"Scale {scale:.3f} steps/cm ({how}).")
        elif scale is not None:
            lines.append(f"No ruler readings; the saved Scale {scale:g} steps/cm will be used.")
        self.cal_scale.setText("\n".join(lines) or "No ruler readings yet.")
        self.cal_home.setText(self._bits_text(cal.home))
        self.cal_near.setText(self._bits_text(cal.near))
        self.cal_far.setText(self._bits_text(cal.far))
        try:
            result = self._calibration_result()
        except ValueError as exc:
            result = None
            self.cal_result.setText(f"Cannot compute: {exc}")
        else:
            if result is None:
                missing = [name for name, value in (("Scale", scale), ("home-end limit", cal.near),
                                                    ("far-end limit", cal.far)) if value is None]
                self.cal_result.setText("Still needed: " + ", ".join(missing) + ".")
            else:
                geometry = self.window.config.track_geometry
                text = [
                    f"Track Length {result.track_length_cm:.2f} cm = |VP far {cal.far[0]:+d} - VP near {cal.near[0]:+d}| / "
                    f"Scale {result.scale:.3f}",
                    f"Home Offset {result.home_offset_cm:.2f} cm = |VP home {cal.home[0] if cal.home else 0:+d} - "
                    f"VP near {cal.near[0]:+d}| / Scale",
                    f"VP {'grows' if result.vp_away_sign > 0 else 'falls'} away from home: Pos/Neg = {result.vp_sign}"
                    + ("" if result.vp_sign == geometry.vp_sign else f" (the config said {geometry.vp_sign})"),
                ]
                if cal.home is None:
                    text.append("Home not found in this calibration: VP 0 is taken as the home switch.")
                if result.home_offset_cm > result.track_length_cm / 2:
                    text.append("Check: home is nearer the far-end limit than the home-end one. Were the runs in the "
                                "right directions?")
                if geometry.home_switch_kind == "limit":
                    text.append("Home Switch Type is a limit switch: LabVIEW asks for Home Offset 2 cm in that case.")
                bits = switch_bits(cal.baseline_vi, cal.home[1] if cal.home else None,
                                   cal.near[1] if cal.near else None, cal.far[1] if cal.far else None)
                if bits:
                    text.append("Input bits: " + ", ".join(f"{name.replace('_', ' ')} {bit}" for name, bit in bits.items()))
                elif cal.baseline_vi is None:
                    text.append("Input bits: read the inputs away from the switches (step 1) to map them.")
                else:
                    text.append("Input bits: no unambiguous change; they stay unmapped.")
                self.cal_result.setText("\n".join(text))
        self.cal_save.setEnabled(self._calibration_safe_result() is not None)

    def _calibration_safe_result(self) -> LimitCalibration | None:
        try:
            return self._calibration_result()
        except ValueError:
            return None

    def save_calibration(self) -> bool:
        result = self._calibration_safe_result()
        if result is None:
            self._fail("Finish the calibration steps first.")
            return False
        geometry = self.window.config.track_geometry
        simulated = not self._is_live_session()
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
        source = f"{'simulated SMC25 rehearsal' if simulated else 'Motor page calibration'} {stamp}"
        text = (f"Save Track Length {result.track_length_cm:.2f} cm, Home Offset {result.home_offset_cm:.2f} cm, "
                f"Scale {result.scale:.3f} steps/cm and Pos/Neg {result.vp_sign} to the Translation Data? "
                "Nothing is sent to the motor.")
        if simulated:
            text += ("\n\nThese readings come from the simulated motor. They are saved for simulation and marked "
                     "\"measured on the simulated motor\", so the instrument still asks for real measurements.")
        if not self._ask("Save track calibration", text, ""):
            return False
        try:
            updated = result.apply(geometry, source)
        except ValueError as exc:
            self._fail(str(exc))
            return False
        scale, how = self._calibration_scale()
        if self._cal.scale_runs:
            updated = updated.with_sources(steps_per_cm=f"{source}: {how}")
        else:
            updated = updated.with_sources(steps_per_cm=geometry.source("steps_per_cm") or source)
        cal = self._cal
        bits = switch_bits(cal.baseline_vi, cal.home[1] if cal.home else None,
                           cal.near[1] if cal.near else None, cal.far[1] if cal.far else None)
        if bits:
            updated = replace(updated, calibrated=updated.calibrated | set(bits), **bits)
            updated = updated.with_sources(**{name: f"{source}: VI bit change" for name in bits})
        message = (f"Motor: track calibrated ({source}): Track Length {updated.track_length_cm:g} cm, "
                   f"Home Offset {updated.home_offset_cm:g} cm, Scale {updated.steps_per_cm:.3f} steps/cm")
        if not self.window.set_tray_geometry(updated, message):
            self._fail("Not saved: wait for the track to stop.")
            return False
        self.result_label.setText(message)
        return True

    def _stations_tab(self) -> QWidget:
        tab = QWidget(); layout = QVBoxLayout(tab); layout.setContentsMargins(12, 12, 12, 12); layout.setSpacing(8)
        scale_row = QHBoxLayout()
        self.scale = QDoubleSpinBox(); self.scale.setRange(0.001, 1_000_000); self.scale.setDecimals(3)
        self.scale.setSuffix(" steps/cm")
        set_scale = button("Save scale"); set_scale.clicked.connect(self.save_scale)
        self.scale_flag = QLabel(); self.scale_flag.setObjectName("mutedNote")
        scale_row.addWidget(_field("Scale", self.scale))
        scale_row.addWidget(set_scale, 0, Qt.AlignmentFlag.AlignBottom)
        scale_row.addWidget(self.scale_flag, 1, Qt.AlignmentFlag.AlignBottom)
        layout.addLayout(scale_row)
        layout.addWidget(_note(
            "As LabVIEW's Track Utilities: move the tray (Move tab) until its reference point, the home-end edge "
            "of the tray, sits at the station (the SQUID first: where the sensor reading of a point source is "
            "largest), then press Set ... here. Find home first in this session so positions count from home. "
            "Nothing is sent to the motor; the current VP is stored."
        ))
        self.stations = QTableWidget(0, 5)
        self.stations.setHorizontalHeaderLabels(["Station (LabVIEW)", "IN", "cm", "steps", "Status"])
        configure_table(self.stations, row_height=30)
        self.stations.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.stations.setMinimumHeight(150)
        layout.addWidget(self.stations, 1)
        row = QHBoxLayout()
        self.station_wait = QCheckBox("Wait in the controller (GF)")
        self.station_wait.setToolTip("Expert: GF holds status replies until the move ends.")
        go = button("Go to selected"); go.clicked.connect(self.go_to_station)
        teach = button("Set station here", "primary"); teach.clicked.connect(self.teach_station)
        self.teach_button = teach
        self.stations.itemSelectionChanged.connect(self._update_teach_button)
        edit = button("Edit position..."); edit.clicked.connect(self.edit_station)
        for widget in (teach, edit, go, self.station_wait):
            row.addWidget(widget)
        row.addStretch()
        layout.addLayout(row)
        self._load_stations()
        return tab

    def _expert_tab(self, limits) -> QWidget:
        tab = QWidget(); layout = QVBoxLayout(tab); layout.setContentsMargins(12, 10, 12, 12); layout.setSpacing(10)
        layout.addWidget(_note(
            "Controller units, as LabVIEW's Driver.vi. Each confirmation lists the exact frames under Show Details."
        ))

        # Speed and ramps (A, D, B, M, J, CH)
        ramps = QGridLayout(); ramps.setHorizontalSpacing(10); ramps.setVerticalSpacing(6)
        self.accel = _spin(limits.min_accel_decel, 127, 50)
        self.decel = _spin(limits.min_accel_decel, 127, 50)
        self.base = _spin(50, min(5000, limits.max_speed), 100, 50, " steps/s")
        self.speed = _spin(50, limits.max_speed, 1000, 100, " steps/s")
        self.jog = _spin(0, 255, 0)
        self.hold = _spin(0, 127, 0)
        self.send_jog = QCheckBox("Send J"); self.send_hold = QCheckBox("Send CH")
        fields = (("Acceleration A", self.accel), ("Deceleration D", self.decel), ("Base rate B", self.base), ("Maximum M", self.speed))
        for col, (label, field) in enumerate(fields):
            ramps.addWidget(_field(label, field), 0, col)
        jog_box = QHBoxLayout(); jog_box.addWidget(self.jog); jog_box.addWidget(self.send_jog)
        hold_box = QHBoxLayout(); hold_box.addWidget(self.hold); hold_box.addWidget(self.send_hold)
        jog_w = QWidget(); jog_w.setLayout(jog_box); jog_box.setContentsMargins(0, 0, 0, 0)
        hold_w = QWidget(); hold_w.setLayout(hold_box); hold_box.setContentsMargins(0, 0, 0, 0)
        ramps.addWidget(_field("Slow jog J", jog_w), 1, 0)
        ramps.addWidget(_field("Hold CH", hold_w), 1, 1)
        apply = button("Write settings"); apply.clicked.connect(self.apply_settings)
        ramps.addWidget(apply, 1, 3, Qt.AlignmentFlag.AlignBottom)
        ramps.setColumnStretch(4, 1)
        presets = QHBoxLayout(); presets.setSpacing(4)
        presets.addWidget(QLabel("LabVIEW presets"))
        for name, tip, values in (
            ("Gentle first test", "A50 D50 B100 M500", (50, 50, 100, 500)),
            ("Find Home Switch", "Find Home Switch.vi: A10 D10 M1000", (10, 10, None, 1000)),
            ("Go To Home", "Go To Home.vi: M5000", (None, None, None, 5000)),
            ("Track Utilities Go", "Track Utilities.vi Go: M6000", (None, None, None, 6000)),
            ("Set ADV default", "Set ADV.vi default: A50 D50 M12000 (capped by motor_test.max_speed)", (50, 50, None, 12000)),
            ("LabVIEW last move", "Registers LabVIEW left in the SMC25 (probe 2026-12-08): A50 D50 B1000 M5235 "
             "(capped by motor_test.max_speed)", LABVIEW_LAST_PROFILE),
        ):
            control = button(name, "tertiary", tooltip=tip)
            control.clicked.connect(lambda _=False, v=values: self._preset(*v))
            presets.addWidget(control)
        presets.addStretch()
        ramps_box = QVBoxLayout(); ramps_box.setSpacing(6)
        ramps_box.addLayout(ramps); ramps_box.addLayout(presets)
        ramps_box.addWidget(_note(
            "Higher A and D give slower ramps; B must not exceed M. The controller allows M up to 12000; this page "
            f"allows {limits.max_speed} (motor_test.max_speed in the config file). J and CH have no read-back."
        ))
        layout.addLayout(ramps_box)

        # Relative and absolute moves in steps
        moves = QGridLayout(); moves.setHorizontalSpacing(10); moves.setVerticalSpacing(6)
        self.rel_steps = _spin(limits.min_relative_steps, limits.max_relative_steps, 100, 10, " steps")
        self.rel_cm = QLabel(); self.rel_cm.setObjectName("mutedNote")
        self.rel_steps.valueChanged.connect(self._update_rel_cm)
        self.rel_direction = QComboBox(); self.rel_direction.addItems(["+", "-"])
        self.rel_wait = QCheckBox("Go and wait (GF)")
        go_rel = button("Move steps"); go_rel.clicked.connect(self.move_relative)
        moves.addWidget(_field("Relative steps (N)", self.rel_steps), 0, 0)
        moves.addWidget(_field("Direction", self.rel_direction), 0, 1)
        moves.addWidget(self.rel_cm, 0, 2, Qt.AlignmentFlag.AlignBottom)
        moves.addWidget(self.rel_wait, 0, 3, Qt.AlignmentFlag.AlignBottom)
        moves.addWidget(go_rel, 0, 4, Qt.AlignmentFlag.AlignBottom)
        self.abs_target = _spin(-8_388_608, 8_388_607, 0, 100, " steps")
        self.abs_wait = QCheckBox("Go and wait (GF)")
        go_abs = button("Go to VP"); go_abs.clicked.connect(self.move_absolute)
        moves.addWidget(_field("Absolute target VP (P)", self.abs_target), 1, 0)
        moves.addWidget(self.abs_wait, 1, 3, Qt.AlignmentFlag.AlignBottom)
        moves.addWidget(go_abs, 1, 4, Qt.AlignmentFlag.AlignBottom)
        self.home_direction = QComboBox(); self.home_direction.addItems(["-", "+"])
        self.home_mode = QComboBox(); self.home_mode.addItems(["H1", "H0"])
        go_home = button("Home"); go_home.clicked.connect(self.home)
        moves.addWidget(_field("Home direction", self.home_direction), 2, 0)
        moves.addWidget(_field("Home mode", self.home_mode), 2, 1)
        moves.addWidget(go_home, 2, 4, Qt.AlignmentFlag.AlignBottom)
        self.register_value = _spin(-8_388_608, 8_388_607, 0, 100, " steps")
        set_z = button("Set register (Z)"); set_z.clicked.connect(self.set_register)
        moves.addWidget(_field("New position register VP", self.register_value), 3, 0)
        moves.addWidget(set_z, 3, 4, Qt.AlignmentFlag.AlignBottom)
        moves.setColumnStretch(2, 1)
        layout.addLayout(moves)

        raw_row = QHBoxLayout()
        self.raw_frames = QLineEdit()
        self.raw_frames.setPlaceholderText("Setter frames separated by spaces, for example  @0  CX  W  J20  P1500  +")
        send = button("Send frames"); send.clicked.connect(self.send_frames)
        raw_row.addWidget(_field("Driver.vi frames", self.raw_frames), 1)
        raw_row.addWidget(send, 0, Qt.AlignmentFlag.AlignBottom)
        layout.addLayout(raw_row)
        layout.addWidget(_note(
            "Z overwrites the position counter and clears the home reference. @ selects a controller address, "
            "CX changes the crystal setting, W waits. Frames that start motion (G, GF, H0, H1, S) are refused "
            "here. SQUID commands are never valid on this port."
        ))
        self._update_rel_cm()
        return tab

    def _registers_panel(self) -> QWidget:
        panel = QWidget(); grid = QGridLayout(panel); grid.setContentsMargins(4, 4, 4, 4)
        grid.setHorizontalSpacing(18); grid.setVerticalSpacing(2)
        panel.setToolTip("Read-only queries: ?, %, VP, VG, VN, VI, VO, VA, VD, VB, VM")
        self.readouts: dict[str, QLabel] = {}
        fields = (
            ("id", "Controller"), ("poll", "Status (%)"), ("vp", "Position VP"), ("cm", "Position"),
            ("vg", "Remaining VG"), ("vn", "Programmed N (VN)"), ("vi", "Inputs VI"), ("vo", "Outputs VO"),
            ("profile", "A / D / B / M"), ("homed", "Reference"),
        )
        for index, (key, label) in enumerate(fields):
            row, col = divmod(index, 5)
            name = QLabel(label); name.setObjectName("fieldLabel")
            value = QLabel("Not read"); value.setObjectName("monoValue")
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            grid.addWidget(name, row * 2, col); grid.addWidget(value, row * 2 + 1, col)
            self.readouts[key] = value
        grid.setRowStretch(4, 1)
        return panel

    # ------------------------------------------------------- small helpers

    def _speed(self) -> SpeedPreset:
        key = self.speed_choice.value() or "normal"
        preset = next(s for s in SPEEDS if s.key == key)
        cap = self.window.config.motor_test.max_speed
        if preset.max_speed > cap:
            preset = replace(preset, max_speed=cap, note=f"{cap} steps/s (capped by motor_test.max_speed)")
        return preset

    def _update_speed_note(self) -> None:
        self.speed_note.setText(self._speed().note)

    def _preset(self, accel, decel, base, speed):
        for field, value in ((self.accel, accel), (self.decel, decel), (self.base, base), (self.speed, speed)):
            if value is not None:
                field.setValue(min(value, field.maximum()))
        if self.base.value() > self.speed.value():
            self.base.setValue(min(100, self.speed.value()))

    def _update_rel_cm(self):
        if not hasattr(self, "rel_cm"):
            return
        geometry = self.window.config.track_geometry
        flag = "" if "steps_per_cm" in geometry.calibrated else " (scale not calibrated)"
        self.rel_cm.setText(f"{self.rel_steps.value() / geometry.steps_per_cm:.2f} cm{flag}")

    def _cm(self, steps: int) -> float:
        return steps_to_cm(steps, self.window.config.track_geometry)

    def _distance_steps(self, cm: float) -> int:
        limits = self.window.config.motor_test
        steps = round(cm * self.window.config.track_geometry.steps_per_cm / 10) * 10
        return max(limits.min_relative_steps, min(limits.max_relative_steps, steps))

    def _update_teach_button(self) -> None:
        if not hasattr(self, "teach_button"):
            return
        row = self.stations.currentRow()
        stations = self.window.config.track_geometry.stations
        name = stations[row].name if 0 <= row < len(stations) else "station"
        self.teach_button.setText(f"Set {name} here")

    def _load_stations(self):
        geometry = self.window.config.track_geometry
        self.scale.setValue(geometry.steps_per_cm)
        calibrated = "steps_per_cm" in geometry.calibrated
        self.scale_flag.setText("Calibrated" if calibrated else "Not calibrated: station targets are placeholders")
        selected = self.stations.currentRow()
        self.stations.setRowCount(len(geometry.stations))
        for row, station in enumerate(geometry.stations):
            source = geometry.source(f"station:{station.name}")
            if not station.calibrated:
                status = "Placeholder"
            elif geometry.measured_on_simulator(f"station:{station.name}"):
                status = "Simulated"
            else:
                status = "Taught"
            values = (
                STATION_LABELS[station.kind], f"{inches(station.position_cm):.2f}", f"{station.position_cm:.2f}",
                str(cm_to_steps(station.position_cm, geometry)), status,
            )
            for col, text in enumerate(values):
                item = QTableWidgetItem(text)
                if source:
                    item.setToolTip(source)
                self.stations.setItem(row, col, item)
        if selected >= 0:
            self.stations.selectRow(selected)
        self._update_teach_button()
        low, high = geometry.travel_cm
        if hasattr(self, "goto_cm"):
            # Go to position covers the travel between the limit switches, nothing beyond.
            self.goto_cm.setRange(low, high)
        current = self.station_choice.currentText() if hasattr(self, "station_choice") else ""
        if hasattr(self, "station_choice"):
            self.station_choice.blockSignals(True)
            self.station_choice.clear()
            for station in geometry.stations:
                suffix = "" if station.calibrated else "  (not calibrated)"
                self.station_choice.addItem(f"{station.name}  {station.position_cm:.1f} cm{suffix}", station.name)
            index = self.station_choice.findData(current.split("  ")[0]) if current else 0
            self.station_choice.setCurrentIndex(max(0, index))
            self.station_choice.blockSignals(False)
        if hasattr(self, "scale_chip"):
            set_chip(self.scale_chip, "Scale calibrated" if calibrated else "Scale not calibrated",
                     "success" if calibrated else "warning")
        if hasattr(self, "track_bar"):
            self._update_position()
        self._update_rel_cm()

    # -------------------------------------------------------------- state

    @property
    def busy(self) -> bool:
        return bool(self._workers)

    @property
    def is_open(self) -> bool:
        return self.motor is not None and self.motor.transport.is_open

    def _live(self) -> bool:
        return self.window.config.hardware_enabled and hardware_access_enabled()

    def _is_live_session(self) -> bool:
        return self.motor is not None and isinstance(self.motor.transport, PySerialTransport)

    def refresh(self) -> None:
        live = self._live()
        if self.is_open:
            if self._is_live_session():
                set_chip(self.connection_chip, f"Live motor on {TRACK_PORT}", "warning")
            else:
                set_chip(self.connection_chip, "Simulated motor", "accent")
        else:
            set_chip(self.connection_chip, "Not connected", "neutral")
            self.connect_button.setToolTip(
                f"Opens {TRACK_PORT} (SMC25, 1200 baud 8N1) and reads its status" if live else
                "Opens a simulated SMC25. Start the app with LONG_CORE_HARDWARE=1 to drive the real motor."
            )
        motion_ok = (
            self.is_open and not self.busy and self.ready.isChecked() and self._status is not None
            and not self.motor.stop_failed and not self.motor.refresh_required
        )
        self.connect_button.setVisible(not self.is_open)
        self.connect_button.setEnabled(not self.is_open and not self.busy)
        self.refresh_button.setVisible(self.is_open)
        self.refresh_button.setEnabled(self.is_open and not self.busy)
        self.disconnect_button.setVisible(self.is_open)
        self.disconnect_button.setEnabled(self.is_open and not self.busy)
        self.ready.setEnabled(self.is_open)
        self.tabs.setEnabled(motion_ok)
        self.stop_button.setEnabled(self.is_open)
        self.abort_button.setEnabled(self.is_open)
        if not self.is_open:
            lock = "Connect to the motor to use these controls."
        elif self.busy:
            lock = "Working. Stop and Abort stay available."
        elif self.motor.stop_failed:
            lock = "The last stop could not be written. Use the hardware stop, then Abort again."
        elif self.motor.refresh_required or self._status is None:
            lock = "Refresh the status before the next move."
        elif not self.ready.isChecked():
            lock = "Tick \"Ready to move\" when you are at the instrument and the track is clear."
        else:
            lock = ""
        self.lock_note.setText(lock)
        self.lock_note.setVisible(bool(lock))
        if self.busy and self.is_open:
            set_chip(self.motion_chip, "Working", "accent")
        homed = self.motor is not None and self.motor.homed
        set_chip(self.reference_chip, "Homed" if homed else "Not homed", "success" if homed else "warning")

    def _update_position(self) -> None:
        geometry = self.window.config.track_geometry
        if self._status is None:
            self.position_value.setText("Not read")
            self.position_unit.setText("")
            self.position_detail.setText("")
            self.track_bar.set_state(geometry, None)
            return
        steps = self._status.status.position
        cm = self._cm(steps)
        calibrated = "steps_per_cm" in geometry.calibrated
        self.position_value.setText(f"{cm:.2f}")
        self.position_unit.setText("cm")
        nearest = min(geometry.stations, key=lambda s: abs(s.position_cm - cm), default=None)
        where = f"; near {nearest.name}" if nearest is not None and abs(nearest.position_cm - cm) < 1.0 else ""
        self.position_detail.setText(
            f"{steps:+d} steps{where}" + ("" if calibrated else "; scale not calibrated")
        )
        self.track_bar.set_state(geometry, cm, self.busy)

    def _commissioning_track_open(self) -> bool:
        page = self.window.pages.get("Commissioning")
        track = getattr(page, "_track", None)
        return track is not None and track.transport.is_open

    # ----------------------------------------------------------- session

    def connect_motor(self) -> None:
        if self.busy or self.is_open:
            return
        if self._commissioning_track_open():
            self.result_label.setText("Close the Commissioning track session first; one motor session at a time.")
            return
        if self._live():
            profile = self.window.config.instruments.profile(Subsystem.TRACK)
            if not profile.port or profile.port.upper() != TRACK_PORT:
                self.result_label.setText(f"Assign the Track motor to {TRACK_PORT} on the Commissioning page first.")
                return
            transport = PySerialTransport(profile)
            provenance = Provenance.LIVE
        else:
            # Switches where the Translation Data puts them, so calibration can be rehearsed.
            transport = SimulatedSmc25.from_geometry(self.window.config.track_geometry)
            provenance = Provenance.SIMULATED
        session = object()
        store = self.window.instrument_state
        self._session = provenance, session
        self.motor = MotorTestController(
            transport, self.window.config.motor_test,
            observer=lambda sample: store.publish_track_sample(sample, provenance, source=SOURCE, session=session),
        )
        motor = self.motor

        def open_and_read():
            motor.transport.open()
            store.open_track_source(SOURCE, provenance, session)
            return "Connected; identity and status verified.", motor.read_full_status()

        self._start("status", open_and_read)

    def refresh_status(self) -> None:
        if self.is_open and not self.busy:
            motor = self.motor
            self._start("status", lambda: ("Status refreshed.", motor.read_full_status()))

    def disconnect_motor(self) -> bool:
        if self.busy:
            return False
        if self.motor is not None:
            self.motor.transport.close()
            if self._session is not None:
                self.window.instrument_state.close_track_source(SOURCE, *self._session)
            self.motor.close_observer()
        self.motor = None
        self._session = None
        self._status = None
        # Readings belong to one controller session's counter.
        self.clear_calibration()
        self.ready.setChecked(False)
        for label in self.readouts.values():
            label.setText("Not read")
        set_chip(self.motion_chip, "Status not read", "neutral")
        self._update_position()
        self.result_label.setText("Disconnected.")
        self.refresh()
        return True

    # ------------------------------------------------------------ actions

    def _ask(self, title: str, text: str, details: str) -> bool:
        """Plain-language confirmation; the exact frames sit under Show Details."""
        box = QMessageBox(QMessageBox.Icon.Question, title, text, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, self)
        box.setDefaultButton(QMessageBox.StandardButton.No)
        box.button(QMessageBox.StandardButton.Yes).setText("Send")
        box.button(QMessageBox.StandardButton.No).setText("Cancel")
        if details:
            box.setDetailedText(details)
        return box.exec() == QMessageBox.StandardButton.Yes

    def _confirm(self, title: str, commands: tuple[str, ...], detail: str, operation) -> None:
        motor = self.motor
        if motor is None or not self.tabs.isEnabled():
            return
        frames = tuple(command.encode("ascii") + b"\r" for command in commands)
        rendered = "  ".join(f"{command}\\r" for command in commands)
        where = f"the live motor on {TRACK_PORT}" if isinstance(motor.transport, PySerialTransport) else "the simulated motor"
        details = (
            f"Frames to send to {where}, in order:\n{rendered}\n\n"
            "Read-only queries (%, VP, VG, ...) are added to verify the result. Stop and Abort stay live."
        )
        if not self._ask(title, f"{detail}\n\nSend to {where}?", details) or motor is not self.motor or not self.tabs.isEnabled():
            return
        authorization = MotionAuthorization(motor.transport, frozenset(frames))
        self.log.appendPlainText(f">>> {title}: {rendered}")

        def run():
            message = operation(authorization)
            return message, motor.read_full_status()

        self._start("command", run)

    def _fail(self, message: str) -> None:
        self.result_label.setText(message)

    def _speed_commands(self, preset: SpeedPreset) -> tuple[MotorSettings | None, tuple[str, ...]]:
        """The settings frames needed before a move, or none if the controller already has them."""
        settings = MotorSettings(preset.accel, preset.decel, preset.base, preset.max_speed, None, None)
        current = self._status.status.profile if self._status is not None else None
        if current is not None and (current.accel, current.decel, current.base, current.max_speed) == (
            preset.accel, preset.decel, preset.base, preset.max_speed,
        ):
            return None, ()
        return settings, self.motor.settings_commands(settings)

    def jog_move(self, direction: str) -> None:
        key = self.jog_distance.value()
        cm = self.jog_custom.value() if key == "custom" else float(key)
        steps = self._distance_steps(cm)
        preset = self._speed()
        try:
            settings, speed_commands = self._speed_commands(preset)
            commands = speed_commands + self.motor.relative_commands(steps, direction)
        except ValueError as exc:
            return self._fail(str(exc))
        start = self._status.status.position
        motor = self.motor
        words = "toward home" if direction == TOWARD_HOME else "away from home"

        def run(auth):
            if settings is not None:
                motor.apply_settings(settings, authorization=auth)
            result = motor.move_relative(steps, direction, authorization=auth)
            moved = self._cm(result.position) - self._cm(start)
            return f"Moved {abs(moved):.2f} cm {words}; now at {self._cm(result.position):.2f} cm."

        self._confirm(
            f"Move {words}", commands,
            f"Move the tray {steps / self.window.config.track_geometry.steps_per_cm:.2f} cm {words} "
            f"at {preset.label.lower()} speed, from {self._cm(start):.2f} cm.", run,
        )

    def _go_to(self, target: int, title: str, description: str, *, wait: bool = False, speed: bool = True) -> None:
        try:
            settings, speed_commands = self._speed_commands(self._speed()) if speed else (None, ())
            commands = speed_commands + tuple(self.motor.absolute_commands(target, wait=wait))
        except Exception as exc:
            return self._fail(str(exc))
        start = self._status.status.position
        distance = abs(target - start)
        if distance > self.window.config.motor_test.max_relative_steps:
            return self._fail(f"That is {distance} steps away; the limit is {self.window.config.motor_test.max_relative_steps}.")
        motor = self.motor

        def run(auth):
            if settings is not None:
                motor.apply_settings(settings, authorization=auth)
            result = motor.move_absolute(target, wait=wait, authorization=auth)
            return f"{title} done; now at {self._cm(result.position):.2f} cm ({result.position:+d} steps)."

        reference = "" if motor.homed else (
            "\n\nThe motor has not been homed in this session, so positions count from wherever the "
            "controller's counter is now. Find home first for real positions."
        )
        self._confirm(title, commands, f"{description}{reference}", run)

    def _target_problem(self, position_cm: float, what: str, station=None) -> str:
        """Why a Go to target must not be sent, or "".

        Never beyond a limit switch. On the live motor the target must also
        rest on measured values: Scale, Track Length, Home Offset, Pos/Neg and,
        for a station, its taught position.
        """
        geometry = self.window.config.track_geometry
        problem = geometry.travel_problem(position_cm, what)
        if problem or not self._is_live_session():
            return problem
        labels = [SETUP_FIELD[name].labview for name in ("steps_per_cm", "track_length_cm", "home_offset_cm", "vp_sign")
                  if not entered(geometry, name)]
        if station is not None and not (station.calibrated and not geometry.measured_on_simulator(f"station:{station.name}")):
            labels.append(f"{station.name} position (teach it on the Stations tab)")
        if labels:
            return (f"{what} rests on placeholder values: " + "; ".join(labels)
                    + ". Calibrate the track (Calibrate track tab) first, or jog the tray.")
        return ""

    def go_to_chosen_station(self) -> None:
        name = self.station_choice.currentData()
        geometry = self.window.config.track_geometry
        station = next((s for s in geometry.stations if s.name == name), None)
        if station is None:
            return self._fail("Choose a station first.")
        problem = self._target_problem(station.position_cm, f"Go to {station.name}", station)
        if problem:
            return self._fail(problem)
        target = cm_to_steps(station.position_cm, geometry)
        self._go_to(
            target, f"Go to {station.name}",
            f"Move the tray to {station.name} at {station.position_cm:.1f} cm, {self._speed().label.lower()} speed.",
        )

    def go_to_position(self) -> None:
        cm = self.goto_cm.value()
        problem = self._target_problem(cm, f"Go to {cm:.1f} cm")
        if problem:
            return self._fail(problem)
        target = cm_to_steps(cm, self.window.config.track_geometry)
        self._go_to(target, f"Go to {cm:.1f} cm", f"Move the tray to {cm:.1f} cm at {self._speed().label.lower()} speed.")

    def apply_settings(self) -> None:
        settings = MotorSettings(
            self.accel.value(), self.decel.value(), self.base.value(), self.speed.value(),
            self.jog.value() if self.send_jog.isChecked() else None,
            self.hold.value() if self.send_hold.isChecked() else None,
        )
        try:
            commands = self.motor.settings_commands(settings)
        except ValueError as exc:
            return self._fail(str(exc))

        def run(auth):
            p = self.motor.apply_settings(settings, authorization=auth)
            return f"Settings verified: A {p.accel}, D {p.decel}, B {p.base}, M {p.max_speed}."

        self._confirm("Write speed and ramps", commands, "Write the settings, then read back A, D, B and M. No travel.", run)

    def move_relative(self) -> None:
        steps, direction, wait = self.rel_steps.value(), self.rel_direction.currentText(), self.rel_wait.isChecked()
        try:
            commands = self.motor.relative_commands(steps, direction, wait=wait)
        except ValueError as exc:
            return self._fail(str(exc))
        start = self._status.status.position

        def run(auth):
            result = self.motor.move_relative(steps, direction, wait=wait, authorization=auth)
            return f"Move done: VP {start} to {result.position} ({result.position - start:+d}); VG {result.remaining}."

        self._confirm(
            "Relative move", commands,
            f"Travel {steps} steps ({steps / self.window.config.track_geometry.steps_per_cm:.2f} cm) in the {direction} "
            f"direction from VP {start}. The motor starts as soon as {commands[-1]} is sent.", run,
        )

    def move_absolute(self) -> None:
        start = self._status.status.position if self._status else 0
        target = self.abs_target.value()
        self._go_to(
            target, "Absolute move", f"Move from VP {start} to VP {target} ({target - start:+d} steps).",
            wait=self.abs_wait.isChecked(), speed=False,
        )

    def _selected_station(self):
        row = self.stations.currentRow()
        if row < 0:
            self._fail("Select a station in the table first.")
            return None
        return self.window.config.track_geometry.stations[row]

    def go_to_station(self) -> None:
        station = self._selected_station()
        if station is None:
            return
        problem = self._target_problem(station.position_cm, f"Go to {station.name}", station)
        if problem:
            return self._fail(problem)
        target = cm_to_steps(station.position_cm, self.window.config.track_geometry)
        self._go_to(
            target, f"Go to {station.name}", f"Move the tray to {station.name} at {station.position_cm:.1f} cm "
            "with the speed already in the controller.", wait=self.station_wait.isChecked(), speed=False,
        )

    def _set_geometry(self, geometry, message: str) -> None:
        self.window.config = replace(self.window.config, track_geometry=geometry)
        self.window.instrument_state.set_geometry(geometry)
        self._load_stations()
        self.window.changed(message)

    def teach_station(self) -> None:
        station = self._selected_station()
        if station is None or self._status is None or self.motor is None:
            return
        if not self.motor.homed:
            return self._fail("Find home first in this session, so the position counts from the home switch "
                              "(Track Utilities stores positions from home).")
        geometry = self.window.config.track_geometry
        vp = self._status.status.position
        position_cm = round(steps_to_cm(vp, geometry), 3)
        problem = geometry.travel_problem(position_cm, station.name)
        if problem:
            return self._fail(problem)
        simulated = not self._is_live_session()
        note = "" if "steps_per_cm" in geometry.calibrated else (
            " The Scale is still a placeholder, so this cm value will be wrong; calibrate the track first.")
        if self._ask(
            f"Set {station.name} here",
            f"Store {station.name} at {position_cm} cm ({inches(position_cm):.2f} IN, VP {vp:+d}): the tray reference "
            f"point is at the station now. Nothing is sent to the motor.{note}", "",
        ):
            stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
            source = f"{'simulated SMC25 rehearsal' if simulated else 'taught on the Motor page'} {stamp}, VP {vp:+d}"
            try:
                updated = geometry.with_station(station.name, position_cm).with_sources(**{f"station:{station.name}": source})
                self._set_geometry(updated, f"Motor: {station.name} set to {position_cm} cm")
            except ValueError as exc:
                self._fail(str(exc))

    def edit_station(self) -> None:
        station = self._selected_station()
        if station is None:
            return
        geometry = self.window.config.track_geometry
        value, ok = QInputDialog.getDouble(
            self, "Station position", f"{station.name} position (cm)", station.position_cm, 0, geometry.track_length_cm, 3,
        )
        if ok:
            try:
                updated = geometry.with_station(station.name, value).with_sources(
                    **{f"station:{station.name}": f"entered on the Motor page {datetime.now():%Y-%m-%d %H:%M}"})
                self._set_geometry(updated, f"Motor: {station.name} set to {value} cm")
            except ValueError as exc:
                self._fail(str(exc))

    def save_scale(self) -> None:
        geometry = self.window.config.track_geometry
        try:
            updated = geometry.with_scale(self.scale.value())
        except ValueError as exc:
            return self._fail(str(exc))
        self._set_geometry(updated, f"Motor: scale set to {self.scale.value()} steps/cm")

    def home(self) -> None:
        direction = self.home_direction.currentText()
        mode = 1 if self.home_mode.currentText() == "H1" else 0
        allow_positive = False
        if direction == "+":
            if not self._ask(
                "Home in the + direction",
                "The expected home direction is -. Confirm you have seen that + leads toward the home switch.", "",
            ):
                return
            allow_positive = True
        commands = self.motor.home_commands(mode, direction=direction)

        def run(auth):
            result = self.motor.home(mode, direction=direction, allow_positive=allow_positive, authorization=auth)
            return f"Home found; position set to {result.position:+d} steps (status {result.poll.value})."

        self._confirm(
            "Find home", commands,
            f"Travel slowly toward the home switch ({direction} direction) from {self._cm(self._status.status.position):.2f} cm "
            "and set position 0 there. Motion starts as soon as the command is sent.", run,
        )

    def slew(self, direction: str) -> None:
        end = "far-end" if direction == "+" else "home-end"
        speed = self._status.status.profile.max_speed if self._status else 0
        settings = None
        commands = self.motor.slew_commands(direction)
        if speed > SLEW_MAX_SPEED:
            normal = next(s for s in SPEEDS if s.key == "normal")
            settings = MotorSettings(normal.accel, normal.decel, normal.base, min(normal.max_speed, SLEW_MAX_SPEED), None, None)
            try:
                commands = self.motor.settings_commands(settings) + commands
            except ValueError as exc:
                return self._fail(str(exc))
            speed = settings.max_speed
        motor = self.motor

        def run(auth):
            if settings is not None:
                motor.apply_settings(settings, authorization=auth)
            result = motor.slew_to_limit(direction, authorization=auth)
            return f"Stopped at the {end} limit at {self._cm(result.position):.2f} cm. Refresh status before more motion."

        self._confirm(
            f"Run to the {end} limit", commands,
            f"Run the tray in the {direction} direction at {speed} steps/s until the {end} limit switch stops it.", run,
        )

    def set_register(self) -> None:
        value = self.register_value.value()
        commands = self.motor.position_register_commands(value)

        def run(auth):
            return f"Position register set: VP {self.motor.set_position_register(value, authorization=auth)}."

        if any((self._cal.home, self._cal.near, self._cal.far, self._cal.scale_runs)):
            if not self._ask("Set position register", "Z moves the counter: the calibration readings taken so far "
                             "would no longer match. Clear them and continue?", ""):
                return
            self.clear_calibration()

        self._confirm(
            "Set position register", commands,
            f"Overwrite the position counter with {value}. No travel; the home reference is cleared.", run,
        )

    def send_frames(self) -> None:
        commands = tuple(self.raw_frames.text().split())
        try:
            self.motor.check_expert_frames(commands)
        except ValueError as exc:
            return self._fail(str(exc))

        def run(auth):
            results = self.motor.send_frames(commands, authorization=auth)
            return "Frames sent: " + ", ".join(f"{r.command} (status {r.poll.value})" for r in results)

        self._confirm("Send Driver.vi frames", commands, "Send each frame and read the status after it. No travel starts.", run)

    def stop(self, name: str) -> None:
        if not self.is_open or name in self._workers:
            return
        action = self.motor.stop if name == "STOP" else self.motor.abort
        self.log.appendPlainText(f">>> {name}")
        words = "Stop" if name == "STOP" else "Abort"

        def run():
            action()
            return f"{words} sent. Refresh the status before more motion.", None

        self._start(name, run)

    # ------------------------------------------------------------ workers

    def _start(self, name: str, operation) -> None:
        worker = _Worker(operation, self)
        self._workers[name] = worker
        worker.result.connect(self._on_result)
        worker.finished.connect(self._on_finished)
        worker.finished.connect(worker.deleteLater)
        self.refresh()
        self.track_bar.set_state(self.window.config.track_geometry, self.track_bar.position_cm, True)
        worker.start()

    def _on_result(self, message: str, ok: bool, status) -> None:
        self._capture_ok &= ok
        if status is not None:
            self._show_status(status)
        if ok and status is not None and self._cal_pending is not None:
            self._record_calibration(status)
        elif not ok:
            self._cal_pending = None
        if not ok and self._status is None and self.motor is not None and not self.motor.transport.is_open:
            message = f"Could not connect: {message}"
        text = message if ok else f"Failed: {message}"
        self.result_label.setText(text)
        self.activity.insertItem(0, f"{datetime.now().strftime('%H:%M:%S')}   {text}")
        while self.activity.count() > 200:
            self.activity.takeItem(self.activity.count() - 1)
        self.window.log_event(f"Motor: {message}")

    def _on_finished(self) -> None:
        for name, worker in list(self._workers.items()):
            if worker is self.sender():
                del self._workers[name]
        if not self.busy and self.motor is not None:
            capture = self.motor.drain_capture(ok=self._capture_ok)
            self._capture_ok = True
            if capture is not None:
                self._render_capture(capture)
                try:
                    self.window.repository.save_probe_capture(capture)
                except OSError as exc:
                    self.log.appendPlainText(f"Capture not saved: {exc}")
            if self.motor.stop_failed:
                self.result_label.setText(
                    f"{self.result_label.text()} The stop could not be written: use the hardware stop, then Abort again."
                )
            if not self.motor.transport.is_open:
                self.motor.close_observer()
                self.motor = None
        self._update_position()
        self.refresh()

    def _show_status(self, full: MotorTestStatus) -> None:
        self._status = full
        status, geometry = full.status, self.window.config.track_geometry
        p = status.profile
        calibrated = "steps_per_cm" in geometry.calibrated
        values = {
            "id": f"SMC{full.identity.controller_id} rev {full.identity.revision}",
            "poll": f"{status.poll.value}  {status.poll.name.lower().replace('_', ' ')}",
            "vp": f"{status.position:+d} steps",
            "cm": f"{steps_to_cm(status.position, geometry):.2f} cm" + ("" if calibrated else " (not calibrated)"),
            "vg": f"{status.remaining} steps",
            "vn": f"{full.programmed_steps} steps",
            "vi": f"{status.inputs:08b}",
            "vo": f"{full.outputs:08b}",
            "profile": f"{p.accel} / {p.decel} / {p.base} / {p.max_speed}",
            "homed": "homed this session" if self.motor and self.motor.homed else "not homed",
        }
        for key, text in values.items():
            self.readouts[key].setText(text)
        words, tone = POLL_WORDS.get(status.poll, (status.poll.name.replace("_", " ").capitalize(), "neutral"))
        set_chip(self.motion_chip, words, tone)
        self._update_position()

    def _render_capture(self, capture) -> None:
        for step in capture.steps:
            flag = "" if step.ok else "  FAIL"
            reply = step.rx_text.replace("\r", "\\r").replace("\n", "\\n")
            note = f"  ({step.note})" if step.note else ""
            self.log.appendPlainText(f"TX {step.command + chr(92) + 'r':<12} RX {reply or '(none)':<18}{step.duration_ms:>5} ms{flag}{note}")
