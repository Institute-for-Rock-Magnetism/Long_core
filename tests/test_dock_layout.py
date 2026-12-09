"""Dockable page panels: arrangement saved per page, reset, never saved in tests."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication, QLabel

from long_core_gui.ui.dock_layout import DockArea

APP = QApplication.instance() or QApplication([])


def _area(settings):
    area = DockArea("test", settings)
    for key in ("a", "b", "c"):
        area.add_panel(key, key.upper(), QLabel(key))
    area.split("a", "b", "horizontal")
    area.split("b", "c", "vertical")
    area.finish()
    area.resize(800, 600)
    area.show()
    APP.processEvents()
    return area


def _tabbed(area, key):
    return bool(area.tabifiedDockWidgets(area.panels[key]))


def test_layout_is_saved_restored_and_reset(tmp_path: Path):
    settings = QSettings(str(tmp_path / "ui.ini"), QSettings.Format.IniFormat)
    area = _area(settings)
    assert not _tabbed(area, "a")
    area.tabify("a", "c")
    area.panels["b"].hide()
    area.save_layout()
    area.close()

    again = _area(settings)
    assert _tabbed(again, "a") and _tabbed(again, "c")
    assert again.panels["b"].isHidden()

    again.reset_layout()
    APP.processEvents()
    assert not _tabbed(again, "a")
    assert not again.panels["b"].isHidden()
    assert settings.value("layouts/test/state") is None
    again.close()


def test_without_settings_nothing_is_saved(tmp_path: Path):
    area = _area(None)
    assert not area.persistent
    area.tabify("a", "c")
    area.save_layout()  # no store: a no-op, never the real registry
    assert area.restore_layout() is False
    area.close()


def test_panels_menu_lists_panels_and_reset():
    area = _area(None)
    labels = [action.text() for action in area.panels_menu().actions() if action.text()]
    assert labels == ["A", "B", "C", "Reset layout"]
    area.close()
