"""Commissioning page: operator-gated hardware probing with raw capture."""

from __future__ import annotations

from typing import TYPE_CHECKING, Callable

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QFrame, QGroupBox, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QMessageBox, QPlainTextEdit, QScrollArea, QSpinBox, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from ..domain.twin import Provenance
from ..infrastructure.config import TRACK_PORT, ConfigValidationError, Subsystem
from ..infrastructure.probe import (
    ProbeSession,
    allowed_commands, iter_available_ports, squid_probe_state,
)
from ..infrastructure.serial_transport import (
    MotionAuthorization, PySerialTransport, hardware_access_enabled,
)
from ..infrastructure.simulated_smc25 import SimulatedSmc25
from ..services.track import TrackController
from .widgets import button, configure_table, page_title, set_status_pill, status_pill

if TYPE_CHECKING:
    from .main_window import MainWindow


class _ProbeWorker(QThread):
    captured = Signal(object)
    failed = Signal(str)

    def __init__(self, subsystem, profile, command, parent=None):
        super().__init__(parent)
        self.subsystem, self.profile, self.command = subsystem, profile, command

    def run(self):
        try:
            transport = PySerialTransport(self.profile)
            session = ProbeSession(self.subsystem, transport)
            self.captured.emit(session.run_custom(self.command) if self.command is not None else session.run())
        except Exception as exc:
            self.failed.emit(str(exc))


class _TrackWorker(QThread):
    result = Signal(str, bool)

    def __init__(self, operation: Callable[[], str], parent: QWidget):
        super().__init__(parent)
        self.operation = operation

    def run(self):
        try:
            self.result.emit(self.operation(), True)
        except Exception as exc:
            self.result.emit(str(exc), False)


