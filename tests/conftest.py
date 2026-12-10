"""Test-wide guards: the suite never reaches real hardware or the IRM database.

Each person signs in to the IRM database in a dialog; LONG_CORE_IRMDB_PASSWORD
(an older shared-password setup) may still be set on the operator's Windows
account and is cleared anyway. These guards run before any test module is
imported.
"""

from __future__ import annotations

import os
import sys
import types

import pytest

_BLOCKED_ENV = ("LONG_CORE_IRMDB_PASSWORD", "LONG_CORE_HARDWARE")

for _name in _BLOCKED_ENV:
    os.environ.pop(_name, None)


def _refuse_connect(*_args, **_kwargs):
    raise RuntimeError("tests must not connect to a real database (pyodbc is blocked in tests)")


# A stand-in pyodbc: any real connection attempt fails loudly. Tests that need a
# live-looking connection patch open_odbc instead.
_fake_pyodbc = types.ModuleType("pyodbc")
_fake_pyodbc.connect = _refuse_connect
_fake_pyodbc.drivers = lambda: []
_fake_pyodbc.version = "blocked-in-tests"
sys.modules["pyodbc"] = _fake_pyodbc


@pytest.fixture(autouse=True)
def _no_live_database(monkeypatch):
    for name in _BLOCKED_ENV:
        monkeypatch.delenv(name, raising=False)
    yield


@pytest.fixture(autouse=True)
def _delete_test_windows():
    """Delete the MainWindows a test made once it is done.

    A closed window is only hidden: its timers (Home tick, twin animation) keep
    running. Hundreds of them slowed the event loop enough that late tests
    missed their timeouts (test_updates' 4 s install watchdog). Windows made
    before the test (setUpClass) are kept, and so is any window whose run or
    motion is still active, so no running thread is destroyed.
    """
    try:
        from PySide6.QtCore import QCoreApplication, QEvent
        from PySide6.QtWidgets import QApplication
        from long_core_gui.ui.main_window import MainWindow
    except Exception:  # Qt not importable: nothing to clean
        yield
        return
    app = QApplication.instance()
    before = {id(w) for w in app.topLevelWidgets()} if app else set()
    yield
    app = QApplication.instance()
    if app is None:
        return
    deleted = False
    for widget in app.topLevelWidgets():
        if id(widget) in before or not isinstance(widget, MainWindow) or widget.isVisible():
            continue
        if widget.engine.active or widget.motion.active:
            continue
        widget.deleteLater()
        deleted = True
    if deleted:
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
