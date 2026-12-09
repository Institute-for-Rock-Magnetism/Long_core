"""IRM database and Queue database-workflow tests (offscreen, simulated DB only)."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import csv
import logging
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication, QMessageBox

from long_core_gui.domain import QueuePlan
from long_core_gui.domain.models import HomingPolicy, TreatmentOrder
from long_core_gui.infrastructure import ApplicationConfig
from long_core_gui.infrastructure.config import IrmDatabaseSettings
from long_core_gui.infrastructure.irm_database import open_simulated, simulated_rows
from long_core_gui.services import WorkspaceRepository
from long_core_gui.ui.database_page import DatabasePage
from long_core_gui.ui.database_login import Credentials, SignInDialog
from long_core_gui.ui.database_session import LAST_LOGIN_SETTING_KEY, LAST_USER_SETTING_KEY, sign_in_problem
from long_core_gui.ui.main_window import MainWindow
from long_core_gui.ui.pages import QueuePage
from test_run_engine import pump_until

APP = QApplication.instance() or QApplication([])


class DatabaseWorkflowTests(unittest.TestCase):
    def setUp(self):
        env_patch = patch.dict(os.environ, {}, clear=False)
        env_patch.start()
        self.addCleanup(env_patch.stop)
        os.environ.pop("LONG_CORE_HARDWARE", None)
        os.environ.pop("LONG_CORE_IRMDB_PASSWORD", None)

        self.temp = tempfile.TemporaryDirectory()
        self.repo = WorkspaceRepository(Path(self.temp.name) / "data")
        self.ui_settings = QSettings(str(Path(self.temp.name) / "ui.ini"), QSettings.Format.IniFormat)
        self.window = MainWindow(
            ApplicationConfig(),
            self.repo,
            logging.getLogger("test_database_ui"),
            settings=self.ui_settings,
        )
        self.session = self.window.database_session
        # The IRM database is reached only by signing in; tests sign in to a
        # stand-in (marked simulated, so nothing is written to the lab database).
        self.stand_in = lambda: open_simulated()
        prompt = lambda *_a: Credentials("tester", "pw", False)
        for target in ("long_core_gui.ui.pages.ask_credentials", "long_core_gui.ui.database_page.ask_credentials"):
            patcher = patch(target, return_value=prompt)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch("long_core_gui.ui.database_session.open_odbc", side_effect=lambda *_a, **_k: self.stand_in())
        patcher.start()
        self.addCleanup(patcher.stop)
        self.queue: QueuePage = self.window.pages["Queue"]
        self.db_page: DatabasePage = self.window.pages["Database"]
        self.window.show_page("Queue")

    def tearDown(self):
        pump_until(lambda: not self.session.busy)
        self.window.close()
        self.window.deleteLater()
        APP.processEvents()
        self.temp.cleanup()

    def connect(self):
        self.queue.connect_database()
        pump_until(lambda: not self.session.busy)
        self.assertTrue(self.session.connected, self.session.last_message)

    def choose(self, user: str):
        self.queue.choose_user(user)
        pump_until(lambda: not self.session.busy)

    # ------------------------------------------------- session & queue flow

    def test_shared_session_starts_disconnected_without_password(self):
        self.assertIn("Database", self.window.nav_buttons)
        self.assertFalse(self.session.connected)
        self.assertEqual(self.queue.db_chip.text(), "Not connected")
        self.assertEqual(self.db_page.connection_chip.text(), "Not connected")
        self.assertFalse(self.queue.add_specimens_button.isEnabled())

    def test_queue_connect_choose_user_filter_and_add_from_database(self):
        self.connect()
        self.assertEqual(self.queue.db_chip.text(), "Test database")
        self.assertEqual(self.db_page.connection_chip.text(), "Test database")
        users = [self.queue.user_picker.itemText(i) for i in range(self.queue.user_picker.count())]
        self.assertEqual(users, ["demo", "demo_student", "teaching"])

        # Searchable user picker resolves a unique substring on Enter.
        self.queue.user_picker.setEditText("teach")
        self.queue._commit_user_text()
        pump_until(lambda: not self.session.busy)
        self.assertEqual(self.session.user, "teaching")
        self.assertEqual(self.queue.specimen_table.rowCount(), 1)

        self.choose("demo")
        self.assertEqual(self.queue.specimen_table.rowCount(), 6)
        self.assertEqual(self.queue.user_chip.text(), "User demo")
        self.assertEqual(self.queue.specimen_count_chip.text(), "6 specimens")
        self.assertTrue(self.queue.db_status.text().startswith("READY - "))
        self.assertEqual(self.ui_settings.value(LAST_USER_SETTING_KEY), "demo")

        # Batch filter + selection count + filtering clears selection so hidden rows cannot be added.
        self.queue.batch.setCurrentIndex(self.queue.batch.findData("FLOW-1"))
        self.assertEqual(self.queue.specimen_table.rowCount(), 2)
        self.queue.specimen_table.selectAll()
        self.assertEqual(self.queue.selection_chip.text(), "2 selected of 2 shown")
        self.assertEqual(self.queue.add_specimens_button.text(), "Add 2 to queue")

        self.queue.specimen_filter.setText("102")
        self.assertEqual(self.queue.specimen_table.rowCount(), 1)
        self.assertEqual(self.queue.selection_chip.text(), "0 selected of 1 shown")
        self.assertFalse(self.queue.add_specimens_button.isEnabled())

        self.queue.specimen_filter.clear()
        self.queue.measurement.setCurrentText("Magnetic Moment")
        self.queue.mode.setCurrentText("Discrete")
        self.queue.positions.setText("0, 10")
        self.assertIn("2 positions (0–10 mm)", self.queue.step_preview.text())

        self.queue.specimen_table.selectAll()
        self.assertEqual(self.queue.add_specimens_button.text(), "Add 2 to queue")
        self.queue.add_selected_to_queue()

        steps = self.window.queue_steps
        self.assertEqual([s.sample.sample_id for s in steps], ["BX-101", "BX-102"])
        self.assertEqual((steps[0].sample.azimuth_deg, steps[0].sample.mass_g, steps[0].sample.owner), (125.0, 23.4, "demo"))
        self.assertEqual(steps[0].discrete.positions_mm, (0.0, 10.0))

        # Queue table shows Source ("Database" + icon), Owner, compact step, and sample tooltip.
        self.assertEqual(self.queue.table.rowCount(), 2)
        self.assertEqual(self.queue.table.item(0, 1).text(), "BX-101")
        self.assertEqual(self.queue.table.item(0, 2).text(), "Database")
        self.assertFalse(self.queue.table.item(0, 2).icon().isNull())
        self.assertEqual(self.queue.table.item(0, 3).text(), "demo")
        self.assertIn("Moment", self.queue.table.item(0, 4).text())
        tip = self.queue.table.item(0, 1).toolTip()
        self.assertIn("125° / 30°", tip)
        self.assertIn("23.4 g", tip)
        self.assertIn("2.2 cm", tip)

        # Double-clicking a specimen row adds it to the queue.
        self.queue._on_specimen_double_clicked(self.queue.specimen_table.model().index(0, 0))
        self.assertEqual(len(self.window.queue_steps), 3)

    def test_typed_id_found_not_found_and_fill_from_database(self):
        self.connect()
        self.choose("demo")
        self.queue.sample_source.set_value("manual")
        self.queue._show_sample_source("manual")

        # Matching typed ID reports match live and fills database details on add.
        self.queue.sample_id.setText("LC-A02")
        self.assertIn("Found in the database", self.queue.manual_match_label.text())
        self.queue.add_step()
        first = self.window.queue_steps[0].sample
        self.assertEqual((first.length_cm, first.collection, first.owner), (148.5, "LAKE-A", "demo"))
        self.assertEqual(self.queue.table.item(0, 2).text(), "Database")

        # Unknown typed ID says no database details and adds as Manual.
        self.queue.sample_id.setText("MANUAL-99")
        self.assertIn("without database details", self.queue.manual_match_label.text())
        self.queue.add_step()
        second = self.window.queue_steps[1].sample
        self.assertIsNone(second.owner)
        self.assertEqual(self.queue.table.item(1, 2).text(), "Manual")
        self.assertEqual(self.queue.table.item(1, 3).text(), "—")

        # Add BX-101 while disconnected, then reconnect and Fill from database.
        self.queue.disconnect_database()
        self.queue.sample_id.setText("BX-101")
        self.queue.add_step()
        self.assertIsNone(self.window.queue_steps[2].sample.owner)
        self.assertEqual(self.queue.table.item(2, 2).text(), "Manual")

        self.connect()
        self.choose("demo")
        self.queue.fill_queue_details()
        filled = self.window.queue_steps[2].sample
        self.assertEqual((filled.mass_g, filled.collection, filled.owner), (23.4, "FLOW-1", "demo"))
        self.assertEqual(self.queue.table.item(2, 2).text(), "Database")
        self.assertIn("Filled details for 1", self.queue.db_status.text())

    def test_specimen_formatting_warnings_and_detail_pane(self):
        custom_specimens = (
            ("TINY-1", "Very small synthetic sample with a long descriptive note", 1.25, "SYN", 45.0, 20.0, None, None, 0.0123, 0.0055, "demo"),
            ("NEG-1", "Negative mass sample", 2.0, "BAD", None, None, None, None, -0.01, 10.0, "demo"),
            ("PH-1", "Placeholder mass sample", 2.2, "PLACE", 90.0, 10.0, None, None, 1000.0, 10.6, "demo"),
        )
        self.stand_in = lambda: open_simulated(None, users=("demo",), specimens=custom_specimens)
        self.connect()
        self.choose("demo")

        rows_by_id = {self.queue.specimen_table.item(r, 0).text(): r for r in range(self.queue.specimen_table.rowCount())}
        tiny_row = rows_by_id["TINY-1"]
        neg_row = rows_by_id["NEG-1"]
        ph_row = rows_by_id["PH-1"]

        # 0.0123 g displays with mg precision instead of truncating to "0.01".
        self.assertEqual(self.queue.specimen_table.item(tiny_row, 4).text(), "12.3 mg")
        self.assertIn("long descriptive note", self.queue.specimen_table.item(tiny_row, 1).toolTip())

        # Non-positive mass and 1000 g placeholder carry warning tooltips.
        self.assertIn("not positive", self.queue.specimen_table.item(neg_row, 4).toolTip().lower())
        self.assertIn("placeholder", self.queue.specimen_table.item(ph_row, 4).toolTip().lower())

        # Selecting NEG-1 populates the detail pane with missing/ignored chips.
        self.queue.specimen_table.selectRow(neg_row)
        self.assertFalse(self.queue.detail_content.isHidden())
        self.assertTrue(self.queue.detail_empty.isHidden())
        self.assertEqual(self.queue.detail_fields["id"].text(), "NEG-1")
        issue_texts = [
            self.queue.detail_issues_layout.itemAt(i).widget().text()
            for i in range(self.queue.detail_issues_layout.count())
        ]
        self.assertTrue(any("Mass ignored: not positive" in t for t in issue_texts), issue_texts)
        self.assertTrue(any("No orientation" in t for t in issue_texts), issue_texts)

        # Adding NEG-1 shows the "Not copied" note and ignores negative mass.
        self.queue.add_selected_to_queue()
        self.assertIsNone(self.window.queue_steps[0].sample.mass_g)
        self.assertIn("Not copied", self.queue.db_status.text())

        # Selecting the queued row shows its details and ignored-field chips.
        self.queue.table.selectRow(0)
        self.assertEqual(self.queue.detail_context_chip.text(), "Database")
        self.assertEqual(self.queue.detail_fields["id"].text(), "NEG-1")

    def test_apply_step_settings_to_selected_rows_preserves_sample(self):
        self.connect()
        self.choose("demo")
        self.queue.batch.setCurrentIndex(self.queue.batch.findData("FLOW-1"))
        self.queue.specimen_table.selectAll()
        self.queue.add_selected_to_queue()
        self.assertEqual(len(self.window.queue_steps), 2)

        self.queue.mode.setCurrentText("Discrete")
        self.queue.positions.setText("0, 10, 20, 30, 40, 50")
        self.queue.value.setValue(20.0)
        self.queue.order.setCurrentText(TreatmentOrder.AFTER_MEASUREMENT.value)
        self.queue.table.selectRow(0)
        self.queue.apply_step_settings_to_selected()

        first, second = self.window.queue_steps[0], self.window.queue_steps[1]
        self.assertEqual(first.sample.sample_id, "BX-101")
        self.assertEqual(first.sample.owner, "demo")
        self.assertEqual(first.sample.mass_g, 23.4)
        self.assertEqual(first.treatment_value, 20.0)
        self.assertEqual(first.treatment_order, TreatmentOrder.AFTER_MEASUREMENT)
        self.assertEqual(first.discrete.positions_mm, (0.0, 10.0, 20.0, 30.0, 40.0, 50.0))
        self.assertEqual(second.treatment_value, 0.0)

    def sign_in(self, page, login="demo", password="pw-1", remember=True, opened=None, error=None):
        """Sign in to the "IRM database" through a page, with open_odbc faked."""
        seen = [] if opened is None else opened

        def fake_open(settings, password_):
            seen.append((settings.user, password_))
            if error:
                raise RuntimeError(error)
            practice = open_simulated()
            practice.simulated = False  # looks like the lab database to the app
            practice.description = "DSN=irmdb"
            return practice

        module = "long_core_gui.ui.pages" if page is self.queue else "long_core_gui.ui.database_page"
        asked = []

        def prompt(suggested, target):
            asked.append(suggested)
            return Credentials(login, password, remember) if login is not None else None

        with patch(f"{module}.ask_credentials", return_value=prompt),                 patch("long_core_gui.ui.database_session.open_odbc", side_effect=fake_open):
            page.connect_database()
            pump_until(lambda: not self.session.busy)
        return seen, asked

    def test_each_person_signs_in_with_their_own_login(self):
        self.assertEqual(self.queue.connect_button.text(), "Sign in...")
        self.assertFalse(hasattr(self.queue, "db_source"))  # no practice database to pick
        opened, asked = self.sign_in(self.queue, "demo_student", "s3cret")
        self.assertEqual(opened, [("demo_student", "s3cret")])
        self.assertTrue(self.session.connected)
        self.assertEqual(self.session.login, "demo_student")
        # The person signing in is shown, and their own specimens are picked.
        self.assertEqual(self.queue.db_chip.text(), "IRM database: demo_student")
        pump_until(lambda: not self.session.busy)
        self.assertEqual(self.session.user, "demo_student")
        self.assertEqual(self.queue.disconnect_button.text(), "Sign out")
        # The password is not kept anywhere in the session or saved settings.
        self.assertNotIn("s3cret", repr(vars(self.session)))
        self.ui_settings.sync()
        saved = {key: self.ui_settings.value(key) for key in self.ui_settings.allKeys()}
        self.assertNotIn("s3cret", repr(saved))
        self.assertEqual(saved.get(LAST_LOGIN_SETTING_KEY), "demo_student")

        # Signing out forgets the login; the next person gets the remembered user name.
        self.queue.disconnect_database()
        self.assertFalse(self.session.connected)
        self.assertEqual(self.session.login, "")
        self.assertEqual(self.queue.connect_button.text(), "Sign in...")
        opened, asked = self.sign_in(self.queue, "teaching", "other-pw", remember=False)
        self.assertEqual(asked, ["demo_student"])
        self.assertEqual(opened, [("teaching", "other-pw")])
        self.assertEqual(self.session.login, "teaching")
        self.assertIsNone(self.ui_settings.value(LAST_LOGIN_SETTING_KEY))

    def test_login_without_a_matching_owner_leaves_the_user_to_choose(self):
        self.sign_in(self.queue, "IRM", "pw")
        self.assertTrue(self.session.connected)
        self.assertEqual(self.session.user, "")
        self.assertIn("Signed in as IRM", self.session.last_message)

    def test_cancelled_sign_in_does_not_connect(self):
        opened, asked = self.sign_in(self.db_page, login=None)
        self.assertEqual(opened, [])
        self.assertEqual(len(asked), 1)
        self.assertFalse(self.session.connected)
        self.assertFalse(self.session.busy)

    def test_failed_sign_in_says_who_and_why(self):
        self.window.show_page("Database")
        self.sign_in(self.db_page, "demo", "wrong", error="Access denied for user 'demo'")
        self.assertFalse(self.session.connected)
        self.assertEqual(self.session.login, "")
        self.assertIn("Could not sign in as demo: the user name or password was not accepted.", self.db_page.message.text())
        # The typed user name is suggested again, the password is not kept.
        _, asked = self.sign_in(self.db_page, login=None)
        self.assertEqual(asked, ["demo"])

    def test_no_sign_in_at_start_even_with_the_old_password_variable(self):
        self.ui_settings.setValue(LAST_USER_SETTING_KEY, "demo")
        with patch.dict(os.environ, {"LONG_CORE_IRMDB_PASSWORD": "secret"}),                 patch("long_core_gui.ui.database_session.open_odbc") as opened:
            win = MainWindow(ApplicationConfig(), self.repo, logging.getLogger("test_no_auto"), settings=self.ui_settings)
            try:
                APP.processEvents()
                self.assertFalse(win.database_session.connected)
                self.assertFalse(win.database_session.busy)
                opened.assert_not_called()
            finally:
                win.close()
                win.deleteLater()
                APP.processEvents()

    def test_sign_in_problems_are_said_in_plain_words(self):
        self.assertIn("not accepted", sign_in_problem("('28000', \"[MySQL] Access denied for user 'x'\")"))
        self.assertIn("could not be reached", sign_in_problem("Can't connect to MySQL server on 'host' (10060)"))
        self.assertIn("not set up", sign_in_problem("[IM002] Data source name not found"))
        self.assertEqual(sign_in_problem("something else"), "something else")

    def test_sign_in_dialog_needs_both_fields_and_hides_the_password(self):
        dialog = SignInDialog("", "DSN=irmdb", self.window)
        self.assertFalse(dialog.sign_in_button.isEnabled())
        dialog.login.setText("demo")
        self.assertFalse(dialog.sign_in_button.isEnabled())
        dialog.password.setText("pw")
        self.assertTrue(dialog.sign_in_button.isEnabled())
        self.assertEqual(dialog.password.echoMode(), dialog.password.EchoMode.Password)
        dialog.show_password.setChecked(True)
        self.assertEqual(dialog.password.echoMode(), dialog.password.EchoMode.Normal)
        credentials = dialog.credentials()
        self.assertEqual((credentials.login, credentials.password), ("demo", "pw"))
        self.assertNotIn("pw", repr(credentials).replace("password", ""))
        dialog.deleteLater()

    # ---------------------------------------------- database page: results

    def _completed_run(self, mode="simulation"):
        self.connect()
        self.choose("demo")
        self.queue.batch.setCurrentIndex(self.queue.batch.findData("FLOW-1"))
        self.queue.specimen_table.selectRow(0)
        self.queue.add_selected_to_queue()
        step = self.window.queue_steps[0]
        run_id = "abcdef123456"
        record = {
            "run_id": run_id,
            "state": "Completed",
            "started_at": "2026-12-08T10:00:00-06:00",
            "mode": mode,
            "plan": QueuePlan((step,), HomingPolicy.EVERY_RUN).to_dict(),
        }
        results = [
            {
                "run_id": run_id, "daq_type": "Sample", "sample_id": "BX-101", "sequence": 4,
                "position_mm": None, "reading": n, "x": 1.0, "y": 2.0, "z": 3.0,
                "timestamp": "2026-12-08T16:00:00+00:00",
            }
            for n in (1, 2)
        ]
        self.repo.save_run(record, results)
        return run_id

    def test_log_results_to_the_simulated_database_once(self):
        run_id = self._completed_run()
        self.window.show_page("Database")
        self.db_page._show_view("results")
        self.assertEqual(self.db_page.run_choice.currentData(), run_id)
        self.assertEqual(self.db_page.result_table.rowCount(), 1)
        self.assertEqual(self.db_page.result_table.item(0, 0).text(), "New")
        self.assertEqual(self.db_page.write_block_reason(), "")
        with patch.object(DatabasePage, "_ask", return_value=True) as asked:
            self.db_page.write_rows()
        pump_until(lambda: not self.session.busy)
        self.assertIn("BX-101", asked.call_args.args[2])
        stored = simulated_rows(self.session.database)
        self.assertEqual(
            [(r["SpecID"], r["SpecOwner"], r["N meas"], r["Meas Type"]) for r in stored],
            [("BX-101", "demo", 2, "AF")],
        )
        self.assertEqual(self.db_page.result_table.item(0, 0).text(), "Written")
        self.assertIn("already in the database", self.db_page.write_block_reason())
        self.db_page._show_view("history")
        self.assertEqual(self.db_page.history_table.rowCount(), 1)
        self.assertEqual(self.db_page.history_table.item(0, 4).text(), "Written")
        export = Path(self.temp.name) / "rows.csv"
        self.db_page.export_rows_to(str(export))
        with export.open(encoding="utf-8") as handle:
            self.assertEqual(next(csv.DictReader(handle))["SpecID"], "BX-101")

    def test_simulated_runs_never_go_to_the_live_database(self):
        self._completed_run()
        self.window.show_page("Database")
        self.db_page._show_view("results")
        # Pretend the shared connection is the live database.
        self.session.database.simulated = False
        self.assertIn("off", self.db_page.write_block_reason())
        self.window.config = replace(self.window.config, irm_database=IrmDatabaseSettings(writes_enabled=True))
        self.db_page.refresh()
        self.assertIn("simulated", self.db_page.write_block_reason())
        self.assertFalse(self.db_page.write_button.isEnabled())

    def test_offer_after_run_asks_and_respects_the_setting(self):
        run_id = self._completed_run()
        with patch.object(DatabasePage, "_ask", return_value=False) as asked:
            self.db_page.offer_after_run(run_id)
        self.assertEqual(asked.call_count, 1)
        self.assertEqual(simulated_rows(self.session.database), [])
        self.db_page.ask_after_run.setChecked(False)
        self.assertFalse(self.window.config.irm_database.ask_after_run)
        with patch.object(DatabasePage, "_ask", return_value=True) as asked:
            self.db_page.offer_after_run(run_id)
        asked.assert_not_called()

    def test_live_connect_without_driver_reports_in_words(self):
        self.window.show_page("Database")
        self.sign_in(self.db_page, "demo", "pw", error="driver missing")
        self.assertFalse(self.session.connected)
        self.assertIn("Could not sign in as demo: driver missing", self.db_page.message.text())

    def test_close_blocked_while_session_busy_and_disconnects_on_close(self):
        self.connect()
        # Simulate an active task to verify closeEvent refuses while busy.
        self.session._task = object()  # type: ignore[assignment]
        with patch.object(QMessageBox, "information") as info:
            self.window.close()
        info.assert_called_once()
        self.assertTrue(self.session.connected)
        self.session._task = None
        self.window.close()
        self.assertFalse(self.session.connected)

    def test_view_results_opens_the_selected_sample_on_results(self):
        self.connect()
        self.choose("demo")
        results = self.window.pages["Plots"]
        self.assertTrue(hasattr(results, "show_sample"))

        # Nothing selected: nothing to show.
        self.queue.specimen_table.clearSelection()
        self.queue.table.clearSelection()
        self.queue.refresh()
        self.assertFalse(self.queue.view_results_button.isEnabled())

        self.queue.specimen_table.selectRow(0)
        selected_id = self.queue.shown[0].specimen_id
        self.assertTrue(self.queue.view_results_button.isEnabled())
        self.queue.view_results_button.click()
        self.assertIs(self.window.stack.currentWidget(), results)

        # The button passes the selected specimen, and then a selected queue row.
        seen: list[str] = []
        with patch.object(results, "show_sample", side_effect=seen.append):
            self.window.show_page("Queue")
            self.queue.view_results_button.click()
            self.queue.specimen_table.selectRow(1)
            second_id = self.queue.shown[1].specimen_id
            self.queue.view_results_button.click()
        self.assertEqual(seen, [selected_id, second_id])

if __name__ == "__main__":
    unittest.main()
