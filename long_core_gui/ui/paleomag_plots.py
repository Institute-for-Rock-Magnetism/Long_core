"""QPainter paleomagnetic plots: equal-area, orthogonal (Zijderveld), decay, downcore.

No plotting dependency: every widget paints itself from plain data and the
active theme palette, so plots follow light and dark mode. Each widget keeps
the screen position of its points for hover tooltips and emits ``hovered``
(the point key, or None) and ``activated`` (the clicked point key).
"""

from __future__ import annotations

from dataclasses import dataclass
from math import ceil, floor, hypot, log10

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen, QTransform
from PySide6.QtWidgets import QSizePolicy, QToolTip, QWidget

from ..services.demag_series import equal_area_xy, schmidt_net
from .theme import active_palette, style_token


@dataclass(frozen=True)
class DirectionPoint:
    """One direction on the equal-area net."""

    key: object
    declination: float
    inclination: float
    label: str = ""  # short text next to the point (unused when empty)
    tooltip: str = ""


@dataclass(frozen=True)
class OrthoPoint:
    """One step of an orthogonal plot: horizontal and vertical projections (y up)."""

    key: object
    horizontal: tuple[float, float]
    vertical: tuple[float, float]
    label: str = ""
    tooltip: str = ""


@dataclass(frozen=True)
class DecayPoint:
    key: object
    x: float
    normalized: float | None
    moment: float
    label: str = ""
    tooltip: str = ""


@dataclass(frozen=True)
class ProfileValue:
    key: object
    position: float
    declination: float | None
    inclination: float | None
    intensity: float
    tooltip: str = ""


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


