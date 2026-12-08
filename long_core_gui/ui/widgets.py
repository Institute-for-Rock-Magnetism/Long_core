"""Small reusable interface components."""

from PySide6.QtCore import Qt, QPointF
from PySide6.QtGui import QColor, QPainter, QRadialGradient
from PySide6.QtWidgets import QFrame, QLabel, QPushButton, QVBoxLayout, QWidget, QGraphicsDropShadowEffect

from ..labupdate.qt import CheckUpdatesButton
from .theme import update_control_palette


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


class MetricCard(QFrame):
    def __init__(self, label: str, value: str = "0", tone: str = "teal") -> None:
        super().__init__()
        self.setObjectName("metricCard")
        self.setProperty("tone", tone)
        glass_shadow(self)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 17)
        layout.setSpacing(6)
        eyebrow = QLabel(label.upper())
        eyebrow.setObjectName("eyebrow")
        self.value = QLabel(value)
        self.value.setObjectName("metricValue")
        layout.addWidget(eyebrow)
        layout.addWidget(self.value)


class GlassCanvas(QWidget):
    """Diffused, static backdrop: glass stays legible without platform blur APIs."""

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#F3F0E8"))
        for x, y, radius, color in (
            (0.36, 0.12, 0.55, "#F4A261"),
            (0.95, 0.65, 0.65, "#80B6AF"),
            (0.60, 0.95, 0.45, "#D7BD8A"),
        ):
            gradient = QRadialGradient(QPointF(self.width()*x, self.height()*y), self.width()*radius)
            tint = QColor(color); tint.setAlpha(65)
            gradient.setColorAt(0, tint); tint.setAlpha(0)
            gradient.setColorAt(1, tint)
            painter.fillRect(self.rect(), gradient)


def glass_shadow(widget: QWidget) -> None:
    shadow = QGraphicsDropShadowEffect(widget)
    shadow.setBlurRadius(24)
    shadow.setOffset(0, 5)
    shadow.setColor(QColor(16, 42, 54, 24))
    widget.setGraphicsEffect(shadow)


class HeaderUpdateButton(CheckUpdatesButton):
    """Themed header update button with an opaque popover and version tooltip."""

    def __init__(self, updater, parent: QWidget | None = None) -> None:
        self._detached = False
        super().__init__(updater, parent=parent)
        self.setFixedSize(28, 28)
        self.popover.setObjectName("UpdatePopover")
        palette = update_control_palette()
        for root in (self, self.popover, self.whats_new_card):
            root.setPalette(palette)
            for child in root.findChildren(QWidget):
                child.setPalette(palette)
        if not self.isVisible():
            self.removeEventFilter(self.popover)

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
