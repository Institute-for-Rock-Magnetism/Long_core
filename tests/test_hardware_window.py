"""The window's hardware run path, on simulated ports only (no COM port is opened).

Covers: the run is refused before any port opens while a blocker remains;
the operator confirms the motion list once; cancelling closes the ports with
no frame sent; a confirmed run moves only to confirmed targets, emits hardware
readings that the correction chain processes, and closes its ports; STOP
aborts the track; a hardware tray scan is stored as source "hardware".
"""

from __future__ import annotations

from dataclasses import replace
import logging
from pathlib import Path
from unittest import mock

import pytest
from PySide6.QtCore import QSettings

from long_core_gui.domain.measurement import MeasurementSettings
from long_core_gui.domain.track_setup import RUN_FIELDS
from long_core_gui.infrastructure import ApplicationConfig
from long_core_gui.infrastructure.config import SquidRunSettings, Subsystem
from long_core_gui.services.storage import WorkspaceRepository
from long_core_gui.ui.hardware_run_dialogs import RunConfirmationDialog
from long_core_gui.ui.main_window import MainWindow
from test_hardware_run import GEOMETRY, FakeSquid, LoggingSmc25, fast_motor  # noqa: F401  (autouse fixture)
from test_run_engine import pump_until
from test_tray import disc


class Ports:
    """Simulated TRACK and SQUID transports handed to the window instead of COM ports."""

    def __init__(self, geometry):
        self.log = []
        self.track = LoggingSmc25.from_geometry(geometry, position=500)
        self.track.log = self.log
        self.squid = FakeSquid(self.log)
        self.opened = []

    def open(self, subsystem):
        transport = self.track if subsystem is Subsystem.TRACK else self.squid
        transport.open()
        self.opened.append(subsystem)
        return transport

    def track_commands(self):
        return [command for port, command in self.log if port == "track"]


@pytest.fixture
def dialogs():
    seen = []
    patches = [mock.patch(f"long_core_gui.ui.main_window.QMessageBox.{name}",
                          side_effect=lambda *a, **k: seen.append(a[1:3]))
               for name in ("warning", "critical", "information", "question")]
    for patch in patches:
        patch.start()
    yield seen
    for patch in patches:
        patch.stop()


def accept_run(self):
    self.operator.setText("tester")
    self.tick.setChecked(True)
    return RunConfirmationDialog.DialogCode.Accepted


@pytest.fixture
def window(tmp_path, dialogs):
    config = ApplicationConfig(
        hardware_enabled=True, squid_run=SquidRunSettings(reading_sign=1),
        measurement=MeasurementSettings(drift_corrected=True),
    )
    win = MainWindow(config, WorkspaceRepository(Path(tmp_path) / "data"), logging.getLogger("test_hw_window"),
                     settings=QSettings(str(Path(tmp_path) / "ui.ini"), QSettings.Format.IniFormat))
    win.config_path = Path(tmp_path) / "config" / "application.json"
    geometry = GEOMETRY.with_holders(5.0, 10.0, 3)
    win.set_tray_geometry(replace(geometry, calibrated=geometry.calibrated | set(RUN_FIELDS)))
    win.ports = Ports(win.config.track_geometry)
    win._open_run_transport = win.ports.open
    yield win
    if win.engine.active:
        win.engine.abort()
        pump_until(lambda: not win.engine.active, timeout=30)
    win.close()


def test_blockers_refuse_before_any_port_opens(window, dialogs):
    window.config = replace(window.config, squid_run=SquidRunSettings())  # reading sign not set
    window.queue_steps = [disc("A", 1)]
    assert window.start_hardware_run() is False
    assert window.ports.opened == []
    assert "reading sign" in dialogs[-1][1]


def test_cancel_at_the_confirmation_closes_the_ports_with_no_frame(window):
    window.queue_steps = [disc("A", 1)]
    with mock.patch.object(RunConfirmationDialog, "exec", return_value=RunConfirmationDialog.DialogCode.Rejected):
        assert window.start_hardware_run() is False
    assert window.ports.opened == [Subsystem.TRACK, Subsystem.SQUID]
    assert window.ports.track_commands() == []
    assert not window.ports.track.is_open and not window.ports.squid.is_open
    assert not window.engine.active


def test_confirmed_run_measures_corrects_and_closes(window, dialogs):
    window.queue_steps = [disc("A", 1), disc("B", 2)]
    with mock.patch.object(RunConfirmationDialog, "exec", accept_run):
        assert window.start_hardware_run(), dialogs
    pump_until(lambda: not window.engine.active, timeout=60)
    assert window.engine.state == "Completed", dialogs
    run_id = window.engine.run_id
    records = [r for r in window.results if r.get("run_id") == run_id]
    assert {r["source"] for r in records} == {"hardware"}
    samples = [r for r in records if r["daq_type"] == "Sample"]
    assert [r["holder"] for r in samples] == [1, 2]
    # The correction chain ran on the hardware records (Bkgnd #2 arrived).
    assert all(r.get("drift_corrected") for r in samples)
    assert window._run_record is None or window._run_record.get("mode") == "hardware"
    assert not window.ports.track.is_open and not window.ports.squid.is_open
    assert "G" in window.ports.track_commands()


def test_stop_aborts_the_track(window, dialogs):
    window.queue_steps = [disc("A", 1)]
    with mock.patch.object(RunConfirmationDialog, "exec", accept_run):
        assert window.start_hardware_run()
    window.engine.abort()
    pump_until(lambda: not window.engine.active, timeout=60)
    assert window.engine.state == "Aborted"
    assert "." in window.ports.track_commands()


def test_hardware_tray_scan_is_stored_as_hardware(window, dialogs):
    with mock.patch.object(RunConfirmationDialog, "exec", accept_run):
        assert window.start_tray_scan(on_instrument=True), dialogs
    pump_until(lambda: not window.engine.active, timeout=60)
    assert window.engine.state == "Completed", dialogs
    scan = window.tray_scan()
    assert scan is not None and scan.source == "hardware"
    assert [p[0] for p in scan.points] == [5.0, 15.0, 25.0]


def test_home_reading_sign_is_saved(window):
    home = window.pages["Overview"]
    home.reading_sign.setCurrentIndex(home.reading_sign.findData(-1))
    assert window.config.squid_run.reading_sign == -1
    home.reading_sign.setCurrentIndex(home.reading_sign.findData(0))
    assert window.config.squid_run.missing()
