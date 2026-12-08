"""Motor test page: drive the SMC25 sample handler on its own, like LabVIEW.

Reproduces the 2G Sample Handler Driver.vi command set and the Track
Utilities.vi manual panel (stations, scale, Go, Home, limit switches, stop).
Every frame that is not a read is shown to the operator and authorized for its
exact bytes before it is sent. STOP (Q) and ABORT (.) never wait.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Callable

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDoubleSpinBox, QFrame, QGridLayout, QGroupBox,
    QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QMessageBox, QPlainTextEdit,
    QScrollArea, QSpinBox, QSplitter, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

from ..domain.twin import Provenance, cm_to_steps, steps_to_cm
from ..infrastructure.config import TRACK_PORT, Subsystem
from ..infrastructure.serial_transport import MotionAuthorization, PySerialTransport, hardware_access_enabled
from ..infrastructure.simulated_smc25 import SimulatedSmc25
from ..services.motor_test import MotorSettings, MotorTestController, MotorTestStatus, SLEW_MAX_SPEED
from .widgets import button, page_title

if TYPE_CHECKING:
    from .main_window import MainWindow

SOURCE = "motor test"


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


class MotorTestPage(QWidget):
    """Separate, supervised test bench for the sample-handler motor."""

    def __init__(self, window: "MainWindow") -> None:
        super().__init__()
        self.window = window
        self.motor: MotorTestController | None = None
        self._session: tuple[Provenance, object] | None = None
        self._workers: dict[str, _Worker] = {}
        self._status: MotorTestStatus | None = None
        self._capture_ok = True
        limits = window.config.motor_test

        outer = QVBoxLayout(self); outer.setContentsMargins(0, 0, 0, 0)
        heading, caption = page_title(
            "Motor test",
            "Run the SMC25 sample-handler motor on its own, with every command the LabVIEW driver and "
            "Track Utilities panel could send. Each frame is shown for confirmation first; STOP and ABORT never wait.",
        )
        outer.addWidget(heading); outer.addWidget(caption)
        # Scroll the body at small window sizes instead of squashing the tabs.
        scroll = QScrollArea(); scroll.setWidgetResizable(True); scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: transparent; }")
        body = QWidget(); body.setObjectName("motorTestBody")
        body.setStyleSheet("QWidget#motorTestBody { background: transparent; }")
        scroll.viewport().setAutoFillBackground(False)
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)
        root = QVBoxLayout(body); root.setContentsMargins(0, 6, 8, 0)

        # -- connection, readiness and stops ---------------------------------
        top = QFrame(); top.setObjectName("safetyCard")
        top_row = QHBoxLayout(top)
        session_col = QVBoxLayout()
        self.mode_label = QLabel(); self.mode_label.setWordWrap(True)
        session_col.addWidget(self.mode_label)
        controls = QHBoxLayout()
        self.connect_button = button("Connect", "primary"); self.connect_button.clicked.connect(self.connect_motor)
        self.refresh_button = button("Refresh status"); self.refresh_button.clicked.connect(self.refresh_status)
        self.disconnect_button = button("Disconnect"); self.disconnect_button.clicked.connect(self.disconnect_motor)
        for control in (self.connect_button, self.refresh_button, self.disconnect_button):
            controls.addWidget(control)
        controls.addStretch()
        session_col.addLayout(controls)
        self.ready = QCheckBox("Operator at the instrument, track clear, ready to STOP")
        self.ready.toggled.connect(self.refresh)
        session_col.addWidget(self.ready)
        top_row.addLayout(session_col, 1)
        self.stop_button = button("STOP  (Q)", "danger")
        self.stop_button.setToolTip("Ramped stop. Sent immediately, even during a move.")
        self.stop_button.clicked.connect(lambda: self.stop("STOP"))
        self.abort_button = button("ABORT  (.)", "danger")
        self.abort_button.setToolTip("Immediate abort, as LabVIEW's stop button. Sent immediately.")
        self.abort_button.clicked.connect(lambda: self.stop("ABORT"))
        for control in (self.stop_button, self.abort_button):
            control.setMinimumSize(150, 64)
            font = control.font(); font.setPointSize(font.pointSize() + 3); font.setBold(True); control.setFont(font)
            top_row.addWidget(control)
        root.addWidget(top)

        # -- status readouts ------------------------------------------------
        status_box = QGroupBox("Controller status")
        status_box.setToolTip("Read-only queries: ?, %, VP, VG, VN, VI, VO, VA, VD, VB, VM")
        grid = QGridLayout(status_box); grid.setVerticalSpacing(2)
        mono = QFont("Consolas"); mono.setStyleHint(QFont.StyleHint.Monospace)
        self.readouts: dict[str, QLabel] = {}
        fields = (
            ("id", "Controller"), ("poll", "Poll (%)"), ("vp", "Position VP"), ("cm", "Position"),
            ("vg", "Remaining VG"), ("vn", "Programmed N (VN)"), ("vi", "Inputs VI"), ("vo", "Outputs VO"),
            ("profile", "A / D / B / M"), ("homed", "Reference"),
        )
        for index, (key, label) in enumerate(fields):
            row, col = divmod(index, 5)
            name = QLabel(label); name.setObjectName("eyebrow")
            value = QLabel("—"); value.setFont(mono)
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            grid.addWidget(name, row * 2, col); grid.addWidget(value, row * 2 + 1, col)
            self.readouts[key] = value
        self.result_label = QLabel("Connect to begin. Nothing is sent until you press Connect.")
        self.result_label.setWordWrap(True)
        grid.addWidget(self.result_label, 4, 0, 1, 5)
        root.addWidget(status_box)

        # -- command tabs over the TX/RX log --------------------------------
        self.tabs = QTabWidget()
        self.tabs.addTab(self._settings_tab(limits), "Speed && ramps")
        self.tabs.addTab(self._move_tab(limits), "Move")
        self.tabs.addTab(self._stations_tab(), "Stations (Track Utilities)")
        self.tabs.addTab(self._home_tab(), "Home && limits")
        self.tabs.addTab(self._advanced_tab(), "Advanced")
        self.log = QPlainTextEdit(); self.log.setReadOnly(True); self.log.setProperty("console", True)
        self.log.setPlaceholderText("Every TX/RX exchange appears here and is saved under probes/ in the workspace.")
        split = QSplitter(Qt.Orientation.Vertical)
        split.addWidget(self.tabs); split.addWidget(self.log)
        split.setChildrenCollapsible(False); split.setSizes([330, 160])
        self.tabs.setMinimumHeight(230); self.log.setMinimumHeight(90)
        root.addWidget(split, 1)
        self.refresh()

    # ------------------------------------------------------------------ tabs

    def _settings_tab(self, limits) -> QWidget:
        tab = QWidget(); layout = QVBoxLayout(tab)
        row = QHBoxLayout()
        self.accel = _spin(limits.min_accel_decel, 127, 50)
        self.decel = _spin(limits.min_accel_decel, 127, 50)
        self.base = _spin(50, min(5000, limits.max_speed), 100, 50, " steps/s")
        self.speed = _spin(50, limits.max_speed, 1000, 100, " steps/s")
        self.jog = _spin(0, 255, 0)
        self.hold = _spin(0, 127, 0)
        self.send_jog = QCheckBox("send J"); self.send_hold = QCheckBox("send CH")
        for label, field in (("Accel A", self.accel), ("Decel D", self.decel), ("Base B", self.base), ("Max M", self.speed)):
            row.addWidget(QLabel(label)); row.addWidget(field)
        row.addStretch()
        layout.addLayout(row)
        row2 = QHBoxLayout()
        row2.addWidget(QLabel("Slow jog J")); row2.addWidget(self.jog); row2.addWidget(self.send_jog)
        row2.addWidget(QLabel("Hold CH")); row2.addWidget(self.hold); row2.addWidget(self.send_hold)
        apply = button("Write settings", "primary"); apply.clicked.connect(self.apply_settings)
        row2.addStretch(); row2.addWidget(apply)
        layout.addLayout(row2)
        presets = QGridLayout(); presets.setHorizontalSpacing(8); presets.setVerticalSpacing(6)
        presets.addWidget(QLabel("LabVIEW presets:"), 0, 0)
        for index, (name, tip, values) in enumerate((
            ("Gentle first test", "A50 D50 B100 M500", (50, 50, 100, 500)),
            ("Find Home Switch", "Find Home Switch.vi: A10 D10 M1000", (10, 10, None, 1000)),
            ("Go To Home", "Go To Home.vi: M5000", (None, None, None, 5000)),
            ("Track Utilities Go", "Track Utilities.vi Go: M6000", (None, None, None, 6000)),
            ("Set ADV default", "Set ADV.vi default: A50 D50 M12000 (capped by motor_test.max_speed)", (50, 50, None, 12000)),
        )):
            control = button(name); control.setToolTip(tip)
            control.clicked.connect(lambda _=False, v=values: self._preset(*v))
            presets.addWidget(control, index // 3, 1 + index % 3)
        presets.setColumnStretch(4, 1)
        layout.addLayout(presets)
        note = QLabel(
            "Higher A/D values give slower ramps. B must not exceed M. The controller limits M to 12000; "
            f"this page allows up to {limits.max_speed} (motor_test.max_speed in the config file). "
            "J and CH have no read-back command; the poll after writing reports a range error."
        )
        note.setWordWrap(True); note.setObjectName("pageSubtitle")
        layout.addWidget(note); layout.addStretch()
        return tab

    def _preset(self, accel, decel, base, speed):
        for field, value in ((self.accel, accel), (self.decel, decel), (self.base, base), (self.speed, speed)):
            if value is not None:
                field.setValue(min(value, field.maximum()))
        if self.base.value() > self.speed.value():
            self.base.setValue(min(100, self.speed.value()))

    def _move_tab(self, limits) -> QWidget:
        tab = QWidget(); layout = QVBoxLayout(tab)
        rel = QGroupBox("Relative move  ( +/-, N<steps>, G or GF )")
        rel_row = QHBoxLayout(rel)
        self.rel_steps = _spin(limits.min_relative_steps, limits.max_relative_steps, 100, 10, " steps")
        self.rel_cm = QLabel()
        self.rel_steps.valueChanged.connect(self._update_rel_cm)
        self.rel_direction = QComboBox(); self.rel_direction.addItems(["+", "-"])
        self.rel_wait = QCheckBox("Go && wait (GF)")
        go_rel = button("Move", "primary"); go_rel.clicked.connect(self.move_relative)
        for widget in (QLabel("Steps"), self.rel_steps, self.rel_cm, QLabel("Direction"), self.rel_direction, self.rel_wait):
            rel_row.addWidget(widget)
        rel_row.addStretch(); rel_row.addWidget(go_rel)
        layout.addWidget(rel)
        absolute = QGroupBox("Absolute move  ( P<position>, G or GF )  as Track Utilities 'Absolute move - P' + 'Go - G'")
        abs_row = QHBoxLayout(absolute)
        self.abs_target = _spin(-8_388_608, 8_388_607, 0, 100, " steps")
        self.abs_wait = QCheckBox("Go && wait (GF)")
        go_abs = button("Go", "primary"); go_abs.clicked.connect(self.move_absolute)
        for widget in (QLabel("Target VP"), self.abs_target, self.abs_wait):
            abs_row.addWidget(widget)
        abs_row.addStretch(); abs_row.addWidget(go_abs)
        layout.addWidget(absolute)
        note = QLabel(
            "Moves use the speed and ramps already in the controller (see the first tab). Distances are limited "
            f"to {limits.max_relative_steps} steps and relative steps to multiples of 10 (avoids creep on 2G handlers). "
            "GF inhibits % status until the motor stops, so this page only polls until the controller answers."
        )
        note.setWordWrap(True); note.setObjectName("pageSubtitle")
        layout.addWidget(note); layout.addStretch()
        self._update_rel_cm()
        return tab

    def _update_rel_cm(self):
        geometry = self.window.config.track_geometry
        flag = "" if "steps_per_cm" in geometry.calibrated else " (uncal.)"
        self.rel_cm.setText(f"= {self.rel_steps.value() / geometry.steps_per_cm:.2f} cm{flag}")

    def _stations_tab(self) -> QWidget:
        tab = QWidget(); layout = QVBoxLayout(tab)
        scale_row = QHBoxLayout()
        self.scale = QDoubleSpinBox(); self.scale.setRange(0.001, 1_000_000); self.scale.setDecimals(3)
        self.scale.setSuffix(" steps/cm")
        set_scale = button("Save scale"); set_scale.clicked.connect(self.save_scale)
        self.scale_flag = QLabel()
        for widget in (QLabel("Scale"), self.scale, set_scale, self.scale_flag):
            scale_row.addWidget(widget)
        scale_row.addStretch()
        layout.addLayout(scale_row)
        self.stations = QTableWidget(0, 4)
        self.stations.setHorizontalHeaderLabels(["Station", "Position (cm)", "Target VP (steps)", "Calibrated"])
        self.stations.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.stations.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.stations.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.stations.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        layout.addWidget(self.stations, 1)
        row = QHBoxLayout()
        self.station_wait = QCheckBox("Go && wait (GF)")
        go = button("Go to station", "primary"); go.clicked.connect(self.go_to_station)
        teach = button("Set station to current position"); teach.clicked.connect(self.teach_station)
        edit = button("Edit cm…"); edit.clicked.connect(self.edit_station)
        for widget in (go, self.station_wait, teach, edit):
            row.addWidget(widget)
        row.addStretch()
        layout.addLayout(row)
        self._load_stations()
        return tab

    def _load_stations(self):
        geometry = self.window.config.track_geometry
        self.scale.setValue(geometry.steps_per_cm)
        calibrated = "steps_per_cm" in geometry.calibrated
        self.scale_flag.setText("calibrated" if calibrated else "NOT calibrated: station targets are placeholders")
        self.stations.setRowCount(len(geometry.stations))
        for row, station in enumerate(geometry.stations):
            values = (
                station.name, f"{station.position_cm:.2f}", str(cm_to_steps(station.position_cm, geometry)),
                "yes" if station.calibrated else "no",
            )
            for col, text in enumerate(values):
                self.stations.setItem(row, col, QTableWidgetItem(text))
        self._update_rel_cm()

    def _home_tab(self) -> QWidget:
        tab = QWidget(); layout = QVBoxLayout(tab)
        home = QGroupBox("Home  ( A10 D10 B50 M1000, direction, H1 or H0 )  as Find Home Switch.vi")
        home_row = QHBoxLayout(home)
        self.home_direction = QComboBox(); self.home_direction.addItems(["-", "+"])
        self.home_mode = QComboBox(); self.home_mode.addItems(["H1", "H0"])
        go_home = button("Home", "primary"); go_home.clicked.connect(self.home)
        for widget in (QLabel("Direction toward the home switch"), self.home_direction, QLabel("Mode"), self.home_mode):
            home_row.addWidget(widget)
        home_row.addStretch(); home_row.addWidget(go_home)
        layout.addWidget(home)
        slew = QGroupBox(f"Slew to a limit switch  ( +/-, S )  as Track Utilities CW/CCW Limit Switch, M ≤ {SLEW_MAX_SPEED}")
        slew_row = QHBoxLayout(slew)
        cw = button("Slew + (CW limit)"); cw.clicked.connect(lambda: self.slew("+"))
        ccw = button("Slew - (CCW limit)"); ccw.clicked.connect(lambda: self.slew("-"))
        slew_row.addWidget(cw); slew_row.addWidget(ccw); slew_row.addStretch()
        layout.addWidget(slew)
        note = QLabel(
            "Home starts motion at once and travels until the home switch; both H0 and H1 zero the position "
            "counter there. Slew runs at M until a hard limit stops it, then the page asks for a status refresh. "
            "A move away from home of more than 200 steps during Home aborts automatically."
        )
        note.setWordWrap(True); note.setObjectName("pageSubtitle")
        layout.addWidget(note); layout.addStretch()
        return tab

    def _advanced_tab(self) -> QWidget:
        tab = QWidget(); layout = QVBoxLayout(tab)
        z_row = QHBoxLayout()
        self.register_value = _spin(-8_388_608, 8_388_607, 0, 100, " steps")
        set_z = button("Set position register (Z)"); set_z.clicked.connect(self.set_register)
        z_row.addWidget(QLabel("New VP")); z_row.addWidget(self.register_value); z_row.addWidget(set_z); z_row.addStretch()
        layout.addLayout(z_row)
        raw_row = QHBoxLayout()
        self.raw_frames = QLineEdit()
        self.raw_frames.setPlaceholderText("Setter frames separated by spaces, e.g.  @0  CX  W  J20  P1500  +")
        send = button("Send frames"); send.clicked.connect(self.send_frames)
        raw_row.addWidget(QLabel("Driver.vi frames")); raw_row.addWidget(self.raw_frames, 1); raw_row.addWidget(send)
        layout.addLayout(raw_row)
        note = QLabel(
            "Z overwrites the position counter and clears the home reference. @ selects a controller address "
            "(this unit answers without one), CX changes the crystal setting, W waits. Frames that start motion "
            "(G, GF, H0, H1, S) are refused here; use the other tabs. SQUID commands are never valid on this port."
        )
        note.setWordWrap(True); note.setObjectName("pageSubtitle")
        layout.addWidget(note); layout.addStretch()
        return tab

    # -------------------------------------------------------------- state

    @property
    def busy(self) -> bool:
        return bool(self._workers)

    @property
    def is_open(self) -> bool:
        return self.motor is not None and self.motor.transport.is_open

    def _live(self) -> bool:
        return self.window.config.hardware_enabled and hardware_access_enabled()

    def refresh(self) -> None:
        live = self._live()
        if self.is_open:
            where = TRACK_PORT if isinstance(self.motor.transport, PySerialTransport) else "the simulator"
            self.mode_label.setText(f"Connected to {where}. {'LIVE MOTOR.' if where == TRACK_PORT else ''}")
        else:
            self.mode_label.setText(
                f"Hardware mode: Connect opens {TRACK_PORT} (SMC25, 1200 8N1)." if live else
                "Simulation: Connect opens a simulated SMC25. Start with LONG_CORE_HARDWARE=1 to drive the real motor."
            )
        motion_ok = (
            self.is_open and not self.busy and self.ready.isChecked() and self._status is not None
            and not self.motor.stop_failed and not self.motor.refresh_required
        )
        self.connect_button.setEnabled(not self.is_open and not self.busy)
        self.refresh_button.setEnabled(self.is_open and not self.busy)
        self.disconnect_button.setEnabled(self.is_open and not self.busy)
        self.ready.setEnabled(self.is_open)
        self.tabs.setEnabled(motion_ok)
        self.stop_button.setEnabled(self.is_open)
        self.abort_button.setEnabled(self.is_open)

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
            transport = SimulatedSmc25()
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
            return "Connected · identity and status verified", motor.read_full_status()

        self._start("status", open_and_read)

    def refresh_status(self) -> None:
        if self.is_open and not self.busy:
            motor = self.motor
            self._start("status", lambda: ("Status refreshed", motor.read_full_status()))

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
        self.ready.setChecked(False)
        for label in self.readouts.values():
            label.setText("—")
        self.result_label.setText("Disconnected.")
        self.refresh()
        return True

    # ------------------------------------------------------------ actions

    def _confirm(self, title: str, commands: tuple[str, ...], detail: str, operation) -> None:
        motor = self.motor
        if motor is None or not self.tabs.isEnabled():
            return
        frames = tuple(command.encode("ascii") + b"\r" for command in commands)
        rendered = "  ".join(f"{command}\\r" for command in commands)
        where = TRACK_PORT + " (LIVE MOTOR)" if isinstance(motor.transport, PySerialTransport) else "Simulation"
        answer = QMessageBox.question(
            self, f"{title} · {where}",
            f"{detail}\n\nFrames to send, in order:\n{rendered}\n\n"
            "Read-only queries (%, V…) are added for verification. STOP and ABORT stay live.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes or motor is not self.motor or not self.tabs.isEnabled():
            return
        authorization = MotionAuthorization(motor.transport, frozenset(frames))
        self.log.appendPlainText(f">>> {title}: {rendered}")

        def run():
            message = operation(authorization)
            return message, motor.read_full_status()

        self._start("command", run)

    def _fail(self, message: str) -> None:
        self.result_label.setText(message)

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
            return f"Settings verified · A {p.accel} / D {p.decel} / B {p.base} / M {p.max_speed}"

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
            return f"Move done · VP {start} → {result.position} ({result.position - start:+d}) · VG {result.remaining}"

        self._confirm(
            "Relative move", commands,
            f"Travel {steps} steps ({steps / self.window.config.track_geometry.steps_per_cm:.2f} cm) in the {direction} "
            f"direction from VP {start}. The motor starts as soon as {commands[-1]} is sent.", run,
        )

    def _absolute(self, target: int, wait: bool, title: str) -> None:
        try:
            commands = self.motor.absolute_commands(target, wait=wait)
        except Exception as exc:
            return self._fail(str(exc))
        start = self._status.status.position
        distance = abs(target - start)
        if distance > self.window.config.motor_test.max_relative_steps:
            return self._fail(f"Target is {distance} steps away; the limit is {self.window.config.motor_test.max_relative_steps}.")

        def run(auth):
            result = self.motor.move_absolute(target, wait=wait, authorization=auth)
            return f"{title} done · VP {start} → {result.position} · VG {result.remaining}"

        reference = "" if self.motor.homed else "\n\nNo home reference in this session: VP targets are relative to the current counter."
        self._confirm(
            title, commands, f"Move from VP {start} to VP {target} ({target - start:+d} steps).{reference}", run,
        )

    def move_absolute(self) -> None:
        self._absolute(self.abs_target.value(), self.abs_wait.isChecked(), "Absolute move")

    def _selected_station(self):
        row = self.stations.currentRow()
        if row < 0:
            self._fail("Select a station first.")
            return None
        return self.window.config.track_geometry.stations[row]

    def go_to_station(self) -> None:
        station = self._selected_station()
        if station is None:
            return
        target = cm_to_steps(station.position_cm, self.window.config.track_geometry)
        self._absolute(target, self.station_wait.isChecked(), f"Go to {station.name}")

    def _set_geometry(self, geometry, message: str) -> None:
        self.window.config = replace(self.window.config, track_geometry=geometry)
        self.window.instrument_state.set_geometry(geometry)
        self._load_stations()
        self.window.changed(message)

    def teach_station(self) -> None:
        station = self._selected_station()
        if station is None or self._status is None:
            return
        geometry = self.window.config.track_geometry
        position_cm = round(steps_to_cm(self._status.status.position, geometry), 3)
        answer = QMessageBox.question(
            self, "Set station position",
            f"Store {station.name} at {position_cm} cm (VP {self._status.status.position})? No command is sent.",
        )
        if answer == QMessageBox.StandardButton.Yes:
            try:
                self._set_geometry(geometry.with_station(station.name, position_cm), f"Motor test: {station.name} = {position_cm} cm")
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
                self._set_geometry(geometry.with_station(station.name, value), f"Motor test: {station.name} = {value} cm")
            except ValueError as exc:
                self._fail(str(exc))

    def save_scale(self) -> None:
        geometry = self.window.config.track_geometry
        try:
            updated = geometry.with_scale(self.scale.value())
        except ValueError as exc:
            return self._fail(str(exc))
        self._set_geometry(updated, f"Motor test: scale = {self.scale.value()} steps/cm")

    def home(self) -> None:
        direction = self.home_direction.currentText()
        mode = 1 if self.home_mode.currentText() == "H1" else 0
        allow_positive = False
        if direction == "+":
            answer = QMessageBox.question(
                self, "Positive home direction",
                "The expected home direction is -. Confirm you have seen that + leads toward the home switch.",
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            allow_positive = True
        commands = self.motor.home_commands(mode, direction=direction)

        def run(auth):
            result = self.motor.home(mode, direction=direction, allow_positive=allow_positive, authorization=auth)
            return f"Home found · VP {result.position} · poll {result.poll.value}"

        self._confirm(
            f"Home ({commands[-1]})", commands,
            f"Set the Find Home Switch profile, then seek home in the {direction} direction. "
            f"Current VP {self._status.status.position}. Motion starts as soon as {commands[-1]} is sent.", run,
        )

    def slew(self, direction: str) -> None:
        commands = self.motor.slew_commands(direction)
        limit = "CW" if direction == "+" else "CCW"

        def run(auth):
            result = self.motor.slew_to_limit(direction, authorization=auth)
            return f"{limit} limit reached · VP {result.position}. Refresh status before more motion."

        speed = self._status.status.profile.max_speed
        self._confirm(
            f"Slew to {limit} limit", commands,
            f"Run in the {direction} direction at M = {speed} steps/s until the {limit} hard limit stops the motor. "
            f"Refused if M > {SLEW_MAX_SPEED}.", run,
        )

    def set_register(self) -> None:
        value = self.register_value.value()
        commands = self.motor.position_register_commands(value)

        def run(auth):
            return f"Position register set · VP {self.motor.set_position_register(value, authorization=auth)}"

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
            return "Frames sent · " + ", ".join(f"{r.command} → poll {r.poll.value}" for r in results)

        self._confirm("Send Driver.vi frames", commands, "Send each frame and poll % after it. No travel starts.", run)

    def stop(self, name: str) -> None:
        if not self.is_open or name in self._workers:
            return
        action = self.motor.stop if name == "STOP" else self.motor.abort
        self.log.appendPlainText(f">>> {name}")

        def run():
            action()
            return f"{name} sent. Refresh status before more motion.", None

        self._start(name, run)

    # ------------------------------------------------------------ workers

    def _start(self, name: str, operation) -> None:
        worker = _Worker(operation, self)
        self._workers[name] = worker
        worker.result.connect(self._on_result)
        worker.finished.connect(self._on_finished)
        worker.finished.connect(worker.deleteLater)
        self.refresh()
        worker.start()

    def _on_result(self, message: str, ok: bool, status) -> None:
        self._capture_ok &= ok
        if status is not None:
            self._show_status(status)
        if not ok and self._status is None and self.motor is not None and not self.motor.transport.is_open:
            message = f"Could not connect · {message}"
        self.result_label.setText(message if ok else f"Failed · {message}")
        self.window.log_event(f"Motor test: {message}")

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
                self.result_label.setText(f"{self.result_label.text()} · STOP write failed: use the hardware stop, then retry ABORT.")
            if not self.motor.transport.is_open:
                self.motor.close_observer()
                self.motor = None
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
            "cm": f"{steps_to_cm(status.position, geometry):.2f} cm" + ("" if calibrated else " (uncal.)"),
            "vg": f"{status.remaining} steps",
            "vn": f"{full.programmed_steps} steps",
            "vi": f"{status.inputs:08b}",
            "vo": f"{full.outputs:08b}",
            "profile": f"{p.accel} / {p.decel} / {p.base} / {p.max_speed}",
            "homed": "homed this session" if self.motor and self.motor.homed else "not homed",
        }
        for key, text in values.items():
            self.readouts[key].setText(text)

    def _render_capture(self, capture) -> None:
        for step in capture.steps:
            flag = "" if step.ok else "  FAIL"
            reply = step.rx_text.replace("\r", "\\r").replace("\n", "\\n")
            note = f"  ({step.note})" if step.note else ""
            self.log.appendPlainText(f"TX {step.command + chr(92) + 'r':<12} RX {reply or '—':<18}{step.duration_ms:>5} ms{flag}{note}")
