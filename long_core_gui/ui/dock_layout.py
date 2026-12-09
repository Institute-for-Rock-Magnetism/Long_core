"""Movable, resizable panels for page bodies (Qt docks inside a page).

A ``DockArea`` is a page body made of panels the operator can drag to another
edge, stack as tabs, float as their own window, resize with the splitters
between them, and hide or show from the Panels menu. Each page's arrangement
is saved under its own key and can be reset to the page's default.

Layouts are saved only when the window was given a settings store
(``MainWindow(settings=...)``); tests that build a window without one never
touch the operator's saved layouts.
"""

from __future__ import annotations

from PySide6.QtCore import QByteArray, QSettings, Qt, QTimer
from PySide6.QtWidgets import QDockWidget, QMainWindow, QMenu, QTabWidget, QWidget

LAYOUT_VERSION = 1
_LAYOUT_KEY = "layouts/{key}/state"
_AREAS = {
    "left": Qt.DockWidgetArea.LeftDockWidgetArea,
    "right": Qt.DockWidgetArea.RightDockWidgetArea,
    "top": Qt.DockWidgetArea.TopDockWidgetArea,
    "bottom": Qt.DockWidgetArea.BottomDockWidgetArea,
}


class DockArea(QMainWindow):
    """A page body of dockable panels. Build panels, then call ``finish()``."""

    def __init__(self, key: str, settings: QSettings | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.Widget)
        self.setObjectName(f"dockArea_{key}")
        self.key = key
        self._settings = settings
        self.panels: dict[str, QDockWidget] = {}
        self._default_state: QByteArray | None = None
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(400)
        self._save_timer.timeout.connect(self._save_if_shown)
        self.setDockOptions(
            QMainWindow.DockOption.AllowNestedDocks
            | QMainWindow.DockOption.AllowTabbedDocks
            | QMainWindow.DockOption.AnimatedDocks
            | QMainWindow.DockOption.GroupedDragging
        )
        self.setDockNestingEnabled(True)
        self.setTabPosition(Qt.DockWidgetArea.AllDockWidgetAreas, QTabWidget.TabPosition.North)
        # No central widget: the panels fill the page and every edge is a drop zone.
        placeholder = QWidget()
        placeholder.setMaximumSize(0, 0)
        self.setCentralWidget(placeholder)

    # ----------------------------------------------------------------- build

    def add_panel(
        self,
        key: str,
        title: str,
        widget: QWidget,
        area: str = "left",
        *,
        closable: bool = True,
        floatable: bool = True,
    ) -> QDockWidget:
        """Add a panel. ``key`` must stay stable: saved layouts refer to it."""
        dock = QDockWidget(title, self)
        dock.setObjectName(f"panel_{self.key}_{key}")
        dock.setWidget(widget)
        features = QDockWidget.DockWidgetFeature.DockWidgetMovable
        if closable:
            features |= QDockWidget.DockWidgetFeature.DockWidgetClosable
        if floatable:
            features |= QDockWidget.DockWidgetFeature.DockWidgetFloatable
        dock.setFeatures(features)
        dock.setAllowedAreas(Qt.DockWidgetArea.AllDockWidgetAreas)
        self.addDockWidget(_AREAS[area], dock)
        for signal in (dock.dockLocationChanged, dock.topLevelChanged, dock.visibilityChanged):
            signal.connect(self._layout_changed)
        self.panels[key] = dock
        return dock

    def split(self, first: str, second: str, orientation: str = "horizontal") -> None:
        """Place panel ``second`` beside (horizontal) or below (vertical) ``first``."""
        self.splitDockWidget(
            self.panels[first], self.panels[second],
            Qt.Orientation.Horizontal if orientation == "horizontal" else Qt.Orientation.Vertical,
        )

    def tabify(self, first: str, second: str) -> None:
        """Stack panel ``second`` as a tab behind ``first``."""
        self.tabifyDockWidget(self.panels[first], self.panels[second])

    def set_sizes(self, keys: list[str], sizes: list[int], orientation: str = "horizontal") -> None:
        self.resizeDocks(
            [self.panels[key] for key in keys], sizes,
            Qt.Orientation.Horizontal if orientation == "horizontal" else Qt.Orientation.Vertical,
        )

    def finish(self) -> None:
        """Record the default arrangement, then restore the saved one if any."""
        self._default_state = self.saveState(LAYOUT_VERSION)
        self.restore_layout()

    # ----------------------------------------------------------- persistence

    @property
    def persistent(self) -> bool:
        return self._settings is not None

    def save_layout(self) -> None:
        if self._settings is not None:
            self._settings.setValue(_LAYOUT_KEY.format(key=self.key), self.saveState(LAYOUT_VERSION))

    def restore_layout(self) -> bool:
        if self._settings is None:
            return False
        state = self._settings.value(_LAYOUT_KEY.format(key=self.key))
        if isinstance(state, (QByteArray, bytes)) and self.restoreState(QByteArray(state), LAYOUT_VERSION):
            self._show_all_if_none_visible()
            return True
        return False

    def reset_layout(self) -> None:
        """Back to the page's default arrangement; every panel docked and shown."""
        for dock in self.panels.values():
            dock.setFloating(False)
            dock.show()
        if self._default_state is not None:
            self.restoreState(self._default_state, LAYOUT_VERSION)
        if self._settings is not None:
            self._settings.remove(_LAYOUT_KEY.format(key=self.key))

    def _show_all_if_none_visible(self) -> None:
        if not any(not dock.isHidden() for dock in self.panels.values()):
            for dock in self.panels.values():
                dock.show()

    def _layout_changed(self, *_args) -> None:
        # Switching to another page hides every panel; that is not a layout change.
        if self._default_state is not None and self._settings is not None and self.isVisible():
            self._save_timer.start()

    def _save_if_shown(self) -> None:
        if self.isVisible():
            self.save_layout()

    # ------------------------------------------------------------------ menu

    def panels_menu(self, parent: QWidget | None = None) -> QMenu:
        """Show/hide each panel, plus Reset layout."""
        menu = QMenu("Panels", parent or self)
        for dock in self.panels.values():
            menu.addAction(dock.toggleViewAction())
        menu.addSeparator()
        menu.addAction("Reset layout", self.reset_layout)
        return menu


def settings_for(window) -> QSettings | None:
    """The window's settings store, or None (tests): layouts are then not saved."""
    return getattr(window, "_ui_settings", None)


__all__ = ["DockArea", "LAYOUT_VERSION", "settings_for"]
