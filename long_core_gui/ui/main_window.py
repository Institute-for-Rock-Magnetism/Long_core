"""Main application shell and orchestration."""

from __future__ import annotations

from datetime import datetime
import logging
from pathlib import Path

from PySide6.QtCore import QSettings, QSize, Qt, QUrl
from PySide6.QtGui import QActionGroup, QCloseEvent, QDesktopServices, QIcon, QKeySequence
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QMainWindow, QMessageBox, QPushButton,
    QStackedWidget, QStatusBar, QVBoxLayout, QWidget,
)

from ..domain import Action, ActionBuilder, HomingPolicy, QueuePlan, QueueStep
from ..infrastructure import ApplicationConfig
from ..services.run_engine import RunEngine
from ..services.storage import WorkspaceRepository
from ..services.twin_feed import InstrumentStateStore
from .data_page import DataPage
from .database_page import DatabasePage
from .database_session import DatabaseSession
from .icons import nav_icon
from .theme import DARK_THEME, LIGHT_THEME, apply_theme, load_saved_theme, save_theme, style_token
from .widgets import GlassCanvas, HeaderUpdateButton, set_dynamic_property
from .commissioning import CommissioningPage
from .motor_test import MotorTestPage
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
        self.database_session.try_auto_connect()

    # Navigation: (section label, page keys). Keys are the page names used
    # everywhere (tests, show_page, --page); labels are what the rail shows.
    NAV_SECTIONS: tuple[tuple[str, tuple[str, ...]], ...] = (
        ("Measure", ("Overview", "Queue", "Run", "Twin", "Plots", "Run data", "Database")),
        ("Instrument", ("Instruments", "Commissioning", "Motor test", "Logs")),
    )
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
            "Logs": LogsPage(self),
        }
        # Built after the Queue page: new database steps use its Add a step form.
        self.pages["Database"] = DatabasePage(self)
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
        for page_name, control in self.nav_buttons.items():
            control.setChecked(page_name == name)
            if page_name != name and (control.hasFocus() or self.focusWidget() is control):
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

    def start_run(self) -> None:
        if not self.queue_steps or self.engine.active: return
        if not self.config.simulation_mode:
            QMessageBox.warning(self, "Hardware execution unavailable", "Live execution requires verified instrument adapters. Enable simulation to run a queue.")
            return
        run_page: RunPage = self.pages["Run"]
        self.homing = HomingPolicy(run_page.homing.currentText())
        try:
            actions = ActionBuilder().build(QueuePlan(tuple(self.queue_steps), self.homing))
        except Exception as exc:
            QMessageBox.warning(self, "Cannot build run", str(exc)); return
        run_page.actions.setPlainText("\n".join(self._format_action(index, action) for index, action in enumerate(actions, 1)))
        self.log_event(f"Built {len(actions)} actions for {len(self.queue_steps)} queue step(s)")
        run_page.progress.setValue(0)
        self.engine.start(actions)
        self._run_record = {"run_id": self.engine.run_id, "state": "Running", "started_at": datetime.now().astimezone().isoformat(), "plan": QueuePlan(tuple(self.queue_steps), self.homing).to_dict(), "actions": len(actions), "mode": "simulation"}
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

    @staticmethod
    def _format_action(index: int, action: Action) -> str:
        details = [action.opcode.value]
        if action.sample_id: details.append(action.sample_id)
        if action.move_target: details.append(action.move_target.value)
        if action.axis: details.append(action.axis.value)
        if action.daq_type: details.append(action.daq_type.value)
        if action.value is not None: details.append(str(action.value))
        return f"{index:03d}  " + "  |  ".join(details)

    def toggle_pause(self) -> None:
        if self.engine.state == "Running": self.engine.pause()
        elif self.engine.state == "Paused": self.engine.resume()

    def abort_run(self) -> None:
        if self.engine.active and QMessageBox.question(self, "Abort run", "Stop at the next safe action boundary?") == QMessageBox.StandardButton.Yes:
            self.engine.abort()

    def _on_action(self, current: int, total: int, action: Action) -> None:
        self.instrument_state.publish_queue(
            expected_action=current, action_index=current, action_total=total, sample_id=action.sample_id,
        )
        self.pages["Run"].highlight_action(current)
        self.log_event(f"Action {current}/{total}: {action.opcode.value} ({action.sample_id or 'queue'})")

    def _on_measurement(self, record: dict[str, object]) -> None:
        self.results.append(record)
        if self.current_page_name in ("Plots", "Overview"):
            self.pages[self.current_page_name].refresh()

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
        self.pages["Run"].detail.setText(f"Simulation {state.lower()}")
        self.status_run.setText(f"Run {state.lower()}")
        if state == "Completed":
            self.pages["Run"].clear_highlight()
        if self._run_record:
            self._run_record.update(state=state, finished_at=datetime.now().astimezone().isoformat())
            try:
                self.repository.save_run(self._run_record, self.results)
            except OSError as exc:
                self.log_event(f"Could not save run record: {exc}", logging.ERROR)
            finished_run = self._run_record["run_id"]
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
        if self.engine.active:
            answer = QMessageBox.question(self, "Run active", "Abort the active simulation and close?")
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
