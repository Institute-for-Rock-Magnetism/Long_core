"""Dependency-free Qt plotting for the four recovered LabVIEW plot families."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

from .theme import active_palette


class MeasurementPlots(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.records: list[dict[str, object]] = []
        self.setMinimumHeight(340)

    def set_records(self, records: list[dict[str, object]]) -> None:
        self.records = [r for r in records if r.get("daq_type") == "Sample"][-400:]
        self.update()

    def paintEvent(self, event) -> None:
        pal = active_palette()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        margin, gap = 10.0, 10.0
        row_height = max(48.0, (self.height() - margin * 2 - gap * 3) / 4.0)
        plots = [
            ("Raw moment (a.u.)", ("x", "y", "z"), (pal.plot_trace_x, pal.plot_trace_y, pal.plot_trace_z), "a.u."),
            ("Intensity (a.u.)", ("intensity",), (pal.plot_trace_intensity,), "a.u."),
            ("Inclination (°)", ("inclination",), (pal.plot_trace_x,), "°"),
            ("Declination (°)", ("declination",), (pal.plot_trace_y,), "°"),
        ]
        title_font = QFont("Segoe UI", 9, QFont.Weight.DemiBold)
        title_metrics = QFontMetricsF(title_font)
        card_bg = QColor(*pal.plot_card_bg)
        card_border = QColor(pal.plot_card_border)
        grid_color = QColor(pal.plot_grid)
        title_color = QColor(pal.plot_title)
        axis_color = QColor(pal.plot_axis)
        empty_color = QColor(pal.plot_empty)
        dot_ring = QColor(*pal.plot_dot_ring)

        for row, (title, keys, colors, unit) in enumerate(plots):
            area = QRectF(margin, margin + row * (row_height + gap), self.width() - 2 * margin, row_height)
            painter.setPen(QPen(card_border, 1))
            painter.setBrush(card_bg)
            painter.drawRoundedRect(area, 13, 13)
            painter.setFont(title_font)
            painter.setPen(title_color)
            painter.drawText(area.adjusted(14, 8, -14, 0), Qt.AlignmentFlag.AlignTop, title)
            graph = area.adjusted(14, 28, -14, -10)
            for division in range(1, 4):
                y = graph.top() + graph.height() * division / 4
                painter.setPen(QPen(grid_color, 1, Qt.PenStyle.DotLine))
                painter.drawLine(graph.left(), y, graph.right(), y)
            if not self.records:
                if row:
                    continue  # one empty-state message is enough
                painter.setFont(QFont("Segoe UI", 9.5))
                painter.setPen(empty_color)
                painter.drawText(
                    graph,
                    Qt.AlignmentFlag.AlignCenter,
                    "No sample readings yet. Run a simulation to plot measurements.",
                )
                continue

            values_by_key = {
                key: [float(record[key]) for record in self.records if record.get(key) is not None]
                for key in keys
            }
            combined = [value for values in values_by_key.values() for value in values]
            if not combined:
                continue
            low, high = min(combined), max(combined)
            if low == high:
                low, high = low - 1.0, high + 1.0
            padding = max((high - low) * 0.08, 1e-9)
            low -= padding
            high += padding

            painter.setFont(QFont("Consolas", 8))
            painter.setPen(axis_color)
            range_text = f"{low:.3g} to {high:.3g} {unit}"
            painter.drawText(
                area.adjusted(0, 8, -14, 0),
                Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignRight,
                range_text,
            )

            legend_x = area.left() + 14 + title_metrics.horizontalAdvance(title) + 18
            for key, color in zip(keys if len(keys) > 1 else (), colors):
                painter.setBrush(QColor(color))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawEllipse(QPointF(legend_x, area.top() + 14), 3, 3)
                painter.setFont(QFont("Segoe UI", 8, QFont.Weight.DemiBold))
                painter.setPen(axis_color)
                painter.drawText(QRectF(legend_x + 7, area.top() + 6, 30, 16), Qt.AlignmentFlag.AlignVCenter, key.upper())
                legend_x += 40

            for key, color in zip(keys, colors):
                values = values_by_key[key]
                if not values:
                    continue
                path = QPainterPath()
                for index, value in enumerate(values):
                    x = graph.left() + graph.width() * index / max(1, len(values) - 1)
                    y = graph.bottom() - graph.height() * (value - low) / (high - low)
                    path.moveTo(QPointF(x, y)) if index == 0 else path.lineTo(QPointF(x, y))
                painter.setPen(QPen(QColor(color), 2.1))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawPath(path)
                last_x = graph.left() + graph.width() * (len(values) - 1) / max(1, len(values) - 1)
                last_y = graph.bottom() - graph.height() * (values[-1] - low) / (high - low)
                painter.setPen(QPen(dot_ring, 1.5))
                painter.setBrush(QColor(color))
                painter.drawEllipse(QPointF(last_x, last_y), 3.4, 3.4)
