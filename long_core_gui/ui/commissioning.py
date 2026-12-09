"""Commissioning page: operator-gated hardware probing with raw capture."""

from __future__ import annotations

from typing import TYPE_CHECKING, Callable

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QMessageBox, QPlainTextEdit, QScrollArea, QSpinBox, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from ..domain.twin import Provenance
from ..infrastructure.config import TRACK_PORT, ConfigValidationError, Subsystem
from ..infrastructure.probe import (
    PROBE_PLANS, ProbeSession,
    allowed_commands, iter_available_ports, squid_probe_state,
)
from ..infrastructure.serial_transport import (
    MotionAuthorization, PySerialTransport, hardware_access_enabled,
)
from ..infrastructure.simulated_smc25 import SimulatedSmc25
from ..services.track import TrackController
from .widgets import PageHeader, WorkPanel, button, chip, configure_table, notice, set_chip, set_dynamic_property

if TYPE_CHECKING:
    from .main_window import MainWindow


# Plain names for the serial subsystems; the enum value stays in the item data.
_SUBSYSTEM_LABELS = {
    Subsystem.TRACK: "Track motor (SMC25)",
    Subsystem.SQUID: "SQUID electronics",
    Subsystem.MS: "Susceptibility meter (MS)",
    Subsystem.DG: "AF degausser (DG)",
    Subsystem.ARM: "ARM bias (ARM)",
    Subsystem.IRM: "IRM pulse magnet",
    Subsystem.FURNACE: "Furnace",
}
_NOT_ASSIGNED = "Not assigned"
_NOT_ASSIGNED_VALUES = {"", "UNASSIGNED", _NOT_ASSIGNED.upper()}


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


class _CollapsibleSection(QFrame):
    """A titled panel whose body is hidden until the operator opens it."""

    def __init__(self, title: str, summary: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("workPanel")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 10, 12, 10)
        outer.setSpacing(6)
        head = QHBoxLayout()
        head.setSpacing(8)
        self.title = QLabel(title)
        self.title.setObjectName("panelTitle")
        head.addWidget(self.title)
        head.addStretch(1)
        self.toggle = button("Show", "tertiary")
        self.toggle.setAccessibleName(f"Show or hide {title}")
        self.toggle.clicked.connect(lambda: self.set_expanded(not self.expanded))
        head.addWidget(self.toggle)
        outer.addLayout(head)
        self.summary = QLabel(summary)
        self.summary.setObjectName("mutedNote")
        self.summary.setWordWrap(True)
        outer.addWidget(self.summary)
        self.body_widget = QWidget()
        self.body = QVBoxLayout(self.body_widget)
        self.body.setContentsMargins(0, 6, 0, 0)
        self.body.setSpacing(10)
        self.body_widget.setVisible(False)
        outer.addWidget(self.body_widget)

    @property
    def expanded(self) -> bool:
        return not self.body_widget.isHidden()

    def set_expanded(self, expanded: bool) -> None:
        self.body_widget.setVisible(expanded)
        self.toggle.setText("Hide" if expanded else "Show")


