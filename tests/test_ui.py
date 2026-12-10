"""End-to-end desktop workflows using isolated simulated workspaces."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import logging
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication, QMessageBox
from long_core_gui.infrastructure import ApplicationConfig, Subsystem, load_application_config
from long_core_gui.services import WorkspaceRepository
from long_core_gui.ui.main_window import MainWindow
from long_core_gui.ui.recipe_dialog import RecipeDialog
from long_core_gui.domain import MeasurementMode, HomingPolicy
from test_run_engine import pump_until

APP = QApplication.instance() or QApplication([])


class DesktopWorkflowTests(unittest.TestCase):
    def setUp(self):
        env_patch = patch.dict(os.environ, {}, clear=False)
        env_patch.start()
        self.addCleanup(env_patch.stop)
        os.environ.pop("LONG_CORE_IRMDB_PASSWORD", None)
        self.temp = tempfile.TemporaryDirectory()
        self.repo = WorkspaceRepository(Path(self.temp.name)/"data")
        self.ui_settings = QSettings(str(Path(self.temp.name) / "ui.ini"), QSettings.Format.IniFormat)
        self.window = MainWindow(
            ApplicationConfig(simulation_speed=1000),
            self.repo,
            logging.getLogger("test_ui"),
            settings=self.ui_settings,
        )
        self.window.config_path = Path(self.temp.name)/"application.json"
        self.window.show()
        APP.processEvents()

    def tearDown(self):
        from long_core_gui.ui.theme import LIGHT_THEME, apply_theme

        if self.window.engine.active:
            self.window.engine.abort()
            pump_until(lambda: not self.window.engine.active)
        self.window.close()
        self.window.deleteLater()
        apply_theme(LIGHT_THEME)
        APP.processEvents()
        self.temp.cleanup()

    def add_recipe(self):
        queue = self.window.pages["Queue"]
        queue.sample_id.setText("CORE-01")
        queue.mode.setCurrentText(MeasurementMode.DISCRETE.value)
        queue.add_step()

    def test_queue_preview_execution_history_and_export(self):
        self.add_recipe()
        run = self.window.pages["Run"]
        run.homing.setCurrentText(HomingPolicy.NEVER.value)
        self.assertIn("SQUID DAQ", run.actions.toPlainText())
        self.assertEqual(self.repo.load()[1], HomingPolicy.NEVER)
        self.window.start_run()
        self.assertFalse(self.window.pages["Queue"].isEnabled())
        pump_until(lambda: not self.window.engine.active)
        # LabVIEW order: Bkgnd #1, each cup once at its centre, then Bkgnd #2.
        self.assertEqual([r["daq_type"] for r in self.window.results], ["Background", "Sample", "Background"])
        self.assertEqual(len(self.repo.list_runs()[0]["results"]), 3)
        self.assertEqual(self.repo.list_runs()[0]["state"], "Completed")
        self.assertEqual(run.progress.value(), 100)
        self.assertTrue(self.window.pages["Queue"].isEnabled())
        data = self.window.pages["Run data"]
        data.run.setCurrentIndex(1)
        self.assertEqual(data.table.rowCount(), 3)
        output = Path(self.temp.name)/"export.csv"
        self.repo.export_results(output, data.records)
        self.assertIn("CORE-01", output.read_text())

    def test_recipe_metadata_and_commissioning_configuration_persist(self):
        self.add_recipe()
        editor = RecipeDialog(self.window.queue_steps[0], self.window)
        editor.fields["sample", "site"].setText("IRM")
        editor.fields["sample", "volume_cc"].setText("12.5")
        editor.fields["discrete", "readings_per_position"].setText("2")
        editor.save()
        self.assertEqual(editor.step.sample.site, "IRM")
        self.assertEqual(editor.step.discrete.readings_per_position, 2)
        page = self.window.pages["Commissioning"]
        page._port_controls[Subsystem.SQUID].setCurrentText("COM42")
        page.save_configuration()
        restored = load_application_config(self.window.config_path)
        self.assertEqual(restored.instruments.profile(Subsystem.SQUID).port, "COM42")
        self.assertEqual(restored.instruments.profile(Subsystem.TRACK).port, "COM4")

    def test_close_waits_for_worker_and_marks_aborted_run(self):
        self.add_recipe()
        self.window.start_run()
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            self.window.close()
        self.assertTrue(self.window._close_pending)
        pump_until(lambda: not self.window.engine.active)
        self.assertFalse(self.window.isVisible())
        self.assertEqual(self.repo.list_runs()[0]["state"], "Aborted")
    def test_closing_commissioning_track_releases_live_twin_feed(self):
        from dataclasses import replace
        from long_core_gui.domain.twin import Provenance, TrackSample
        from long_core_gui.infrastructure.simulated_smc25 import SimulatedSmc25

        self.window.config = replace(self.window.config, hardware_enabled=True)
        page = self.window.pages["Commissioning"]
        store = self.window.instrument_state
        store.publish_track_sample(TrackSample(1, 55000), Provenance.SIMULATED, source="run-sim")
        with patch("long_core_gui.ui.commissioning.PySerialTransport", SimulatedSmc25), patch(
            "long_core_gui.ui.commissioning.hardware_access_enabled", return_value=True,
        ):
            page._refresh_track_status()
            pump_until(lambda: not page.track_busy and store.snapshot().track.last is not None
                       and store.snapshot().track.provenance is Provenance.LIVE)
            self.assertEqual(store.snapshot().track.last.position_steps, 1000)
            self.assertTrue(page.close_track())
        self.assertEqual(store.snapshot().track.provenance, Provenance.SIMULATED)
        self.assertEqual(store.snapshot().track.last.position_steps, 55000)

    def test_background_probe_uses_capture_and_releases_thread(self):
        from dataclasses import replace
        from long_core_gui.infrastructure.serial_transport import SimulatedSerialTransport
        self.window.config = replace(self.window.config, hardware_enabled=True)
        page = self.window.pages["Commissioning"]
        profile = self.window.config.instruments.profile(Subsystem.SQUID)
        transport = SimulatedSerialTransport(profile, responses=["F1 R1 SE LC\r"])
        with patch("long_core_gui.ui.commissioning.PySerialTransport", return_value=transport):
            page._start_probe(Subsystem.SQUID, profile)
            self.assertTrue(page.busy)
            pump_until(lambda: not page.busy)
        self.assertEqual(page.table.item(list(Subsystem).index(Subsystem.SQUID), 4).text(), "OK")
        self.assertEqual(len(list((self.repo.directory/"probes").glob("*.json"))), 1)
        self.assertEqual(transport.writes, (b"\rZSSA\r",))

    def test_commissioning_layout_hides_engineering_until_needed(self):
        from long_core_gui.infrastructure.simulated_smc25 import SimulatedSmc25

        page = self.window.pages["Commissioning"]
        self.window.show_page("Commissioning")
        APP.processEvents()
        self.assertEqual(page.header.title.text(), "Commissioning")
        self.assertEqual(page.probe_button.property("kind"), "primary")
        actions = [page.header.actions.itemAt(i).widget() for i in range(page.header.actions.count())]
        self.assertEqual(actions, [page.detect_button, page.save_button, page.probe_button])
        self.assertEqual(
            [w for w in page.findChildren(type(page.probe_button)) if w.property("kind") == "primary"],
            [page.probe_button],
        )
        headers = [page.table.horizontalHeaderItem(i).text() for i in range(page.table.columnCount())]
        self.assertEqual(headers, ["Instrument", "Port", "Baud rate", "Read-only probe", "Last result"])
        self.assertEqual(page.table.item(0, 4).text(), "Not probed")
        # Rows show plain names but still resolve to the subsystem enum.
        squid_row = list(Subsystem).index(Subsystem.SQUID)
        page.table.selectRow(squid_row)
        self.assertEqual(page._selected_subsystem(), Subsystem.SQUID)
        self.assertEqual(page._profile_for(Subsystem.MS).port, None)
        # Raw commands and the duplicate track panel start collapsed.
        self.assertFalse(page.raw_section.expanded)
        self.assertFalse(page.track_section.expanded)
        self.assertTrue(page.custom_input.isHidden() or not page.custom_input.isVisible())
        self.assertIn("allowlist", page.raw_section.body_widget.findChildren(type(page.gate_label))[0].text())
        self.assertIn("Motor page", page.track_section.summary.text())
        # Opening the track forces the panel open so Stop and Abort stay reachable.
        with patch("long_core_gui.ui.commissioning.hardware_access_enabled", return_value=False):
            page._refresh_track_status()
            self.assertTrue(page.track_busy)
            self.assertTrue(page.track_section.expanded)
            self.assertFalse(page.track_section.toggle.isEnabled())
            pump_until(lambda: not page.track_busy)
        self.assertIsInstance(page._track.transport, SimulatedSmc25)
        self.assertTrue(page.track_section.expanded)
        self.assertTrue(page.track_stop.isVisible() and page.track_stop.isEnabled())
        self.assertTrue(page.close_track())
        self.assertTrue(page.track_section.toggle.isEnabled())

    def test_header_update_button_opens_popover(self):
        from PySide6.QtCore import QSettings
        from PySide6.QtGui import QPalette
        from PySide6.QtWidgets import QFrame
        from long_core_gui import __version__
        from long_core_gui.labupdate.qt import CheckUpdatesButton
        from long_core_gui.services.updates import InstrumentUpdater, long_core_busy_reason, update_config
        from long_core_gui.ui.theme import APP_STYLE

        def forbidden_opener(*_args, **_kwargs):
            raise AssertionError("UI test must not access the network")

        self.assertIsNone(self.window.update_button)
        previous_style = APP.styleSheet()
        APP.setStyleSheet(APP_STYLE)
        settings = QSettings(str(Path(self.temp.name) / "updates.ini"), QSettings.Format.IniFormat)
        updater = InstrumentUpdater(
            update_config(), __version__, self.window,
            busy_reason=lambda: long_core_busy_reason(self.window),
            opener=forbidden_opener,
            preview="available",
            settings=settings,
        )
        try:
            self.window.attach_updater(updater)
            APP.processEvents()
            button = self.window.update_button
            topbar = self.window.findChild(QFrame, "topbar")
            self.assertIs(self.window.updater, updater)
            self.assertIsInstance(button, CheckUpdatesButton)
            self.assertIsNotNone(topbar)
            self.assertIn(button, topbar.findChildren(CheckUpdatesButton))
            self.assertTrue(button.isVisible())
            self.assertTrue(button.property("badge"))
            self.assertEqual(button.toolTip(), f"Check for updates (v{__version__})")
            surface = button.popover.palette().color(QPalette.ColorRole.Button)
            ink = button.popover.palette().color(QPalette.ColorRole.WindowText)
            self.assertEqual(surface.alpha(), 255)
            self.assertGreater(surface.lightness(), 200)
            self.assertLess(ink.lightness(), 100)

            self.assertFalse(button.popover.isVisible())
            button.click()
            APP.processEvents()
            self.assertTrue(button.popover.isVisible())
            self.assertIn("2.0.0", button.popover.status.text())
            self.assertEqual(button.popover.notes.text(), "Release notes")

            button.click()
            APP.processEvents()
            self.assertFalse(button.popover.isVisible())
        finally:
            updater.shutdown()
            APP.setStyleSheet(previous_style)

    def test_attach_updater_replaces_button_and_keeps_tooltip_on_offline_check(self):
        from urllib.error import URLError
        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QFrame
        from long_core_gui import __version__
        from long_core_gui.labupdate.qt import CheckUpdatesButton
        from long_core_gui.services.updates import InstrumentUpdater, long_core_busy_reason, update_config

        def offline_opener(*_args, **_kwargs):
            raise URLError("offline")

        settings = QSettings(str(Path(self.temp.name) / "updates-offline.ini"), QSettings.Format.IniFormat)
        first = InstrumentUpdater(
            update_config(), __version__, self.window,
            busy_reason=lambda: long_core_busy_reason(self.window),
            opener=offline_opener,
            preview="idle",
            settings=settings,
        )
        second = InstrumentUpdater(
            update_config(), __version__, self.window,
            busy_reason=lambda: long_core_busy_reason(self.window),
            opener=offline_opener,
            settings=settings,
        )
        try:
            self.window.attach_updater(first)
            self.window.attach_updater(second)
            APP.processEvents()
            topbar = self.window.findChild(QFrame, "topbar")
            buttons = topbar.findChildren(CheckUpdatesButton)
            self.assertEqual(len(buttons), 1)
            button = buttons[0]
            self.assertIs(button, self.window.update_button)
            button.click()
            pump_until(lambda: not second._jobs)
            APP.processEvents()
            self.assertTrue(button.popover.isVisible())
            self.assertEqual(second.state.status, "error")
            self.assertEqual(button.toolTip(), f"Check for updates (v{__version__})")
        finally:
            first.shutdown()
            second.shutdown()

    def test_theme_toggle_persists_with_explicit_ini_qsettings(self):
        from long_core_gui.ui.theme import (
            APP_STYLE, DARK_APP_STYLE, DARK_THEME, LIGHT_THEME, _STYLE_TOKENS, active_theme,
        )

        for key in (*_STYLE_TOKENS[LIGHT_THEME], "ASSETS_DIR"):
            token = f"__{key}__"
            self.assertNotIn(token, APP_STYLE)
            self.assertNotIn(token, DARK_APP_STYLE)
        self.assertEqual(self.window.theme_mode, LIGHT_THEME)
        self.assertEqual(self.window.theme_button.text(), "Dark mode")

        self.window.theme_button.click()
        APP.processEvents()
        self.assertEqual(self.window.theme_mode, DARK_THEME)
        self.assertEqual(active_theme(), DARK_THEME)
        self.assertEqual(self.window.theme_button.text(), "Light mode")
        self.assertEqual(self.ui_settings.value("ui/theme"), DARK_THEME)

        # A new window reading the same INI settings restores dark mode.
        second = MainWindow(
            ApplicationConfig(simulation_speed=1000),
            self.repo,
            logging.getLogger("test_ui_theme"),
            settings=self.ui_settings,
        )
        try:
            self.assertEqual(second.theme_mode, DARK_THEME)
            self.assertEqual(second.theme_button.text(), "Light mode")
            second.theme_button.click()
            APP.processEvents()
            self.assertEqual(second.theme_mode, LIGHT_THEME)
            self.assertEqual(self.ui_settings.value("ui/theme"), LIGHT_THEME)
        finally:
            second.close()
            second.deleteLater()
            APP.processEvents()

    def test_sidebar_safety_card_and_mode_badge_distinguish_hardware_and_simulation(self):
        self.assertEqual(self.window.mode_badge.text(), "Simulation only")
        self.assertIn("Simulation only", self.window.safety_title.text())
        self.assertIn("closed", self.window.safety_copy.text().lower())

        hw_settings = QSettings(str(Path(self.temp.name) / "ui-hw.ini"), QSettings.Format.IniFormat)
        hw_window = MainWindow(
            ApplicationConfig(simulation_speed=1000, hardware_enabled=True),
            self.repo,
            logging.getLogger("test_ui_hw"),
            settings=hw_settings,
        )
        try:
            self.assertEqual(hw_window.mode_badge.text(), "Hardware probes enabled")
            self.assertEqual(hw_window.mode_badge.objectName(), "modeBadgeLive")
            self.assertIn("probes enabled", hw_window.safety_title.text())
            self.assertIn("simulated", hw_window.safety_copy.text().lower())
        finally:
            hw_window.close()
            hw_window.deleteLater()
            APP.processEvents()

    def test_pages_consistency_units_pills_and_viewport_sizes(self):
        queue = self.window.pages["Queue"]
        self.assertEqual(queue.add_button.property("kind"), "primary")
        self.assertEqual(queue._toolbar_buttons["Clear"].property("kind"), "dangerOutline")
        self.assertFalse(queue._toolbar_buttons["Clear"].isEnabled())
        self.assertEqual(queue.value.suffix(), " mT")

        data = self.window.pages["Run data"]
        self.assertEqual(data.status_pill.text(), "No data")
        self.assertEqual(data.status_pill.property("state"), "none")
        headers = [data.table.horizontalHeaderItem(i).text() for i in range(data.table.columnCount())]
        self.assertIn("Position (mm)", headers)
        self.assertIn("X (a.u.)", headers)
        self.assertIn("Inclination (°)", headers)
        self.assertIn("Geo incl. (°)", headers)

        plots = self.window.pages["Plots"]
        self.assertEqual(plots.status_pill.text(), "No data")
        self.assertEqual(plots.status_pill.property("state"), "none")

        commissioning = self.window.pages["Commissioning"]
        self.assertEqual(commissioning.track_stop.property("kind"), "danger")
        self.assertEqual(commissioning.track_abort.property("kind"), "danger")
        self.assertEqual(commissioning.gate_pill.text(), "Simulated")
        self.assertEqual(commissioning.gate_pill.property("tone"), "warning")

        for size in ((1080, 700), (1440, 900)):
            self.window.resize(*size)
            for name in self.window.pages:
                self.window.show_page(name)
                APP.processEvents()
                self.assertFalse(self.window.grab().isNull(), f"failed to render {name} at {size}")

    def test_home_workflow_rows_and_logs_append_filter_and_clear_view(self):
        home = self.window.pages["Overview"]
        self.window.show_page("Overview")
        self.assertEqual(home.header.title.text(), "Home")
        self.assertEqual(home.queue_row.chip.text(), "Tray 0 of 8")
        self.assertIn("Empty", home.queue_row.status.text())
        # The one filled button on Home is Move; it needs a target first.
        primary = [b for b in home.findChildren(type(home.move_button)) if b.property("kind") == "primary"]
        self.assertEqual(primary, [home.move_button])
        self.assertFalse(home.move_button.isEnabled())
        self.add_recipe()
        self.assertEqual(home.queue_row.chip.text(), "Tray 1 of 8")
        self.assertIn("Ready: 1 cup", home.run_row.status.text())
        home.queue_row.action.click()
        self.assertIs(self.window.stack.currentWidget(), self.window.pages["Queue"])

        logs = self.window.pages["Logs"]
        self.window.show_page("Logs")
        first = logs.text.item(0)
        before = logs.text.count()
        self.window.log_event("alpha event")
        self.window.log_event("beta event")
        self.assertEqual(logs.text.count(), before + 2)
        self.assertIs(logs.text.item(0), first, "Logs must append, not rebuild")
        logs.filter.setText("alpha")
        shown = [logs.text.item(i).text() for i in range(logs.text.count()) if not logs.text.item(i).isHidden()]
        self.assertEqual(len(shown), 1)
        self.assertTrue(shown[0].endswith("alpha event"))
        self.window.log_event("gamma event")
        self.assertTrue(logs.text.item(logs.text.count() - 1).isHidden())
        logs.filter.clear()
        logs.clear_view()
        self.assertEqual(logs.text.count(), 0)
        self.assertGreater(len(self.window.events), 0, "Clear view must not drop recorded events")
        self.window.log_event("delta event")
        self.assertEqual(logs.text.count(), 1)

    def test_queue_database_and_run_data_expose_dock_areas_and_reset_layout(self):
        from long_core_gui.ui.dock_layout import DockArea

        expected = (
            ("Queue", "queue", ["samples", "steps", "review", "details"], ("samples", "details"), "steps"),
            ("Database", "database", ["results", "history"], ("results", "history"), "history"),
            ("Run data", "run_data", ["filters", "measurements", "details"], ("filters", "details"), "measurements"),
        )
        self.window.resize(1440, 900)
        for page_name, area_key, panel_keys, tab_pair, hide_key in expected:
            self.window.show_page(page_name)
            APP.processEvents()
            page = self.window.pages[page_name]
            area = page.dock_area
            self.assertIsInstance(area, DockArea)
            self.assertEqual(area.key, area_key)
            self.assertEqual(list(area.panels), panel_keys)
            self.assertIsNotNone(page.panels_button.menu())

            first, second = tab_pair
            self.assertFalse(bool(area.tabifiedDockWidgets(area.panels[first])), f"{page_name} default should not be tabbed at 1440x900")
            area.tabify(first, second)
            APP.processEvents()
            self.assertTrue(bool(area.tabifiedDockWidgets(area.panels[first])), page_name)

            area.panels[hide_key].hide()
            APP.processEvents()
            self.assertTrue(area.panels[hide_key].isHidden(), page_name)

            area.reset_layout()
            APP.processEvents()
            self.assertFalse(bool(area.tabifiedDockWidgets(area.panels[first])), page_name)
            for key in panel_keys:
                self.assertFalse(area.panels[key].isHidden(), f"{page_name}.{key}")

        queue = self.window.pages["Queue"]
        queue_titles = {k: dock.windowTitle() for k, dock in queue.dock_area.panels.items()}
        self.assertEqual(
            queue_titles,
            {"samples": "1 Samples", "steps": "2 Steps", "review": "3 Review", "details": "Sample details"},
        )
        self.window.show_page("Queue")
        APP.processEvents()
        specimen_rows = queue.specimen_table.viewport().height() / queue.specimen_table.verticalHeader().defaultSectionSize()
        queue_rows = queue.table.viewport().height() / queue.table.verticalHeader().defaultSectionSize()
        self.assertGreaterEqual(specimen_rows, 9.5, f"specimen table too short: {specimen_rows:.1f} rows")
        self.assertGreaterEqual(queue_rows, 5.5, f"queue table too short: {queue_rows:.1f} rows")
