"""Small reusable interface components."""

from __future__ import annotations

import re

from PySide6.QtCore import QEvent, QObject, QPointF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QPainter, QRadialGradient
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QSizePolicy,
    QTabBar,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import isValid as shiboken_is_valid

from ..labupdate.qt import CheckUpdatesButton
from .theme import active_palette, update_control_palette


def repolish(widget: QWidget) -> None:
    """Re-apply QSS rules after mutating a dynamic Qt property."""
    style = widget.style()
    if style is not None:
        style.unpolish(widget)
        style.polish(widget)


def set_dynamic_property(widget: QWidget, name: str, value: str) -> None:
    """Update a QSS dynamic property only when it actually changes."""
    if widget.property(name) != value:
        widget.setProperty(name, value)
        repolish(widget)


def mono_font(size_pt: int = 10, *, bold: bool = False) -> QFont:
    """Return a clean tabular/monospace font guaranteed available on Windows."""
    font = QFont("Consolas", size_pt)
    if bold:
        font.setBold(True)
    return font


def page_title(title: str, subtitle: str) -> tuple[QLabel, QLabel]:
    heading = QLabel(title)
    heading.setObjectName("pageTitle")
    caption = QLabel(subtitle)
    caption.setObjectName("pageSubtitle")
    caption.setWordWrap(True)
    return heading, caption


def button(text: str, kind: str = "secondary", *, tooltip: str = "") -> QPushButton:
    control = QPushButton(text)
    control.setProperty("kind", kind)
    control.setCursor(Qt.CursorShape.PointingHandCursor)
    if tooltip:
        control.setToolTip(tooltip)
    return control