def _sub_heading(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("fieldLabel")
    return label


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
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        root = QVBoxLayout(content)
        root.setContentsMargins(0, 0, 6, 0)
        root.setSpacing(12)
        shell.addWidget(scroll)
        scroll.setWidget(content)

        # Header: what the page is for, plus the three common actions.
        self.header = PageHeader(
            "Commissioning",
            "Check that each instrument answers on its serial port. Probes send only "
            "read-only queries and save every byte.",
        )
        self.detect_button = button("Detect ports", tooltip="List the serial ports Windows can see")
        self.detect_button.clicked.connect(self.detect_ports)
        self.save_button = button("Save configuration", tooltip="Save the port and baud rate choices")
        self.save_button.clicked.connect(self.save_configuration)
        self.probe_button = button(
            "Run read-only probe", "primary",
            tooltip="Open the selected instrument's port briefly and send its read-only queries",
        )
        self.probe_button.clicked.connect(self.run_probe)
        for control in (self.detect_button, self.save_button, self.probe_button):
            self.header.add_action(control)
        self.gate_pill = chip("Simulated", "warning")
        self.header.add_chip(self.gate_pill)
        root.addWidget(self.header)

        self.gate = notice("", "accent")
        self.gate_label = self.gate.label
        root.addWidget(self.gate)

        # Serial ports: one row per instrument.
        ports_panel = WorkPanel("Serial ports")
        ports_hint = QLabel("Select an instrument, check its port and baud rate, then run the read-only probe.")
        ports_hint.setObjectName("mutedNote")
        ports_hint.setWordWrap(True)
        ports_panel.body.addWidget(ports_hint)
        self.table = QTableWidget(len(Subsystem), 5)
        self.table.setHorizontalHeaderLabels(
            ["Instrument", "Port", "Baud rate", "Read-only probe", "Last result"]
        )
        configure_table(self.table, row_height=40, stretch=True)
        header = self.table.horizontalHeader()
        header.setMinimumSectionSize(90)
        for column, width in ((1, 164), (2, 112)):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Fixed)
            self.table.setColumnWidth(column, width)
        self.table.setMinimumHeight(len(Subsystem) * 40 + 42)
        self._ports = [_NOT_ASSIGNED, "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9"]
        self._port_controls: dict[Subsystem, QComboBox] = {}
        self._baud_controls: dict[Subsystem, QComboBox] = {}
        for row, subsystem in enumerate(Subsystem):
            profile = window.config.instruments.profile(subsystem)
            name_item = QTableWidgetItem(_SUBSYSTEM_LABELS.get(subsystem, subsystem.value))
            name_item.setData(Qt.ItemDataRole.UserRole, subsystem.value)
            name_item.setFlags(name_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.table.setItem(row, 0, name_item)
            port_box = QComboBox(); port_box.setEditable(True); port_box.addItems(self._ports)
            # The global QLineEdit padding would double up inside the editable combo.
            port_box.lineEdit().setStyleSheet("padding: 0; border: none; background: transparent;")
            port_box.setCurrentText(profile.port or _NOT_ASSIGNED)
            port_box.lineEdit().setCursorPosition(0)
            port_box.setAccessibleName(f"{_SUBSYSTEM_LABELS.get(subsystem, subsystem.value)} port")
            self._port_controls[subsystem] = port_box
            self.table.setCellWidget(row, 1, port_box)
            baud_choices = ["1200", "9600", "19200", "38400", "57600", "115200"]
            baud_box = QComboBox(); baud_box.addItems(baud_choices)
            if str(profile.baudrate) not in baud_choices:
                baud_box.addItem(str(profile.baudrate))
            baud_box.setCurrentText(str(profile.baudrate))
            baud_box.setAccessibleName(f"{_SUBSYSTEM_LABELS.get(subsystem, subsystem.value)} baud rate")
            self._baud_controls[subsystem] = baud_box
            self.table.setCellWidget(row, 2, baud_box)
            steps = PROBE_PLANS.get(subsystem, ())
            if steps:
                probe_text = ", ".join(step.name.replace("-", " ") for step in steps)
                probe_text = probe_text[:1].upper() + probe_text[1:]
                probe_tip = "Sends: " + "; ".join(
                    f"{step.command} ({step.description})" for step in steps
                )
            else:
                probe_text = "None recovered"
                probe_tip = "No read-only query is known; use a raw command under Engineering"
            commands_item = QTableWidgetItem(probe_text)
            commands_item.setToolTip(probe_tip)
            self.table.setItem(row, 3, commands_item)
            self.table.setItem(row, 4, QTableWidgetItem("Not probed"))
        ports_panel.body.addWidget(self.table)
        root.addWidget(ports_panel)

        # Probe capture: the bytes of the last probe in the light console style.
        capture_panel = WorkPanel("Probe capture")
        capture_hint = QLabel(
            "Bytes sent (TX) and received (RX) by the last probe. Every capture is also saved "
            "in the workspace probes folder."
        )
        capture_hint.setObjectName("mutedNote")
        capture_hint.setWordWrap(True)
        capture_panel.body.addWidget(capture_hint)
        self.log = QPlainTextEdit(); self.log.setReadOnly(True)
        self.log.setProperty("console", True)
        self.log.setMinimumHeight(140)
        self.log.setPlaceholderText("Run a probe to see the bytes sent and received.")
        capture_panel.body.addWidget(self.log, 1)
        root.addWidget(capture_panel)

        # Engineering: raw commands outside the allowlist.
        self.raw_section = _CollapsibleSection(
            "Raw command (engineering)",
            "Send one typed command to the selected instrument. For commissioning only.",
        )
        raw_warning = notice(
            "Raw commands bypass the read-only allowlist. Each one asks for confirmation before it "
            "is sent and is saved in the capture as custom. Send only ID or status queries, never "
            "motion, degauss or treatment commands.",
            "warning",
        )
        self.raw_section.body.addWidget(raw_warning)
        raw_row = QHBoxLayout()
        raw_row.setSpacing(8)
        self.custom_input = QLineEdit()
        self.custom_input.setPlaceholderText("Command for the selected instrument")
        self.custom_input.setAccessibleName("Raw command")
        raw_row.addWidget(self.custom_input, 1)
        self.custom_button = button("Send raw command", "secondary", tooltip="Asks for confirmation before sending")
        self.custom_button.clicked.connect(self.send_raw)
        raw_row.addWidget(self.custom_button)
        self.raw_section.body.addLayout(raw_row)
        root.addWidget(self.raw_section)

        self._add_track_panel(root)
        root.addStretch(1)
        self.refresh()

    # ------------------------------------------------------------------

    def refresh(self) -> None:
        enabled = self.window.config.hardware_enabled
        if enabled:
            set_chip(self.gate_pill, "Live hardware", "accent")
            set_dynamic_property(self.gate, "tone", "warning")
            self.gate_label.setText(
                "Hardware mode is on. Probes open real serial ports, and the track motor panel "
                "below drives COM4 after operator confirmation."
            )
        else:
            set_chip(self.gate_pill, "Simulated", "warning")
            set_dynamic_property(self.gate, "tone", "accent")
            self.gate_label.setText(
                "Simulation only: probes are off and the track motor panel uses a simulated "
                "controller. Start the app with LONG_CORE_HARDWARE=1 to commission the instrument."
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
        # Keep Stop and Abort on screen whenever the track is open or a worker runs.
        if track_open or self.track_busy:
            self.track_section.set_expanded(True)
        self.track_section.toggle.setEnabled(not (track_open or self.track_busy))

    def _add_track_panel(self, root):
        self.track_section = _CollapsibleSection(
            "Track motor (engineering)",
            "For everyday moves and homing use the Motor page. This is the original SMC25 "
            "commissioning panel; every motion asks for confirmation.",
        )
        layout = self.track_section.body

        layout.addWidget(_sub_heading("Connection"))
        status_row = QHBoxLayout()
        status_row.setSpacing(8)
        self.track_refresh = button("Refresh status", tooltip="Open the track and read ID, poll, position and profile")
        self.track_refresh.clicked.connect(self._refresh_track_status)
        self.track_close = button("Close track")
        self.track_close.clicked.connect(self.close_track)
        status_row.addWidget(self.track_refresh)
        status_row.addWidget(self.track_close)
        status_row.addStretch(1)
        layout.addLayout(status_row)
        self.track_status = QLabel("Not open. Refresh status opens the track.")
        self.track_status.setObjectName("monoStatus")
        self.track_status.setWordWrap(True)
        self.track_status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.track_status)

        self.track_ready = QCheckBox("Operator is at the instrument, the track is clear and Stop is within reach")
        self.track_ready.toggled.connect(self.refresh)
        layout.addWidget(self.track_ready)

        self.track_motion = QWidget()
        motion = QVBoxLayout(self.track_motion)
        motion.setContentsMargins(0, 0, 0, 0)
        motion.setSpacing(8)
        limits = self.window.config.track_commissioning

        motion.addWidget(_sub_heading("Motion profile"))
        profile_grid = QGridLayout()
        profile_grid.setHorizontalSpacing(8)
        profile_grid.setVerticalSpacing(6)
        self.track_accel = self._track_spin(profile_grid, 0, 0, "Acceleration (A)", limits.min_accel_decel, 127, 50)
        self.track_decel = self._track_spin(profile_grid, 0, 1, "Deceleration (D)", limits.min_accel_decel, 127, 50)
        self.track_base = self._track_spin(profile_grid, 1, 0, "Base speed (B)", 50, limits.max_speed, 100)
        self.track_base.setSuffix(" st/s")
        self.track_speed = self._track_spin(profile_grid, 1, 1, "Max speed (M)", 50, limits.max_speed, 200)
        self.track_speed.setSuffix(" st/s")
        profile_grid.setColumnStretch(4, 1)
        motion.addLayout(profile_grid)
        profile_row = QHBoxLayout()
        set_profile = button("Set profile", tooltip="Write A, D, B and M, then read them back")
        set_profile.clicked.connect(self._set_track_profile)
        profile_row.addWidget(set_profile)
        profile_row.addStretch()
        motion.addLayout(profile_row)

        motion.addWidget(_sub_heading("Relative move"))
        move_row = QHBoxLayout()
        move_row.setSpacing(8)
        move_row.addWidget(QLabel("Steps"))
        self.track_steps = QSpinBox()
        self.track_steps.setRange(limits.min_relative_steps, limits.max_relative_steps)
        self.track_steps.setValue(100)
        self.track_steps.setAccessibleName("Steps")
        self.track_steps.setSuffix(" st")
        self.track_steps.setSingleStep(10)
        move_row.addWidget(self.track_steps)
        self.track_direction = QComboBox()
        self.track_direction.addItems(["+", "-"])
        self.track_direction.setAccessibleName("Move direction")
        move_row.addWidget(QLabel("Direction"))
        move_row.addWidget(self.track_direction)
        stage = button("Stage move", tooltip="Set direction and step count; the track does not move yet")
        stage.clicked.connect(self._stage_track_move)
        move_row.addWidget(stage)
        self.track_go = button("Go", tooltip="Start the staged move (sends G)")
        self.track_go.clicked.connect(self._go_track)
        move_row.addWidget(self.track_go)
        move_row.addStretch()
        motion.addLayout(move_row)
        move_hint = QLabel("Make the first move + (away from home), then - to come back.")
        move_hint.setObjectName("mutedNote")
        move_hint.setWordWrap(True)
        motion.addWidget(move_hint)

        motion.addWidget(_sub_heading("Home"))
        home_row = QHBoxLayout()
        home_row.setSpacing(8)
        self.track_home_direction = QComboBox()
        self.track_home_direction.addItems(["-", "+"])
        self.track_home_direction.setAccessibleName("Home direction (toward home switch)")
        home_row.addWidget(QLabel("Direction toward the home switch"))
        home_row.addWidget(self.track_home_direction)
        home = button("Home", tooltip="Seek the home switch (sends H1); asks for confirmation")
        home.clicked.connect(self._home_track)
        home_row.addWidget(home)
        home_row.addStretch()
        motion.addLayout(home_row)
        layout.addWidget(self.track_motion)

        stops = QHBoxLayout()
        stops.setSpacing(8)
        self.track_result = QLabel()
        self.track_result.setObjectName("monoStatus")
        self.track_result.setWordWrap(True)
        self.track_result.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        stops.addWidget(self.track_result, 1)
        self.track_stop = button("Stop", "danger", tooltip="Stop the move (sends Q)")
        self.track_stop.clicked.connect(lambda: self._stop_track("STOP"))
        self.track_abort = button("Abort", "danger", tooltip="Stop immediately (sends .)")
        self.track_abort.clicked.connect(lambda: self._stop_track("ABORT"))
        for control in (self.track_stop, self.track_abort):
            control.setMinimumSize(112, 40)
            stops.addWidget(control)
        layout.addLayout(stops)
        root.addWidget(self.track_section)

    @staticmethod
    def _track_spin(grid, row, pair, label, low, high, initial):
        field = QSpinBox()
        field.setRange(low, high)
        field.setValue(initial)
        field.setAccessibleName(label)
        caption = QLabel(label)
        caption.setObjectName("fieldLabel")
        grid.addWidget(caption, row, pair * 2)
        grid.addWidget(field, row, pair * 2 + 1)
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
                f"{mode}; ID {identity.controller_id}, rev {identity.revision}; "
                f"poll {status.poll.value}; position {status.position} steps; "
                f"remaining {status.remaining}; inputs {status.inputs:08b}; "
                f"A {p.accel}, D {p.decel}, B {p.base}, M {p.max_speed}"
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
        self.track_status.setText("Not open. Refresh status opens the track.")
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
            self, f"{title} ({mode})",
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
            return f"Profile verified: A {p.accel}, D {p.decel}, B {p.base}, M {p.max_speed}"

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
            return f"Staged {result.signed_steps:+d} steps; VN verified {result.steps}. Press Go to move."

        self._confirm_track("Stage track move", commands, "Set direction and N, then verify VN. Travel is zero.", stage)

    def _go_track(self):
        track = self._track
        staged = track.staged_move
        if staged is None:
            return

        def go(auth):
            result = track.go(authorization=auth)
            return f"Move complete; poll {result.poll.value}; VP {result.position}; VG {result.remaining}"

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
            return f"Home established; poll {result.poll.value}; VP {result.position}; VG {result.remaining}"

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
            return f"{name.capitalize()} sent"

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
                message = f"{name.capitalize()} write failed: {message}"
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
                    f"{self.track_result.text()} Stop write failed. Use the instrument stop and retry Abort."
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
            QMessageBox.information(self, "Select an instrument", "Select one row in the port table first.")
            return None
        return Subsystem(self.table.item(rows[0].row(), 0).data(Qt.ItemDataRole.UserRole))

    def _profile_for(self, subsystem: Subsystem):
        from dataclasses import replace
        port = self._port_controls[subsystem].currentText().strip()
        return replace(self.window.config.instruments.profile(subsystem),
                       port=None if port.upper() in _NOT_ASSIGNED_VALUES else port,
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
        detail = ", ".join(commands) if commands else "none recovered; use a raw command"
        answer = QMessageBox.question(
            self,
            f"Probe {_SUBSYSTEM_LABELS.get(subsystem, subsystem.value)} on {profile.port}?",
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
            f"Send raw {command!r} to {_SUBSYSTEM_LABELS.get(subsystem, subsystem.value)}?",
            "This is an unverified command. It will be recorded as 'custom' in "
            "the capture. The probe allowlist will not protect you from typos; "
            "make sure it is a status or ID query, not motion or treatment.\n\n"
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
        self.table.item(self._subsystem_row(Subsystem(capture.subsystem)), 4).setText("OK" if capture.ok else "Mismatch or timeout")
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
            f"{capture.profile.get('baudrate')} baud, {capture.started_at}"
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
        self.log.appendPlainText("Capture saved to the workspace probes folder.")