class CommissioningPage(QWidget):
    """Probe each subsystem with read-only commands and capture raw replies."""

    _track_opened = Signal()

    def __init__(self, window: "MainWindow") -> None:
        super().__init__()
        self.window = window
        self._probe_worker = None
        self._track: TrackController | None = None
        self._track_session: tuple[Provenance, object] | None = None
        self._track_verified = False
        self._track_workers: dict[str, _TrackWorker] = {}
        self._track_capture_ok = True
        self._track_opened.connect(self.refresh, Qt.ConnectionType.QueuedConnection)
        shell = QVBoxLayout(self)
        shell.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        root = QVBoxLayout(content)
        root.setContentsMargins(0, 0, 6, 0)
        root.setSpacing(10)
        shell.addWidget(scroll)
        scroll.setWidget(content)
        heading, caption = page_title(
            "Commissioning",
            "Probe instruments with allowlisted ID/status commands and capture every byte. "
            "Expert raw commands bypass the allowlist and always require explicit confirmation.",
        )
        root.addWidget(heading); root.addWidget(caption); root.addSpacing(6)

        self.gate = QFrame(); self.gate.setObjectName("safetyCard")
        gate_layout = QHBoxLayout(self.gate)
        gate_layout.setContentsMargins(14, 10, 14, 10)
        gate_layout.setSpacing(10)
        self.gate_pill = status_pill("SIMULATED", "simulated")
        gate_layout.addWidget(self.gate_pill)
        self.gate_label = QLabel()
        self.gate_label.setWordWrap(True)
        gate_layout.addWidget(self.gate_label, 1)
        self.detect_button = button("Detect ports")
        self.detect_button.clicked.connect(self.detect_ports)
        gate_layout.addWidget(self.detect_button)
        root.addWidget(self.gate)

        self.table = QTableWidget(len(Subsystem), 5)
        self.table.setHorizontalHeaderLabels(
            ["Subsystem", "Port", "Baud (bps)", "Probe commands", "Last result"]
        )
        configure_table(self.table, row_height=40, stretch=True)
        self.table.setMinimumHeight(len(Subsystem) * 40 + 42)
        self._ports = ["UNASSIGNED", "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9"]
        self._port_controls: dict[Subsystem, QComboBox] = {}
        self._baud_controls: dict[Subsystem, QComboBox] = {}
        for row, subsystem in enumerate(Subsystem):
            profile = window.config.instruments.profile(subsystem)
            name_item = QTableWidgetItem(subsystem.value)
            name_item.setFlags(name_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.table.setItem(row, 0, name_item)
            port_box = QComboBox(); port_box.setEditable(True); port_box.addItems(self._ports)
            port_box.setCurrentText(profile.port or "UNASSIGNED")
            self._port_controls[subsystem] = port_box
            self.table.setCellWidget(row, 1, port_box)
            baud_choices = ["1200", "9600", "19200", "38400", "57600", "115200"]
            baud_box = QComboBox(); baud_box.addItems(baud_choices)
            if str(profile.baudrate) not in baud_choices:
                baud_box.addItem(str(profile.baudrate))
            baud_box.setCurrentText(str(profile.baudrate))
            self._baud_controls[subsystem] = baud_box
            self.table.setCellWidget(row, 2, baud_box)
            commands = ", ".join(sorted(allowed_commands(subsystem))) or "raw only"
            self.table.setItem(row, 3, QTableWidgetItem(commands))
            self.table.setItem(row, 4, QTableWidgetItem("not probed"))
        root.addWidget(self.table)

        controls = QHBoxLayout()
        self.probe_button = button("Run read-only probe", "primary")
        self.probe_button.clicked.connect(self.run_probe)
        controls.addWidget(self.probe_button)
        self.custom_input = QLineEdit()
        self.custom_input.setPlaceholderText("Raw command for the selected subsystem (recorded as custom)")
        controls.addWidget(self.custom_input, 1)
        self.custom_button = button("Send raw")
        self.custom_button.clicked.connect(self.send_raw)
        controls.addWidget(self.custom_button)
        self.save_button = button("Save configuration")
        self.save_button.clicked.connect(self.save_configuration)
        controls.addWidget(self.save_button)
        root.addLayout(controls)

        self._add_track_panel(root)

        self.log = QPlainTextEdit(); self.log.setReadOnly(True)
        self.log.setProperty("console", True)
        self.log.setMinimumHeight(120)
        self.log.setPlaceholderText("Select a subsystem and run a probe to inspect transmitted and received bytes.")
        root.addWidget(self.log, 1)
        self.refresh()

    # ------------------------------------------------------------------

    def refresh(self) -> None:
        enabled = self.window.config.hardware_enabled
        if enabled:
            set_status_pill(self.gate_pill, "LIVE", "live")
            self.gate_label.setText(
                "Hardware mode is enabled. The Track motor panel controls COM4 with operator confirmation."
            )
        else:
            set_status_pill(self.gate_pill, "SIMULATED", "simulated")
            self.gate_label.setText(
                "The Track motor panel runs in simulation. Start the application with "
                "LONG_CORE_HARDWARE=1 to commission COM4."
            )
        track_open = self._track is not None and self._track.transport.is_open
        probes_available = not self.busy and not track_open
        self.probe_button.setEnabled(enabled and probes_available)
        self.custom_button.setEnabled(enabled and probes_available)
        self.table.setEnabled(probes_available)
        self.save_button.setEnabled(probes_available)
        self.detect_button.setEnabled(probes_available)
        self.track_refresh.setEnabled(not self.busy)
        stop_failed = track_open and self._track.stop_failed
        self.track_close.setEnabled(track_open and not self.busy)
        self.track_ready.setEnabled(track_open and not self.busy)
        self.track_motion.setEnabled(
            track_open and self._track_verified and not self.busy
            and not stop_failed and not self._track.refresh_required and self.track_ready.isChecked()
        )
        self.track_go.setEnabled(self._track is not None and self._track.staged_move is not None)
        self.track_stop.setEnabled(track_open)
        self.track_abort.setEnabled(track_open)

    def _add_track_panel(self, root):
        panel = QGroupBox("Track motor")
        layout = QVBoxLayout(panel)
        status = QGroupBox("Status")
        status_row = QHBoxLayout(status)
        self.track_refresh = button("Refresh")
        self.track_refresh.clicked.connect(self._refresh_track_status)
        self.track_close = button("Close track")
        self.track_close.clicked.connect(self.close_track)
        self.track_status = QLabel("Open the track with Refresh.")
        self.track_status.setObjectName("monoStatus")
        self.track_status.setWordWrap(True)
        status_row.addWidget(self.track_refresh)
        status_row.addWidget(self.track_close)
        status_row.addWidget(self.track_status, 1)
        layout.addWidget(status)

        self.track_ready = QCheckBox("Operator at the instrument, track clear, ready to press STOP")
        self.track_ready.toggled.connect(self.refresh)
        layout.addWidget(self.track_ready)
        self.track_motion = QGroupBox("Motion")
        motion = QVBoxLayout(self.track_motion)
        profile_row = QHBoxLayout()
        move_row = QHBoxLayout()
        home_row = QHBoxLayout()
        motion.addLayout(profile_row)
        motion.addLayout(move_row)
        motion.addLayout(home_row)
        limits = self.window.config.track_commissioning
        self.track_accel = self._track_spin(profile_row, "A", limits.min_accel_decel, 127, 50)
        self.track_decel = self._track_spin(profile_row, "D", limits.min_accel_decel, 127, 50)
        self.track_base = self._track_spin(profile_row, "B", 50, limits.max_speed, 100)
        self.track_base.setSuffix(" st/s")
        self.track_speed = self._track_spin(profile_row, "M", 50, limits.max_speed, 200)
        self.track_speed.setSuffix(" st/s")
        set_profile = button("Set profile")
        set_profile.clicked.connect(self._set_track_profile)
        profile_row.addWidget(set_profile)
        profile_row.addStretch()
        self.track_steps = self._track_spin(
            move_row, "Steps", limits.min_relative_steps, limits.max_relative_steps, 100,
        )
        self.track_steps.setSuffix(" st")
        self.track_steps.setSingleStep(10)
        self.track_direction = QComboBox()
        self.track_direction.addItems(["+", "-"])
        self.track_direction.setAccessibleName("Move direction")
        move_row.addWidget(QLabel("Move direction"))
        move_row.addWidget(self.track_direction)
        stage = button("Stage move")
        stage.clicked.connect(self._stage_track_move)
        move_row.addWidget(stage)
        self.track_go = button("GO", "primary")
        self.track_go.clicked.connect(self._go_track)
        move_row.addWidget(self.track_go)
        move_row.addStretch()
        move_hint = QLabel("First move + away from home, then - back.")
        move_hint.setObjectName("mutedNote")
        motion.insertWidget(2, move_hint)
        self.track_home_direction = QComboBox()
        self.track_home_direction.addItems(["-", "+"])
        self.track_home_direction.setAccessibleName("Home direction (toward home switch)")
        home_row.addWidget(QLabel("Home direction (toward home switch)"))
        home_row.addWidget(self.track_home_direction)
        home = button("Home (H1)")
        home.clicked.connect(self._home_track)
        home_row.addWidget(home)
        home_row.addStretch()
        layout.addWidget(self.track_motion)

        stops = QHBoxLayout()
        self.track_result = QLabel()
        self.track_result.setObjectName("monoStatus")
        self.track_result.setWordWrap(True)
        stops.addWidget(self.track_result, 1)
        self.track_stop = button("STOP (Q)", "danger")
        self.track_stop.clicked.connect(lambda: self._stop_track("STOP"))
        self.track_abort = button("ABORT (.)", "danger")
        self.track_abort.clicked.connect(lambda: self._stop_track("ABORT"))
        for control in (self.track_stop, self.track_abort):
            control.setMinimumSize(112, 40)
            stops.addWidget(control)
        layout.addLayout(stops)
        root.addWidget(panel)

    @staticmethod
    def _track_spin(layout, label, low, high, initial):
        field = QSpinBox()
        field.setRange(low, high)
        field.setValue(initial)
        field.setAccessibleName(label)
        layout.addWidget(QLabel(label))
        layout.addWidget(field)
        return field

    def _refresh_track_status(self):
        if self.busy:
            return
        if self._track is None:
            motor_test = self.window.pages.get("Motor test") if hasattr(self.window, "pages") else None
            if motor_test is not None and motor_test.is_open:
                self.track_result.setText("Disconnect the Motor test page first; one motor session at a time.")
                return
            profile = self._profile_for(Subsystem.TRACK)
            if self.window.config.hardware_enabled and hardware_access_enabled():
                if not profile.port or profile.port.upper() != TRACK_PORT:
                    self.track_result.setText("Assign the Track motor to its verified COM4 port.")
                    return
                transport = PySerialTransport(profile)
                provenance = Provenance.LIVE
            else:
                transport = SimulatedSmc25()
                provenance = Provenance.SIMULATED
            store = self.window.instrument_state
            session = object()
            self._track_session = provenance, session
            self._track = TrackController(
                transport, self.window.config.track_commissioning,
                observer=lambda sample: store.publish_track_sample(
                    sample, provenance, source="commissioning", session=session,
                ),
            )
        track = self._track
        track_session = self._track_session
        self._track_verified = False

        def read():
            track.transport.open()
            self.window.instrument_state.open_track_source("commissioning", *track_session)
            self._track_opened.emit()
            identity = track.verify_identity()
            status = track.read_status()
            p = status.profile
            mode = track.transport.profile.port if isinstance(track.transport, PySerialTransport) else "Simulation"
            return (
                f"{mode} · ID {identity.controller_id}, rev {identity.revision} · "
                f"Poll {status.poll.value} · Position {status.position} steps · "
                f"Remaining {status.remaining} · Inputs {status.inputs:08b} · "
                f"A {p.accel} / D {p.decel} / B {p.base} / M {p.max_speed}"
            )

        self._start_track_worker("status", read)

    def close_track(self):
        if self.track_busy:
            return False
        if self._track is not None:
            self._track.transport.close()
            self.window.instrument_state.close_track_source("commissioning", *self._track_session)
            self._track.close_observer()
            self._track = None
            self._track_session = None
        self._track_verified = False
        self.track_ready.setChecked(False)
        self.track_status.setText("Open the track with Refresh.")
        self.track_result.clear()
        self.refresh()
        return True

    def _confirm_track(self, title, commands, detail, operation):
        track = self._track
        if not self.track_motion.isEnabled() or track is None:
            return
        frames = tuple(command.encode("ascii") + b"\r" for command in commands)
        rendered = ", ".join(repr(frame.decode("ascii")) for frame in frames)
        mode = ("COM4" if isinstance(track.transport, PySerialTransport) else "Simulation")
        answer = QMessageBox.question(
            self, f"{title} · {mode}",
            f"{detail}\n\nAuthorized TX frames: {rendered}\n"
            "The controller will also be queried for verification.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes or self.busy or track is not self._track:
            return
        if not self.track_motion.isEnabled():
            return
        authorization = MotionAuthorization(track.transport, frozenset(frames))
        self._start_track_worker("motion", lambda: operation(authorization))

    def _set_track_profile(self):
        track = self._track
        values = tuple(field.value() for field in (
            self.track_accel, self.track_decel, self.track_base, self.track_speed,
        ))
        try:
            commands = track.profile_commands(*values)
        except ValueError as exc:
            self.track_result.setText(str(exc))
            return

        def set_profile(auth):
            p = track.set_profile(*values, authorization=auth)
            return f"Profile verified · A {p.accel} / D {p.decel} / B {p.base} / M {p.max_speed}"

        self._confirm_track("Set track profile", commands, "Write the profile and read back A, D, B and M.", set_profile)

    def _stage_track_move(self):
        track = self._track
        steps, direction = self.track_steps.value(), self.track_direction.currentText()
        try:
            commands = track.stage_commands(steps, direction)
        except ValueError as exc:
            self.track_result.setText(str(exc))
            return

        def stage(auth):
            result = track.stage_relative_move(steps, direction, authorization=auth)
            return f"Staged {result.signed_steps:+d} steps · VN verified {result.steps} · Press GO to move"

        self._confirm_track("Stage track move", commands, "Set direction and N, then verify VN. Travel is zero.", stage)

    def _go_track(self):
        track = self._track
        staged = track.staged_move
        if staged is None:
            return

        def go(auth):
            result = track.go(authorization=auth)
            return f"Move complete · Poll {result.poll.value} · VP {result.position} · VG {result.remaining}"

        expectation = "+ should increase VP." if staged.direction == "+" else "- should decrease VP."
        self._confirm_track(
            "Move track", ("G",), f"Expected travel {staged.signed_steps:+d} steps. {expectation}", go,
        )

    def _home_track(self):
        track = self._track
        if track is None or not self.track_motion.isEnabled():
            return
        position = track.last_position
        if position is None:
            self.track_result.setText("Refresh to read the current VP before Home.")
            return
        direction = self.track_home_direction.currentText()
        allow_positive = False
        if direction == "+":
            answer = QMessageBox.question(
                self, "Confirm positive home direction",
                "The expected home direction is -. Confirm you have verified that + leads "
                "toward the home switch on this instrument.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes or track is not self._track:
                return
            allow_positive = True
        expected_change = "increase" if allow_positive else "decrease"

        def home(auth):
            result = track.home(direction=direction, allow_positive=allow_positive, authorization=auth)
            return f"Home established · Poll {result.poll.value} · VP {result.position} · VG {result.remaining}"

        self._confirm_track(
            "Home track", track.home_commands(direction=direction),
            f"Current VP = {position} steps (last read). VP should {expected_change} toward 0.\n\n"
            f"H1 starts motion immediately in the {direction} direction and seeks the home switch. "
            "Confirm that the selected direction leads to the home switch before proceeding.",
            home,
        )

    def _stop_track(self, name):
        if self._track is None or not self._track.transport.is_open or name in self._track_workers:
            return
        action = self._track.stop if name == "STOP" else self._track.abort

        def stop():
            action()
            return f"{name} sent"

        self._start_track_worker(name, stop)

    @property
    def track_busy(self):
        return bool(self._track_workers)

    def _start_track_worker(self, name, operation):
        worker = _TrackWorker(operation, self)
        self._track_workers[name] = worker
        worker.result.connect(self._track_result_ready)
        worker.finished.connect(self._track_finished)
        worker.finished.connect(worker.deleteLater)
        self.refresh()
        worker.start()

    def _track_result_ready(self, message, ok):
        name = next(name for name, worker in self._track_workers.items() if worker is self.sender())
        if name == "status" and ok:
            self._track_verified = True
        else:
            if name in {"STOP", "ABORT"} and not ok:
                message = f"{name} write failed · {message}"
            self.track_result.setText(message)
        if self._track.refresh_required:
            self.track_status.setText("Refresh track status before more motion.")
        elif name == "status" and ok:
            self.track_status.setText(message)
        self._track_capture_ok &= ok

    def _track_finished(self):
        for name, worker in self._track_workers.items():
            if worker is self.sender():
                del self._track_workers[name]
                break
        if not self.track_busy:
            if self._track.stop_failed:
                self.track_result.setText(
                    f"{self.track_result.text()} · Stop write failed. Use the instrument stop and retry ABORT."
                )
            capture = self._track.drain_capture(ok=self._track_capture_ok)
            self._track_capture_ok = True
            if not self._track.transport.is_open:
                self._track = None
            if capture is not None:
                self._capture_ready(capture)
        self.refresh()

    def detect_ports(self) -> None:
        found = sorted(iter_available_ports())
        if not found:
            QMessageBox.information(self, "Port detection", "No serial ports detected.")
            return
        self._ports = found + [port for port in self._ports if port not in found]
        for box in self._port_controls.values():
            current = box.currentText()
            box.clear(); box.addItems(self._ports); box.setCurrentText(current)
        self.log.appendPlainText(f"Detected ports: {', '.join(found)}")

    def _selected_subsystem(self) -> Subsystem | None:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            QMessageBox.information(self, "Select a subsystem", "Select one row first.")
            return None
        return Subsystem(self.table.item(rows[0].row(), 0).text())

    def _profile_for(self, subsystem: Subsystem):
        from dataclasses import replace
        port = self._port_controls[subsystem].currentText().strip()
        return replace(self.window.config.instruments.profile(subsystem),
                       port=None if port == "UNASSIGNED" or not port else port,
                       baudrate=int(self._baud_controls[subsystem].currentText()))

    def run_probe(self) -> None:
        subsystem = self._selected_subsystem()
        if subsystem is None:
            return
        profile = self._profile_for(subsystem)
        if profile.port is None:
            QMessageBox.warning(self, "Port required", "Assign a verified serial port first.")
            return
        commands = sorted(allowed_commands(subsystem))
        detail = ", ".join(commands) if commands else "no recovered commands — use raw"
        answer = QMessageBox.question(
            self,
            f"Probe {subsystem.value} on {profile.port}?",
            f"Read-only commands: {detail}\n\n"
            f"Port {profile.port} at {profile.baudrate} baud will be opened "
            f"briefly and every reply captured. Continue?",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._start_probe(subsystem, profile)

    def send_raw(self) -> None:
        subsystem = self._selected_subsystem()
        if subsystem is None:
            return
        command = self.custom_input.text().strip()
        if not command:
            QMessageBox.information(self, "Raw command", "Enter a command first.")
            return
        profile = self._profile_for(subsystem)
        answer = QMessageBox.question(
            self,
            f"Send raw {command!r} to {subsystem.value}?",
            "This is an unverified command. It will be recorded as 'custom' in "
            "the capture. The probe allowlist will not protect you from typos — "
            "make sure it is a status/ID query, not motion or treatment.\n\n"
            f"Port {profile.port} at {profile.baudrate} baud. Continue?",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._start_probe(subsystem, profile, command)

    @property
    def busy(self):
        return self._probe_worker is not None or self.track_busy

    def _start_probe(self, subsystem, profile, command=None):
        if self.busy or self._track is not None or not self.window.config.hardware_enabled:
            return
        if profile.port is None:
            QMessageBox.warning(self, "Port required", "Assign a verified serial port first.")
            return
        worker = _ProbeWorker(subsystem, profile, command, self)
        self._probe_worker = worker
        worker.captured.connect(self._capture_ready)
        worker.failed.connect(lambda message: QMessageBox.critical(self, "Probe failed", message))
        worker.finished.connect(self._probe_finished)
        worker.finished.connect(worker.deleteLater)
        self.refresh()
        self.log.appendPlainText(f"Probing {subsystem.value} on {profile.port}...")
        worker.start()

    def _capture_ready(self, capture):
        squid = squid_probe_state(capture)
        if squid is not None:
            self.window.instrument_state.publish_squid(squid)
        try:
            saved = self.window.repository.save_probe_capture(capture)
        except OSError as exc:
            QMessageBox.critical(self, "Capture save failed", str(exc))
            self._render_capture(capture)
            return
        self._render_capture(capture)
        self.table.item(self._subsystem_row(Subsystem(capture.subsystem)), 4).setText("OK" if capture.ok else "mismatch/timeout")
        self.window.log_event(f"Probe capture saved: {saved.name}")

    def _probe_finished(self):
        self._probe_worker = None
        self.refresh()

    def save_configuration(self) -> None:
        from dataclasses import replace
        from ..infrastructure.config import SerialProfile

        profiles: dict[Subsystem, SerialProfile] = {}
        for subsystem in Subsystem:
            profiles[subsystem] = self._profile_for(subsystem)
        try:
            instruments = type(self.window.config.instruments)(profiles=profiles)
        except ConfigValidationError as exc:
            QMessageBox.critical(self, "Invalid configuration", str(exc))
            return
        self.window.config = replace(self.window.config, instruments=instruments)
        self.window.changed("Saved instrument configuration")

    # ------------------------------------------------------------------

    def _subsystem_row(self, subsystem: Subsystem) -> int:
        return list(Subsystem).index(subsystem)

    def _render_capture(self, capture) -> None:
        self.log.clear()
        self.log.appendPlainText(
            f"{capture.subsystem} on {capture.profile.get('port')} at "
            f"{capture.profile.get('baudrate')} baud — {capture.started_at}"
        )
        for step in (*capture.steps, *capture.custom):
            status = "ok" if step.ok else "FAIL"
            self.log.appendPlainText("")
            self.log.appendPlainText(f"[{status}] {step.name}: {step.command!r}")
            self.log.appendPlainText(f"  TX {step.tx_hex}")
            self.log.appendPlainText(f"  RX {step.rx_hex}  ({step.rx_bytes} bytes)")
            if step.rx_text:
                self.log.appendPlainText(f"  as text: {step.rx_text!r}")
            if step.note:
                self.log.appendPlainText(f"  note: {step.note}")
        self.log.appendPlainText("")
        self.log.appendPlainText("Capture saved to the workspace probes/ folder.")
