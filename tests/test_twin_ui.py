"""UI tests for the display-only Instrument Twin page."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import logging
from pathlib import Path
import tempfile
import unittest

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from long_core_gui.domain.twin import (
    CoilState,
    Provenance,
    QueueProgress,
    SquidAxisState,
    SquidState,
    StationKind,
    TrackGeometry,
    TrackSample,
    cm_to_steps,
)
from long_core_gui.infrastructure import ApplicationConfig
from long_core_gui.services import WorkspaceRepository
from long_core_gui.ui.main_window import MainWindow

APP = QApplication.instance() or QApplication([])


class InstrumentTwinUiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.repo = WorkspaceRepository(Path(self.temp.name) / "data")
        self.ui_settings = QSettings(str(Path(self.temp.name) / "ui.ini"), QSettings.Format.IniFormat)
        self.window = MainWindow(
            ApplicationConfig(simulation_speed=10.0),
            self.repo,
            logging.getLogger("test_twin_ui"),
            settings=self.ui_settings,
        )
        self.window.show()
        APP.processEvents()

    def tearDown(self):
        from long_core_gui.ui.theme import LIGHT_THEME, apply_theme

        self.window.close()
        apply_theme(LIGHT_THEME)
        self.temp.cleanup()

    def test_twin_page_registered_in_workspace_nav_after_run(self):
        self.assertIn("Twin", self.window.pages)
        self.assertIn("Twin", self.window.nav_buttons)
        nav_order = list(self.window.nav_buttons.keys())
        self.assertEqual(nav_order.index("Twin"), nav_order.index("Run") + 1)

    def test_timer_runs_only_while_visible(self):
        twin = self.window.pages["Twin"]
        # Initially Overview is shown, so Twin is hidden and timer must be stopped.
        self.assertFalse(twin._timer.isActive())

        self.window.show_page("Twin")
        APP.processEvents()
        self.assertTrue(twin._timer.isActive())

        self.window.show_page("Overview")
        APP.processEvents()
        self.assertFalse(twin._timer.isActive())

    def test_paint_fixtures_and_edge_cases_do_not_raise(self):
        twin = self.window.pages["Twin"]
        store = self.window.instrument_state
        self.window.show_page("Twin")

        # 1. Idle / no data at both sizes
        twin.set_now_provider(lambda: 1000.0)
        for size in ((1440, 900), (1080, 700)):
            self.window.resize(*size)
            twin.refresh()
            APP.processEvents()
            pixmap = twin.grab()
            self.assertFalse(pixmap.isNull())

        # 2. Mid-move AF Tracking + ARM Axial ON + IRM Firing
        geometry = TrackGeometry()
        stage2_steps = cm_to_steps(geometry.station(StationKind.DEGAUSS_STAGE_2).position_cm, geometry)
        store.publish_track_sample(
            TrackSample(999.55, 48000, stage2_steps - 48000, "INDEXING", target_steps=stage2_steps, direction=1, moving=True, homed=True, time_scale=10.0),
            Provenance.SIMULATED, source="run-sim", reset=True,
        )
        store.publish_track_sample(
            TrackSample(999.80, 51750, stage2_steps - 51750, "INDEXING", target_steps=stage2_steps, direction=1, moving=True, homed=True, time_scale=10.0),
            Provenance.SIMULATED, source="run-sim",
        )
        store.publish_coil(CoilState("AF", "Tracking", "X", 80.0, "mT", False, Provenance.SIMULATED, 999.8))
        store.publish_coil(CoilState("ARM", "Axial ON", "Axial", 0.5, "G", False, Provenance.SIMULATED, 999.8))
        store.publish_coil(CoilState("IRM", "Firing", None, 1000.0, "Oe", False, Provenance.SIMULATED, 999.8))
        store.publish_queue(QueueProgress(run_state="Running", queue_line_index=2, queue_line_total=3, sample_id="UC-002", action_index=14, action_total=29, action_name="DG TRACKING?", program_state="Waiting On Tracking State @", provenance=Provenance.SIMULATED))
        twin.refresh()
        APP.processEvents()
        self.assertFalse(twin.grab().isNull())
        self.assertIn("x10 playback", twin._prov_chips["Track"].text())

        # 3. Homing with no target + right-hand home side
        store.set_geometry(TrackGeometry(home_side="right"))
        store.publish_track_sample(
            TrackSample(1000.0, 20000, None, "INDEXING", target_steps=None, direction=-1, moving=True, homed=False, event="home", message="Seeking home switch"),
            Provenance.SIMULATED, source="run-sim", reset=True,
        )
        twin.refresh()
        APP.processEvents()
        self.assertFalse(twin.grab().isNull())

        # 4. Stale moving track
        twin.set_now_provider(lambda: 1010.0)
        APP.processEvents()
        self.assertEqual(twin._prov_chips["Track"].property("state"), "stale")
        self.assertFalse(twin.grab().isNull())

        # 5. LIVE SQUID DAQ On with open loop + flux jump + SIM ghost
        live_session = object()
        store.open_track_source("commissioning", Provenance.LIVE, live_session)
        store.publish_track_sample(
            TrackSample(1009.8, 93500, 0, "NORMAL", moving=False, homed=True),
            Provenance.LIVE, source="commissioning", session=live_session, reset=True,
        )
        store.publish_squid(
            SquidState(
                status="DAQ On",
                x=SquidAxisState(1.2e-5, True, "1x range", "1 Hz", "Enable fast slew", 0),
                y=SquidAxisState(-4.5e-6, False, "10x range", "1 Hz", "Enable fast slew", 3),
                z=SquidAxisState(2.1e-5, True, "1x range", "1 Hz", "Enable fast slew", 0),
                position_cm=12.0,
                provenance=Provenance.LIVE,
                t=1009.8,
            )
        )
        twin.refresh()
        APP.processEvents()
        self.assertEqual(twin._prov_chips["Track"].property("state"), "live")
        self.assertEqual(twin._prov_chips["SQUID"].property("state"), "live")
        self.assertFalse(twin.grab().isNull())

    def test_interpolated_position_lands_between_samples_and_stops_when_idle(self):
        twin = self.window.pages["Twin"]
        store = self.window.instrument_state
        store.set_geometry(TrackGeometry())
        self.window.show_page("Twin")

        # Moving from 40.0 cm -> 50.0 cm at 10 cm/s sim rate (2.5 cm per 0.25 s)
        store.publish_track_sample(
            TrackSample(100.0, 40_000, 10_000, "INDEXING", target_steps=50_000, direction=1, moving=True, homed=True),
            Provenance.SIMULATED, source="run-sim", reset=True,
        )
        store.publish_track_sample(
            TrackSample(100.25, 42_500, 7_500, "INDEXING", target_steps=50_000, direction=1, moving=True, homed=True),
            Provenance.SIMULATED, source="run-sim",
        )

        # At t = 100.25 -> 42.5 cm; at t = 100.375 -> 43.75 cm (strictly between 42.5 and 50.0)
        twin.set_now_provider(lambda: 100.25)
        twin.grab()
        pos_start = twin.schematic.last_readout.position_cm

        twin.set_now_provider(lambda: 100.375)
        twin.grab()
        pos_mid = twin.schematic.last_readout.position_cm

        self.assertAlmostEqual(pos_start, 42.5, places=3)
        self.assertGreater(pos_mid, pos_start)
        self.assertLess(pos_mid, 50.0)
        self.assertAlmostEqual(pos_mid, 43.75, places=3)

        # When not moving, advancing now must not invent motion
        store.publish_track_sample(
            TrackSample(100.5, 45_000, 0, "MOVE_COMPLETE", target_steps=45_000, direction=0, moving=False, homed=True),
            Provenance.SIMULATED, source="run-sim",
        )
        twin.set_now_provider(lambda: 100.5)
        twin.grab()
        pos_stopped_1 = twin.schematic.last_readout.position_cm

        twin.set_now_provider(lambda: 105.0)
        twin.grab()
        pos_stopped_2 = twin.schematic.last_readout.position_cm
        self.assertEqual(pos_stopped_1, pos_stopped_2)

    def test_target_marker_and_pill_map_to_target_cm(self):
        twin = self.window.pages["Twin"]
        store = self.window.instrument_state
        geometry = TrackGeometry()
        store.set_geometry(geometry)
        self.window.resize(1440, 900)
        self.window.show_page("Twin")

        # Moving toward Degauss stage #2 (73.1 cm) — uncalibrated
        stage2_cm = geometry.station(StationKind.DEGAUSS_STAGE_2).position_cm
        target_steps = cm_to_steps(stage2_cm, geometry)
        store.publish_track_sample(
            TrackSample(100.0, cm_to_steps(48.0, geometry), target_steps - 48000, "INDEXING", target_steps=target_steps, direction=1, moving=True, homed=True),
            Provenance.SIMULATED, source="run-sim", reset=True,
        )
        twin.set_now_provider(lambda: 100.1)
        APP.processEvents()
        twin.grab()

        rail = twin.schematic.last_rail_rect
        self.assertIsNotNone(rail)
        expected_x = rail.left() + (stage2_cm / geometry.track_length_cm) * rail.width()
        self.assertAlmostEqual(twin.schematic.last_target_x, expected_x, delta=1.0)
        pill = twin.schematic.last_target_pill_rect
        self.assertIsNotNone(pill)
        self.assertAlmostEqual(pill.center().x(), expected_x, delta=1.5)
        self.assertIn("Degauss stage 2", twin.schematic.last_target_label)
        self.assertIn("≈", twin.schematic.last_target_label)
        self.assertIn(f"{stage2_cm:.1f} cm", twin.schematic.last_target_label)

        # Calibrated move to a non-station coordinate (62.0 cm) — no station name, no ≈
        cal_geom = geometry.with_scale(1000.0, calibrated=True)
        store.set_geometry(cal_geom)
        target_steps_2 = cm_to_steps(62.0, cal_geom)
        store.publish_track_sample(
            TrackSample(101.0, cm_to_steps(48.0, cal_geom), target_steps_2 - 48000, "INDEXING", target_steps=target_steps_2, direction=1, moving=True, homed=True),
            Provenance.SIMULATED, source="run-sim", reset=True,
        )
        twin.set_now_provider(lambda: 101.1)
        APP.processEvents()
        twin.grab()

        expected_x_2 = twin.schematic.last_rail_rect.left() + (62.0 / cal_geom.track_length_cm) * twin.schematic.last_rail_rect.width()
        self.assertAlmostEqual(twin.schematic.last_target_x, expected_x_2, delta=1.0)
        self.assertEqual(twin.schematic.last_target_label, "Target: 62.0 cm")

    def test_on_tick_throttles_label_resync_by_version_or_one_second(self):
        twin = self.window.pages["Twin"]
        store = self.window.instrument_state
        self.window.show_page("Twin")

        clock = [500.0]
        twin.set_now_provider(lambda: clock[0])
        before = twin._label_sync_count

        # Same version, < 1 s elapsed -> no label resync
        clock[0] = 500.5
        twin._on_tick()
        self.assertEqual(twin._label_sync_count, before)

        # >= 1 s elapsed -> age resync runs once
        clock[0] = 501.1
        twin._on_tick()
        self.assertEqual(twin._label_sync_count, before + 1)

        # Snapshot version changes immediately -> resync runs right away
        clock[0] = 501.15
        store.publish_track_sample(
            TrackSample(501.1, 1000, 0, "NORMAL", moving=False, homed=True),
            Provenance.SIMULATED, source="run-sim", reset=True,
        )
        twin._on_tick()
        self.assertEqual(twin._label_sync_count, before + 2)

    def test_sidebar_safety_card_not_clipped_at_1080x700(self):
        from PySide6.QtWidgets import QFrame, QLabel

        self.window.resize(1080, 700)
        self.window.show_page("Twin")
        APP.processEvents()

        sidebar = self.window.findChild(QFrame, "sidebar")
        safety_card = self.window.findChild(QFrame, "sidebarSafety")
        safety_copy = self.window.findChild(QLabel, "sidebarSafetyCopy")
        self.assertIsNotNone(sidebar)
        self.assertIsNotNone(safety_card)
        self.assertIsNotNone(safety_copy)
        # Safety card must fit inside the sidebar and its text label must fit inside the card.
        self.assertLessEqual(safety_card.geometry().bottom(), sidebar.height())
        self.assertGreaterEqual(safety_copy.height(), safety_copy.sizeHint().height())

    def test_static_no_command_paths_in_twin_ui(self):
        twin_dir = Path(__file__).resolve().parents[1] / "long_core_gui" / "ui" / "twin"
        files = sorted(twin_dir.rglob("*.py"))
        self.assertTrue(files, "expected python modules under long_core_gui/ui/twin")
        forbidden = (
            ".write(",
            "MotionAuthorization",
            "TrackController",
            "engine.start",
            "engine.abort",
            "engine.pause",
            "serial_transport",
            "probe",
        )
        for path in files:
            source = path.read_text(encoding="utf-8")
            for token in forbidden:
                self.assertNotIn(
                    token,
                    source,
                    f"forbidden command/hardware token {token!r} found in {path.name}",
                )

    def test_twin_dark_theme_and_station_labels_fit_at_1080x700(self):
        from long_core_gui.ui.theme import DARK_THEME

        twin = self.window.pages["Twin"]
        self.window.set_theme(DARK_THEME, persist=False)
        self.window.resize(1080, 700)
        self.window.show_page("Twin")
        APP.processEvents()
        self.assertFalse(twin.grab().isNull())
        self.assertIsNotNone(twin.schematic.last_station_labels_bottom)
        self.assertLessEqual(twin.schematic.last_station_labels_bottom, twin.schematic.height())
        self.assertIn("st", twin._track_steps.text())
        self.assertIn("st/s", twin._track_steps.text())

    def test_twin_and_run_schematic_show_no_ms_or_irm_instruments(self):
        """This instrument has no MS meter or IRM pulse magnet; the twin must not draw them."""
        import re
        from unittest.mock import patch

        from PySide6.QtGui import QPainter
        from PySide6.QtWidgets import QLabel

        drawn: list[str] = []

        class RecordingPainter(QPainter):
            def drawText(self, *args):
                drawn.extend(arg for arg in args if isinstance(arg, str))
                return super().drawText(*args)

        twin = self.window.pages["Twin"]
        run_twin = self.window.pages["Run"].twin
        store = self.window.instrument_state
        geometry = TrackGeometry()
        store.set_geometry(geometry)
        # Even if a feed reports an IRM coil or an MS reading, nothing about them is shown.
        store.publish_coil(CoilState("AF", "Tracking", "X", 80.0, "mT", False, Provenance.SIMULATED, 999.8))
        store.publish_coil(CoilState("IRM", "Firing", None, 1000.0, "Oe", False, Provenance.SIMULATED, 999.8))
        store.publish_queue(QueueProgress(run_state="Running", action_name="SQUID DAQ", daq_type="Sample", provenance=Provenance.SIMULATED))
        # Tray parked on the recovered MS station, heading for the IRM stage station.
        ms_cm = geometry.station(StationKind.MS).position_cm
        irm_cm = geometry.station(StationKind.IRM_STAGE).position_cm
        store.publish_track_sample(
            TrackSample(999.8, cm_to_steps(ms_cm, geometry), 5000, "INDEXING", target_steps=cm_to_steps(irm_cm, geometry), direction=1, moving=True, homed=True),
            Provenance.SIMULATED, source="run-sim", reset=True,
        )
        twin.set_now_provider(lambda: 1000.0)
        run_twin.set_now_provider(lambda: 1000.0)

        ms_or_irm = re.compile(r"\b(MS|IRM)\b|Susc")
        with patch("long_core_gui.ui.twin.schematic.QPainter", RecordingPainter):
            for page_name, panel in (("Twin", twin), ("Run", run_twin)):
                for size in ((1440, 900), (1080, 700)):
                    self.window.resize(*size)
                    self.window.show_page(page_name)
                    panel.refresh()
                    APP.processEvents()
                    self.assertFalse(panel.schematic.grab().isNull())

        self.assertIn("AF coil", drawn)
        self.assertIn("SQUID", drawn)
        offending = [text for text in drawn if ms_or_irm.search(text)]
        self.assertEqual(offending, [], f"schematic drew MS/IRM text: {offending}")
        self.assertNotRegex(twin.schematic.last_target_label, ms_or_irm)

        self.assertEqual(tuple(twin._coil_rows), ("AF", "ARM"))
        page_text = [label.text() for label in twin.findChildren(QLabel) if label.text()]
        self.assertIn("AF and ARM coils", page_text)
        offending_labels = [text for text in page_text if ms_or_irm.search(text)]
        self.assertEqual(offending_labels, [], f"twin page shows MS/IRM text: {offending_labels}")
        self.assertNotRegex(run_twin.summary.text(), ms_or_irm)

    def test_twin_text_is_sentence_case_without_middle_dots(self):
        from PySide6.QtWidgets import QLabel

        twin = self.window.pages["Twin"]
        self.window.show_page("Twin")
        twin.refresh()
        APP.processEvents()
        texts = [label.text() for label in twin.findChildren(QLabel) if label.text()]
        texts.extend(chip.text() for chip in twin._prov_chips.values())
        self.assertFalse([t for t in texts if "·" in t], "middle dots in twin text")
        self.assertFalse([t for t in texts if t in {"NO DATA", "SIMULATED", "UNCAL", "NOT HOMED"}])
        self.assertEqual(twin._prov_chips["Track"].text(), "Track: no data")