class PageHeader(QWidget):
    """One header row per page, as in the UPB suite.

    Title and a one-line subtitle on the left; the page's actions on the right
    (at most one of them filled, the current task); an optional row of chips
    below for facts about the current state.
    """

    def __init__(self, title: str, subtitle: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(6)
        row = QHBoxLayout()
        row.setSpacing(8)
        text = QVBoxLayout()
        text.setSpacing(1)
        self.title, self.subtitle = page_title(title, subtitle)
        text.addWidget(self.title)
        text.addWidget(self.subtitle)
        # Only hide here: showing a widget before it has a parent opens it as its
        # own window, which flashed on screen at start-up.
        if not subtitle:
            self.subtitle.hide()
        row.addLayout(text, 1)
        self.actions = QHBoxLayout()
        self.actions.setSpacing(8)
        row.addLayout(self.actions)
        outer.addLayout(row)
        self.chips = QHBoxLayout()
        self.chips.setSpacing(6)
        self._chip_row = QWidget()
        self._chip_row.setLayout(self.chips)
        self.chips.setContentsMargins(0, 0, 0, 0)
        self._chip_row.setVisible(False)
        outer.addWidget(self._chip_row)

    def add_action(self, widget: QWidget) -> QWidget:
        self.actions.addWidget(widget)
        return widget

    def add_chip(self, widget: QWidget) -> QWidget:
        if self.chips.count() and self.chips.itemAt(self.chips.count() - 1).spacerItem():
            self.chips.insertWidget(self.chips.count() - 1, widget)
        else:
            self.chips.addWidget(widget)
            self.chips.addStretch()
        self._chip_row.setVisible(True)
        return widget


class WorkPanel(QFrame):
    """A titled glass panel: one containing surface per area."""

    def __init__(self, title: str = "", parent: QWidget | None = None, *, margins: int = 12) -> None:
        super().__init__(parent)
        self.setObjectName("workPanel")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(margins, 10 if title else margins, margins, margins)
        outer.setSpacing(8)
        self.header = QHBoxLayout()
        self.header.setSpacing(6)
        self.title = QLabel(title)
        self.title.setObjectName("panelTitle")
        self.header.addWidget(self.title)
        self.header.addStretch()
        if title:
            outer.addLayout(self.header)
        self.body = QVBoxLayout()
        self.body.setSpacing(8)
        outer.addLayout(self.body, 1)

    def add_header_widget(self, widget: QWidget) -> QWidget:
        self.header.addWidget(widget)
        return widget


class DockPanelBody(QFrame):
    """Rounded glass body placed inside a ``QDockWidget`` (title comes from the dock)."""

    def __init__(self, parent: QWidget | None = None, *, margins: int = 10, spacing: int = 6) -> None:
        super().__init__(parent)
        self.setObjectName("dockBody")
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(margins, margins, margins, margins)
        self.body.setSpacing(spacing)


def panels_button(dock_area, *, tooltip: str = "Show, hide, or reset panels") -> QPushButton:
    """Header button that opens a ``DockArea``'s Panels menu."""
    control = button("Panels", "tertiary", tooltip=tooltip)
    control.setObjectName("panelsButton")
    control.setMenu(dock_area.panels_menu(control))
    return control


def polish_dock_tabs(dock_area) -> None:
    """Prevent Qt's dock tab bars from eliding labels or drawing a baseline."""
    for bar in dock_area.findChildren(QTabBar):
        bar.setDrawBase(False)
        bar.setElideMode(Qt.TextElideMode.ElideNone)
        bar.setExpanding(False)
        bar.setUsesScrollButtons(False)


def chip(text: str = "", tone: str = "neutral") -> QLabel:
    """A short fact or state chip; tone is neutral, accent, success, warning or danger."""
    label = QLabel(text)
    label.setObjectName("chip")
    label.setProperty("tone", tone)
    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    label.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
    return label


def set_chip(label: QLabel, text: str, tone: str = "neutral") -> None:
    if label.text() != text:
        label.setText(text)
    set_dynamic_property(label, "tone", tone)


def notice(text: str, tone: str = "warning") -> QFrame:
    """A tinted one-line notice (warning, danger, accent or success) with wrapping text."""
    frame = QFrame()
    frame.setObjectName("noticeCard")
    frame.setProperty("tone", tone)
    layout = QHBoxLayout(frame)
    layout.setContentsMargins(12, 8, 12, 8)
    label = QLabel(text)
    label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    layout.addWidget(label, 1)
    frame.label = label  # type: ignore[attr-defined]
    return frame


class SegmentedControl(QFrame):
    """One bordered group of mutually exclusive options (a view or mode switch)."""

    def __init__(self, options: list[tuple[str, str]], value: str | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("segmentGroup")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.setSpacing(2)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self.buttons: dict[str, QPushButton] = {}
        self._callbacks: list = []
        for key, label in options:
            control = button(label, "segment")
            control.setCheckable(True)
            self._group.addButton(control)
            layout.addWidget(control)
            self.buttons[key] = control
            control.clicked.connect(lambda _checked=False, k=key: self._emit(k))
        self.set_value(value if value is not None else options[0][0])

    def value(self) -> str:
        for key, control in self.buttons.items():
            if control.isChecked():
                return key
        return ""

    def set_value(self, key: str) -> None:
        if key in self.buttons:
            self.buttons[key].setChecked(True)

    def on_change(self, callback) -> None:
        self._callbacks.append(callback)

    def _emit(self, key: str) -> None:
        for callback in self._callbacks:
            callback(key)


def divider() -> QFrame:
    line = QFrame()
    line.setObjectName("divider")
    line.setFrameShape(QFrame.Shape.NoFrame)
    return line


def status_pill(text: str = "NO DATA", state: str = "none") -> QLabel:
    """Consistent semantic status pill (SIMULATED, LIVE, NO DATA, STALE)."""
    pill = QLabel(text)
    pill.setObjectName("statusPill")
    pill.setProperty("state", state)
    pill.setAlignment(Qt.AlignmentFlag.AlignCenter)
    pill.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
    return pill


def set_status_pill(pill: QLabel, text: str, state: str) -> None:
    """Update a status pill's text and semantic state ('live'|'simulated'|'none'|'stale')."""
    if pill.text() != text:
        pill.setText(text)
    set_dynamic_property(pill, "state", state)


SORT_ROLE = int(Qt.ItemDataRole.UserRole) + 40
_LEADING_NUMBER = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")


def _sort_key(item: QTableWidgetItem) -> tuple:
    """Numbers sort by value and before text; blanks and dashes sort last."""
    explicit = item.data(SORT_ROLE)
    if explicit is not None:
        if isinstance(explicit, (int, float)) and not isinstance(explicit, bool):
            return (0, float(explicit), "")
        return (1, 0.0, str(explicit).casefold())
    text = item.text().strip()
    if not text or text in {"—", "-"}:
        return (2, 0.0, "")
    match = _LEADING_NUMBER.match(text)
    if match is not None:
        try:
            return (0, float(match.group()), text.casefold())
        except ValueError:
            pass
    return (1, 0.0, text.casefold())


class SortItem(QTableWidgetItem):
    """A table cell that sorts numbers by value (``SORT_ROLE`` overrides the key)."""

    def __lt__(self, other: QTableWidgetItem) -> bool:  # noqa: D105 (Qt sort hook)
        return _sort_key(self) < _sort_key(other)


def table_item(text: str, *, sort_key: object = None, tooltip: str = "") -> SortItem:
    item = SortItem(text)
    if sort_key is not None:
        item.setData(SORT_ROLE, sort_key)
    if tooltip:
        item.setToolTip(tooltip)
    return item


class TableFill:
    """``with TableFill(table):`` pauses sorting while rows are written.

    QTableWidget re-sorts after every ``setItem`` when sorting is on, which
    scatters the cells of a row being filled across rows.
    """

    def __init__(self, table: QTableWidget) -> None:
        self.table = table
        self._sorting = False

    def __enter__(self) -> QTableWidget:
        self._sorting = self.table.isSortingEnabled()
        self.table.setSortingEnabled(False)
        return self.table

    def __exit__(self, *_exc) -> None:
        if self._sorting:
            self.table.setSortingEnabled(True)


def make_table_adjustable(
    table: QTableWidget,
    key: str,
    settings=None,
    *,
    widths: dict[int, int] | None = None,
    sortable: bool = False,
    version: int = 1,
) -> None:
    """Let the operator resize, fit and (optionally) sort a table's columns.

    Columns resize by dragging the header edges; double-clicking an edge fits
    the column to its contents. Clicking a header sorts when ``sortable``
    (numbers by value; see ``SortItem``). Widths and the sort column are kept
    in ``settings`` under ``tables/<key>`` only when a settings store is given,
    as ``DockArea`` does for layouts, so tests never touch saved state.
    """
    header = table.horizontalHeader()
    header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
    header.setStretchLastSection(True)
    header.setMinimumSectionSize(40)
    header.setSectionsClickable(sortable)
    header.setSectionsMovable(False)
    table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
    table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
    table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
    table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
    table.setWordWrap(False)
    table.setTextElideMode(Qt.TextElideMode.ElideRight)
    for column, width in (widths or {}).items():
        header.resizeSection(column, width)
    if sortable:
        header.setSortIndicatorShown(True)
        header.setSortIndicatorClearable(True)
        header.setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
        table.setSortingEnabled(True)
    # Fit on double-click of a header edge (QTableView does this for
    # Interactive sections; connect it explicitly so it never depends on that).
    header.sectionHandleDoubleClicked.connect(table.resizeColumnToContents)
    table._default_header_state = header.saveState()  # type: ignore[attr-defined]
    if settings is None:
        return
    store_key = f"tables/{key}/v{version}/header"
    saved = settings.value(store_key)
    if saved is not None:
        try:
            header.restoreState(saved)
        except (TypeError, ValueError):
            pass
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(True)

    timer = QTimer(table)
    timer.setSingleShot(True)
    timer.setInterval(300)

    def save() -> None:
        if shiboken_is_valid(table) and shiboken_is_valid(settings):
            settings.setValue(store_key, header.saveState())

    timer.timeout.connect(save)
    header.sectionResized.connect(lambda *_a: timer.start())
    header.sortIndicatorChanged.connect(lambda *_a: timer.start())
    table._header_save_timer = timer  # type: ignore[attr-defined]


def mono_table_item(text: str, *, align_right: bool = False) -> QTableWidgetItem:
    """Create a read-only monospace table cell for numeric/tabular values."""
    item = SortItem(text)
    item.setFont(mono_font(9))
    alignment = Qt.AlignmentFlag.AlignVCenter | (
        Qt.AlignmentFlag.AlignRight if align_right else Qt.AlignmentFlag.AlignLeft
    )
    item.setTextAlignment(alignment)
    return item


class _EmptyTableOverlay(QObject):
    """Centers an unobtrusive empty-state caption inside an empty QTableWidget."""

    def __init__(self, table: QTableWidget, message: str) -> None:
        super().__init__(table)
        self._table = table
        self._label = QLabel(message, table.viewport())
        self._label.setObjectName("emptyOverlay")
        self._label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._label.setWordWrap(True)
        self._label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        table.viewport().installEventFilter(self)
        model = table.model()
        if model is not None:
            model.rowsInserted.connect(self.sync)
            model.rowsRemoved.connect(self.sync)
            model.modelReset.connect(self.sync)
        self.sync()

    def set_text(self, message: str) -> None:
        self._label.setText(message)

    def sync(self, *_args) -> None:
        # Model signals and viewport events can arrive while the table is torn down.
        if not shiboken_is_valid(self._table) or not shiboken_is_valid(self._label):
            return
        empty = self._table.rowCount() == 0
        self._label.setVisible(empty)
        if empty:
            self._label.setGeometry(self._table.viewport().rect().adjusted(16, 12, -16, -12))

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if not shiboken_is_valid(self._table):
            return False
        if watched is self._table.viewport() and event.type() in {
            QEvent.Type.Resize,
            QEvent.Type.Show,
        }:
            self.sync()
        return super().eventFilter(watched, event)


def configure_table(
    table: QTableWidget,
    *,
    row_height: int = 36,
    selection_mode: QAbstractItemView.SelectionMode = QAbstractItemView.SelectionMode.SingleSelection,
    stretch: bool = True,
    empty_text: str | None = None,
) -> _EmptyTableOverlay | None:
    """Apply consistent selection, header, row-height, and empty-state styling."""
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setSelectionMode(selection_mode)
    table.setAlternatingRowColors(True)
    table.setShowGrid(True)
    table.verticalHeader().setVisible(False)
    table.verticalHeader().setDefaultSectionSize(row_height)
    header = table.horizontalHeader()
    header.setHighlightSections(False)
    header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    if stretch:
        header.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
    if empty_text:
        overlay = _EmptyTableOverlay(table, empty_text)
        table._empty_overlay = overlay  # type: ignore[attr-defined]
        return overlay
    return None


class MetricCard(QFrame):
    def __init__(self, label: str, value: str = "0", tone: str = "teal", *, mono: bool = False) -> None:
        super().__init__()
        self.setObjectName("metricCard")
        self.setProperty("tone", tone)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 10, 14, 11)
        layout.setSpacing(2)
        eyebrow = QLabel(label[:1].upper() + label[1:])
        eyebrow.setObjectName("eyebrow")
        self.value = QLabel(value)
        self.value.setObjectName("metricValue")
        if mono:
            self.value.setProperty("mono", True)
        layout.addWidget(eyebrow)
        layout.addWidget(self.value)


class GlassCanvas(QWidget):
    """The UPB suite wallpaper: the window colour with three soft radial glows."""

    def paintEvent(self, event) -> None:
        pal = active_palette()
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(pal.canvas_bg))
        reach = max(self.width(), self.height())
        for x, y, radius, color, alpha in pal.canvas_glows:
            gradient = QRadialGradient(QPointF(self.width() * x, self.height() * y), reach * radius)
            tint = QColor(color)
            tint.setAlpha(alpha)
            gradient.setColorAt(0, tint)
            tint.setAlpha(0)
            gradient.setColorAt(1, tint)
            painter.fillRect(self.rect(), gradient)


