"""Interactive QPainter paleomagnetic plots: equal-area, orthogonal (Zijderveld) and decay.

No plotting dependency: every widget paints itself from plain data and the
active theme palette, so plots follow light and dark mode.

Interaction shared by all plots:

- mouse wheel zooms about the cursor, dragging pans, double-click resets;
  until the operator zooms, the view fits the data (and follows live data);
- clicking a point emits ``activated`` with the point key; the arrow keys emit
  ``navigate`` (-1 / +1) and Esc emits ``clear_requested``, so the page keeps
  one selection shared by every plot and the step table;
- the right-click menu has Reset view, Show step labels, Copy image,
  Save image as PNG and Export data as CSV (plus plot-specific entries);
- hovering a point shows its tooltip; the orthogonal and decay plots also
  draw a crosshair with the cursor's data coordinates.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from math import ceil, floor, hypot, log10
from pathlib import Path
from typing import Any, Mapping

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QAction, QActionGroup, QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen, QPixmap, QTransform,
)
from PySide6.QtWidgets import QApplication, QFileDialog, QMenu, QMessageBox, QSizePolicy, QToolTip, QWidget

from ..services.demag_series import equal_area_xy, schmidt_net
from .theme import active_palette, style_token

#: Leading columns of every CSV export, filled from each point's ``row``.
EXPORT_COLUMNS = ("Step", "Treatment", "Frame", "Dec", "Inc", "M", "M/M0")
ZOOM_NOTE = "Zoomed, double-click to fit"


@dataclass(frozen=True)
class DirectionPoint:
    """One direction on the equal-area net."""

    key: object
    declination: float
    inclination: float
    label: str = ""
    tooltip: str = ""
    row: Mapping[str, Any] = field(default_factory=dict, compare=False)


@dataclass(frozen=True)
class OrthoPoint:
    """One step of an orthogonal plot: horizontal and vertical projections (y up)."""

    key: object
    horizontal: tuple[float, float]
    vertical: tuple[float, float]
    label: str = ""
    tooltip: str = ""
    row: Mapping[str, Any] = field(default_factory=dict, compare=False)


@dataclass(frozen=True)
class DecayPoint:
    key: object
    x: float
    normalized: float | None
    moment: float
    label: str = ""
    tooltip: str = ""
    row: Mapping[str, Any] = field(default_factory=dict, compare=False)


@dataclass(frozen=True)
class Viewport:
    """Visible data range (y up)."""

    x0: float
    x1: float
    y0: float
    y1: float

    @property
    def width(self) -> float:
        return self.x1 - self.x0

    @property
    def height(self) -> float:
        return self.y1 - self.y0


def nice_step(span: float, target: int = 5) -> float:
    """A 1-2-2.5-5 step that gives about ``target`` intervals over ``span``."""
    if span <= 0:
        return 1.0
    raw = span / max(1, target)
    magnitude = 10 ** floor(log10(raw))
    for factor in (1.0, 2.0, 2.5, 5.0, 10.0):
        if raw <= factor * magnitude:
            return factor * magnitude
    return 10.0 * magnitude


def _ticks(low: float, high: float, target: int = 5, step: float | None = None) -> list[float]:
    step = step or nice_step(high - low, target)
    values = []
    value = ceil(low / step - 1e-9) * step
    while value <= high + step * 1e-6 and len(values) < 200:
        values.append(0.0 if abs(value) < step * 1e-9 else value)
        value += step
    return values


def _fmt(value: float) -> str:
    if value == 0:
        return "0"
    magnitude = abs(value)
    if magnitude >= 1e4 or magnitude < 1e-2:
        return f"{value:.1e}"
    return f"{value:.3g}"


class _PlotBase(QWidget):
    hovered = Signal(object)
    activated = Signal(object)
    navigate = Signal(int)
    clear_requested = Signal()
    view_changed = Signal()

    HIT_RADIUS = 9.0
    EQUAL_ASPECT = False
    CROSSHAIR = False

    def __init__(self, empty_text: str = "No measurements for this sample yet", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumSize(180, 150)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.empty_text = empty_text
        self.caption = ""
        self.highlight: object = None
        self.show_labels = True
        self._view: Viewport | None = None
        self._targets: list[tuple[QPointF, object, str]] = []
        self._hover_key: object = None
        self._cursor: QPointF | None = None
        self._press: QPointF | None = None
        self._last: QPointF | None = None
        self._dragging = False

    # ------------------------------------------------------------- state
    def set_empty_text(self, text: str) -> None:
        if text != self.empty_text:
            self.empty_text = text
            self.update()

    def set_caption(self, text: str) -> None:
        if text != self.caption:
            self.caption = text
            self.update()

    def set_highlight(self, key: object) -> None:
        if key != self.highlight:
            self.highlight = key
            self.update()

    def set_show_labels(self, show: bool) -> None:
        self.show_labels = bool(show)
        self.update()

    def has_data(self) -> bool:  # pragma: no cover - overridden
        return False

    # ---------------------------------------------------------- viewport
    def data_bounds(self) -> Viewport | None:  # pragma: no cover - overridden
        return None

    def plot_area(self) -> QRectF:
        return QRectF(self.rect()).adjusted(36, 30, -20, -34)

    @property
    def zoomed(self) -> bool:
        return self._view is not None

    def current_view(self) -> Viewport:
        """The visible data range: the operator's zoom, else the data fitted."""
        view = self._view or self.data_bounds() or Viewport(-1, 1, -1, 1)
        if view.width <= 0:
            view = Viewport(view.x0 - 1, view.x1 + 1, view.y0, view.y1)
        if view.height <= 0:
            view = Viewport(view.x0, view.x1, view.y0 - 1, view.y1 + 1)
        if not self.EQUAL_ASPECT:
            return view
        area = self.plot_area()
        if area.width() <= 0 or area.height() <= 0:
            return view
        scale = max(view.width / area.width(), view.height / area.height())
        cx, cy = (view.x0 + view.x1) / 2, (view.y0 + view.y1) / 2
        half_w, half_h = area.width() * scale / 2, area.height() * scale / 2
        return Viewport(cx - half_w, cx + half_w, cy - half_h, cy + half_h)

    def to_screen(self, x: float, y: float, view: Viewport | None = None) -> QPointF:
        view = view or self.current_view()
        area = self.plot_area()
        return QPointF(
            area.left() + (x - view.x0) / view.width * area.width(),
            area.bottom() - (y - view.y0) / view.height * area.height(),
        )

    def from_screen(self, point: QPointF, view: Viewport | None = None) -> tuple[float, float]:
        view = view or self.current_view()
        area = self.plot_area()
        return (
            view.x0 + (point.x() - area.left()) / max(1.0, area.width()) * view.width,
            view.y0 + (area.bottom() - point.y()) / max(1.0, area.height()) * view.height,
        )

    def zoom_at(self, point: QPointF, factor: float) -> None:
        """Zoom by ``factor`` (below 1 zooms in) keeping the data under ``point`` in place."""
        view = self.current_view()
        cx, cy = self.from_screen(point, view)
        self._view = Viewport(
            cx - (cx - view.x0) * factor, cx + (view.x1 - cx) * factor,
            cy - (cy - view.y0) * factor, cy + (view.y1 - cy) * factor,
        )
        self.update()
        self.view_changed.emit()

    def pan_by(self, dx: float, dy: float) -> None:
        """Move the view with a drag of ``dx``, ``dy`` pixels."""
        view = self.current_view()
        area = self.plot_area()
        shift_x = -dx * view.width / max(1.0, area.width())
        shift_y = dy * view.height / max(1.0, area.height())
        self._view = Viewport(view.x0 + shift_x, view.x1 + shift_x, view.y0 + shift_y, view.y1 + shift_y)
        self.update()
        self.view_changed.emit()

    def reset_view(self) -> None:
        if self._view is not None:
            self._view = None
            self.update()
            self.view_changed.emit()

    # ---------------------------------------------------- colours, fonts
    @staticmethod
    def colors() -> dict[str, QColor]:
        pal = active_palette()
        return {
            "ink": QColor(pal.plot_title),
            "axis": QColor(pal.plot_axis),
            "grid": QColor(pal.plot_grid),
            "muted": QColor(pal.plot_empty),
            "accent": QColor(style_token("accent")),
            "second": QColor(pal.plot_trace_x),
            "solid": QColor(style_token("surface_solid")),
        }

    @staticmethod
    def label_font(size: float = 8.0, bold: bool = False) -> QFont:
        font = QFont("Segoe UI")
        font.setPointSizeF(size)
        if bold:
            font.setWeight(QFont.Weight.DemiBold)
        return font

    @staticmethod
    def number_font(size: float = 7.5) -> QFont:
        font = QFont("Consolas")
        font.setPointSizeF(size)
        return font

    # ------------------------------------------------------------ paint
    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        colors = self.colors()
        self._targets = []
        self._paint_caption(painter, colors)
        if not self.has_data():
            self.paint_empty(painter, colors)
            return
        view = self.current_view()
        self.paint_plot(painter, colors, view)
        if self.CROSSHAIR:
            self._paint_crosshair(painter, colors, view)
        self._paint_zoom_note(painter, colors)

    def paint_plot(self, painter: QPainter, colors: dict[str, QColor], view: Viewport) -> None:  # pragma: no cover
        raise NotImplementedError

    def _paint_zoom_note(self, painter: QPainter, colors: dict[str, QColor]) -> None:
        if self.zoomed:
            painter.setFont(self.label_font(7.5))
            painter.setPen(colors["accent"])
            painter.drawText(QRectF(0, 0, self.width() - 2, 15), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, ZOOM_NOTE)

    def _paint_caption(self, painter: QPainter, colors: dict[str, QColor]) -> None:
        if not self.caption:
            return
        font = self.label_font(8)
        painter.setFont(font)
        painter.setPen(colors["muted"])
        reserve = 150 if self.zoomed else 4
        text = QFontMetricsF(font).elidedText(self.caption, Qt.TextElideMode.ElideRight, max(20, self.width() - reserve))
        painter.drawText(QRectF(2, 0, self.width() - 4, 15), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)

    def paint_empty(self, painter: QPainter, colors: dict[str, QColor]) -> None:
        painter.setFont(self.label_font(9.5))
        painter.setPen(colors["muted"])
        painter.drawText(
            QRectF(self.rect()).adjusted(16, 16, -16, -16),
            Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, self.empty_text,
        )

    def readout(self, x: float, y: float) -> str:
        return f"x {_fmt(x)}, y {_fmt(y)}"

    def _paint_crosshair(self, painter: QPainter, colors: dict[str, QColor], view: Viewport) -> None:
        area = self.plot_area()
        cursor = self._cursor
        if cursor is None or not area.contains(cursor) or self._dragging:
            return
        painter.setPen(QPen(colors["muted"], 1, Qt.PenStyle.DashLine))
        painter.drawLine(QPointF(area.left(), cursor.y()), QPointF(area.right(), cursor.y()))
        painter.drawLine(QPointF(cursor.x(), area.top()), QPointF(cursor.x(), area.bottom()))
        text = self.readout(*self.from_screen(cursor, view))
        font = self.number_font(7.5)
        painter.setFont(font)
        width = QFontMetricsF(font).horizontalAdvance(text) + 12
        box = QRectF(area.right() - width, area.top() + 2, width, 16)
        background = QColor(colors["solid"])
        background.setAlpha(225)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(background)
        painter.drawRoundedRect(box, 4, 4)
        painter.setPen(colors["axis"])
        painter.drawText(box, Qt.AlignmentFlag.AlignCenter, text)

    def add_target(self, point: QPointF, key: object, tooltip: str) -> None:
        self._targets.append((point, key, tooltip))

    def draw_marker(
        self, painter: QPainter, center: QPointF, color: QColor, *, filled: bool, colors: dict[str, QColor],
        size: float = 3.6, square: bool = False,
    ) -> None:
        painter.setPen(QPen(color, 1.5))
        painter.setBrush(color if filled else colors["solid"])
        if square:
            painter.drawRect(QRectF(center.x() - size, center.y() - size, 2 * size, 2 * size))
        else:
            painter.drawEllipse(center, size, size)

    def draw_highlight(self, painter: QPainter, center: QPointF, colors: dict[str, QColor]) -> None:
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(colors["ink"], 1.8))
        painter.drawEllipse(center, 8.0, 8.0)

    @staticmethod
    def spaced_labels(spots: list[QPointF], labels: list[str], minimum: float = 20.0) -> list[tuple[QPointF, str]]:
        """Labels that do not crowd one already placed (first and last placed first)."""
        placed: list[QPointF] = []
        kept: list[tuple[QPointF, str]] = []
        order = list(range(len(spots)))
        if len(order) > 1:
            order = [0, len(order) - 1] + order[1:-1]
        for index in order:
            spot, label = spots[index], labels[index]
            if label and all(hypot(spot.x() - o.x(), spot.y() - o.y()) >= minimum for o in placed):
                placed.append(spot)
                kept.append((spot, label))
        return kept

    @staticmethod
    def path_through(spots: list[QPointF]) -> QPainterPath:
        path = QPainterPath(spots[0])
        for spot in spots[1:]:
            path.lineTo(spot)
        return path

    # ------------------------------------------------------------ mouse
    def _hit(self, position: QPointF) -> tuple[object, str] | None:
        best, best_distance = None, self.HIT_RADIUS
        for point, key, tooltip in self._targets:
            distance = hypot(point.x() - position.x(), point.y() - position.y())
            if distance <= best_distance:
                best, best_distance = (key, tooltip), distance
        return best

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._press = self._last = event.position()
            self._dragging = False
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        position = event.position()
        if self._press is not None and event.buttons() & Qt.MouseButton.LeftButton:
            if not self._dragging and hypot(position.x() - self._press.x(), position.y() - self._press.y()) > 4:
                self._dragging = True
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
                QToolTip.hideText()
            if self._dragging and self.has_data():
                self.pan_by(position.x() - self._last.x(), position.y() - self._last.y())
            self._last = position
            return
        hit = self._hit(position)
        key = hit[0] if hit else None
        if hit and hit[1]:
            QToolTip.showText(event.globalPosition().toPoint(), hit[1], self)
        elif not hit:
            QToolTip.hideText()
        if hit:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        elif self.CROSSHAIR:
            self.setCursor(Qt.CursorShape.CrossCursor)
        else:
            self.unsetCursor()
        if key != self._hover_key:
            self._hover_key = key
            self.hovered.emit(key)
        if self.CROSSHAIR:
            self._cursor = position
            self.update()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            if not self._dragging:
                hit = self._hit(event.position())
                if hit:
                    self.activated.emit(hit[0])
            self._press = self._last = None
            self._dragging = False
            self.unsetCursor()
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.reset_view()
        super().mouseDoubleClickEvent(event)

    def wheelEvent(self, event) -> None:
        steps = event.angleDelta().y() / 120.0
        if steps and self.has_data():
            self.zoom_at(event.position(), 0.85 ** steps)
            event.accept()
            return
        super().wheelEvent(event)

    def leaveEvent(self, event) -> None:
        self._cursor = None
        if self._hover_key is not None:
            self._hover_key = None
            self.hovered.emit(None)
        self.update()
        super().leaveEvent(event)

    def keyPressEvent(self, event) -> None:
        key = event.key()
        if event.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier):
            super().keyPressEvent(event)
            return
        if key in (Qt.Key.Key_Left, Qt.Key.Key_Up):
            self.navigate.emit(-1)
        elif key in (Qt.Key.Key_Right, Qt.Key.Key_Down):
            self.navigate.emit(1)
        elif key == Qt.Key.Key_Escape:
            self.clear_requested.emit()
        else:
            super().keyPressEvent(event)
            return
        event.accept()

    # ------------------------------------------------------ context menu
    def context_menu(self) -> QMenu:
        menu = QMenu(self)
        reset = menu.addAction("Reset view", self.reset_view)
        reset.setEnabled(self.zoomed)
        labels = menu.addAction("Show step labels")
        labels.setCheckable(True)
        labels.setChecked(self.show_labels)
        labels.toggled.connect(self.set_show_labels)
        self.extra_menu(menu)
        menu.addSeparator()
        menu.addAction("Copy image", self.copy_image)
        menu.addAction("Save image as PNG...", self._save_image_dialog)
        export = menu.addAction("Export data as CSV...", self._export_csv_dialog)
        export.setEnabled(self.has_data())
        return menu

    def extra_menu(self, menu: QMenu) -> None:
        """Plot-specific entries (after the view entries)."""

    def contextMenuEvent(self, event) -> None:
        self.context_menu().exec(event.globalPos())

    def image(self) -> QPixmap:
        return self.grab()

    def copy_image(self) -> None:
        QApplication.clipboard().setPixmap(self.image())

    def save_image(self, path: str | Path) -> bool:
        return self.image().save(str(path), "PNG")

    def export_rows(self) -> list[dict[str, Any]]:  # pragma: no cover - overridden
        return []

    def export_csv(self, path: str | Path) -> int:
        """Write the plotted points; returns the number of rows."""
        rows = self.export_rows()
        columns = list(EXPORT_COLUMNS)
        for row in rows:
            columns += [name for name in row if name not in columns]
        with Path(path).open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)
        return len(rows)

    def _file_stem(self) -> str:
        return (self.accessibleName() or type(self).__name__).lower().replace(" ", "-")

    def _save_image_dialog(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Save plot image", f"{self._file_stem()}.png", "PNG image (*.png)")
        if path and not self.save_image(path):
            QMessageBox.warning(self, "Image not saved", f"Could not write {path}.")

    def _export_csv_dialog(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Export plot data", f"{self._file_stem()}.csv", "CSV (*.csv)")
        if path:
            try:
                self.export_csv(path)
            except OSError as exc:
                QMessageBox.warning(self, "Export failed", str(exc))


class EqualAreaPlot(_PlotBase):
    """Schmidt (Lambert equal-area) net with a 10-degree grid.

    Lower-hemisphere directions are filled, upper-hemisphere open. In path
    mode the points are joined in order and the first one is drawn as a
    square; in scatter mode (one point per position) they are not joined.
    """

    EQUAL_ASPECT = True
    LIMIT = 1.25  # room for the N/E/S/W letters outside the primitive circle

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent=parent)
        self.setAccessibleName("Equal area")
        self.points: list[DirectionPoint] = []
        self.connect = True
        self._net = QPainterPath()
        for line in schmidt_net(10.0):
            self._net.moveTo(line[0][0], line[0][1])
            for x, y in line[1:]:
                self._net.lineTo(x, y)

    def set_points(self, points: list[DirectionPoint], *, connect: bool = True) -> None:
        self.points = [p for p in points if p.declination is not None and p.inclination is not None]
        self.connect = connect
        self.update()

    def has_data(self) -> bool:
        return bool(self.points)

    def plot_area(self) -> QRectF:
        return QRectF(self.rect()).adjusted(4, 16, -4, -16)

    def data_bounds(self) -> Viewport:
        return Viewport(-self.LIMIT, self.LIMIT, -self.LIMIT, self.LIMIT)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        colors = self.colors()
        self._targets = []
        view = self.current_view()
        painter.save()
        painter.setClipRect(self.plot_area().adjusted(-4, -4, 4, 4))
        self._paint_net(painter, colors, view)
        if self.points:
            self.paint_plot(painter, colors, view)
        painter.restore()
        self._paint_caption(painter, colors)
        if not self.points:
            center = self.to_screen(0, 0, view)
            box = QRectF(center.x() - 110, center.y() - 24, 220, 48)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(colors["solid"])
            painter.drawRoundedRect(box, 8, 8)
            painter.setFont(self.label_font(9))
            painter.setPen(colors["muted"])
            painter.drawText(box.adjusted(6, 0, -6, 0), Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, self.empty_text)
            return
        painter.setFont(self.label_font(7.5))
        painter.setPen(colors["muted"])
        legend = "● lower  ○ upper hemisphere" + ("  ■ first step" if self.connect else "")
        painter.drawText(QRectF(2, self.height() - 14, self.width() - 4, 14), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, legend)
        self._paint_zoom_note(painter, colors)

    def _paint_net(self, painter: QPainter, colors: dict[str, QColor], view: Viewport) -> None:
        center = self.to_screen(0, 0, view)
        radius = self.to_screen(1, 0, view).x() - center.x()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(colors["solid"])
        painter.drawEllipse(center, radius, radius)
        pen = QPen(colors["grid"], 0.8)
        pen.setCosmetic(True)
        painter.save()
        painter.setTransform(QTransform().translate(center.x(), center.y()).scale(radius, -radius), True)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(self._net)
        painter.drawLine(QPointF(-1, 0), QPointF(1, 0))
        painter.drawLine(QPointF(0, -1), QPointF(0, 1))
        painter.restore()
        painter.setPen(QPen(colors["axis"], 1.2))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(center, radius, radius)
        for degree in range(0, 360, 10):
            x, y, _ = equal_area_xy(degree, 0.0)
            length = 7.0 if degree % 90 == 0 else 3.5
            outer = QPointF(center.x() + x * radius, center.y() - y * radius)
            inner = QPointF(center.x() + x * (radius - length), center.y() - y * (radius - length))
            painter.drawLine(inner, outer)
        painter.setFont(self.label_font(8.5, bold=True))
        painter.setPen(colors["axis"])
        for text, dx, dy in (("N", 0, -1), ("E", 1, 0), ("S", 0, 1), ("W", -1, 0)):
            spot = QPointF(center.x() + dx * (radius + 11), center.y() + dy * (radius + 11))
            painter.drawText(QRectF(spot.x() - 10, spot.y() - 9, 20, 18), Qt.AlignmentFlag.AlignCenter, text)
        painter.setPen(QPen(colors["axis"], 1))
        painter.drawLine(QPointF(center.x() - 4, center.y()), QPointF(center.x() + 4, center.y()))
        painter.drawLine(QPointF(center.x(), center.y() - 4), QPointF(center.x(), center.y() + 4))

    def screen_points(self, view: Viewport | None = None) -> list[tuple[QPointF, bool]]:
        result = []
        for point in self.points:
            x, y, lower = equal_area_xy(point.declination, point.inclination)
            result.append((self.to_screen(x, y, view), lower))
        return result

    def paint_plot(self, painter: QPainter, colors: dict[str, QColor], view: Viewport) -> None:
        accent = colors["accent"]
        screen = self.screen_points(view)
        if self.connect and len(screen) > 1:
            line = QColor(accent)
            line.setAlpha(150)
            painter.setPen(QPen(line, 1.3))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(self.path_through([spot for spot, _ in screen]))
        highlighted = None
        for index, (point, (spot, lower)) in enumerate(zip(self.points, screen)):
            first = self.connect and index == 0
            self.draw_marker(painter, spot, accent, filled=lower, colors=colors, size=4.3 if first else 3.6, square=first)
            self.add_target(spot, point.key, point.tooltip)
            if point.key == self.highlight:
                highlighted = spot
        if self.show_labels:
            painter.setFont(self.number_font(7.5))
            painter.setPen(colors["axis"])
            for spot, label in self.spaced_labels([s for s, _ in screen], [p.label for p in self.points]):
                painter.drawText(QPointF(spot.x() + 6, spot.y() - 5), label)
        if highlighted is not None:
            self.draw_highlight(painter, highlighted, colors)

    def export_rows(self) -> list[dict[str, Any]]:
        rows = []
        for point in self.points:
            x, y, lower = equal_area_xy(point.declination, point.inclination)
            rows.append({**point.row, "x": x, "y": y, "Hemisphere": "lower" if lower else "upper"})
        return rows


class ZijderveldPlot(_PlotBase):
    """Orthogonal projection with equal axes through the origin.

    Horizontal projection filled, vertical projection open (North to the
    right; E and Down point down the page).
    """

    EQUAL_ASPECT = True
    CROSSHAIR = True

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent=parent)
        self.setAccessibleName("Orthogonal projection")
        self.points: list[OrthoPoint] = []
        self.axes = ("N", "S", "W, Up", "E, Down")
        self.unit = "a.u."

    def set_points(self, points: list[OrthoPoint], axes: tuple[str, str, str, str], unit: str = "a.u.") -> None:
        if axes != self.axes:
            self._view = None  # another frame: the old zoom means nothing there
        self.points, self.axes, self.unit = list(points), axes, unit
        self.update()

    def has_data(self) -> bool:
        return bool(self.points)

    def plot_area(self) -> QRectF:
        return QRectF(self.rect()).adjusted(40, 34, -40, -34)

    def data_bounds(self) -> Viewport | None:
        if not self.points:
            return None
        xs = [0.0] + [v for p in self.points for v in (p.horizontal[0], p.vertical[0])]
        ys = [0.0] + [v for p in self.points for v in (p.horizontal[1], p.vertical[1])]
        span = max(max(xs) - min(xs), max(ys) - min(ys), 1e-12)
        pad = span * 0.06
        return Viewport(min(xs) - pad, max(xs) + pad, min(ys) - pad, max(ys) + pad)

    def readout(self, x: float, y: float) -> str:
        right, _left, top, _bottom = self.axes
        return f"{right} {_fmt(x)}   {top} {_fmt(y)} {self.unit}"

    def paint_plot(self, painter: QPainter, colors: dict[str, QColor], view: Viewport) -> None:
        area = self.plot_area()
        origin = self.to_screen(0, 0, view)
        ox = min(max(origin.x(), area.left()), area.right())
        oy = min(max(origin.y(), area.top()), area.bottom())
        painter.setPen(QPen(colors["axis"], 1.1))
        painter.drawLine(QPointF(area.left(), oy), QPointF(area.right(), oy))
        painter.drawLine(QPointF(ox, area.top()), QPointF(ox, area.bottom()))
        step = nice_step(max(view.width, view.height), 6)
        painter.setPen(QPen(colors["axis"], 1))
        for tick in _ticks(view.x0, view.x1, step=step):
            if tick:
                x = self.to_screen(tick, 0, view).x()
                painter.drawLine(QPointF(x, oy - 3), QPointF(x, oy + 3))
        for tick in _ticks(view.y0, view.y1, step=step):
            if tick:
                y = self.to_screen(0, tick, view).y()
                painter.drawLine(QPointF(ox - 3, y), QPointF(ox + 3, y))
        right_name, left_name, top_name, bottom_name = self.axes
        painter.setFont(self.label_font(8, bold=True))
        painter.setPen(colors["axis"])
        painter.drawText(QRectF(area.right() + 3, oy - 9, 37, 18), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, right_name)
        painter.drawText(QRectF(area.left() - 40, oy - 9, 37, 18), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, left_name)
        painter.drawText(QRectF(ox - 60, area.top() - 19, 120, 16), Qt.AlignmentFlag.AlignCenter, top_name)
        painter.drawText(QRectF(ox - 60, area.bottom() + 2, 120, 16), Qt.AlignmentFlag.AlignCenter, bottom_name)

        painter.save()
        painter.setClipRect(area.adjusted(-6, -6, 6, 6))
        horizontal = [self.to_screen(*p.horizontal, view) for p in self.points]
        vertical = [self.to_screen(*p.vertical, view) for p in self.points]
        accent, second = colors["accent"], colors["second"]
        for spots, color in ((horizontal, accent), (vertical, second)):
            if len(spots) > 1:
                line = QColor(color)
                line.setAlpha(170)
                painter.setPen(QPen(line, 1.3))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawPath(self.path_through(spots))
        highlighted = []
        for point, h_spot, v_spot in zip(self.points, horizontal, vertical):
            self.draw_marker(painter, v_spot, second, filled=False, colors=colors)
            self.draw_marker(painter, h_spot, accent, filled=True, colors=colors)
            self.add_target(h_spot, point.key, point.tooltip)
            self.add_target(v_spot, point.key, point.tooltip)
            if point.key == self.highlight:
                highlighted += [h_spot, v_spot]
        if self.show_labels:
            painter.setFont(self.number_font(7.5))
            painter.setPen(colors["axis"])
            for spot, label in self.spaced_labels(horizontal, [p.label for p in self.points], 22.0):
                painter.drawText(QPointF(spot.x() + 6, spot.y() - 5), label)
        for spot in highlighted:
            self.draw_highlight(painter, spot, colors)
        painter.restore()
        painter.setFont(self.label_font(7.5))
        painter.setPen(colors["muted"])
        legend = f"● horizontal  ○ vertical   ticks {_fmt(step)} {self.unit}"
        painter.drawText(QRectF(2, self.height() - 14, self.width() - 4, 14), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, legend)

    def export_rows(self) -> list[dict[str, Any]]:
        return [
            {**p.row, "x": p.horizontal[0], "y horizontal": p.horizontal[1], "y vertical": p.vertical[1]}
            for p in self.points
        ]