def _ticks(low: float, high: float, target: int = 5) -> list[float]:
    step = nice_step(high - low, target)
    first = ceil(low / step - 1e-9) * step
    values = []
    value = first
    while value <= high + step * 1e-6:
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

    HIT_RADIUS = 9.0

    def __init__(self, empty_text: str = "No measurements for this sample yet", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setMinimumSize(180, 150)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.empty_text = empty_text
        self.caption = ""
        self.highlight: object = None
        self._targets: list[tuple[QPointF, object, str]] = []
        self._hover_key: object = None

    # -- state
    def set_empty_text(self, text: str) -> None:
        if text != self.empty_text:
            self.empty_text = text
            self.update()

    def set_caption(self, text: str) -> None:
        """Context line painted at the top left (elided to fit)."""
        if text != self.caption:
            self.caption = text
            self.update()

    def paint_caption(self, painter: QPainter, colors: dict[str, QColor]) -> None:
        if not self.caption:
            return
        font = self.label_font(8)
        painter.setFont(font)
        painter.setPen(colors["muted"])
        text = QFontMetricsF(font).elidedText(self.caption, Qt.TextElideMode.ElideRight, self.width() - 8)
        painter.drawText(QRectF(2, 0, self.width() - 4, 15), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)

    @staticmethod
    def spaced_labels(spots: list[QPointF], labels: list[str], minimum: float = 20.0) -> list[tuple[QPointF, str]]:
        """Labels that do not crowd an earlier label (first and last always kept when clear)."""
        placed: list[QPointF] = []
        kept: list[tuple[QPointF, str]] = []
        order = list(range(len(spots)))
        if len(order) > 1:
            order = [0, len(order) - 1] + order[1:-1]
        for index in order:
            spot, label = spots[index], labels[index]
            if not label:
                continue
            if all(hypot(spot.x() - other.x(), spot.y() - other.y()) >= minimum for other in placed):
                placed.append(spot)
                kept.append((spot, label))
        return kept

    def set_highlight(self, key: object) -> None:
        if key != self.highlight:
            self.highlight = key
            self.update()

    def has_data(self) -> bool:  # pragma: no cover - overridden
        return False

    # -- colours and fonts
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
            "third": QColor(pal.plot_trace_y),
            "surface": QColor(*pal.plot_card_bg),
            "solid": QColor(style_token("surface_solid")),
            "ring": QColor(*pal.plot_dot_ring),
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

    def paint_empty(self, painter: QPainter, colors: dict[str, QColor]) -> None:
        painter.setFont(self.label_font(9.5))
        painter.setPen(colors["muted"])
        painter.drawText(
            QRectF(self.rect()).adjusted(16, 16, -16, -16),
            Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, self.empty_text,
        )

    def add_target(self, point: QPointF, key: object, tooltip: str) -> None:
        self._targets.append((point, key, tooltip))

    # -- mouse
    def _hit(self, position: QPointF) -> tuple[object, str] | None:
        best, best_distance = None, self.HIT_RADIUS
        for point, key, tooltip in self._targets:
            distance = hypot(point.x() - position.x(), point.y() - position.y())
            if distance <= best_distance:
                best, best_distance = (key, tooltip), distance
        return best

    def mouseMoveEvent(self, event) -> None:
        hit = self._hit(event.position())
        key = hit[0] if hit else None
        if hit and hit[1]:
            QToolTip.showText(event.globalPosition().toPoint(), hit[1], self)
        elif not hit:
            QToolTip.hideText()
        if key != self._hover_key:
            self._hover_key = key
            self.hovered.emit(key)
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:
        if self._hover_key is not None:
            self._hover_key = None
            self.hovered.emit(None)
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            hit = self._hit(event.position())
            if hit:
                self.activated.emit(hit[0])
        super().mouseReleaseEvent(event)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        colors = self.colors()
        self._targets = []
        self.paint_caption(painter, colors)
        if not self.has_data():
            self.paint_empty(painter, colors)
            return
        self.paint_plot(painter, colors)

    def paint_plot(self, painter: QPainter, colors: dict[str, QColor]) -> None:  # pragma: no cover
        raise NotImplementedError

    # -- markers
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
        painter.setPen(QPen(colors["ink"], 1.6))
        painter.drawEllipse(center, 7.5, 7.5)


class EqualAreaPlot(_PlotBase):
    """Schmidt (Lambert equal-area) net with a 10-degree grid.

    Lower-hemisphere directions are filled, upper-hemisphere open. In path
    mode the points are joined in order and the first one is drawn as a
    square; in scatter mode (one point per position) they are not joined.
    """

    MARGIN = 18.0

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent=parent)
        self.points: list[DirectionPoint] = []
        self.connect = True
        self._net = QPainterPath()
        for line in schmidt_net(10.0):
            self._net.moveTo(line[0][0], -line[0][1])
            for x, y in line[1:]:
                self._net.lineTo(x, -y)

    def set_points(self, points: list[DirectionPoint], *, connect: bool = True) -> None:
        self.points = [p for p in points if p.declination is not None and p.inclination is not None]
        self.connect = connect
        self.update()

    def has_data(self) -> bool:
        return bool(self.points)

    def geometry_for(self) -> tuple[QPointF, float]:
        top, bottom = 14.0, 14.0  # caption above, legend below
        height = self.height() - top - bottom
        radius = max(20.0, min(self.width(), height) / 2.0 - self.MARGIN)
        return QPointF(self.width() / 2.0, top + height / 2.0), radius

    def to_screen(self, declination: float, inclination: float) -> tuple[QPointF, bool]:
        center, radius = self.geometry_for()
        x, y, lower = equal_area_xy(declination, inclination)
        return QPointF(center.x() + x * radius, center.y() - y * radius), lower

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        colors = self.colors()
        self._targets = []
        self.paint_caption(painter, colors)
        self._paint_net(painter, colors)
        if not self.points:
            painter.setFont(self.label_font(9))
            painter.setPen(colors["muted"])
            center, radius = self.geometry_for()
            box = QRectF(center.x() - radius * 0.8, center.y() - 26, radius * 1.6, 52)
            painter.setBrush(colors["solid"])
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(box, 8, 8)
            painter.setPen(colors["muted"])
            painter.drawText(box.adjusted(6, 0, -6, 0), Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, self.empty_text)
            return
        self.paint_plot(painter, colors)

    def _paint_net(self, painter: QPainter, colors: dict[str, QColor]) -> None:
        center, radius = self.geometry_for()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(colors["solid"])
        painter.drawEllipse(center, radius, radius)
        grid = QColor(colors["grid"])
        pen = QPen(grid, 0.8)
        pen.setCosmetic(True)
        painter.save()
        painter.setTransform(QTransform().translate(center.x(), center.y()).scale(radius, radius), True)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(self._net)
        painter.drawLine(QPointF(-1, 0), QPointF(1, 0))
        painter.drawLine(QPointF(0, -1), QPointF(0, 1))
        painter.restore()
        painter.setPen(QPen(colors["axis"], 1.2))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(center, radius, radius)
        # Ticks every 10 degrees on the primitive, longer at the cardinal points.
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

    def paint_plot(self, painter: QPainter, colors: dict[str, QColor]) -> None:
        accent = colors["accent"]
        screen = [self.to_screen(p.declination, p.inclination) for p in self.points]
        if self.connect and len(screen) > 1:
            line = QColor(accent)
            line.setAlpha(150)
            painter.setPen(QPen(line, 1.3))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            path = QPainterPath(screen[0][0])
            for spot, _ in screen[1:]:
                path.lineTo(spot)
            painter.drawPath(path)
        highlighted = None
        for index, (point, (spot, lower)) in enumerate(zip(self.points, screen)):
            first = self.connect and index == 0
            self.draw_marker(painter, spot, accent, filled=lower, colors=colors, size=4.3 if first else 3.6, square=first)
            self.add_target(spot, point.key, point.tooltip)
            if point.key == self.highlight:
                highlighted = spot
        if self.connect and self.points:
            painter.setFont(self.number_font(7.5))
            painter.setPen(colors["axis"])
            spots = [spot for spot, _ in screen]
            for spot, label in self.spaced_labels(spots, [p.label for p in self.points]):
                painter.drawText(QPointF(spot.x() + 6, spot.y() - 5), label)
        if highlighted is not None:
            self.draw_highlight(painter, highlighted, colors)
        painter.setFont(self.label_font(7.5))
        painter.setPen(colors["muted"])
        painter.drawText(
            QRectF(2, self.height() - 14, self.width() - 4, 14), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            "● lower  ○ upper hemisphere" + ("  ■ first" if self.connect else ""),
        )


