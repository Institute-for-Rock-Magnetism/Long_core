"""Monochrome line icons for navigation, drawn at runtime.

Same rules as the UPB suite: a 24 x 24 grid, round caps and joins, 1.6 px
stroke, no fill or tile. Each icon is rendered in the theme's secondary ink
and, for the checked state, in the accent colour.
"""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap


def _home(p: QPainterPath) -> None:
    p.moveTo(4, 11); p.lineTo(12, 4.5); p.lineTo(20, 11)
    p.moveTo(6.5, 9.5); p.lineTo(6.5, 19.5); p.lineTo(17.5, 19.5); p.lineTo(17.5, 9.5)
    p.moveTo(10, 19.5); p.lineTo(10, 14.5); p.lineTo(14, 14.5); p.lineTo(14, 19.5)


def _queue(p: QPainterPath) -> None:
    for y in (7, 12, 17):
        p.addEllipse(QPointF(5.5, y), 1.1, 1.1)
        p.moveTo(9, y); p.lineTo(19.5, y)


def _run(p: QPainterPath) -> None:
    p.addEllipse(QPointF(12, 12), 8.5, 8.5)
    p.moveTo(10, 8.5); p.lineTo(16, 12); p.lineTo(10, 15.5); p.closeSubpath()


def _twin(p: QPainterPath) -> None:
    p.addRoundedRect(QRectF(3, 13, 18, 4), 2, 2)
    p.addRoundedRect(QRectF(5.5, 6, 4.5, 4.5), 1.2, 1.2)
    p.addEllipse(QPointF(16, 8.3), 2.4, 2.4)
    p.moveTo(7.8, 10.5); p.lineTo(7.8, 13)
    p.moveTo(16, 10.7); p.lineTo(16, 13)


def _plots(p: QPainterPath) -> None:
    p.moveTo(4, 4); p.lineTo(4, 20); p.lineTo(20, 20)
    p.moveTo(7, 16); p.lineTo(11, 11); p.lineTo(14, 13.5); p.lineTo(19.5, 7)


def _data(p: QPainterPath) -> None:
    p.addRoundedRect(QRectF(4, 5, 16, 14), 2, 2)
    p.moveTo(4, 10); p.lineTo(20, 10)
    p.moveTo(4, 14.5); p.lineTo(20, 14.5)
    p.moveTo(10, 10); p.lineTo(10, 19)


def _database(p: QPainterPath) -> None:
    p.addEllipse(QRectF(5, 3.5, 14, 4.5))
    p.moveTo(5, 5.75); p.lineTo(5, 18.25)
    p.moveTo(19, 5.75); p.lineTo(19, 18.25)
    p.moveTo(5, 12); p.cubicTo(5, 15, 19, 15, 19, 12)
    p.moveTo(5, 18.25); p.cubicTo(5, 21.25, 19, 21.25, 19, 18.25)


def _instruments(p: QPainterPath) -> None:
    p.addRoundedRect(QRectF(3.5, 8, 17, 8), 2, 2)
    for x in (7.5, 11, 14.5):
        p.addEllipse(QPointF(x, 12), 0.9, 0.9)
    p.moveTo(17.5, 12); p.lineTo(17.6, 12)
    p.moveTo(8, 16); p.lineTo(8, 19)
    p.moveTo(16, 16); p.lineTo(16, 19)


def _commissioning(p: QPainterPath) -> None:
    p.moveTo(4, 12); p.lineTo(7, 12); p.lineTo(9, 7); p.lineTo(12, 17); p.lineTo(14.5, 9.5); p.lineTo(16, 12); p.lineTo(20, 12)


def _motor(p: QPainterPath) -> None:
    p.moveTo(4, 12); p.lineTo(20, 12)
    p.moveTo(7, 9); p.lineTo(4, 12); p.lineTo(7, 15)
    p.moveTo(17, 9); p.lineTo(20, 12); p.lineTo(17, 15)
    p.addRoundedRect(QRectF(9.5, 5, 5, 4), 1, 1)
    p.moveTo(12, 9); p.lineTo(12, 12)


def _logs(p: QPainterPath) -> None:
    p.moveTo(14, 3.5); p.lineTo(6.5, 3.5); p.lineTo(6.5, 20.5); p.lineTo(17.5, 20.5); p.lineTo(17.5, 7); p.lineTo(14, 3.5)
    p.lineTo(14, 7); p.lineTo(17.5, 7)
    for y in (11, 14, 17):
        p.moveTo(9.5, y); p.lineTo(14.5, y)


_DRAWINGS = {
    "Overview": _home, "Queue": _queue, "Run": _run, "Twin": _twin, "Plots": _plots,
    "Run data": _data, "Database": _database, "Instruments": _instruments, "Commissioning": _commissioning,
    "Motor test": _motor, "Logs": _logs,
}


def _pixmap(name: str, color: str, size: int, ratio: float) -> QPixmap:
    pixmap = QPixmap(round(size * ratio), round(size * ratio))
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.scale(size / 24, size / 24)
    pen = QPen(QColor(color), 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    path = QPainterPath()
    _DRAWINGS[name](path)
    painter.drawPath(path)
    painter.end()
    return pixmap


def nav_icon(name: str, color: str, checked_color: str, *, size: int = 18, ratio: float = 2.0) -> QIcon:
    """A two-state icon: secondary ink normally, accent when checked."""
    icon = QIcon()
    if name not in _DRAWINGS:
        return icon
    icon.addPixmap(_pixmap(name, color, size, ratio), QIcon.Mode.Normal, QIcon.State.Off)
    icon.addPixmap(_pixmap(name, checked_color, size, ratio), QIcon.Mode.Normal, QIcon.State.On)
    icon.addPixmap(_pixmap(name, checked_color, size, ratio), QIcon.Mode.Active, QIcon.State.On)
    return icon


def small_icon(name: str, color: str, *, size: int = 14, ratio: float = 2.0) -> QIcon:
    """A single-colour monochrome icon for inline badges and table cells."""
    icon = QIcon()
    if name not in _DRAWINGS:
        return icon
    icon.addPixmap(_pixmap(name, color, size, ratio), QIcon.Mode.Normal, QIcon.State.Off)
    return icon