class DecayPlot(_PlotBase):
    """M/M0 (or moment) against treatment, points joined in step order; linear or log."""

    CROSSHAIR = True
    mode_changed = Signal(bool)  # True: M/M0

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent=parent)
        self.setAccessibleName("Decay")
        self.points: list[DecayPoint] = []
        self.x_label = "Treatment"
        self.normalized = True
        self.log_scale = False
        self.unit = "a.u."
        self.categorical: list[str] = []

    def set_points(self, points: list[DecayPoint], x_label: str, *, unit: str = "a.u.", categorical: list[str] | None = None) -> None:
        if x_label != self.x_label:
            self._view = None
        self.points, self.x_label, self.unit = list(points), x_label, unit
        self.categorical = list(categorical or [])
        self.update()

    def set_normalized(self, normalized: bool) -> None:
        if normalized != self.normalized:
            self.normalized = normalized
            self._view = None
            self.update()
            self.mode_changed.emit(normalized)

    def set_log_scale(self, log_scale: bool) -> None:
        if log_scale != self.log_scale:
            self.log_scale = log_scale
            self._view = None
            self.update()

    def values(self) -> list[float | None]:
        values = [p.normalized if self.normalized else p.moment for p in self.points]
        if self.log_scale:
            return [log10(v) if v is not None and v > 0 else None for v in values]
        return values

    def has_data(self) -> bool:
        return any(value is not None for value in self.values())

    def y_name(self) -> str:
        return "M/M0" if self.normalized else f"M ({self.unit})"

    def plot_area(self) -> QRectF:
        return QRectF(self.rect()).adjusted(50, 34, -14, -38)

    def data_bounds(self) -> Viewport | None:
        values = self.values()
        pairs = [(p.x, v) for p, v in zip(self.points, values) if v is not None]
        if not pairs:
            return None
        xs = [x for x, _ in pairs]
        ys = [v for _, v in pairs]
        low_x, high_x = min(xs), max(xs)
        if high_x == low_x:
            low_x, high_x = low_x - 1, high_x + 1
        pad = (high_x - low_x) * 0.05
        if self.log_scale:
            low, high = min(ys), max(ys)
            return Viewport(low_x - pad, high_x + pad, low - 0.15, max(high, low + 0.3) + 0.15)
        top = max(ys)
        high_y = max(1.12, top * 1.1) if self.normalized else max(top * 1.12, 1e-12)
        return Viewport(low_x - pad, high_x + pad, 0.0, high_y)

    def readout(self, x: float, y: float) -> str:
        value = 10 ** y if self.log_scale else y
        name = "Step" if self.categorical else self.x_label.split(" (")[0]
        return f"{name} {_fmt(x)}   {self.y_name().split(' (')[0]} {_fmt(value)}"

    def _y_ticks(self, view: Viewport) -> list[tuple[float, str]]:
        if not self.log_scale:
            return [(t, _fmt(t)) for t in _ticks(view.y0, view.y1, 4)]
        ticks = []
        for exponent in range(floor(view.y0), ceil(view.y1) + 1):
            for factor in ((1,) if view.height > 2.5 else (1, 2, 5)):
                value = exponent + log10(factor)
                if view.y0 <= value <= view.y1:
                    ticks.append((value, _fmt(10 ** value)))
        return ticks

    def paint_plot(self, painter: QPainter, colors: dict[str, QColor], view: Viewport) -> None:
        area = self.plot_area()
        values = self.values()
        painter.setFont(self.number_font())
        for value, text in self._y_ticks(view):
            y = self.to_screen(0, value, view).y()
            painter.setPen(QPen(colors["grid"], 1))
            painter.drawLine(QPointF(area.left(), y), QPointF(area.right(), y))
            painter.setPen(colors["axis"])
            painter.drawText(QRectF(0, y - 8, area.left() - 6, 16), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, text)
        painter.setPen(QPen(colors["axis"], 1.1))
        painter.drawLine(area.bottomLeft(), area.bottomRight())
        painter.drawLine(area.bottomLeft(), area.topLeft())
        if self.categorical:
            x_ticks = [(p.x, label) for p, label in zip(self.points, self.categorical) if view.x0 <= p.x <= view.x1]
            every = max(1, ceil(len(x_ticks) / max(1, int(area.width() // 46))))
            x_ticks = [tick for index, tick in enumerate(x_ticks) if index % every == 0]
        else:
            x_ticks = [(t, _fmt(t)) for t in _ticks(view.x0, view.x1, max(2, int(area.width() // 70)))]
        for value, text in x_ticks:
            x = self.to_screen(value, 0, view).x()
            painter.setPen(QPen(colors["axis"], 1))
            painter.drawLine(QPointF(x, area.bottom()), QPointF(x, area.bottom() + 4))
            painter.drawText(QRectF(x - 30, area.bottom() + 5, 60, 14), Qt.AlignmentFlag.AlignHCenter, text)
        painter.setFont(self.label_font(8))
        painter.setPen(colors["axis"])
        painter.drawText(QRectF(area.left(), self.height() - 17, area.width(), 15), Qt.AlignmentFlag.AlignCenter, self.x_label)
        y_label = self.y_name() + (", log scale" if self.log_scale else "")
        painter.drawText(QRectF(4, area.top() - 18, 200, 14), Qt.AlignmentFlag.AlignLeft, y_label)

        painter.save()
        painter.setClipRect(area.adjusted(-6, -6, 6, 6))
        spots = [(p, self.to_screen(p.x, v, view)) for p, v in zip(self.points, values) if v is not None]
        accent = colors["accent"]
        if len(spots) > 1:
            painter.setPen(QPen(accent, 1.8))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(self.path_through([spot for _, spot in spots]))
        highlighted = None
        for point, spot in spots:
            self.draw_marker(painter, spot, accent, filled=True, colors=colors)
            self.add_target(spot, point.key, point.tooltip)
            if point.key == self.highlight:
                highlighted = spot
        if self.show_labels and not self.categorical:
            painter.setFont(self.number_font(7.5))
            painter.setPen(colors["axis"])
            for spot, label in self.spaced_labels([s for _, s in spots], [p.label for p, _ in spots], 24.0):
                painter.drawText(QPointF(spot.x() + 5, spot.y() - 6), label)
        if highlighted is not None:
            self.draw_highlight(painter, highlighted, colors)
        painter.restore()

    def extra_menu(self, menu: QMenu) -> None:
        menu.addSeparator()
        group = QActionGroup(menu)
        for text, normalized in (("M/M0", True), ("Moment", False)):
            action = QAction(text, menu)
            action.setCheckable(True)
            action.setChecked(self.normalized == normalized)
            action.triggered.connect(lambda _checked=False, n=normalized: self.set_normalized(n))
            group.addAction(action)
            menu.addAction(action)
        log_action = menu.addAction("Log scale")
        log_action.setCheckable(True)
        log_action.setChecked(self.log_scale)
        log_action.toggled.connect(self.set_log_scale)

    def export_rows(self) -> list[dict[str, Any]]:
        rows = []
        for point in self.points:
            y = point.normalized if self.normalized else point.moment
            rows.append({**point.row, "x": point.x, "y": y})
        return rows