def glass_shadow(widget: QWidget) -> None:
    """Kept for callers; panels no longer use a drop-shadow effect.

    QGraphicsDropShadowEffect renders the whole widget offscreen on every
    paint, which made pages with many cards slow to repaint. The UPB suite's
    panels use a border and a translucent surface instead.
    """
    del widget


class HeaderUpdateButton(CheckUpdatesButton):
    """Themed header update button with an opaque popover and version tooltip."""

    def __init__(self, updater, parent: QWidget | None = None) -> None:
        self._detached = False
        super().__init__(updater, parent=parent)
        self.setFixedSize(28, 28)
        self.popover.setObjectName("UpdatePopover")
        self.apply_theme()
        if not self.isVisible():
            self.removeEventFilter(self.popover)

    def apply_theme(self, theme: str | None = None) -> None:
        palette = update_control_palette(theme)
        for root in (self, self.popover, self.whats_new_card):
            root.setPalette(palette)
            for child in root.findChildren(QWidget):
                child.setPalette(palette)
        self.update()

    def _changed(self, state) -> None:
        super()._changed(state)
        self.setToolTip(f"Check for updates (v{self.updater.version.removeprefix('v')})")

    def showEvent(self, event) -> None:
        if not self._detached:
            self.installEventFilter(self.popover)
        super().showEvent(event)

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self.removeEventFilter(self.popover)

    def detach(self) -> None:
        self._detached = True
        window = self.window()
        self.popover.hide()
        self.whats_new_card.hide()
        self.hide()
        self.removeEventFilter(self.popover)
        if window is not None:
            window.removeEventFilter(self.popover)
