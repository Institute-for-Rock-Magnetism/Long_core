"""Main application shell and orchestration."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from functools import partial
from uuid import uuid4
import logging
from pathlib import Path

from PySide6.QtCore import QSettings, QSize, Qt, QUrl
from PySide6.QtGui import QActionGroup, QCloseEvent, QDesktopServices, QIcon, QKeySequence
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QMainWindow, QMessageBox, QPushButton,
    QStackedWidget, QStatusBar, QVBoxLayout, QWidget,
)

from ..services import run_processing
from ..services.dat_writer import treatment_columns, write_dat
from ..domain import Action, ActionBuilder, ActionOpcode, DomainValidationError, HomingPolicy, MoveTarget, QueuePlan, QueueStep
from ..domain.tray import TrayTarget, TrayTargetKind, is_tray_run, tray_steps
from ..domain.track_setup import missing_setup
from ..domain.travel import check_run_travel
from ..domain.twin import StationKind, TrackGeometry
from ..infrastructure import ApplicationConfig
from ..services.run_engine import RunEngine
from ..services import hardware_run as hw
from ..services.hardware_engine import HardwareRunWorker, OperatorRequest
from .hardware_run_dialogs import OfflinePauseDialog, RunConfirmationDialog, TreatmentConfirmationDialog
from ..services.storage import WorkspaceRepository
from ..services.twin_feed import InstrumentStateStore
from .data_page import DataPage
from .database_page import DatabasePage
from .database_session import DatabaseSession
from .icons import nav_icon
from .theme import DARK_THEME, LIGHT_THEME, apply_theme, load_saved_theme, save_theme, style_token
from .widgets import GlassCanvas, HeaderUpdateButton, set_dynamic_property
from .commissioning import CommissioningPage
from .motor_test import SPEEDS, MotorTestPage
from .track_setup import TrackSetupPage
from .pages import InstrumentsPage, LogsPage, OverviewPage, QueuePage, RunPage
from .results_page import ResultsPage
from .twin import InstrumentTwinPage


class MainWindow(QMainWindow):
    def __init__(
        self,
        config: ApplicationConfig,
        repository: WorkspaceRepository,
        logger: logging.Logger,
        *,
        settings: QSettings | None = None,
    ) -> None:
        super().__init__()
        self.config, self.repository, self.logger = config, repository, logger
        self._ui_settings = settings
        self.theme_mode = load_saved_theme(settings)
        self.queue_steps: list[QueueStep] = []
        self.results: list[dict[str, object]] = []
        self.homing = HomingPolicy.EVERY_QUEUE
        self.events: list[str] = []
        self._close_pending = False
        self._run_record = None
        self.instrument_state = InstrumentStateStore(config.track_geometry)
        self.database_session = DatabaseSession(self)
        self.engine = RunEngine(self, self.instrument_state, config.simulation_speed)
        self.engine.action_started.connect(self._on_action)
        self.engine.measurement_ready.connect(self._on_measurement)
        self.engine.progress_changed.connect(self._on_progress)
        self.engine.state_changed.connect(self._on_state)
        self.engine.failed.connect(self._on_failure)
        self.engine.finished.connect(self._on_finished)
        self.engine.checkpoint.connect(self._checkpoint)
        # Homing and click-to-move run on their own engine so they never touch
        # the Run page, run records or results.
        self.motion = RunEngine(self, self.instrument_state, config.simulation_speed)
        self._motion_job = ""
        self.motion.failed.connect(lambda message: self.log_event(f"Track motion failed: {message}", logging.ERROR))
        self.motion.finished.connect(self._on_motion_finished)
        self.setWindowTitle("Long Core Control")
        icon_path = Path(__file__).resolve().parent / "assets" / "long-core-control.png"
        if icon_path.exists():
            self.setWindowIcon(QIcon(str(icon_path)))
        self.resize(1440, 900)
        self.setMinimumSize(1080, 700)
        self._build_ui()
        self.set_theme(self.theme_mode, persist=False)
        self._restore()
        self.show_page("Overview")

    # Navigation: (section label, page keys). Keys are the page names used
    # everywhere (tests, show_page, --page); labels are what the rail shows.
    NAV_SECTIONS: tuple[tuple[str, tuple[str, ...]], ...] = (
        ("Measure", ("Overview", "Queue", "Run", "Twin", "Plots", "Run data", "Database")),
        ("Instrument", ("Instruments", "Commissioning", "Motor test", "Logs")),
    )
    # Pages reached from another page; its sidebar button stays lit (the sidebar has no room at 700 px).
    NAV_PARENT = {"Track setup": "Motor test"}
    NAV_LABELS = {"Overview": "Home", "Plots": "Results", "Motor test": "Motor"}

    def _build_ui(self) -> None:
        central = GlassCanvas(); shell = QHBoxLayout(central); shell.setContentsMargins(12, 4, 12, 8); shell.setSpacing(12)
        sidebar = QFrame(); sidebar.setObjectName("sidebar"); sidebar.setFixedWidth(196)
        nav = QVBoxLayout(sidebar); nav.setContentsMargins(10, 14, 10, 10); nav.setSpacing(2)

        brand_row = QHBoxLayout(); brand_row.setContentsMargins(6, 0, 4, 0); brand_row.setSpacing(10)
        brand_mark = QLabel(); brand_mark.setObjectName("brandMark")
        icon_path = Path(__file__).resolve().parent / "assets" / "long-core-control.png"
        if icon_path.exists():
            brand_mark.setPixmap(QIcon(str(icon_path)).pixmap(30, 30))
        brand_copy = QVBoxLayout(); brand_copy.setSpacing(0)
        brand = QLabel("Long Core"); brand.setObjectName("brand")
        caption = QLabel("U-channel magnetometer"); caption.setObjectName("brandCaption")
        brand_copy.addWidget(brand); brand_copy.addWidget(caption)
        brand_row.addWidget(brand_mark); brand_row.addLayout(brand_copy, 1)
        nav.addLayout(brand_row); nav.addSpacing(12)

        self.stack = QStackedWidget()
        self.pages = {
            "Overview": OverviewPage(self), "Queue": QueuePage(self), "Run": RunPage(self),
            "Twin": InstrumentTwinPage(self), "Plots": ResultsPage(self), "Run data": DataPage(self), "Database": None,
            "Instruments": InstrumentsPage(self), "Commissioning": CommissioningPage(self), "Motor test": MotorTestPage(self),
            "Track setup": None, "Logs": LogsPage(self),
        }
        # Built after the Queue page: new database steps use its Add a step form.
        self.pages["Database"] = DatabasePage(self)
        self.pages["Track setup"] = TrackSetupPage(self)
        self.nav_buttons: dict[str, QPushButton] = {}
        for index, (section, names) in enumerate(self.NAV_SECTIONS):
            if index:
                nav.addSpacing(8)
            label = QLabel(section); label.setObjectName("navSection")
            nav.addWidget(label)
            for name in names:
                control = QPushButton(self.NAV_LABELS.get(name, name)); control.setCheckable(True); control.setProperty("kind", "nav")
                control.setCursor(Qt.CursorShape.PointingHandCursor)
                control.setFocusPolicy(Qt.FocusPolicy.TabFocus)
                control.setAccessibleName(name)
                control.setIconSize(QSize(18, 18))
                control.clicked.connect(lambda checked=False, target=name: self.show_page(target))
                nav.addWidget(control); self.nav_buttons[name] = control; self.stack.addWidget(self.pages[name])
        for name in self.NAV_PARENT:
            self.stack.addWidget(self.pages[name])
        nav.addStretch()

        safety_card = QFrame(); safety_card.setObjectName("sidebarSafety")
        hw_state = "enabled" if self.config.hardware_enabled else "locked"
        safety_card.setProperty("hardware", hw_state)
        safety_layout = QVBoxLayout(safety_card); safety_layout.setContentsMargins(10, 8, 10, 8); safety_layout.setSpacing(2)
        safety_title = QLabel("Hardware probes enabled" if self.config.hardware_enabled else "Simulation only")
        safety_title.setObjectName("sidebarSafetyTitle")
        safety_title.setProperty("hardware", hw_state)
        safety = QLabel(
            "Read-only probes and the gated motor reach the instrument. Runs stay simulated."
            if self.config.hardware_enabled
            else "Serial ports stay closed. Nothing is sent to the instrument."
        )
        safety.setObjectName("sidebarSafetyCopy"); safety.setWordWrap(True)
        safety_layout.addWidget(safety_title); safety_layout.addWidget(safety)
        self.safety_card, self.safety_title, self.safety_copy = safety_card, safety_title, safety
        nav.addWidget(safety_card)

        body = QFrame(); body.setObjectName("contentBody")
        body_layout = QVBoxLayout(body); body_layout.setContentsMargins(18, 14, 18, 14); body_layout.addWidget(self.stack)
        shell.addWidget(sidebar); shell.addWidget(body, 1); self.setCentralWidget(central)

        self._build_menus()
        self._build_status_bar()

    def _build_menus(self) -> None:
        bar = self.menuBar()
        file_menu = bar.addMenu("&File")
        queue_page = self.pages["Queue"]
        file_menu.addAction("Import queue...", lambda: (self.show_page("Queue"), queue_page.import_plan()))
        file_menu.addAction("Export queue...", lambda: (self.show_page("Queue"), queue_page.export_plan()))
        file_menu.addSeparator()
        file_menu.addAction("Open data folder", self.open_data_folder)
        file_menu.addSeparator()
        quit_action = file_menu.addAction("Quit", self.close)
        quit_action.setShortcut(QKeySequence.StandardKey.Quit)

        view_menu = bar.addMenu("&View")
        self._theme_actions = QActionGroup(self)
        for mode, label in ((LIGHT_THEME, "Light theme"), (DARK_THEME, "Dark theme")):
            action = view_menu.addAction(label, lambda m=mode: self.set_theme(m))
            action.setCheckable(True)
            self._theme_actions.addAction(action)
            action.setData(mode)

        go_menu = bar.addMenu("&Go")
        for index, (_section, names) in enumerate(self.NAV_SECTIONS):
            if index:
                go_menu.addSeparator()
            for name in names:
                action = go_menu.addAction(self.NAV_LABELS.get(name, name), lambda n=name: self.show_page(n))
                position = list(self.pages).index(name) + 1
                if position <= 9:
                    action.setShortcut(QKeySequence(f"Ctrl+{position}"))
                elif position == 10:
                    action.setShortcut(QKeySequence("Ctrl+0"))
                for child, parent in self.NAV_PARENT.items():
                    if parent == name:
                        go_menu.addAction(child, lambda n=child: self.show_page(n))

        help_menu = bar.addMenu("&Help")
        help_menu.addAction("Motor test guide", lambda: self._open_doc("MOTOR_TEST_GUIDE.md"))
        help_menu.addAction("About Long Core Control", self._about)

        corner = QFrame(); corner.setObjectName("topbar"); corner_layout = QHBoxLayout(corner); corner_layout.setContentsMargins(0, 2, 10, 2); corner_layout.setSpacing(8)
        self._top_layout, self.updater, self.update_button = corner_layout, None, None
        self.theme_button = QPushButton("Dark mode")
        self.theme_button.setObjectName("themeToggle")
        self.theme_button.setProperty("kind", "tertiary")
        self.theme_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.theme_button.setAccessibleName("Toggle light and dark theme")
        self.theme_button.clicked.connect(self.toggle_theme)
        corner_layout.addWidget(self.theme_button)
        self.mode_badge = QLabel("Hardware probes enabled" if self.config.hardware_enabled else "Simulation only")
        self.mode_badge.setObjectName("modeBadgeLive" if self.config.hardware_enabled else "modeBadge")
        self.mode_badge.setToolTip(self.safety_copy.text())
        corner_layout.addWidget(self.mode_badge)
        # PySide does not transfer ownership here; keep the wrapper alive.
        self._menu_corner = corner
        bar.setCornerWidget(corner, Qt.Corner.TopRightCorner)

    def _build_status_bar(self) -> None:
        status = QStatusBar(); status.setSizeGripEnabled(False)
        self.status_message = QLabel("Ready")
        self.status_run = QLabel("Run idle")
        status.addWidget(self.status_message, 1)
        status.addPermanentWidget(self.status_run)
        self.setStatusBar(status)

    def open_data_folder(self) -> None:
        root = getattr(self.repository, "directory", None)
        if root is not None:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(root)))

    def _open_doc(self, name: str) -> None:
        path = Path(__file__).resolve().parents[2] / "docs" / name
        if path.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        else:
            QMessageBox.information(self, "Guide not found", f"{name} is not installed with this build.")

    def _about(self) -> None:
        QMessageBox.about(
            self, "About Long Core Control",
            "Long Core Control drives the 2G U-channel long-core magnetometer at the "
            "Institute for Rock Magnetism. Runs are simulated; hardware access is limited "
            "to read-only probes and the operator-confirmed motor page.",
        )

    def _refresh_nav_icons(self) -> None:
        secondary = style_token("ink_secondary")
        accent = style_token("accent")
        for name, control in self.nav_buttons.items():
            control.setIcon(nav_icon(name, secondary, accent))

    def _restore(self) -> None:
        try:
            self.queue_steps, self.homing, self.results = self.repository.load()
            self.log_event("Workspace restored")
        except RuntimeError as exc:
            self.log_event(str(exc), level=logging.ERROR)
            QMessageBox.warning(self, "Workspace recovery", str(exc))
        for record in self.repository.list_runs():
            if record.get("state") in {"Running", "Paused", "Stopping"}:
                record["state"] = "Interrupted"
                self.repository.save_run(record, record.get("results", []))
                self.log_event(f"Recovered interrupted run {record['run_id'][:8]}")
        self.refresh_all()

    def attach_updater(self, updater) -> None:
        if self.update_button is not None:
            self.update_button.detach()
            self._top_layout.removeWidget(self.update_button)
            self.update_button.setParent(None)
            self.update_button.deleteLater()
        self.updater = updater
        self.update_button = HeaderUpdateButton(updater, self._top_layout.parentWidget())
        self._top_layout.insertWidget(0, self.update_button, 0, Qt.AlignmentFlag.AlignVCenter)

    def set_theme(self, theme: str, *, persist: bool = True) -> str:
        mode = apply_theme(theme, self)
        self.theme_mode = mode
        if persist:
            save_theme(mode, self._ui_settings)
        is_dark = mode == DARK_THEME
        self.theme_button.setText("Light mode" if is_dark else "Dark mode")
        self.theme_button.setToolTip("Switch to light theme" if is_dark else "Switch to dark theme")
        set_dynamic_property(self.theme_button, "theme", mode)
        for action in self._theme_actions.actions():
            action.setChecked(action.data() == mode)
        self._refresh_nav_icons()
        if self.update_button is not None:
            self.update_button.apply_theme(mode)
        return mode

    def toggle_theme(self) -> None:
        self.set_theme(LIGHT_THEME if self.theme_mode == DARK_THEME else DARK_THEME)

    @property
    def current_page_name(self) -> str:
        current = self.stack.currentWidget()
        return next((name for name, page in self.pages.items() if page is current), "")

    def show_page(self, name: str) -> None:
        if name != "Commissioning" and self.pages["Commissioning"].track_busy:
            name = "Commissioning"
        elif name != "Motor test" and self.pages["Motor test"].busy:
            name = "Motor test"
        self.stack.setCurrentWidget(self.pages[name])
        lit = self.NAV_PARENT.get(name, name)
        for page_name, control in self.nav_buttons.items():
            control.setChecked(page_name == lit)
            if page_name != lit and (control.hasFocus() or self.focusWidget() is control):
                control.clearFocus()  # the old page's button would keep a focus outline
        refresh = getattr(self.pages[name], "refresh", None)
        if refresh: refresh()

    def refresh_all(self) -> None:
        """Refresh pages after a change.

        While a run is active, events arrive several times a second; then only
        the visible page refreshes (every page refreshes again in show_page).
        """
        current = self.stack.currentWidget()
        state = (self.engine.active, self.engine.state)
        state_changed = state != getattr(self, "_refreshed_state", None)
        self._refreshed_state = state
        pages = [current] if self.engine.active and not state_changed else self.pages.values()
        for page in pages:
            refresh = getattr(page, "refresh", None)
            if refresh: refresh()

    def changed(self, message: str) -> None:
        self.log_event(message); self._persist(); self.refresh_all()

    def log_event(self, message: str, level: int = logging.INFO) -> None:
        line = f"{datetime.now().strftime('%H:%M:%S')}  {message}"
        self.events.append(line); self.events = self.events[-500:]
        self.logger.log(level, message)
        if hasattr(self, "status_message"):
            self.status_message.setText(message)
        current = self.current_page_name
        if current in ("Overview", "Logs"):
            self.pages[current].refresh()

    def _checkpoint(self) -> None:
        self._persist()
        if self._run_record:
            self.repository.save_run(self._run_record, self.results)

    def _persist(self) -> None:
        try:
            self.repository.save(self.queue_steps, self.homing, self.results)
            if getattr(self, "config_path", None):
                from ..infrastructure import save_application_config
                save_application_config(self.config_path, self.config)
        except Exception as exc:
            self.log_event(f"Could not save workspace: {exc}", logging.ERROR)

    # ---------------------------------------------------------------- runs

    def run_steps(self) -> tuple[QueueStep, ...]:
        """Queue steps the next run takes.

        With any holder set this is a tray run: only the steps on the tray, in
        holder order; the others stay queued for a later run. Otherwise every
        queue step runs as before.
        """
        steps = tuple(self.queue_steps)
        return tray_steps(steps) if is_tray_run(steps) else steps

    def build_run_actions(self) -> tuple[Action, ...]:
        """The action list start_run would execute now, pre-run homing included.

        Raises DomainValidationError with a plain message when the run cannot
        be built (duplicate holders, too many specimens, Magnetic
        Susceptibility, ...). Returns () for an empty queue.
        """
        steps = self.run_steps()
        if not steps:
            return ()
        geometry = self.config.track_geometry
        settings = self.config.measurement
        if settings.tray_corrected and self.tray_scan() is None:
            raise DomainValidationError({"tray_corrected": (
                f"Tray Corrected is on, but the {self.config.active_tray} has no empty-tray scan yet; "
                "run a tray scan on the Home page first, or turn Tray Corrected off"
            )})
        actions = ActionBuilder().build(QueuePlan(steps, self.homing), geometry, settings)
        if not self._homes_first(actions):
            actions = self._homing_actions("pre-run home") + actions
        # Refuse targets beyond the limit switches before anything moves.
        check_run_travel(actions, geometry)
        return actions

    def set_measurement_settings(self, settings) -> None:
        """Save the LabVIEW Measurement Parameters switches (Home page)."""
        if settings == self.config.measurement:
            return
        self.config = replace(self.config, measurement=settings)
        self._persist()
        self.log_event(
            f"Measurement: {settings.daqs_to_average} DAQ(s) per position, drift corrected "
            f"{'on' if settings.drift_corrected else 'off'}, tray corrected {'on' if settings.tray_corrected else 'off'}, "
            f"strip leader/trailer {'on' if settings.strip_leader_trailer else 'off'}"
        )

    def set_squid_reading_sign(self, sign: int) -> None:
        """The operator's choice of SQUID reading sign for runs on the instrument (+1, -1, or 0 not set)."""
        if sign == self.config.squid_run.reading_sign:
            return
        self.config = replace(self.config, squid_run=replace(self.config.squid_run, reading_sign=sign))
        self._persist()
        self.log_event(f"SQUID reading sign for instrument runs: {'not set' if sign == 0 else f'{sign:+d}'}")

    def tray_scan(self):
        """The latest empty-tray scan of the active tray, or None (LabVIEW NRM Tray #n)."""
        library = getattr(self, "_tray_scans", None)
        if library is None:
            try:
                library = self.repository.load_tray_scans()
            except (OSError, ValueError) as exc:
                self.log_event(f"Cannot read the tray scans: {exc}", logging.ERROR)
                return None
            self._tray_scans = library
        return library.latest(self.config.active_tray)

    def hardware_run_blockers(self, steps: tuple[QueueStep, ...] | None = None) -> tuple[str, ...]:
        """Set Up values (LabVIEW names) still placeholders that a run on the instrument needs."""
        steps = self.run_steps() if steps is None else steps
        return missing_setup(self.config.track_geometry, tray=is_tray_run(steps))

    @staticmethod
    def _homes_first(actions: tuple[Action, ...]) -> bool:
        return bool(actions) and actions[0].opcode is ActionOpcode.MOVE and actions[0].move_target is MoveTarget.HOME

    @staticmethod
    def _homing_actions(purpose: str = "home track", velocity_cm_s: float | None = None) -> tuple[Action, ...]:
        """The homing routine: one MOVE Home (Looking for Home Switch, then Move Done)."""
        parameters = {} if velocity_cm_s is None else {"velocity_cm_s": velocity_cm_s}
        return (Action(ActionOpcode.MOVE, purpose=purpose, move_target=MoveTarget.HOME, parameters=parameters),)

    def start_run(self) -> None:
        if not self.queue_steps or self.engine.active: return
        if self.motion.active:
            QMessageBox.information(self, "Track moving", "Wait for the track to stop before starting a run."); return
        if not self.config.simulation_mode:
            missing = self.hardware_run_blockers()
            text = "Live execution requires verified instrument adapters. Enable simulation to run a queue."
            if missing:
                text += ("\n\nThese Set Up values are still placeholders; measure or enter them on the Track setup "
                         "and Motor pages first:\n- " + "\n- ".join(missing))
            QMessageBox.warning(self, "Hardware execution unavailable", text)
            return
        run_page: RunPage = self.pages["Run"]
        self.homing = HomingPolicy(run_page.homing.currentText())
        steps = self.run_steps()
        try:
            # Runs are simulated in every mode, so the pre-run homing is simulated too.
            actions = self.build_run_actions()
        except Exception as exc:
            QMessageBox.warning(self, "Cannot build run", str(exc)); return
        run_page.actions.setPlainText("\n".join(self._format_action(index, action) for index, action in enumerate(actions, 1)))
        if is_tray_run(steps):
            holders = ", ".join(str(step.holder) for step in steps)
            waiting = len(self.queue_steps) - len(steps)
            self.log_event(f"Tray run: {len(steps)} specimen(s) in holders {holders}"
                           + (f"; {waiting} step(s) stay queued for a later run" if waiting else ""))
            if not self.config.track_geometry.holders_calibrated:
                self.log_event("Holder positions are placeholders until the tray's Center Offset and "
                               "Center Separation are measured and saved", logging.WARNING)
        self.log_event(f"Built {len(actions)} actions for {len(steps)} queue step(s)")
        run_page.progress.setValue(0)
        self._run_steps = {step.sample.sample_id: (number, step) for number, step in enumerate(steps, start=1)}
        self._run_tray_scan = self.tray_scan() if self.config.measurement.tray_corrected else None
        self.engine.start(actions)
        self._run_record = {"run_id": self.engine.run_id, "state": "Running", "kind": "sample",
                            "measurement": self.config.measurement.to_dict(), "started_at": datetime.now().astimezone().isoformat(), "plan": QueuePlan(steps, self.homing).to_dict(), "actions": len(actions), "mode": "simulation"}
        if is_tray_run(steps):
            # Which tray type (and LabVIEW Tray #) the holder positions came from.
            self._run_record["tray"] = self.config.tray.to_dict()
        try:
            self.repository.save_run(self._run_record, self.results)
        except OSError as exc:
            self.log_event(f"Cannot create run record: {exc}", logging.ERROR)
            self.engine.abort()
        self.refresh_all()
        if self.engine.active:
            # Wherever the run was started (Queue or Run page), watch it live on
            # the Run page, which embeds the instrument twin.
            self.show_page("Run")

    # ------------------------------------------------------- hardware runs

    def _open_run_transport(self, subsystem):
        """Open one serial port for a hardware run (tests replace this; they never open a COM port)."""
        from ..infrastructure.serial_transport import PySerialTransport
        transport = PySerialTransport(self.config.instruments.profile(subsystem))
        transport.open()
        return transport

    def _port_holders(self) -> tuple[str, ...]:
        """Pages that hold a port the run needs; one session per port."""
        holders = []
        motor = self.pages.get("Motor test")
        if getattr(motor, "is_open", False):
            holders.append("the Motor test page has the track connected")
        commissioning = self.pages.get("Commissioning")
        if getattr(commissioning, "_track", None) is not None and commissioning._track.transport.is_open:
            holders.append("the Commissioning page has a track session open")
        if getattr(commissioning, "busy", False):
            holders.append("the Commissioning page is probing a port")
        return tuple(holders)

    def hardware_start_blockers(self, steps: tuple[QueueStep, ...] | None = None) -> tuple[str, ...]:
        """Everything that stops a run on the instrument before any port is opened."""
        from ..infrastructure.config import Subsystem, TRACK_PORT
        problems = list(self.hardware_run_blockers(steps))
        problems += list(self.config.squid_run.missing())
        if not self.config.hardware_enabled:
            problems.insert(0, "hardware access is locked (start the app with LONG_CORE_HARDWARE=1)")
        track = self.config.instruments.profile(Subsystem.TRACK)
        squid = self.config.instruments.profile(Subsystem.SQUID)
        if (track.port or "").upper() != TRACK_PORT:
            problems.append(f"the Track motor must be on {TRACK_PORT} (Commissioning page)")
        if not squid.port or squid.port.upper() == TRACK_PORT:
            problems.append(f"the SQUID needs its own port, not {TRACK_PORT} (Commissioning page)")
        problems += list(self._port_holders())
        return tuple(problems)

    def start_hardware_run(self) -> bool:
        """Run the queue on the instrument after the operator confirms its motion once."""
        if not self.queue_steps or self.engine.active:
            return False
        if self.motion.active:
            QMessageBox.information(self, "Track moving", "Wait for the track to stop before starting a run.")
            return False
        run_page: RunPage = self.pages["Run"]
        self.homing = HomingPolicy(run_page.homing.currentText())
        steps = self.run_steps()
        try:
            actions = self.build_run_actions()
        except Exception as exc:
            QMessageBox.warning(self, "Cannot build run", str(exc))
            return False
        record = {"kind": "sample", "plan": QueuePlan(steps, self.homing).to_dict()}
        if is_tray_run(steps):
            record["tray"] = self.config.tray.to_dict()
        run_steps = {step.sample.sample_id: (number, step) for number, step in enumerate(steps, start=1)}
        tray_scan = self.tray_scan() if self.config.measurement.tray_corrected else None
        if tray_scan is not None and tray_scan.source != "hardware":
            QMessageBox.warning(
                self, "Tray scan is simulated",
                f"Tray corrected is on, but the {self.config.active_tray}'s only scan is simulated. Scan the empty "
                "tray on the instrument first, or turn Tray corrected off.",
            )
            return False
        return self._launch_hardware(actions, record, steps, run_steps, tray_scan)

    def _launch_hardware(self, actions, record, steps, run_steps, tray_scan) -> bool:
        from ..infrastructure.config import Subsystem
        from ..infrastructure.protocols import SquidRange
        from ..infrastructure.serial_transport import RunAuthorization
        from ..infrastructure.protocols import Axis as SquidAxis
        from ..services.track import TrackController

        blockers = self.hardware_start_blockers(steps)
        if blockers:
            QMessageBox.warning(self, "Cannot run on the instrument",
                                "Fix these first:\n- " + "\n- ".join(blockers))
            return False
        squid_settings = self.config.squid_run
        try:
            calibration = hw.SquidRunCalibration(
                squid_settings.x_cal, squid_settings.y_cal, squid_settings.z_cal,
                ranges={SquidAxis.X: SquidRange(squid_settings.x_range), SquidAxis.Y: SquidRange(squid_settings.y_range),
                        SquidAxis.Z: SquidRange(squid_settings.z_range)},
                reading_sign=squid_settings.reading_sign,
            )
        except ValueError as exc:
            QMessageBox.warning(self, "SQUID calibration", str(exc))
            return False
        opened = []

        def close_ports() -> None:
            for transport in opened:
                try:
                    transport.close()
                except Exception as exc:  # runs on the run thread: log only, no GUI
                    if self.logger is not None:
                        self.logger.warning("Closing a run port failed: %s", exc)

        try:
            # Opening a port sends nothing; every frame after this is checked.
            track_transport = self._open_run_transport(Subsystem.TRACK)
            opened.append(track_transport)
            squid_transport = self._open_run_transport(Subsystem.SQUID)
            opened.append(squid_transport)
            controller = TrackController(track_transport, self.config.track_commissioning)
            run_id = uuid4().hex
            # The AF/ARM ports are not commissioned yet, so a run with an inline
            # treatment is refused here (treatment_driver=None).
            plan = hw.prepare_hardware_run(actions, self.config.track_geometry, controller, run_id=run_id)
        except Exception as exc:
            close_ports()
            QMessageBox.warning(self, "Cannot run on the instrument", str(exc))
            return False
        notes = (f"SQUID calibration {calibration.x:g} / {calibration.y:g} / {calibration.z:g}, "
                 f"reading sign {calibration.reading_sign:+d}.",)
        dialog = RunConfirmationDialog(plan.motion, self, getattr(self, "_last_operator", ""), notes)
        if dialog.exec() != RunConfirmationDialog.DialogCode.Accepted:
            close_ports()
            self.log_event("Run on the instrument cancelled at the confirmation")
            return False
        operator = dialog.operator_name()
        authorization = None
        try:
            confirmation = plan.motion.confirm(
                operator=operator, displayed_digest=dialog.displayed_digest, at_instrument=dialog.tick.isChecked(),
            )
            authorization = RunAuthorization(track_transport, confirmation)
            factory = partial(hw.HardwareRunExecutor, plan, authorization, controller, squid_transport, calibration)
            worker = HardwareRunWorker(factory, len(actions), on_close=close_ports)
        except Exception as exc:  # TrackCommandDenied, RunPlanError, or anything unexpected
            if authorization is not None:
                authorization.revoke()
            close_ports()
            QMessageBox.warning(self, "Cannot run on the instrument", str(exc))
            return False
        self._last_operator = operator
        worker.operator_request.connect(self._on_operator_request)
        self._hardware_worker = worker
        run_page: RunPage = self.pages["Run"]
        run_page.actions.setPlainText("\n".join(self._format_action(i, a) for i, a in enumerate(actions, 1)))
        run_page.progress.setValue(0)
        self._run_steps = run_steps
        self._run_tray_scan = tray_scan
        self.engine.start_worker(worker, run_id, len(actions), f"Running on the instrument ({operator})")
        self._run_record = {
            "run_id": run_id, "state": "Running", "started_at": datetime.now().astimezone().isoformat(),
            "actions": len(actions), "mode": "hardware", "operator": operator, "motion_digest": plan.motion.digest,
            "measurement": self.config.measurement.to_dict(), "squid_run": squid_settings.to_dict(), **record,
        }
        self.log_event(f"Run {run_id[:8]} on the instrument, confirmed by {operator}: {len(actions)} actions, "
                       f"{len(plan.motion.targets)} track targets")
        try:
            self.repository.save_run(self._run_record, self.results)
        except OSError as exc:
            self.log_event(f"Cannot create run record: {exc}", logging.ERROR)
            self.engine.abort()
        self.refresh_all()
        self.show_page("Run")
        return True

    def _on_operator_request(self, request: OperatorRequest) -> None:
        """A paused or treatment step of a hardware run waits here for the operator."""
        if request.answered:
            return
        if request.kind == "pause":
            dialog = OfflinePauseDialog(request.payload, self)
            if dialog.exec() == OfflinePauseDialog.DialogCode.Accepted:
                resume = dialog.resume_value()
                self.log_event(f"Run resumed after {resume.offline_treatment}: {resume.comment}")
                request.reply(resume)
            else:
                request.reply(None)
        elif request.kind == "treatment":
            dialog = TreatmentConfirmationDialog(request.payload, self, getattr(self, "_last_operator", ""))
            if dialog.exec() == TreatmentConfirmationDialog.DialogCode.Accepted:
                consent = dialog.consent()
                self.log_event(f"Treatment confirmed by {consent.operator}")
                request.reply(consent)
            else:
                request.reply(None)
        else:
            request.reply(None)

    # ------------------------------------------------------- track and tray

    #: Click-to-move speeds, the Motor test page's presets (recovered LabVIEW ramps).
    TRAY_SPEEDS: tuple[str, ...] = tuple(preset.label for preset in SPEEDS)

    @property
    def hardware_motion(self) -> bool:
        """True when hardware is enabled: the app then never moves the track on its own."""
        return self.config.hardware_enabled

    @property
    def track_busy(self) -> bool:
        return self.engine.active or self.motion.active

    def home_track(self) -> bool:
        """Home the track; True when a simulated homing started.

        Simulation: runs the homing routine (MOVE Home) on the simulated tray;
        the twin shows it and the result is logged. With hardware enabled it
        never moves: it opens the Motor test page's operator-confirmed Find
        home and returns False.
        """
        if self.hardware_motion:
            page = self.pages["Motor test"]
            self.show_page("Motor test")
            self._motor_tab(page, "Home and limits")
            message = ("Homing moves the real track, so it is done on the Motor page: connect, tick Ready to move, "
                       "then press Find home and confirm.")
            self._motor_note(page, message)
            self.log_event("Homing: use Find home on the Motor page (the app does not move the track on its own)")
            return False
        if self.track_busy:
            self.log_event("Cannot home now: the track is busy", logging.WARNING)
            return False
        return self._start_motion("Homing", self._homing_actions())

    def move_tray_to(self, target: TrayTarget, speed: str = "Normal") -> bool:
        """Move the tray to a target; True when a simulated move started.

        ``speed`` is one of TRAY_SPEEDS. Simulation: the simulated tray moves
        there at that speed and the twin animates it. With hardware enabled it
        never moves: it opens the Motor test page with the target position
        and speed filled in for the operator to confirm, and returns False.
        """
        if not isinstance(target, TrayTarget):
            raise TypeError("target must be a TrayTarget")
        preset = next((p for p in SPEEDS if speed in (p.label, p.key)), None)
        if preset is None:
            raise ValueError(f"speed must be one of {', '.join(self.TRAY_SPEEDS)}")
        geometry = self.config.track_geometry
        position_cm = target.reference_cm(geometry)
        steps_per_s = min(preset.max_speed, self.config.motor_test.max_speed)
        velocity_cm_s = steps_per_s / geometry.steps_per_cm
        if self.hardware_motion:
            page = self.pages["Motor test"]
            self.show_page("Motor test")
            speed_choice = getattr(page, "speed_choice", None)
            if speed_choice is not None:
                speed_choice.set_value(preset.key)
            if target.kind is TrayTargetKind.HOME:
                self._motor_tab(page, "Home and limits")
                message = "To bring the tray home, tick Ready to move, then press Find home and confirm."
            else:
                self._motor_tab(page, "Move")
                problem = geometry.travel_problem(position_cm, target.label[:1].upper() + target.label[1:])
                if problem:
                    # Never clamp a hardware target to the end of the track: say why instead.
                    self._motor_note(page, f"Not set: {problem}")
                    self.log_event(f"Move to {target.label} refused: beyond a limit switch", logging.WARNING)
                    return False
                goto = getattr(page, "goto_cm", None)
                if goto is not None:
                    goto.setValue(position_cm)
                message = (f"Go to position is set to {position_cm:.1f} cm ({target.label}) at "
                           f"{preset.label.lower()} speed. Tick Ready to move, then press Go to position and confirm.")
                stations = (target.station,) if target.station is not None else ()
                missing = missing_setup(geometry, tray=target.kind is TrayTargetKind.HOLDER, stations=stations, run=False)
                if missing:
                    message += " Placeholders behind this position: " + "; ".join(missing) + "."
            self._motor_note(page, message)
            self.log_event(f"Move to {target.label}: confirm it on the Motor page")
            return False
        if self.track_busy:
            self.log_event("Cannot move the tray now: the track is busy", logging.WARNING)
            return False
        problem = geometry.travel_problem(position_cm, target.label[:1].upper() + target.label[1:])
        if problem:
            self.log_event(f"Move refused: {problem}", logging.WARNING)
            return False
        if target.kind is TrayTargetKind.HOME:
            actions = self._homing_actions("go home", velocity_cm_s)
        else:
            parameters = {"reference_cm": position_cm, "velocity_cm_s": velocity_cm_s}
            if target.kind is TrayTargetKind.HOLDER:
                parameters["holder"] = target.holder
            actions = (Action(ActionOpcode.MOVE, purpose=f"go to {target.label}", move_target=MoveTarget.MEASURE,
                              parameters=parameters),)
        return self._start_motion(f"Move to {target.label} ({preset.label.lower()})", actions)

    def stop_tray_motion(self) -> None:
        """Stop a simulated homing or click-to-move at once."""
        if self.motion.active:
            self.motion.abort()

    def holder_track_positions_cm(self) -> tuple[float, ...]:
        """Track position of the tray reference that puts each holder (1..count) under the SQUID.

        Follows from the latest homing and the geometry: home switch, home
        offset, tray offset, tray top, holder offset and holder spacing. These
        are placeholders while ``config.track_geometry.holders_calibrated`` is
        False (the LabVIEW VIs store no site values).
        """
        geometry = self.config.track_geometry
        return tuple(geometry.reference_for_holder(n, StationKind.SQUID) for n in range(1, geometry.holder_count + 1))

    def tray_homed_at(self) -> datetime | None:
        """Local time of the latest completed homing (simulated or live), or None."""
        homed_at = self.instrument_state.snapshot().homed_at
        return datetime.fromtimestamp(homed_at).astimezone() if homed_at is not None else None

    def set_tray_geometry(self, geometry: TrackGeometry, message: str = "Tray geometry saved") -> bool:
        """Save new track/tray geometry to the config file and show it on the twin at once.

        Refused (False) while a run or a simulated move is under way.
        """
        if not isinstance(geometry, TrackGeometry):
            raise TypeError("geometry must be a TrackGeometry")
        if self.track_busy:
            self.log_event("Geometry not changed: wait for the track to stop", logging.WARNING)
            return False
        self.config = replace(self.config, track_geometry=geometry)
        self.instrument_state.set_geometry(geometry)
        load_stations = getattr(self.pages["Motor test"], "_load_stations", None)
        if load_stations is not None:
            load_stations()
        self.changed(message)
        return True

    def select_tray(self, name: str) -> bool:
        """Make another tray type active: the Home page, runs and the twin use its values."""
        if self.track_busy:
            self.log_event("Tray type not changed: wait for the track to stop", logging.WARNING)
            return False
        if name == self.config.active_tray:
            return True
        self.config = self.config.with_active_tray(name)
        self.instrument_state.set_geometry(self.config.track_geometry)
        self.changed(f"Active tray: {name}")
        return True

    def save_tray_profile(self, profile, *, select: bool = False, message: str = "") -> bool:
        """Add or update a tray type in the config (and the twin, when it is the active one)."""
        if self.track_busy:
            self.log_event("Tray type not saved: wait for the track to stop", logging.WARNING)
            return False
        self.config = self.config.with_tray(profile, select=select)
        self.instrument_state.set_geometry(self.config.track_geometry)
        self.changed(message or f"Tray type saved: {profile.name}")
        return True

    def _start_motion(self, job: str, actions: tuple[Action, ...]) -> bool:
        self._motion_job = job
        self.motion.start(actions)
        self.log_event(f"{job} (simulated)")
        self.refresh_all()
        return True

    def _on_motion_finished(self, state: str) -> None:
        job, self._motion_job = self._motion_job, ""
        if state == "Completed":
            homed = self.tray_homed_at()
            suffix = f"; home at {homed.strftime('%H:%M:%S')}" if homed and job == "Homing" else ""
            self.log_event(f"{job} done (simulated){suffix}")
        else:
            self.log_event(f"{job} {state.lower()} (simulated)", logging.WARNING)
        self.refresh_all()
        if self._close_pending and not self.engine.active:
            self.close()

    @staticmethod
    def _motor_tab(page, name: str) -> None:
        tabs = getattr(page, "tabs", None)
        if tabs is None:
            return
        for index in range(tabs.count()):
            if tabs.tabText(index) == name:
                tabs.setCurrentIndex(index)
                return

    @staticmethod
    def _motor_note(page, message: str) -> None:
        label = getattr(page, "result_label", None)
        if label is not None:
            label.setText(message)

    @staticmethod
    def _format_action(index: int, action: Action) -> str:
        details = [action.opcode.value]
        if action.sample_id: details.append(action.sample_id)
        if action.move_target: details.append(action.move_target.value)
        if action.parameters.get("holder") is not None: details.append(f"holder {action.parameters['holder']}")
        if action.axis: details.append(action.axis.value)
        if action.daq_type: details.append(action.daq_type.value)
        if action.value is not None: details.append(str(action.value))
        return f"{index:03d}  " + "  |  ".join(details)

    def toggle_pause(self) -> None:
        if self.engine.state == "Running": self.engine.pause()
        elif self.engine.state == "Paused": self.engine.resume()

    def abort_run(self) -> None:
        hardware = self.engine.active and not self.engine.can_pause
        question = ("Stop the run on the instrument now? The track stops at once and the coils are switched off."
                    if hardware else "Stop at the next safe action boundary?")
        if self.engine.active and QMessageBox.question(self, "Abort run", question) == QMessageBox.StandardButton.Yes:
            self.engine.abort()

    def _on_action(self, current: int, total: int, action: Action) -> None:
        self.instrument_state.publish_queue(
            expected_action=current, action_index=current, action_total=total, sample_id=action.sample_id,
        )
        self.pages["Run"].highlight_action(current)
        self.log_event(f"Action {current}/{total}: {action.opcode.value} ({action.sample_id or 'queue'})")

    def _on_measurement(self, record: dict[str, object]) -> None:
        self.results.append(record)
        if record.get("daq_type") == "Background" and record.get("background_index") == 2:
            self._process_measurement(record)
        if self.current_page_name in ("Plots", "Overview"):
            self.pages[self.current_page_name].refresh()

    def _process_measurement(self, closing: dict[str, object]) -> None:
        """Long Core Data Processor: correct a measurement once its Bkgnd #2 is in."""
        key = run_processing.group_key(closing)
        if key is None or closing.get("subject") == "TRAY":
            return
        group = run_processing.group_records(self.results, key)
        steps = getattr(self, "_run_steps", {})

        def metadata_for(sample_id):
            entry = steps.get(sample_id)
            return entry[1].sample if entry else None

        problems = run_processing.process_group(
            group, self.config.measurement, tray_scan=getattr(self, "_run_tray_scan", None),
            metadata_for=metadata_for,
        )
        for problem in problems:
            self.log_event(f"Not corrected: {problem}", logging.WARNING)

    def start_tray_scan(self, on_instrument: bool = False) -> bool:
        """Scan the empty active tray (Tray Information.vi); the result corrects later runs.

        ``on_instrument`` runs it on the hardware after the operator confirms
        its motion once; otherwise it is simulated, and a simulated scan is
        marked so and never corrects hardware data.
        """
        if self.engine.active or self.motion.active:
            QMessageBox.information(self, "Busy", "Wait for the run or the track to stop first.")
            return False
        geometry = self.config.track_geometry
        tray = self.config.active_tray
        try:
            actions = ActionBuilder().build_tray_scan(geometry, self.config.measurement, tray, self.homing)
            if not self._homes_first(actions):
                actions = self._homing_actions("pre-run home") + actions
            check_run_travel(actions, geometry)
        except Exception as exc:
            QMessageBox.warning(self, "Cannot scan the tray", str(exc))
            return False
        if on_instrument:
            record = {"kind": "tray scan", "tray_name": tray, "tray": self.config.tray.to_dict()}
            return self._launch_hardware(actions, record, (), {}, None)
        self._run_steps = {}
        self._run_tray_scan = None
        self.engine.start(actions)
        self._run_record = {
            "run_id": self.engine.run_id, "state": "Running", "kind": "tray scan", "tray_name": tray,
            "started_at": datetime.now().astimezone().isoformat(), "actions": len(actions), "mode": "simulation",
            "measurement": self.config.measurement.to_dict(), "tray": self.config.tray.to_dict(),
        }
        self.log_event(f"Empty-tray scan of the {tray}: {len(actions)} actions")
        self.refresh_all()
        self.show_page("Run")
        return True

    def _store_tray_scan(self, run_id: str, tray_name: str) -> None:
        geometry = self.config.track_geometry
        records = [r for r in self.results if r.get("run_id") == run_id]
        try:
            scan = run_processing.tray_scan_from_records(
                records, tray_name,
                source="hardware" if (self._run_record or {}).get("mode") == "hardware" else "simulated",
                sample_interval_cm=geometry.sample_interval_cm,
                leader_cm=geometry.leader_length_cm, trailer_cm=geometry.trailer_length_cm,
            )
            self._tray_scans = self.repository.save_tray_scan(scan)
        except (DomainValidationError, OSError, ValueError) as exc:
            self.log_event(f"Tray scan not stored: {exc}", logging.ERROR)
            QMessageBox.warning(self, "Tray scan not stored", str(exc))
            return
        self.log_event(f"Stored the empty-tray scan of the {tray_name}: {len(scan.points)} positions, "
                       f"{'drift corrected' if scan.drift_corrected else 'not drift corrected'}")

    def _write_dat(self, run_id: str) -> None:
        """Long Core Header/Data Writer: one tab-separated .DAT file per run, LabVIEW columns."""
        rows = [r for r in self.results if r.get("run_id") == run_id and r.get("x_corr") is not None]
        if not rows:
            return
        geometry = self.config.track_geometry
        steps = getattr(self, "_run_steps", {})
        base = {"Leader length": geometry.leader_length_cm, "Trailer length": geometry.trailer_length_cm,
                "Settling time": geometry.delay_after_move_s}

        def context(row):
            values = dict(base)
            entry = steps.get(row.get("sample_id"))
            if entry:
                number, step = entry
                values["Run #"] = number
                if step.sample.volume_cc:
                    values["Volume"] = step.sample.volume_cc
                values.update(treatment_columns(step.treatment_type, step.treatment_value))
            return values

        started = (self._run_record or {}).get("started_at", "")[:19].replace(":", "").replace("-", "")
        path = Path(self.repository.directory) / "dat" / f"{started or 'run'}_{run_id[:8]}.DAT"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            write_dat(path, rows, context, save_leader_trailer=not self.config.measurement.strip_leader_trailer)
        except (OSError, ValueError) as exc:
            self.log_event(f"Could not write the .DAT file: {exc}", logging.ERROR)
            return
        self.log_event(f"Wrote {path.name} ({len(rows)} rows)")

    def _on_progress(self, current: int, total: int) -> None:
        self.instrument_state.publish_queue(expected_action=current, completed_actions=current)
        self.pages["Run"].progress.setValue(round(current * 100 / total))

    def _on_state(self, state: str, message: str) -> None:
        self.instrument_state.publish_queue(run_state=state)
        page: RunPage = self.pages["Run"]
        page.state.setText(state); page.detail.setText(message); page.pause.setText("Resume" if state == "Paused" else "Pause")
        self.status_run.setText(f"Run {state.lower()}")
        self.log_event(message); self.refresh_all()

    def _on_failure(self, message: str) -> None:
        self.log_event(message, logging.ERROR); QMessageBox.critical(self, "Run failed", message)

    def _on_finished(self, state: str) -> None:
        self.instrument_state.publish_queue(run_state=state)
        self.pages["Run"].state.setText(state)
        mode = "Run" if (self._run_record or {}).get("mode") == "hardware" else "Simulation"
        self.pages["Run"].detail.setText(f"{mode} {state.lower()}")
        self.status_run.setText(f"Run {state.lower()}")
        if state == "Completed":
            self.pages["Run"].clear_highlight()
        if self._run_record and state == "Completed":
            if self._run_record.get("kind") == "tray scan":
                self._store_tray_scan(self._run_record["run_id"], self._run_record["tray_name"])
            else:
                self._write_dat(self._run_record["run_id"])
        if self._run_record:
            self._run_record.update(state=state, finished_at=datetime.now().astimezone().isoformat())
            try:
                self.repository.save_run(self._run_record, self.results)
            except OSError as exc:
                self.log_event(f"Could not save run record: {exc}", logging.ERROR)
            finished_run = self._run_record["run_id"] if self._run_record.get("kind") != "tray scan" else None
            self._run_record = None
        else:
            finished_run = None
        self.log_event(f"Run {state.lower()}")
        self._persist(); self.refresh_all()
        if self._close_pending:
            self.close()
        elif finished_run and state == "Completed":
            # Save Yes-No.vi: offer to log the results (only when connected and allowed).
            self.pages["Database"].offer_after_run(finished_run)

    def closeEvent(self, event: QCloseEvent) -> None:
        commissioning = self.pages["Commissioning"]
        if commissioning.track_busy:
            self.show_page("Commissioning")
            event.ignore()
            return
        if self.database_session.busy:
            QMessageBox.information(self, "Database busy", "Wait for the database to finish before closing.")
            event.ignore(); return
        motor_test = self.pages["Motor test"]
        if motor_test.busy:
            self.show_page("Motor test")
            event.ignore()
            return
        if commissioning.busy:
            QMessageBox.information(self, "Probe in progress", "Wait for the serial probe to finish before closing.")
            event.ignore(); return
        if self.motion.active:
            self._close_pending = True
            self.motion.abort()
            event.ignore()
            return
        if self.engine.active:
            what = "simulation" if self.engine.can_pause else "run on the instrument (track abort, coils off)"
            answer = QMessageBox.question(self, "Run active", f"Abort the active {what} and close?")
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore(); return
            self._close_pending = True
            self.engine.abort()
            event.ignore()
            return
        commissioning.close_track()
        motor_test.disconnect_motor()
        self.database_session.disconnect()
        self._persist(); event.accept()
