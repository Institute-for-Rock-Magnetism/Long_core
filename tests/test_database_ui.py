"""IRM database page, offscreen and against the simulated database only."""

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

from PySide6.QtWidgets import QApplication

from long_core_gui.domain import QueuePlan
from long_core_gui.domain.models import HomingPolicy
from long_core_gui.infrastructure import ApplicationConfig
from long_core_gui.infrastructure.config import IrmDatabaseSettings
from long_core_gui.infrastructure.irm_database import simulated_rows
from long_core_gui.services import WorkspaceRepository
from long_core_gui.ui.database_page import DatabasePage
from long_core_gui.ui.main_window import MainWindow
from test_run_engine import pump_until

APP = QApplication.instance() or QApplication([])


class DatabasePageTests(unittest.TestCase):
    def setUp(self):
        os.environ.pop("LONG_CORE_HARDWARE", None)
        self.temp = tempfile.TemporaryDirectory()
        self.repo = WorkspaceRepository(Path(self.temp.name) / "data")
        self.window = MainWindow(ApplicationConfig(), self.repo, logging.getLogger("test_database_ui"))
        self.page: DatabasePage = self.window.pages["Database"]
        self.window.show_page("Database")

    def tearDown(self):
        pump_until(lambda: not self.page.busy)
        self.window.close()
        self.window.deleteLater()
        APP.processEvents()
        self.temp.cleanup()

    def connect(self):
        self.page.connect_database()
        pump_until(lambda: not self.page.busy)
        self.assertTrue(self.page.connected, self.page.message.text())

    def choose(self, user):
        self.page.choose_user(user)
        pump_until(lambda: not self.page.busy)

    def test_page_is_in_the_rail_and_starts_disconnected(self):
        self.assertIn("Database", self.window.nav_buttons)
        self.assertEqual(self.page.connection_chip.text(), "Not connected")
        self.assertFalse(self.page.add_button.isEnabled())

    def test_users_specimens_filters_and_add_to_queue(self):
        self.connect()
        self.assertEqual(self.page.user_list.count(), 3)
        self.page.user_filter.setText("teach")
        self.assertEqual([self.page.user_list.item(i).text() for i in range(self.page.user_list.count())], ["teaching"])
        self.page.user_filter.clear()
        self.choose("demo")
        self.assertEqual(self.page.specimen_table.rowCount(), 6)
        self.assertEqual(self.page.user_chip.text(), "User demo")
        self.page.batch.setCurrentIndex(self.page.batch.findData("FLOW-1"))
        self.assertEqual(self.page.specimen_table.rowCount(), 2)
        self.assertIn("2 of 6", self.page.count_chip.text())
        self.page.specimen_filter.setText("102")
        self.assertEqual(self.page.specimen_table.rowCount(), 1)
        self.page.specimen_filter.clear()
        queue = self.window.pages["Queue"]
        queue.measurement.setCurrentText("Magnetic Moment")
        queue.mode.setCurrentText("Discrete")
        queue.positions.setText("0, 10")
        self.page.refresh()
        self.assertIn("Discrete", self.page.template_note.text().title())
        self.page.specimen_table.selectAll()
        self.assertEqual(self.page.add_button.text(), "Add 2 to queue")
        self.page.add_selected_to_queue()
        steps = self.window.queue_steps
        self.assertEqual([s.sample.sample_id for s in steps], ["BX-101", "BX-102"])
        self.assertEqual((steps[0].sample.azimuth_deg, steps[0].sample.mass_g, steps[0].sample.owner), (125.0, 23.4, "demo"))
        self.assertEqual(steps[0].discrete.positions_mm, (0.0, 10.0))

    def test_fill_details_for_queued_samples(self):
        self.connect()
        queue = self.window.pages["Queue"]
        queue.sample_id.setText("LC-A02")
        queue.add_step()
        self.choose("demo")
        self.page.fill_queue_details()
        sample = self.window.queue_steps[0].sample
        self.assertEqual((sample.length_cm, sample.collection), (148.5, "LAKE-A"))
        self.assertIn("Filled details for 1", self.page.message.text())

    def _completed_run(self, mode="simulation"):
        self.connect()
        self.choose("demo")
        self.page.batch.setCurrentIndex(self.page.batch.findData("FLOW-1"))
        self.page.specimen_table.selectRow(0)
        self.page.add_selected_to_queue()
        step = self.window.queue_steps[0]
        run_id = "abcdef123456"
        record = {
            "run_id": run_id, "state": "Completed", "started_at": "2026-12-08T10:00:00-06:00", "mode": mode,
            "plan": QueuePlan((step,), HomingPolicy.EVERY_RUN).to_dict(),
        }
        results = [
            {"run_id": run_id, "daq_type": "Sample", "sample_id": "BX-101", "sequence": 4, "position_mm": None,
             "reading": n, "x": 1.0, "y": 2.0, "z": 3.0, "timestamp": "2026-12-08T16:00:00+00:00"}
            for n in (1, 2)
        ]
        self.repo.save_run(record, results)
        return run_id

    def test_log_results_to_the_simulated_database_once(self):
        run_id = self._completed_run()
        self.page.view.set_value("results")
        self.page._show_view("results")
        self.assertEqual(self.page.run_choice.currentData(), run_id)
        self.assertEqual(self.page.result_table.rowCount(), 1)
        self.assertEqual(self.page.result_table.item(0, 0).text(), "New")
        self.assertEqual(self.page.write_block_reason(), "")
        with patch.object(DatabasePage, "_ask", return_value=True) as asked:
            self.page.write_rows()
        pump_until(lambda: not self.page.busy)
        self.assertIn("BX-101", asked.call_args.args[2])
        stored = simulated_rows(self.page.database)
        self.assertEqual([(r["SpecID"], r["SpecOwner"], r["N meas"], r["Meas Type"]) for r in stored], [("BX-101", "demo", 2, "AF")])  # the Queue form defaults to Degauss XYZ
        self.assertEqual(self.page.result_table.item(0, 0).text(), "Written")
        self.assertIn("already in the database", self.page.write_block_reason())
        self.page._show_view("history")
        self.assertEqual(self.page.history_table.rowCount(), 1)
        self.assertEqual(self.page.history_table.item(0, 4).text(), "Written")
        export = Path(self.temp.name) / "rows.csv"
        self.page.export_rows_to(str(export))
        with export.open(encoding="utf-8") as handle:
            self.assertEqual(next(csv.DictReader(handle))["SpecID"], "BX-101")

    def test_simulated_runs_never_go_to_the_live_database(self):
        self._completed_run()
        self.page._show_view("results")
        # Pretend the connection is the live database.
        self.page.database.simulated = False
        self.assertIn("off", self.page.write_block_reason())
        self.window.config = replace(self.window.config, irm_database=IrmDatabaseSettings(writes_enabled=True))
        self.page.refresh()  # the settings dialog does this after saving
        self.assertIn("simulated", self.page.write_block_reason())
        self.assertFalse(self.page.write_button.isEnabled())

    def test_offer_after_run_asks_and_respects_the_setting(self):
        run_id = self._completed_run()
        with patch.object(DatabasePage, "_ask", return_value=False) as asked:
            self.page.offer_after_run(run_id)
        self.assertEqual(asked.call_count, 1)
        self.assertEqual(simulated_rows(self.page.database), [])
        self.page.ask_after_run.setChecked(False)
        self.assertFalse(self.window.config.irm_database.ask_after_run)
        with patch.object(DatabasePage, "_ask", return_value=True) as asked:
            self.page.offer_after_run(run_id)
        asked.assert_not_called()

    def test_live_connect_without_driver_reports_in_words(self):
        self.page.source.set_value("live")
        with patch.dict(os.environ, {"LONG_CORE_IRMDB_PASSWORD": "pw"}), \
                patch("long_core_gui.ui.database_page.open_odbc", side_effect=RuntimeError("driver missing")):
            self.page.connect_database()
            pump_until(lambda: not self.page.busy)
        self.assertFalse(self.page.connected)
        self.assertIn("Could not connect: driver missing", self.page.message.text())


if __name__ == "__main__":
    unittest.main()