class ZijderveldPlot(_PlotBase):
    """Orthogonal projection with equal axes through the origin.

    Horizontal projection filled, vertical projection open (North to the
    right; E and Down point down the page).
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent=parent)
        self.points: list[OrthoPoint] = []
        self.axes = ("N", "S", "W, Up", "E, Down")
        self.unit = "a.u."

    def set_points(self, points: list[OrthoPoint], axes: tuple[str, str, str, str], unit: str = "a.u.") -> None:
        self.points, self.axes, self.unit = list(points), axes, unit
        self.update()

    def has_data(self) -> bool:
        return bool(self.points)

    def paint_plot(self, painter: QPainter, colors: dict[str, QColor]) -> None:
        xs = [0.0] + [v for p in self.points for v in (p.horizontal[0], p.vertical[0])]
        ys = [0.0] + [v for p in self.points for v in (p.horizontal[1], p.vertical[1])]
        low_x, high_x, low_y, high_y = min(xs), max(xs), min(ys), max(ys)
        span = max(high_x - low_x, high_y - low_y, 1e-12)
        pad = span * 0.06
        low_x, high_x, low_y, high_y = low_x - pad, high_x + pad, low_y - pad, high_y + pad
        area = QRectF(self.rect()).adjusted(34, 34, -34, -34)
        scale = min(area.width() / (high_x - low_x), area.height() / (high_y - low_y))
        cx = area.center().x() - (low_x + high_x) / 2 * scale
        cy = area.center().y() + (low_y + high_y) / 2 * scale

        def to_screen(point: tuple[float, float]) -> QPointF:
            return QPointF(cx + point[0] * scale, cy - point[1] * scale)

        left, right = cx + low_x * scale, cx + high_x * scale
        top, bottom = cy - high_y * scale, cy - low_y * scale
        painter.setPen(QPen(colors["axis"], 1.1))
        painter.drawLine(QPointF(left, cy), QPointF(right, cy))
        painter.drawLine(QPointF(cx, top), QPointF(cx, bottom))
        step = nice_step(span, 5)
        painter.setPen(QPen(colors["axis"], 1))
        for tick in _ticks(low_x, high_x, max(2, round((high_x - low_x) / step))):
            if tick:
                x = cx + tick * scale
                painter.drawLine(QPointF(x, cy - 3), QPointF(x, cy + 3))
        for tick in _ticks(low_y, high_y, max(2, round((high_y - low_y) / step))):
            if tick:
                y = cy - tick * scale
                painter.drawLine(QPointF(cx - 3, y), QPointF(cx + 3, y))
        right_name, left_name, top_name, bottom_name = self.axes
        painter.setFont(self.label_font(8, bold=True))
        painter.setPen(colors["axis"])
        painter.drawText(QRectF(right + 3, cy - 9, 34, 18), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, right_name)
        painter.drawText(QRectF(left - 37, cy - 9, 34, 18), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, left_name)
        painter.drawText(QRectF(cx - 60, top - 19, 120, 16), Qt.AlignmentFlag.AlignCenter, top_name)
        painter.drawText(QRectF(cx - 60, bottom + 2, 120, 16), Qt.AlignmentFlag.AlignCenter, bottom_name)

        horizontal = [to_screen(p.horizontal) for p in self.points]
        vertical = [to_screen(p.vertical) for p in self.points]
        accent, second = colors["accent"], colors["second"]
        for spots, color in ((horizontal, accent), (vertical, second)):
            if len(spots) > 1:
                path = QPainterPath(spots[0])
                for spot in spots[1:]:
                    path.lineTo(spot)
                line = QColor(color)
                line.setAlpha(170)
                painter.setPen(QPen(line, 1.3))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawPath(path)
        highlighted = []
        for point, h_spot, v_spot in zip(self.points, horizontal, vertical):
            self.draw_marker(painter, v_spot, second, filled=False, colors=colors)
            self.draw_marker(painter, h_spot, accent, filled=True, colors=colors)
            self.add_target(h_spot, point.key, point.tooltip)
            self.add_target(v_spot, point.key, point.tooltip)
            if point.key == self.highlight:
                highlighted += [h_spot, v_spot]
        painter.setFont(self.number_font(7.5))
        painter.setPen(colors["axis"])
        for spot, label in self.spaced_labels(horizontal, [p.label for p in self.points], 22.0):
            painter.drawText(QPointF(spot.x() + 6, spot.y() - 5), label)
        for spot in highlighted:
            self.draw_highlight(painter, spot, colors)
        painter.setFont(self.label_font(7.5))
        painter.setPen(colors["muted"])
        legend = f"● horizontal  ○ vertical   ticks {_fmt(step)} {self.unit}"
        painter.drawText(QRectF(2, self.height() - 14, self.width() - 4, 14), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, legend)


class DecayPlot(_PlotBase):
    """M/M0 (or moment) against treatment, points joined in step order."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent=parent)
        self.points: list[DecayPoint] = []
        self.x_label = "Treatment"
        self.normalized = True
        self.unit = "a.u."
        self.categorical: list[str] = []

    def set_points(self, points: list[DecayPoint], x_label: str, *, unit: str = "a.u.", categorical: list[str] | None = None) -> None:
        self.points, self.x_label, self.unit = list(points), x_label, unit
        self.categorical = list(categorical or [])
        self.update()

    def set_normalized(self, normalized: bool) -> None:
        if normalized != self.normalized:
            self.normalized = normalized
            self.update()

    def values(self) -> list[float | None]:
        return [p.normalized if self.normalized else p.moment for p in self.points]

    def has_data(self) -> bool:
        return any(value is not None for value in self.values())

    def paint_plot(self, painter: QPainter, colors: dict[str, QColor]) -> None:
        values = self.values()
        top = max(v for v in values if v is not None)
        high_y = max(1.05, top * 1.06) if self.normalized else max(top * 1.08, 1e-12)
        xs = [p.x for p in self.points]
        low_x, high_x = min(xs), max(xs)
        if high_x == low_x:
            low_x, high_x = low_x - 1, high_x + 1
        pad = (high_x - low_x) * 0.04
        low_x, high_x = low_x - pad, high_x + pad
        metrics = QFontMetricsF(self.number_font())
        y_ticks = _ticks(0.0, high_y, 4)
        left_margin = 10 + max(metrics.horizontalAdvance(_fmt(t)) for t in y_ticks)
        area = QRectF(self.rect()).adjusted(left_margin + 6, 34, -14, -38)

        def to_screen(x: float, y: float) -> QPointF:
            return QPointF(
                area.left() + (x - low_x) / (high_x - low_x) * area.width(),
                area.bottom() - y / high_y * area.height(),
            )

        painter.setFont(self.number_font())
        for tick in y_ticks:
            y = area.bottom() - tick / high_y * area.height()
            painter.setPen(QPen(colors["grid"], 1))
            painter.drawLine(QPointF(area.left(), y), QPointF(area.right(), y))
            painter.setPen(colors["axis"])
            painter.drawText(QRectF(0, y - 8, left_margin, 16), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, _fmt(tick))
        painter.setPen(QPen(colors["axis"], 1.1))
        painter.drawLine(area.bottomLeft(), area.bottomRight())
        painter.drawLine(area.bottomLeft(), area.topLeft())
        if self.categorical:
            x_ticks = [(p.x, label) for p, label in zip(self.points, self.categorical)]
            every = max(1, ceil(len(x_ticks) / max(1, int(area.width() // 46))))
            x_ticks = [tick for index, tick in enumerate(x_ticks) if index % every == 0]
        else:
            x_ticks = [(t, _fmt(t)) for t in _ticks(low_x, high_x, max(2, int(area.width() // 70)))]
        for value, text in x_ticks:
            x = to_screen(value, 0).x()
            painter.setPen(QPen(colors["axis"], 1))
            painter.drawLine(QPointF(x, area.bottom()), QPointF(x, area.bottom() + 4))
            painter.drawText(QRectF(x - 30, area.bottom() + 5, 60, 14), Qt.AlignmentFlag.AlignHCenter, text)
        painter.setFont(self.label_font(8))
        painter.setPen(colors["axis"])
        painter.drawText(QRectF(area.left(), self.height() - 17, area.width(), 15), Qt.AlignmentFlag.AlignCenter, self.x_label)
        y_label = "M/M0" if self.normalized else f"M ({self.unit})"
        painter.drawText(QRectF(area.left() - left_margin, area.top() - 20, 160, 14), Qt.AlignmentFlag.AlignLeft, y_label)

        spots = [(p, to_screen(p.x, v)) for p, v in zip(self.points, values) if v is not None]
        accent = colors["accent"]
        if len(spots) > 1:
            path = QPainterPath(spots[0][1])
            for _, spot in spots[1:]:
                path.lineTo(spot)
            painter.setPen(QPen(accent, 1.8))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(path)
        highlighted = None
        for point, spot in spots:
            self.draw_marker(painter, spot, accent, filled=True, colors=colors)
            self.add_target(spot, point.key, point.tooltip)
            if point.key == self.highlight:
                highlighted = spot
        if highlighted is not None:
            self.draw_highlight(painter, highlighted, colors)


class DowncorePlot(_PlotBase):
    """Declination, inclination and intensity against position, stacked strips."""

    STRIPS = (("Dec (°)", "declination"), ("Inc (°)", "inclination"), ("M", "intensity"))

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent=parent)
        self.values: list[ProfileValue] = []
        self.position_label = "Position (mm)"
        self.unit = "a.u."

    def set_values(self, values: list[ProfileValue], position_label: str = "Position (mm)", unit: str = "a.u.") -> None:
        self.values = sorted(values, key=lambda v: v.position)
        self.position_label, self.unit = position_label, unit
        self.update()

    def has_data(self) -> bool:
        return bool(self.values)

    def paint_plot(self, painter: QPainter, colors: dict[str, QColor]) -> None:
        positions = [v.position for v in self.values]
        low_x, high_x = min(positions), max(positions)
        if high_x == low_x:
            low_x, high_x = low_x - 10, high_x + 10
        pad = (high_x - low_x) * 0.03
        low_x, high_x = low_x - pad, high_x + pad
        left_margin = 58.0
        area = QRectF(self.rect()).adjusted(left_margin, 20, -12, -36)
        gap = 8.0
        strip_height = (area.height() - gap * 2) / 3
        strip_colors = (colors["third"], colors["accent"], colors["ink"])
        x_of = lambda value: area.left() + (value - low_x) / (high_x - low_x) * area.width()  # noqa: E731
        highlighted = []
        for index, ((title, name), color) in enumerate(zip(self.STRIPS, strip_colors)):
            strip = QRectF(area.left(), area.top() + index * (strip_height + gap), area.width(), strip_height)
            data = [(v, getattr(v, name)) for v in self.values if getattr(v, name) is not None]
            if name == "declination":
                low, high, ticks = 0.0, 360.0, [0.0, 180.0, 360.0] if strip_height < 60 else [0.0, 90.0, 180.0, 270.0, 360.0]
            elif name == "inclination":
                low, high, ticks = -90.0, 90.0, [-90.0, 0.0, 90.0] if strip_height < 60 else [-90.0, -45.0, 0.0, 45.0, 90.0]
            else:
                top = max((value for _, value in data), default=1.0) or 1.0
                low, high = 0.0, top * 1.1
                ticks = _ticks(low, high, 2 if strip_height < 60 else 3)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(colors["solid"])
            painter.drawRect(strip)
            painter.setFont(self.number_font(7))
            for tick in ticks:
                y = strip.bottom() - (tick - low) / (high - low) * strip.height()
                painter.setPen(QPen(colors["grid"], 1))
                painter.drawLine(QPointF(strip.left(), y), QPointF(strip.right(), y))
                painter.setPen(colors["axis"])
                painter.drawText(QRectF(strip.left() - 30, y - 7, 27, 14), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, _fmt(tick))
            painter.setPen(QPen(colors["axis"], 1))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(strip)
            painter.save()
            painter.translate(strip.left() - 46, strip.center().y())
            painter.rotate(-90)
            painter.setFont(self.label_font(8, bold=True))
            painter.setPen(color)
            label = title if name != "intensity" else f"M ({self.unit})"
            painter.drawText(QRectF(-strip.height() / 2, -8, strip.height(), 16), Qt.AlignmentFlag.AlignCenter, label)
            painter.restore()
            spots = [(v, QPointF(x_of(v.position), strip.bottom() - (value - low) / (high - low) * strip.height())) for v, value in data]
            if len(spots) > 1 and name != "declination":
                path = QPainterPath(spots[0][1])
                for _, spot in spots[1:]:
                    path.lineTo(spot)
                line = QColor(color)
                line.setAlpha(170)
                painter.setPen(QPen(line, 1.4))
                painter.drawPath(path)
            for value, spot in spots:
                self.draw_marker(painter, spot, color, filled=True, colors=colors, size=2.8)
                self.add_target(spot, value.key, value.tooltip)
                if value.key == self.highlight:
                    highlighted.append(spot)
        painter.setFont(self.number_font(7.5))
        painter.setPen(colors["axis"])
        for tick in _ticks(low_x, high_x, max(2, int(area.width() // 80))):
            x = x_of(tick)
            painter.drawLine(QPointF(x, area.bottom()), QPointF(x, area.bottom() + 4))
            painter.drawText(QRectF(x - 30, area.bottom() + 5, 60, 14), Qt.AlignmentFlag.AlignHCenter, _fmt(tick))
        painter.setFont(self.label_font(8))
        painter.drawText(QRectF(area.left(), self.height() - 17, area.width(), 15), Qt.AlignmentFlag.AlignCenter, self.position_label)
        for spot in highlighted:
            self.draw_highlight(painter, spot, colors)
