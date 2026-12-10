"""Queue page: tray cups, multi-selection, specimen search, type-ahead and adjustable tables.

Offscreen, simulated database stand-in only; no serial port is opened.
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import logging
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QModelIndex, QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QHeaderView, QMessageBox

from long_core_gui.domain import MeasurementMode, MeasurementType, TreatmentType
from long_core_gui.infrastructure import ApplicationConfig
from long_core_gui.infrastructure.irm_database import open_simulated
from long_core_gui.services import WorkspaceRepository
from long_core_gui.ui.database_login import Credentials
from long_core_gui.ui.main_window import MainWindow
from long_core_gui.ui.recipe_dialog import measurement_choices
from long_core_gui.ui.specimen_search import text_matches
from test_run_engine import pump_until

APP = QApplication.instance() or QApplication([])


def _many_specimens(count: int = 320) -> tuple[tuple, ...]:
    rows = [
        (f"CORE-{i:03d}", f"Core section {i}", float(1 + i % 150), f"B{i % 7}", 0.0, 90.0, None, None,
         None if i % 5 else 10.0 + i, None, "Yiming_Z")
        for i in range(count)
    ]
    rows += [
        ("AX10-3r", "Axial lake core, 3r", 2.0, "AX", 10.0, 5.0, None, None, 12.0, 8.0, "Yiming_Z"),
        ("AX14-8a", "Axial lake core, 8a", 10.0, "AX", 20.0, 5.0, None, None, 9.0, 8.0, "Yiming_Z"),
        ("AX17-1-ams", "AMS cube from AX17", 150.0, "AX", 30.0, 5.0, None, None, 7.5, 8.0, "Yiming_Z"),
    ]
    return tuple(rows)


class _QueueCase(unittest.TestCase):
    specimens: tuple[tuple, ...] | None = None
    user = "demo"

    def setUp(self):
        env_patch = patch.dict(os.environ, {}, clear=False)
        env_patch.start()
        self.addCleanup(env_patch.stop)
        os.environ.pop("LONG_CORE_IRMDB_PASSWORD", None)
        self.temp = tempfile.TemporaryDirectory()
        self.ui_settings = QSettings(str(Path(self.temp.name) / "ui.ini"), QSettings.Format.IniFormat)
        self.window = MainWindow(
            ApplicationConfig(simulation_speed=1000), WorkspaceRepository(Path(self.temp.name) / "data"),
            logging.getLogger("test_queue_tray"), settings=self.ui_settings,
        )
        if self.specimens is None:
            self.stand_in = lambda: open_simulated()
        else:
            self.stand_in = lambda: open_simulated(None, users=(self.user,), specimens=self.specimens)
        prompt = lambda *_a: Credentials("tester", "pw", False)
        for target, kwargs in (
            ("long_core_gui.ui.pages.ask_credentials", {"return_value": prompt}),
            ("long_core_gui.ui.database_session.open_odbc", {"side_effect": lambda *_a, **_k: self.stand_in()}),
        ):
            patcher = patch(target, **kwargs)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.queue = self.window.pages["Queue"]
        self.session = self.window.database_session
        self.window.resize(1440, 900)
        self.window.show()
        self.window.show_page("Queue")
        APP.processEvents()

    def tearDown(self):
        pump_until(lambda: not self.session.busy)
        if self.window.engine.active:
            self.window.engine.abort()
            pump_until(lambda: not self.window.engine.active)
        self.window.close()
        self.window.deleteLater()
        APP.processEvents()
        self.temp.cleanup()

    def sign_in(self):
        self.queue.connect_database()
        pump_until(lambda: not self.session.busy)
        self.queue.choose_user(self.user)
        pump_until(lambda: not self.session.busy)

    def add_manual(self, *ids: str, mode: MeasurementMode = MeasurementMode.DISCRETE):
        self.queue.mode.setCurrentText(mode.value)
        for sample_id in ids:
            self.queue.sample_id.setText(sample_id)
            self.queue.add_step()

    def select_rows(self, rows):
        self.queue.table.clearSelection()
        for row in rows:
            self.queue.table.selectionModel().select(
                self.queue.table.model().index(row, 0),
                self.queue.table.selectionModel().SelectionFlag.Select | self.queue.table.selectionModel().SelectionFlag.Rows,
            )

    def cups(self):
        return [step.holder for step in self.window.queue_steps]


class TrayCupTests(_QueueCase):
    def test_new_rows_take_free_cups_and_the_ninth_waits_off_the_tray(self):
        self.add_manual(*(f"S-{i}" for i in range(1, 11)))
        self.assertEqual(self.cups(), [1, 2, 3, 4, 5, 6, 7, 8, None, None])
        self.assertEqual(self.queue.tray_chip.text(), "Tray 8 of 8")
        self.assertEqual(self.queue.tray_header_chip.text(), "Tray 8 of 8")
        self.assertEqual(self.queue.table.item(0, 1).text(), "1")
        self.assertEqual(self.queue.table.item(9, 1).text(), "—")
        self.assertTrue(self.queue.start_run_button.isEnabled())

    def test_put_on_tray_refuses_beyond_eight_and_take_off_frees_cups(self):
        self.add_manual(*(f"S-{i}" for i in range(1, 11)))
        self.select_rows([8, 9])
        with patch.object(QMessageBox, "information") as told:
            self.assertEqual(self.queue.put_selected_on_tray(), 0)
        told.assert_called_once()
        self.assertIn("holds 8", told.call_args.args[2])
        self.assertEqual(self.cups()[8:], [None, None])

        self.select_rows([1, 4, 6])
        self.assertEqual(self.queue.take_selected_off_tray(), 3)
        self.assertEqual(self.cups()[:8], [1, None, 3, 4, None, 6, None, 8])
        self.assertEqual(self.queue.tray_chip.text(), "Tray 5 of 8")

        self.select_rows([8, 9])
        self.assertEqual(self.queue.put_selected_on_tray(), 2)
        self.assertEqual(self.cups()[8:], [2, 5])

    def test_choose_a_cup_swaps_with_the_sample_already_there(self):
        self.add_manual("A", "B", "C")
        self.assertTrue(self.queue.set_cup(0, 3))
        self.assertEqual(self.cups(), [3, 2, 1])
        self.assertTrue(self.queue.set_cup(1, None))
        self.assertEqual(self.cups(), [3, None, 1])
        self.queue._fill_cup_menu(self.queue.cup_menu, 1)
        labels = [a.text() for a in self.queue.cup_menu.actions() if a.text()]
        self.assertIn("Cup 2 (empty)", labels)
        self.assertIn("Cup 1: C (swap)", labels)
        self.assertIn("Off the tray", labels)

    def test_apply_steps_keeps_sample_and_cup_for_the_next_demag_step(self):
        self.add_manual("A", "B", "C")
        self.queue.set_cup(2, 1)  # swap C into cup 1: the tray stays filled from cup 1
        before = [(s.sample, s.holder) for s in self.window.queue_steps]
        self.queue.treatment.setCurrentText(TreatmentType.FURNACE.value)
        self.queue.value.setValue(300.0)
        self.select_rows([0, 1, 2])
        self.queue.apply_step_settings_to_selected()
        after = self.window.queue_steps
        self.assertEqual([(s.sample, s.holder) for s in after], before)
        self.assertTrue(all(s.treatment_type is TreatmentType.FURNACE and s.treatment_value == 300.0 for s in after))
        self.assertEqual([s.discrete.positions_mm for s in after], [(0.0,)] * 3)
        self.assertTrue(self.queue.start_run_button.isEnabled())

    def test_one_treatment_per_tray(self):
        self.queue.treatment.setCurrentText(TreatmentType.DEGAUSS_XYZ.value)
        self.queue.value.setValue(20.0)
        self.add_manual("A", "B")
        self.queue.value.setValue(30.0)
        self.add_manual("C")
        self.assertEqual(self.cups(), [1, 2, 3])
        self.assertFalse(self.queue.start_run_button.isEnabled())
        self.assertIn("different treatments", self.queue.start_run_button.toolTip())
        self.assertTrue(self.queue.tray_notice.isVisibleTo(self.queue))
        self.assertEqual(self.queue.tray_chip.property("tone"), "warning")
        run = self.window.pages["Run"]
        run.preview()
        self.assertTrue(run.actions.toPlainText().startswith("Cannot build this run:"))
        home = self.window.pages["Overview"]
        home.refresh()
        self.assertIn("different treatments", home.run_row.status.text())

        # Apply steps on one tray row applies to the whole tray.
        self.select_rows([0])
        self.queue.value.setValue(40.0)
        self.queue.apply_step_settings_to_selected()
        self.assertEqual([s.treatment_value for s in self.window.queue_steps], [40.0, 40.0, 40.0])
        self.assertEqual(self.cups(), [1, 2, 3])
        self.assertIn("all 3 samples on the tray", self.queue._last_action_status[0])
        self.assertTrue(self.queue.start_run_button.isEnabled())
        self.assertFalse(self.queue.tray_notice.isVisibleTo(self.queue))
        run.preview()
        self.assertIn("holder 3", run.actions.toPlainText())

    def test_rows_off_the_tray_keep_their_own_treatment(self):
        self.add_manual(*(f"S-{i}" for i in range(1, 10)))
        self.select_rows([8])
        self.queue.value.setValue(55.0)
        self.queue.apply_step_settings_to_selected()
        values = [s.treatment_value for s in self.window.queue_steps]
        self.assertEqual(values[8], 55.0)
        self.assertNotIn(55.0, values[:8])
        self.assertTrue(self.queue.start_run_button.isEnabled())

    def test_start_run_needs_one_to_eight_on_the_tray(self):
        self.assertFalse(self.queue.start_run_button.isEnabled())
        self.add_manual("A", "B")
        self.assertTrue(self.queue.start_run_button.isEnabled())
        self.select_rows([0, 1])
        self.queue.take_selected_off_tray()
        self.assertFalse(self.queue.start_run_button.isEnabled())
        self.assertIn("Put 1 to 8 samples on the tray", self.queue.start_run_button.toolTip())
        # A queue of Continuous cores uses no cups.
        self.window.queue_steps.clear()
        self.add_manual("CORE-1", mode=MeasurementMode.CONTINUOUS)
        self.assertEqual(self.cups(), [None])
        self.assertTrue(self.queue.start_run_button.isEnabled())

    def test_duplicate_is_off_the_tray_and_continuous_apply_drops_the_cup(self):
        self.add_manual("A")
        self.queue.table.selectRow(0)
        self.queue.duplicate_selected()
        self.assertEqual(self.cups(), [1, None])
        self.queue.mode.setCurrentText(MeasurementMode.CONTINUOUS.value)
        self.select_rows([0])
        self.queue.apply_step_settings_to_selected()
        self.assertEqual(self.cups(), [None, None])

    def test_no_susceptibility_option_and_cup_positions_replace_the_mm_list(self):
        items = [self.queue.measurement.itemText(i) for i in range(self.queue.measurement.count())]
        self.assertNotIn(MeasurementType.MAGNETIC_SUSCEPTIBILITY.value, items)
        self.assertNotIn(MeasurementType.MAGNETIC_SUSCEPTIBILITY.value, measurement_choices())
        self.assertFalse(hasattr(self.queue, "positions"))
        self.queue.mode.setCurrentText(MeasurementMode.DISCRETE.value)
        self.assertIn("cup centre", self.queue.position_info.text())
        self.assertIn("cup centre", self.queue.step_preview.text())
        self.queue.mode.setCurrentText(MeasurementMode.CONTINUOUS.value)
        self.assertIn("continuous", self.queue.position_info.text())

    def test_review_table_ctrl_shift_and_ctrl_a_selection(self):
        self.add_manual(*(f"S-{i}" for i in range(1, 7)))
        table = self.queue.table
        APP.processEvents()

        def click(row, modifier=Qt.KeyboardModifier.NoModifier):
            rect = table.visualRect(table.model().index(row, 2))
            QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, modifier, rect.center())

        def selected():
            return sorted({i.row() for i in table.selectedIndexes()})

        click(0)
        click(2, Qt.KeyboardModifier.ControlModifier)
        click(4, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(selected(), [0, 2, 4])
        click(1)
        click(3, Qt.KeyboardModifier.ShiftModifier)
        self.assertEqual(selected(), [1, 2, 3])
        table.setFocus()
        QTest.keyClick(table, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(selected(), list(range(6)))
        # A refresh keeps the selection.
        self.window.refresh_all()
        self.assertEqual(selected(), list(range(6)))

    def test_specimen_table_multi_selection_and_adds_selected(self):
        self.sign_in()
        table = self.queue.specimen_table
        APP.processEvents()

        def click(row, modifier=Qt.KeyboardModifier.NoModifier):
            rect = table.visualRect(table.model().index(row, 0))
            QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, modifier, rect.center())

        click(0)
        click(2, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(self.queue.selection_chip.text(), "2 selected of 6 shown")
        click(1)
        click(4, Qt.KeyboardModifier.ShiftModifier)
        self.assertEqual(self.queue.selection_chip.text(), "4 selected of 6 shown")
        table.setFocus()
        QTest.keyClick(table, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(self.queue.selection_chip.text(), "6 selected of 6 shown")
        self.queue.add_selected_to_queue()
        self.assertEqual(len(self.window.queue_steps), 6)


class SpecimenSearchTests(_QueueCase):
    specimens = _many_specimens()
    user = "Yiming_Z"

    def shown_ids(self):
        table = self.queue.specimen_table
        return [table.item(r, 0).text() for r in range(table.rowCount())]

    def test_search_is_forgiving_about_case_spaces_and_separators(self):
        self.sign_in()
        total = len(self.specimens)
        self.assertEqual(self.queue.shown_chip.text(), f"{total} of {total} shown")
        for typed, expected in (
            ("ax10 3r", ["AX10-3r"]),
            ("  AX14-8A ", ["AX14-8a"]),
            ("ax17_1 ams", ["AX17-1-ams"]),
            ("ax103r", ["AX10-3r"]),
        ):
            self.queue.specimen_filter.setText(typed)
            self.assertEqual(self.shown_ids(), expected, typed)
            self.assertEqual(self.queue.shown_chip.text(), f"1 of {total} shown")
        # Description and batch match too.
        self.queue.specimen_filter.setText("axial lake")
        self.assertEqual(sorted(self.shown_ids()), ["AX10-3r", "AX14-8a"])
        self.queue.specimen_filter.setText("ax")
        self.assertEqual(sorted(self.shown_ids()), ["AX10-3r", "AX14-8a", "AX17-1-ams"])
        self.assertEqual(self.queue.specimen_table.verticalScrollBar().value(), 0)

        self.queue.specimen_filter.setText("zzz-none")
        self.assertEqual(self.shown_ids(), [])
        overlay = self.queue.specimen_table._empty_overlay._label.text()
        self.assertIn('"zzz-none"', overlay)
        self.assertIn(f"all {total}", overlay)
        self.assertEqual(self.queue.shown_chip.property("tone"), "warning")

    def test_match_case_is_optional_and_remembered(self):
        self.sign_in()
        self.queue.specimen_filter.setText("ax10")
        self.assertEqual(self.shown_ids(), ["AX10-3r"])
        self.queue.match_case_button.click()
        self.assertTrue(self.queue.manual_match_case_button.isChecked())
        self.assertEqual(self.shown_ids(), [])
        self.queue.specimen_filter.setText("AX10 3r")  # separators stay loose with Match case on
        self.assertEqual(self.shown_ids(), ["AX10-3r"])
        self.assertIn(str(self.ui_settings.value("queue/match_case")).lower(), {"true", "1"})
        self.assertTrue(text_matches(["AX10-3r"], "ax", match_case=False))
        self.assertFalse(text_matches(["AX10-3r"], "ax", match_case=True))

    def test_header_sorts_numbers_by_value_and_widths_are_kept(self):
        self.sign_in()
        table = self.queue.specimen_table
        header = table.horizontalHeader()
        self.assertEqual(header.sectionResizeMode(1), QHeaderView.ResizeMode.Interactive)
        self.queue.specimen_filter.setText("ax")
        table.sortByColumn(3, Qt.SortOrder.AscendingOrder)  # Length (cm): 2, 10, 150
        self.assertEqual(self.shown_ids(), ["AX10-3r", "AX14-8a", "AX17-1-ams"])
        table.sortByColumn(4, Qt.SortOrder.DescendingOrder)  # Mass: 12, 9, 7.5 g
        self.assertEqual(self.shown_ids(), ["AX10-3r", "AX14-8a", "AX17-1-ams"])
        # Selection maps to the right specimen after sorting.
        table.selectRow(2)
        self.assertEqual([s.specimen_id for s in self.queue._selected_specimens()], ["AX17-1-ams"])
        # Filling again while sorted keeps each row's cells together.
        self.queue.specimen_filter.setText("ax1")
        self.assertEqual(table.item(0, 1).text(), "Axial lake core, 3r")

        header.resizeSection(1, 333)
        table._header_save_timer.timeout.emit()
        self.assertIsNotNone(self.ui_settings.value("tables/queue_specimens/v1/header"))
        second = MainWindow(
            ApplicationConfig(simulation_speed=1000), WorkspaceRepository(Path(self.temp.name) / "data2"),
            logging.getLogger("test_queue_tray_2"), settings=self.ui_settings,
        )
        try:
            self.assertEqual(second.pages["Queue"].specimen_table.horizontalHeader().sectionSize(1), 333)
        finally:
            second.close()
            second.deleteLater()
            APP.processEvents()


class TypeAheadTests(_QueueCase):
    specimens = _many_specimens(40)
    user = "Yiming_Z"

    def setUp(self):
        super().setUp()
        self.sign_in()
        self.queue.sample_source.set_value("manual")
        self.queue._show_sample_source("manual")

    def test_partial_id_lists_matches_and_picking_fills_details(self):
        self.queue.sample_id.setText("AX")
        label = self.queue.manual_match_label.text()
        self.assertIn("3 specimens match 'AX'", label)
        self.assertNotIn("WARNING", label)
        self.assertEqual(self.queue.completion_ids()[:3], ["AX10-3r", "AX14-8a", "AX17-1-ams"])
        self.assertEqual(self.queue.manual_match_list.count(), 3)
        # The popup lists "ID — description (batch)"; picking inserts only the ID.
        first = self.queue._id_completer_model.index(0, 0)
        self.assertEqual(first.data(), "AX10-3r — Axial lake core, 3r (AX)")
        self.assertEqual(self.queue._id_completer.pathFromIndex(first), "AX10-3r")
        self.queue._id_completer.activated[QModelIndex].emit(first)
        self.assertEqual(self.queue.sample_id.text(), "AX10-3r")
        self.queue.pick_sample_id("AX14-8a")
        self.assertIn("Found in Yiming_Z's specimens: Axial lake core, 8a", self.queue.manual_match_label.text())
        self.queue.add_step()
        step = self.window.queue_steps[-1]
        self.assertEqual((step.sample.sample_id, step.sample.owner, step.sample.mass_g), ("AX14-8a", "Yiming_Z", 9.0))

    def test_ambiguous_add_asks_and_unknown_id_warns(self):
        self.queue.sample_id.setText("ax1")
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No) as asked:
            self.queue.add_step()
        asked.assert_called_once()
        self.assertEqual(self.window.queue_steps, [])
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            self.queue.add_step()
        self.assertEqual(self.window.queue_steps[-1].sample.sample_id, "ax1")
        self.assertIsNone(self.window.queue_steps[-1].sample.owner)

        self.queue.sample_id.setText("QQ-404")
        self.assertIn("WARNING - Not found in Yiming_Z's specimens", self.queue.manual_match_label.text())
        # Exact ID, typed in another case, is found when Match case is off.
        self.queue.sample_id.setText("ax10-3R")
        self.assertIn("READY - Found", self.queue.manual_match_label.text())

    def test_several_matches_can_be_added_at_once(self):
        self.queue.sample_id.setText("AX")
        matches = self.queue.manual_match_list
        matches.item(0).setSelected(True)
        matches.item(2).setSelected(True)
        self.assertEqual(self.queue.add_matches_button.text(), "Add 2 selected")
        self.queue.add_selected_matches()
        self.assertEqual([s.sample.sample_id for s in self.window.queue_steps], ["AX10-3r", "AX17-1-ams"])


class AdjustableTableTests(unittest.TestCase):
    def test_numbers_sort_by_value_blanks_last_and_nothing_saved_without_a_store(self):
        from PySide6.QtWidgets import QTableWidget
        from long_core_gui.ui.widgets import TableFill, make_table_adjustable, mono_table_item, table_item

        table = QTableWidget(0, 2)
        make_table_adjustable(table, "t", None, widths={0: 90}, sortable=True)
        self.assertFalse(hasattr(table, "_header_save_timer"))
        self.assertEqual(table.horizontalHeader().sectionSize(0), 90)
        values = [("b", "10"), ("a", "9.5"), ("c", ""), ("d", "-2"), ("e", "100 g")]
        with TableFill(table):
            self.assertFalse(table.isSortingEnabled())
            table.setRowCount(len(values))
            for row, (name, number) in enumerate(values):
                table.setItem(row, 0, table_item(name, tooltip=name))
                table.setItem(row, 1, mono_table_item(number, align_right=True))
        self.assertTrue(table.isSortingEnabled())
        table.sortByColumn(1, Qt.SortOrder.AscendingOrder)
        self.assertEqual([table.item(r, 1).text() for r in range(5)], ["-2", "9.5", "10", "100 g", ""])
        table.sortByColumn(0, Qt.SortOrder.DescendingOrder)
        self.assertEqual(table.item(0, 0).text(), "e")
        self.assertEqual(table.item(0, 0).toolTip(), "e")
        table.deleteLater()


if __name__ == "__main__":
    unittest.main()
