"""Main application shell and orchestration."""

from __future__ import annotations

from datetime import datetime
import logging
from pathlib import Path

from PySide6.QtCore import QSettings, Qt
from PySide6.QtGui import QCloseEvent, QIcon
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QMainWindow, QMessageBox, QPushButton,
    QStackedWidget, QVBoxLayout, QWidget,
)

from ..domain import Action, ActionBuilder, HomingPolicy, QueuePlan, QueueStep
from ..infrastructure import ApplicationConfig
from ..services.run_engine import RunEngine
from ..services.storage import WorkspaceRepository
from ..services.twin_feed import InstrumentStateStore
from .data_page import DataPage
from .theme import DARK_THEME, LIGHT_THEME, apply_theme, load_saved_theme, save_theme
from .widgets import GlassCanvas, HeaderUpdateButton, set_dynamic_property
from .commissioning import CommissioningPage
from .motor_test import MotorTestPage
from .pages import InstrumentsPage, LogsPage, OverviewPage, PlotsPage, QueuePage, RunPage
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

    def _build_ui(self) -> None:
        central = GlassCanvas(); shell = QHBoxLayout(central); shell.setContentsMargins(14, 14, 14, 14); shell.setSpacing(14)
        sidebar = QFrame(); sidebar.setObjectName("sidebar"); sidebar.setFixedWidth(248)
        nav = QVBoxLayout(sidebar); nav.setContentsMargins(18, 18, 18, 16); nav.setSpacing(5)

        brand_row = QHBoxLayout(); brand_row.setSpacing(12)
        brand_mark = QLabel("LC"); brand_mark.setObjectName("brandMark"); brand_mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        brand_copy = QVBoxLayout(); brand_copy.setSpacing(1)
        brand = QLabel("LONG CORE"); brand.setObjectName("brand")
        caption = QLabel("PALEOMAGNETIC LAB"); caption.setObjectName("brandCaption")
        brand_copy.addWidget(brand); brand_copy.addWidget(caption)
        brand_row.addWidget(brand_mark); brand_row.addLayout(brand_copy, 1)
        nav.addLayout(brand_row); nav.addSpacing(16)

        self.stack = QStackedWidget()
        self.pages = {
            "Overview": OverviewPage(self), "Queue": QueuePage(self), "Run": RunPage(self),
            "Twin": InstrumentTwinPage(self), "Plots": PlotsPage(self), "Run data": DataPage(self),
            "Instruments": InstrumentsPage(self), "Commissioning": CommissioningPage(self), "Motor test": MotorTestPage(self),
            "Logs": LogsPage(self),
        }
        self.nav_buttons: dict[str, QPushButton] = {}
        workspace_label = QLabel("WORKSPACE"); workspace_label.setObjectName("navSection")
        nav.addWidget(workspace_label)
        for name in ("Overview", "Queue", "Run", "Twin", "Plots", "Run data"):
            page = self.pages[name]
            control = QPushButton(name); control.setCheckable(True); control.setProperty("kind", "nav")
            control.clicked.connect(lambda checked=False, target=name: self.show_page(target))
            nav.addWidget(control); self.nav_buttons[name] = control; self.stack.addWidget(page)
        nav.addSpacing(12)
        system_label = QLabel("SYSTEM"); system_label.setObjectName("navSection")
        nav.addWidget(system_label)
        for name in ("Instruments", "Commissioning", "Motor test", "Logs"):
            page = self.pages[name]
            control = QPushButton(name); control.setCheckable(True); control.setProperty("kind", "nav")
            control.clicked.connect(lambda checked=False, target=name: self.show_page(target))
            nav.addWidget(control); self.nav_buttons[name] = control; self.stack.addWidget(page)
        nav.addStretch()

        safety_card = QFrame(); safety_card.setObjectName("sidebarSafety")
        hw_state = "enabled" if self.config.hardware_enabled else "locked"
        safety_card.setProperty("hardware", hw_state)
        safety_layout = QVBoxLayout(safety_card); safety_layout.setContentsMargins(12, 9, 12, 9); safety_layout.setSpacing(3)
        safety_title = QLabel(
            "HARDWARE PROBES ENABLED" if self.config.hardware_enabled else "SIMULATION ONLY · LOCKED"
        )
        safety_title.setObjectName("sidebarSafetyTitle")
        safety_title.setProperty("hardware", hw_state)
        safety = QLabel(
            "Read-only probes & gated track\nRuns stay simulated" if self.config.hardware_enabled
            else "Physical serial ports closed\nNo hardware I/O active"
        )
        safety.setObjectName("sidebarSafetyCopy"); safety.setWordWrap(True)
        safety_layout.addWidget(safety_title); safety_layout.addWidget(safety)
        self.safety_card, self.safety_title, self.safety_copy = safety_card, safety_title, safety
        nav.addWidget(safety_card)

        content = QVBoxLayout(); content.setContentsMargins(0, 0, 0, 0); content.setSpacing(10)
        top = QFrame(); top.setObjectName("topbar"); top_layout = QHBoxLayout(top); top_layout.setContentsMargins(24, 10, 24, 10); top_layout.setSpacing(10)
        location = QVBoxLayout(); location.setSpacing(0)
        app_label = QLabel("2G U-CHANNEL LONG CORE"); app_label.setObjectName("topEyebrow")
        self.page_location = QLabel("Control center"); self.page_location.setObjectName("topLocation")
        location.addWidget(app_label); location.addWidget(self.page_location)
        top_layout.addLayout(location); top_layout.addStretch()
        self._top_layout, self.updater, self.update_button = top_layout, None, None
        self.theme_button = QPushButton("Dark mode")
        self.theme_button.setObjectName("themeToggle")
        self.theme_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.theme_button.setAccessibleName("Toggle light and dark theme")
        self.theme_button.clicked.connect(self.toggle_theme)
        top_layout.addWidget(self.theme_button)
        self.mode_badge = QLabel("HARDWARE PROBES ENABLED" if self.config.hardware_enabled else "SIMULATION ONLY")
        self.mode_badge.setObjectName("modeBadgeLive" if self.config.hardware_enabled else "modeBadge")
        top_layout.addWidget(self.mode_badge)
        body = QFrame(); body.setObjectName("contentBody")
        body_layout = QVBoxLayout(body); body_layout.setContentsMargins(16, 12, 16, 14); body_layout.addWidget(self.stack)
        content.addWidget(top); content.addWidget(body, 1)
        content_widget = QWidget(); content_widget.setLayout(content)
        shell.addWidget(sidebar); shell.addWidget(content_widget, 1); self.setCentralWidget(central)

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
        self._top_layout.insertWidget(1, self.update_button, 0, Qt.AlignmentFlag.AlignVCenter)

    def set_theme(self, theme: str, *, persist: bool = True) -> str:
        mode = apply_theme(theme, self)
        self.theme_mode = mode
        if persist:
            save_theme(mode, self._ui_settings)
        is_dark = mode == DARK_THEME
        self.theme_button.setText("Light mode" if is_dark else "Dark mode")
        self.theme_button.setToolTip("Switch to light theme" if is_dark else "Switch to dark theme")
        set_dynamic_property(self.theme_button, "theme", mode)
        if self.update_button is not None:
            self.update_button.apply_theme(mode)
        return mode

    def toggle_theme(self) -> None:
        self.set_theme(LIGHT_THEME if self.theme_mode == DARK_THEME else DARK_THEME)

    def show_page(self, name: str) -> None:
        if name != "Commissioning" and self.pages["Commissioning"].track_busy:
            name = "Commissioning"
        elif name != "Motor test" and self.pages["Motor test"].busy:
            name = "Motor test"
        self.stack.setCurrentWidget(self.pages[name])
        self.page_location.setText(name)
        for page_name, control in self.nav_buttons.items(): control.setChecked(page_name == name)
        refresh = getattr(self.pages[name], "refresh", None)
        if refresh: refresh()

    def refresh_all(self) -> None:
        for page in self.pages.values():
            refresh = getattr(page, "refresh", None)
            if refresh: refresh()

    def changed(self, message: str) -> None:
        self.log_event(message); self._persist(); self.refresh_all()

    def log_event(self, message: str, level: int = logging.INFO) -> None:
        line = f"{datetime.now().strftime('%H:%M:%S')}  {message}"
        self.events.append(line); self.events = self.events[-500:]
        self.logger.log(level, message)
        for name in ("Overview", "Logs"):
            page = self.pages.get(name)
            if page and hasattr(page, "refresh"): page.refresh()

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
        self.pages["Plots"].refresh()
        self.pages["Overview"].refresh()

    def _on_progress(self, current: int, total: int) -> None:
        self.instrument_state.publish_queue(expected_action=current, completed_actions=current)
        self.pages["Run"].progress.setValue(round(current * 100 / total))

    def _on_state(self, state: str, message: str) -> None:
        self.instrument_state.publish_queue(run_state=state)
        page: RunPage = self.pages["Run"]
        page.state.setText(state); page.detail.setText(message); page.pause.setText("Resume" if state == "Paused" else "Pause")
        self.log_event(message); self.refresh_all()

    def _on_failure(self, message: str) -> None:
        self.log_event(message, logging.ERROR); QMessageBox.critical(self, "Run failed", message)

    def _on_finished(self, state: str) -> None:
        self.instrument_state.publish_queue(run_state=state)
        self.pages["Run"].state.setText(state)
        self.pages["Run"].detail.setText(f"Simulation {state.lower()}")
        if state == "Completed":
            self.pages["Run"].clear_highlight()
        if self._run_record:
            self._run_record.update(state=state, finished_at=datetime.now().astimezone().isoformat())
            try:
                self.repository.save_run(self._run_record, self.results)
            except OSError as exc:
                self.log_event(f"Could not save run record: {exc}", logging.ERROR)
            self._run_record = None
        self.log_event(f"Run {state.lower()}")
        self._persist(); self.refresh_all()
        if self._close_pending:
            self.close()

    def closeEvent(self, event: QCloseEvent) -> None:
        commissioning = self.pages["Commissioning"]
        if commissioning.track_busy:
            self.show_page("Commissioning")
            event.ignore()
            return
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
        self._persist(); event.accept()
