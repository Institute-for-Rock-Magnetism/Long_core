"""Small reusable interface components."""

from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QPointF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QRadialGradient
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QGraphicsDropShadowEffect,
    QHeaderView,
    QLabel,
    QPushButton,
    QSizePolicy,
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


def button(text: str, kind: str = "secondary") -> QPushButton:
    control = QPushButton(text)
    control.setProperty("kind", kind)
    control.setCursor(Qt.CursorShape.PointingHandCursor)
    return control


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


def mono_table_item(text: str, *, align_right: bool = False) -> QTableWidgetItem:
    """Create a read-only monospace table cell for numeric/tabular values."""
    item = QTableWidgetItem(text)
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
        glass_shadow(self)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 15)
        layout.setSpacing(6)
        eyebrow = QLabel(label.upper())
        eyebrow.setObjectName("eyebrow")
        self.value = QLabel(value)
        self.value.setObjectName("metricValue")
        if mono:
            self.value.setProperty("mono", True)
        layout.addWidget(eyebrow)
        layout.addWidget(self.value)


class GlassCanvas(QWidget):
    """Diffused, static backdrop: glass stays legible without platform blur APIs."""

    def paintEvent(self, event) -> None:
        pal = active_palette()
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(pal.canvas_bg))
        for x, y, radius, color, alpha in pal.canvas_glows:
            gradient = QRadialGradient(QPointF(self.width() * x, self.height() * y), self.width() * radius)
            tint = QColor(color)
            tint.setAlpha(alpha)
            gradient.setColorAt(0, tint)
            tint.setAlpha(0)
            gradient.setColorAt(1, tint)
            painter.fillRect(self.rect(), gradient)


def glass_shadow(widget: QWidget) -> None:
    shadow = QGraphicsDropShadowEffect(widget)
    shadow.setBlurRadius(22)
    shadow.setOffset(0, 4)
    r, g, b, a = active_palette().shadow_rgba
    shadow.setColor(QColor(r, g, b, a))
    widget.setGraphicsEffect(shadow)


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
