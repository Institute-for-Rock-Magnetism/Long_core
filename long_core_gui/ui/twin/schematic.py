"""QPainter schematic of the 2G U-channel long-core track and instruments."""

from __future__ import annotations

from dataclasses import replace
import time
from typing import Callable

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetricsF,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
    QRadialGradient,
)
from PySide6.QtWidgets import QSizePolicy, QToolTip, QWidget

from ...domain.twin import (
    CoilState,
    InstrumentState,
    Provenance,
    Station,
    StationKind,
    TrackGeometry,
    TrackReadout,
    track_readout,
)
from ...services.twin_feed import InstrumentStateStore
from ..theme import ThemePalette, active_palette, style_token
from ..tray import TrayTargetChoice
from .formatting import (
    display_status,
    format_cm,
    format_coil_amplitude,
    nearest_visible_station,
    station_label,
    visible_stations,
)

# Instruments fitted on this track: the AF coil (with the ARM bias winding)
# and the SQUID. MS and IRM stations are hidden by ``visible_stations``.
_INSTRUMENT_KINDS = {
    StationKind.AF_COIL,
    StationKind.SQUID,
}
_AF_PHASES = ("Ramp Up", "Tracking", "Ramp Down", "Zero")
_AF_PHASE_LABELS = ("Ramp up", "Tracking", "Ramp down", "Zero")
_AF_PHASE_SHORT = ("Up", "Track", "Down", "Zero")
_AF_ACTIVE = {"Ramp Up", "Tracking", "Ramp Down"}
_ARM_ACTIVE = {"Axial ON", "Trans. ON"}


def _on_fill(pal: ThemePalette) -> QColor:
    """Text colour for labels drawn on a solid accent, orange or danger fill."""
    return QColor("#FFFFFF") if pal.mode == "light" else QColor(pal.canvas_bg)


def _tint(color: str, alpha: int) -> QColor:
    tinted = QColor(color)
    tinted.setAlpha(alpha)
    return tinted


class TrackSchematic(QWidget):
    """Scaled schematic of the 2G track, tray, cups, switches, and coils.

    It only draws. In interactive mode (``set_interactive(True)``) a click on
    the home switch, a cup or a station selects it as a target and emits
    ``target_selected``; it never moves anything. The page that embeds it owns
    the explicit Move button.
    """

    target_selected = Signal(object)

    def __init__(
        self,
        store: InstrumentStateStore,
        now_provider: Callable[[], float] = time.monotonic,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._store = store
        self._now_provider = now_provider
        self._last_readout: TrackReadout | None = None
        self._last_rail_rect: QRectF | None = None
        self._last_target_x: float | None = None
        self._last_target_pill_rect: QRectF | None = None
        self._last_target_label: str = ""
        self._last_station_labels_bottom: float | None = None
        self._interactive = False
        self._selected: TrayTargetChoice | None = None
        self._preview_geometry: TrackGeometry | None = None
        self._hit_regions: list[tuple[QRectF, TrayTargetChoice, str]] = []
        self._last_cup_rects: dict[int, QRectF] = {}
        self._planned_contents: dict[int, str] = {}
        self.setMinimumHeight(196)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def set_now_provider(self, provider: Callable[[], float]) -> None:
        self._now_provider = provider
        self.update()

    @property
    def last_readout(self) -> TrackReadout | None:
        return self._last_readout

    @property
    def last_rail_rect(self) -> QRectF | None:
        return self._last_rail_rect

    @property
    def last_target_x(self) -> float | None:
        return self._last_target_x

    @property
    def last_target_pill_rect(self) -> QRectF | None:
        return self._last_target_pill_rect

    @property
    def last_target_label(self) -> str:
        return self._last_target_label

    @property
    def last_station_labels_bottom(self) -> float | None:
        return self._last_station_labels_bottom

    @property
    def last_cup_rects(self) -> dict[int, QRectF]:
        """Cup number -> drawn rectangle, from the last paint."""
        return dict(self._last_cup_rects)

    @property
    def hit_regions(self) -> list[tuple[QRectF, TrayTargetChoice, str]]:
        """Clickable (rectangle, target, tooltip) regions from the last paint."""
        return list(self._hit_regions)

    # ---------------------------------------------------- target selection

    def set_interactive(self, interactive: bool) -> None:
        self._interactive = bool(interactive)
        self.setMouseTracking(self._interactive)
        if not self._interactive:
            self.unsetCursor()
        self.update()

    @property
    def interactive(self) -> bool:
        return self._interactive

    @property
    def selected_target(self) -> TrayTargetChoice | None:
        return self._selected

    def set_selected_target(self, target: TrayTargetChoice | None) -> None:
        if target != self._selected:
            self._selected = target
            self.update()

    def set_planned_contents(self, contents: dict[int, str]) -> None:
        """Cup -> sample planned for the next run, drawn while no run reports tray contents."""
        contents = dict(contents)
        if contents != self._planned_contents:
            self._planned_contents = contents
            self.update()

    def set_preview_geometry(self, geometry: TrackGeometry | None) -> None:
        """Draw with unsaved holder settings (``None`` returns to the store's geometry)."""
        self._preview_geometry = geometry
        self.update()

    def target_at(self, point: QPointF) -> TrayTargetChoice | None:
        # Cups sit on top of the rail and stations: they win ties.
        for rect, target, _tip in self._hit_regions:
            if rect.contains(point):
                return target
        return None

    def _tooltip_at(self, point: QPointF) -> str:
        for rect, _target, tip in self._hit_regions:
            if rect.contains(point):
                return tip
        return ""

    def mousePressEvent(self, event) -> None:
        if self._interactive and event.button() == Qt.MouseButton.LeftButton:
            target = self.target_at(event.position())
            if target is not None:
                self.set_selected_target(target)
                self.target_selected.emit(target)
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._interactive:
            if self.target_at(event.position()) is not None:
                self.setCursor(Qt.CursorShape.PointingHandCursor)
            else:
                self.unsetCursor()
        super().mouseMoveEvent(event)

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.ToolTip:
            tip = self._tooltip_at(QPointF(event.pos()))
            if tip:
                QToolTip.showText(event.globalPos(), tip, self)
            else:
                QToolTip.hideText()
                event.ignore()
            return True
        return super().event(event)

    def paintEvent(self, event) -> None:
        now = self._now_provider()
        snap = self._store.snapshot(now)
        if self._preview_geometry is not None:
            snap = replace(snap, geometry=self._preview_geometry)
        readout = track_readout(snap.track, snap.geometry, now)
        pal = active_palette()
        self._hit_regions = []
        self._last_cup_rects = {}
        self._last_readout = readout
        self._last_target_x = None
        self._last_target_pill_rect = None
        self._last_target_label = ""
        self._last_station_labels_bottom = None
        ghost_readout = None
        if snap.track.provenance is Provenance.LIVE and snap.simulated_track.last is not None:
            ghost_readout = track_readout(snap.simulated_track, snap.geometry, now)

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        w = float(self.width())
        h = float(self.height())
        if w < 120 or h < 120:
            return

        geometry = snap.geometry
        compact = h < 275 or w < 860

        pad_x = 34.0 if compact else 44.0
        rail_left = pad_x
        rail_right = w - pad_x
        rail_w = max(80.0, rail_right - rail_left)

        def cm_to_x(cm: float) -> float:
            return rail_left + (cm / geometry.track_length_cm) * rail_w

        # Adaptive vertical layout so station labels stay inside widget bounds at 1080x700 and 1440x900.
        if compact:
            top_bar_y = 5.0
            top_bar_h = 18.0
            callout_gap = 2.0
            callout_h = 18.0
            af_gap = 3.0
            af_strip_h = 15.0
            rail_gap = 19.0
            rail_h = 22.0
            ruler_gap = 4.0
            row1_off = 18.0
            row2_off = 13.0
            label_h = 13.0
            bottom_pad = 4.0
        else:
            top_bar_y = 8.0
            top_bar_h = 20.0
            callout_gap = 4.0
            callout_h = 20.0
            af_gap = 5.0
            af_strip_h = 17.0
            rail_gap = 26.0
            rail_h = 30.0
            ruler_gap = 5.0
            row1_off = 21.0
            row2_off = 15.0
            label_h = 14.0
            bottom_pad = 6.0
        fixed_total = (
            top_bar_y + top_bar_h + callout_gap + callout_h + 2.0 + af_gap + af_strip_h + rail_gap
            + rail_h + ruler_gap + row1_off + row2_off + label_h + bottom_pad
        )
        if compact:
            inst_h = max(28.0, min(56.0, h - fixed_total))
        else:
            inst_h = max(36.0, min(92.0, (h - fixed_total) * 0.6))
        # Centre the drawing below the banner when the panel is taller than it needs.
        spare = max(0.0, h - fixed_total - inst_h)
        callout_y = top_bar_y + top_bar_h + callout_gap + spare * 0.5
        inst_top = callout_y + callout_h + 2.0

        af_strip_y = inst_top + inst_h + af_gap
        rail_y = af_strip_y + af_strip_h + rail_gap
        ruler_y = rail_y + rail_h + ruler_gap
        station_row1_y = ruler_y + row1_off
        station_row2_y = station_row1_y + row2_off
        self._last_station_labels_bottom = station_row2_y + label_h

        all_stations_uncal = all(not s.calibrated for s in visible_stations(geometry))
        bits_unverified = bool(set(geometry.INPUT_BITS) - geometry.calibrated)

        # 1. Top banner & compact legend
        self._draw_top_bar(
            painter,
            QRectF(14.0, top_bar_y, w - 28.0, top_bar_h),
            snap,
            all_stations_uncal,
            compact,
            pal,
        )

        # 2. Vertical dashed guide lines from stations down through the rail
        self._draw_station_guides(
            painter, geometry, cm_to_x, inst_top + inst_h * 0.5, rail_y + rail_h + 2.0, pal
        )

        # 3. Instrument glyphs (AF/ARM coil, SQUID) and their callout pills + AF 4-segment strip
        self._draw_instruments(
            painter,
            snap,
            cm_to_x,
            callout_y,
            callout_h,
            inst_top,
            inst_h,
            af_strip_y,
            af_strip_h,
            rail_y,
            rail_h,
            all_stations_uncal,
            compact,
            pal,
        )

        # 4. Scaled rail (hatched when SIMULATED, solid when LIVE)
        rail_rect = QRectF(rail_left, rail_y, rail_w, rail_h)
        self._last_rail_rect = rail_rect
        self._draw_rail(painter, rail_rect, snap.track.provenance, pal)

        # 5. Limit and Home switches at track ends
        self._draw_switches(painter, snap, rail_rect, cm_to_x, bits_unverified, compact, pal)

        # 6. Simulated ghost tray (only when LIVE primary + simulated track exists)
        if ghost_readout is not None and ghost_readout.position_cm is not None:
            self._draw_ghost_tray(
                painter,
                geometry,
                ghost_readout.position_cm,
                cm_to_x,
                rail_rect,
                label="Simulated",
                color=QColor(pal.gold_ink),
                fill=_tint(pal.gold_border, 85),
                border=QColor(pal.gold_border),
                pal=pal,
            )

        # 7. Secondary target tray ghost or homing indicator
        sample = snap.track.last
        show_target = False
        if sample is not None and sample.moving:
            if sample.event == "home" and sample.target_steps is None:
                self._draw_homing_banner(
                    painter,
                    rail_rect,
                    geometry.home_side,
                    sample.message or "Seeking home switch",
                    pal,
                )
            elif readout.target_cm is not None:
                show_target = True
                orange = QColor(pal.orange)
                self._draw_ghost_tray(
                    painter,
                    geometry,
                    readout.target_cm,
                    cm_to_x,
                    rail_rect,
                    label="",
                    color=orange,
                    fill=QColor(orange.red(), orange.green(), orange.blue(), 28),
                    border=QColor(orange.red(), orange.green(), orange.blue(), 115),
                    pal=pal,
                )

        # 7b. Where the selected target would put the tray (interactive mode only)
        destination = self._destination_cm(geometry)
        if self._interactive and destination is not None and not (sample is not None and sample.moving):
            accent = QColor(style_token("accent"))
            self._draw_ghost_tray(
                painter,
                geometry,
                destination,
                cm_to_x,
                rail_rect,
                label="",
                color=accent,
                fill=QColor(accent.red(), accent.green(), accent.blue(), 22),
                border=QColor(accent.red(), accent.green(), accent.blue(), 150),
                pal=pal,
            )

        # 8. Primary tray, its cups + direction chevrons (position-driven)
        contents = {holder: sample_id for holder, sample_id in snap.tray_contents} or dict(self._planned_contents)
        if readout.position_cm is not None:
            self._draw_tray(
                painter,
                geometry,
                readout.position_cm,
                cm_to_x,
                rail_rect,
                sample_id=snap.queue.sample_id or "",
                provenance=snap.track.provenance,
                pal=pal,
                contents=contents,
                active_holder=snap.active_holder,
                compact=compact,
            )
            if sample is not None and sample.moving and readout.direction:
                self._draw_direction_chevrons(
                    painter, geometry, readout, cm_to_x, rail_rect, pal
                )
        else:
            self._draw_no_position_notice(painter, rail_rect, pal)

        # 8b. SQUID dashed sensing region overlay across rail & tray
        self._draw_squid_sensing_region(
            painter,
            cm_to_x(geometry.station(StationKind.SQUID).position_cm),
            rail_y,
            rail_h,
            snap.squid.provenance is not Provenance.NONE and snap.squid.status == "DAQ On",
            compact,
            pal,
        )

        # 8c. Primary target reference caret & destination pill anchored at target_cm
        if show_target and readout.target_cm is not None:
            self._draw_target_marker(painter, geometry, readout, cm_to_x, rail_rect, compact, pal)

        # 9. Ruler ticks every 10 cm with monospace labels
        self._draw_ruler(painter, geometry, cm_to_x, rail_left, rail_right, ruler_y, compact, pal)

        # 10. Waypoint station markers and staggered station names
        self._draw_station_labels(
            painter,
            geometry,
            cm_to_x,
            rail_y + rail_h,
            station_row1_y,
            station_row2_y,
            label_h,
            w,
            all_stations_uncal,
            compact,
            pal,
        )
        # Cups win over stations and the rail when regions overlap.
        self._hit_regions.sort(key=lambda region: region[1].kind != "holder")

    def _destination_cm(self, geometry: TrackGeometry) -> float | None:
        """Tray-reference position the selected target would move to."""
        target = self._selected
        if target is None:
            return None
        try:
            if target.kind == "home":
                return geometry.reference_cm
            if target.kind == "holder" and target.holder is not None:
                return geometry.reference_for_holder(target.holder, StationKind.SQUID)
            if target.kind == "station" and target.station is not None:
                return geometry.station(target.station).position_cm
        except (ValueError, StopIteration):
            return None
        return None

    def _add_hit(self, rect: QRectF, target: TrayTargetChoice, tip: str) -> None:
        if self._interactive:
            self._hit_regions.append((QRectF(rect), target, tip))

    def _draw_selection_ring(self, painter: QPainter, rect: QRectF, radius: float) -> None:
        accent = QColor(style_token("accent"))
        painter.save()
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(accent, 2.2))
        painter.drawRoundedRect(rect, radius, radius)
        painter.restore()

    def _draw_top_bar(
        self,
        painter: QPainter,
        rect: QRectF,
        snap: InstrumentState,
        all_uncal: bool,
        compact: bool,
        pal: ThemePalette,
    ) -> None:
        font = QFont("Segoe UI", 8 if compact else 8.5, QFont.Weight.DemiBold)
        painter.setFont(font)
        fm = QFontMetricsF(font)

        left_x = rect.left()
        if all_uncal:
            banner_text = "Geometry not calibrated; positions are placeholders"
            bw = fm.horizontalAdvance(banner_text) + 18.0
            banner = QRectF(left_x, rect.top(), bw, rect.height())
            painter.setPen(QPen(QColor(pal.gold_border), 1.0))
            painter.setBrush(QColor(pal.gold_bg))
            painter.drawRoundedRect(banner, 8.0, 8.0)
            painter.setPen(QColor(pal.gold_ink))
            painter.drawText(banner, Qt.AlignmentFlag.AlignCenter, banner_text)
            left_x = banner.right() + 8.0

        # Right-side compact legend
        right_x = rect.right()
        items: list[tuple[str, QColor, bool]] = []
        if snap.track.provenance is Provenance.SIMULATED:
            items.append(("Hatched rail: simulated", QColor(pal.gold_ink), True))
        elif snap.track.provenance is Provenance.LIVE:
            items.append(("Solid rail: live", QColor(pal.teal), False))
        items.append(("Sample", QColor(pal.sample_fill_live), False))
        items.append(("Leader and trailer", QColor(pal.leader_fill), False))

        legend_font = QFont("Segoe UI", 7.5 if compact else 8)
        painter.setFont(legend_font)
        lfm = QFontMetricsF(legend_font)
        for label, swatch, hatched in reversed(items):
            tw = lfm.horizontalAdvance(label)
            box_w = 10.0
            total_w = box_w + 5.0 + tw
            if right_x - total_w < left_x + 8.0:
                break
            x0 = right_x - total_w
            sw_rect = QRectF(x0, rect.center().y() - 4.5, box_w, 9.0)
            painter.setPen(QPen(QColor(pal.rail_border), 0.9))
            if hatched:
                painter.setBrush(QBrush(QColor(pal.gold_border), Qt.BrushStyle.BDiagPattern))
            else:
                painter.setBrush(swatch)
            painter.drawRoundedRect(sw_rect, 2.5, 2.5)
            painter.setPen(QColor(pal.muted))
            painter.drawText(
                QRectF(x0 + box_w + 4.0, rect.top(), tw + 2.0, rect.height()),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                label,
            )
            right_x = x0 - 12.0

    def _draw_station_guides(
        self,
        painter: QPainter,
        geometry: TrackGeometry,
        cm_to_x: Callable[[float], float],
        y_top: float,
        y_bottom: float,
        pal: ThemePalette,
    ) -> None:
        inst_color = QColor(*pal.guide_inst)
        way_color = QColor(*pal.guide_way)
        for station in visible_stations(geometry):
            x = cm_to_x(station.position_cm)
            is_inst = station.kind in _INSTRUMENT_KINDS
            pen_style = Qt.PenStyle.SolidLine if station.calibrated else Qt.PenStyle.DashLine
            painter.setPen(QPen(inst_color if is_inst else way_color, 1.0, pen_style))
            painter.drawLine(QPointF(x, y_top if is_inst else y_bottom - 14.0), QPointF(x, y_bottom))

    def _draw_instruments(
        self,
        painter: QPainter,
        snap: InstrumentState,
        cm_to_x: Callable[[float], float],
        callout_y: float,
        callout_h: float,
        inst_top: float,
        inst_h: float,
        af_strip_y: float,
        af_strip_h: float,
        rail_y: float,
        rail_h: float,
        all_uncal: bool,
        compact: bool,
        pal: ThemePalette,
    ) -> None:
        geometry = snap.geometry
        af_coil = snap.coils.get("AF")
        arm_coil = snap.coils.get("ARM")

        af_station = geometry.station(StationKind.AF_COIL)
        self._draw_af_arm_glyph(
            painter, af_station, cm_to_x(af_station.position_cm),
            callout_y, callout_h, inst_top, inst_h, af_strip_y, af_strip_h,
            af_coil, arm_coil, all_uncal, compact, pal,
        )

        squid_station = geometry.station(StationKind.SQUID)
        self._draw_squid_glyph(
            painter, squid_station, cm_to_x(squid_station.position_cm),
            callout_y, callout_h, inst_top, inst_h, rail_y, rail_h,
            snap, all_uncal, compact, pal,
        )

    def _draw_callout_pill(
        self,
        painter: QPainter,
        cx: float,
        y: float,
        h: float,
        text: str,
        bg: QColor,
        fg: QColor,
        border: QColor | None = None,
        compact: bool = False,
    ) -> None:
        font = QFont("Segoe UI", 7.4 if compact else 8, QFont.Weight.Bold)
        painter.setFont(font)
        fm = QFontMetricsF(font)
        pw = fm.horizontalAdvance(text) + 14.0
        px = max(12.0, min(self.width() - pw - 12.0, cx - pw / 2.0))
        rect = QRectF(px, y, pw, h)
        painter.setPen(QPen(border, 1.0) if border else Qt.PenStyle.NoPen)
        painter.setBrush(bg)
        painter.drawRoundedRect(rect, h / 2.0, h / 2.0)
        painter.setPen(fg)
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)

    def _draw_uncal_microtag(self, painter: QPainter, x: float, y: float, pal: ThemePalette) -> None:
        font = QFont("Segoe UI", 6.8, QFont.Weight.DemiBold)
        painter.setFont(font)
        text = "Not calibrated"
        tw = QFontMetricsF(font).horizontalAdvance(text) + 10.0
        tag = QRectF(x - tw / 2.0, y, tw, 13.0)
        painter.setPen(QPen(QColor(pal.gold_border), 0.8))
        painter.setBrush(QColor(pal.gold_bg))
        painter.drawRoundedRect(tag, 5.0, 5.0)
        painter.setPen(QColor(pal.gold_ink))
        painter.drawText(tag, Qt.AlignmentFlag.AlignCenter, text)

    def _draw_af_arm_glyph(
        self,
        painter: QPainter,
        station: Station,
        cx: float,
        callout_y: float,
        callout_h: float,
        inst_top: float,
        inst_h: float,
        af_strip_y: float,
        af_strip_h: float,
        af: CoilState | None,
        arm: CoilState | None,
        all_uncal: bool,
        compact: bool,
        pal: ThemePalette,
    ) -> None:
        af_status = af.status if af and af.provenance is not Provenance.NONE else ""
        arm_status = arm.status if arm and arm.provenance is not Provenance.NONE else ""
        af_on = af_status in _AF_ACTIVE
        arm_on = arm_status in _ARM_ACTIVE
        orange = QColor(pal.orange)
        teal = QColor(pal.teal)

        bw = 64.0 if compact else 84.0
        rect = QRectF(cx - bw / 2.0, inst_top, bw, inst_h)

        if af_on:
            glow = QRadialGradient(rect.center(), bw * 0.85)
            c0 = QColor(pal.orange_glow)
            c0.setAlpha(140 if af_status == "Tracking" else 95)
            c1 = QColor(pal.orange_glow)
            c1.setAlpha(0)
            glow.setColorAt(0.0, c0)
            glow.setColorAt(1.0, c1)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(glow)
            painter.drawEllipse(rect.center(), bw * 0.85, inst_h * 0.85)

        fill = QColor(pal.af_active_fill) if af_on else QColor(pal.inst_idle_fill)
        border = orange if af_on else QColor(pal.inst_idle_border)
        painter.setPen(QPen(border, 1.8 if af_on else 1.2))
        painter.setBrush(fill)
        painter.drawRoundedRect(rect, 9.0, 9.0)
        af_target = TrayTargetChoice.at_station(StationKind.AF_COIL)
        self._add_hit(rect, af_target, f"AF coil center, {station.position_cm:.1f} cm: click to select")
        if self._interactive and self._selected == af_target:
            self._draw_selection_ring(painter, rect.adjusted(-3.0, -3.0, 3.0, 3.0), 11.0)

        rib_color = orange if af_on else QColor(pal.inst_idle_rib)
        painter.setPen(QPen(rib_color, 1.2))
        for offset in (6.0, 10.0):
            painter.drawLine(QPointF(rect.left() + offset, rect.top() + 5), QPointF(rect.left() + offset, rect.bottom() - 5))
            painter.drawLine(QPointF(rect.right() - offset, rect.top() + 5), QPointF(rect.right() - offset, rect.bottom() - 5))

        arm_rect = rect.adjusted(14.0, 4.0, -14.0, -4.0)
        arm_border = teal if arm_on else QColor(pal.inst_idle_border)
        arm_fill = QColor(teal.red(), teal.green(), teal.blue(), 42) if arm_on else Qt.BrushStyle.NoBrush
        painter.setPen(QPen(arm_border, 1.6 if arm_on else 1.0, Qt.PenStyle.SolidLine if arm_on else Qt.PenStyle.DashLine))
        painter.setBrush(arm_fill)
        painter.drawRoundedRect(arm_rect, 5.0, 5.0)

        painter.setFont(QFont("Segoe UI", 7.6 if compact else 8.5, QFont.Weight.Bold))
        painter.setPen(orange if af_on else QColor(pal.ink))
        painter.drawText(
            QRectF(rect.left(), rect.top() + 2.0, rect.width(), rect.height() * 0.54),
            Qt.AlignmentFlag.AlignCenter,
            "AF coil",
        )
        painter.setFont(QFont("Segoe UI", 6.4 if compact else 7, QFont.Weight.DemiBold))
        painter.setPen(teal if arm_on else QColor(pal.muted))
        painter.drawText(
            QRectF(rect.left(), rect.top() + rect.height() * 0.48, rect.width(), rect.height() * 0.46),
            Qt.AlignmentFlag.AlignCenter,
            "ARM bias",
        )

        parts: list[str] = []
        if af_on or af_status == "Zero":
            amp = format_coil_amplitude(af)
            axis_txt = f" {af.axis}" if af and af.axis else ""
            head = f"AF {display_status(af_status).lower()}{axis_txt}"
            parts.append(f"{head}, {amp}" if amp else head)
        if arm_on:
            amp = format_coil_amplitude(arm)
            head = f"ARM {display_status(arm_status).lower()}"
            parts.append(f"{head}, {amp}" if amp else head)
        if parts:
            bg = orange if af_on else teal
            self._draw_callout_pill(painter, cx, callout_y, callout_h, "; ".join(parts), bg, _on_fill(pal), compact=compact)
        elif not all_uncal and not station.calibrated:
            self._draw_uncal_microtag(painter, cx, callout_y + 3.0, pal)

        labels = _AF_PHASE_SHORT if compact else _AF_PHASE_LABELS
        strip_font = QFont("Segoe UI", 6.8 if compact else 7.2, QFont.Weight.Bold)
        painter.setFont(strip_font)
        sfm = QFontMetricsF(strip_font)
        min_seg = max(sfm.horizontalAdvance(lbl) for lbl in labels) + 12.0
        seg_w = max(36.0 if compact else 56.0, min_seg)
        strip_w = seg_w * 4.0
        sx = max(12.0, min(self.width() - strip_w - 12.0, cx - strip_w / 2.0))
        for idx, (phase, label) in enumerate(zip(_AF_PHASES, labels)):
            seg = QRectF(sx + idx * seg_w, af_strip_y, seg_w - 2.0, af_strip_h)
            is_current = af_status == phase
            if is_current:
                seg_bg = teal if phase == "Zero" else orange
                seg_fg = _on_fill(pal)
                seg_border = seg_bg
            else:
                seg_bg = QColor(pal.af_seg_idle_bg)
                seg_fg = QColor(pal.af_seg_idle_fg)
                seg_border = QColor(pal.af_seg_idle_border)
            painter.setPen(QPen(seg_border, 0.9))
            painter.setBrush(seg_bg)
            painter.drawRoundedRect(seg, 4.0, 4.0)
            painter.setPen(seg_fg)
            painter.drawText(seg, Qt.AlignmentFlag.AlignCenter, label)

    def _draw_squid_glyph(
        self,
        painter: QPainter,
        station: Station,
        cx: float,
        callout_y: float,
        callout_h: float,
        inst_top: float,
        inst_h: float,
        rail_y: float,
        rail_h: float,
        snap: InstrumentState,
        all_uncal: bool,
        compact: bool,
        pal: ThemePalette,
    ) -> None:
        squid = snap.squid
        daq_on = squid.provenance is not Provenance.NONE and squid.status == "DAQ On"
        has_issue = any(
            getattr(squid, ax).locked is False
            or (getattr(squid, ax).flux_jumps or 0) > 0
            for ax in ("x", "y", "z")
        )
        teal = QColor(pal.teal)
        danger = QColor(pal.danger)

        body_w = 54.0 if compact else 70.0
        neck_w = body_w * 0.44
        neck_h = max(6.0, inst_h * 0.20)
        body_rect = QRectF(cx - body_w / 2.0, inst_top + neck_h, body_w, inst_h - neck_h)
        neck_rect = QRectF(cx - neck_w / 2.0, inst_top, neck_w, neck_h + 3.0)

        if daq_on:
            glow = QRadialGradient(body_rect.center(), body_w * 0.9)
            glow.setColorAt(0.0, QColor(teal.red(), teal.green(), teal.blue(), 105))
            glow.setColorAt(1.0, QColor(teal.red(), teal.green(), teal.blue(), 0))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(glow)
            painter.drawEllipse(body_rect.center(), body_w * 0.85, inst_h * 0.8)

        painter.setPen(QPen(teal if daq_on else QColor(pal.inst_idle_border), 1.6 if daq_on else 1.2))
        painter.setBrush(_tint(pal.teal, 46) if daq_on else QColor(pal.squid_idle_fill))
        painter.drawRoundedRect(neck_rect, 3.0, 3.0)
        painter.drawRoundedRect(body_rect, 10.0, 10.0)
        squid_target = TrayTargetChoice.at_station(StationKind.SQUID)
        self._add_hit(body_rect.united(neck_rect), squid_target, f"SQUID, {station.position_cm:.1f} cm: click to select")
        if self._interactive and self._selected == squid_target:
            self._draw_selection_ring(painter, body_rect.united(neck_rect).adjusted(-3.0, -3.0, 3.0, 3.0), 12.0)

        painter.setPen(QPen(teal if daq_on else QColor(pal.inst_idle_rib), 1.0))
        painter.drawLine(
            QPointF(body_rect.left() + 6.0, body_rect.top() + 5.0),
            QPointF(body_rect.right() - 6.0, body_rect.top() + 5.0),
        )

        painter.setFont(QFont("Segoe UI", 7.8 if compact else 8.5, QFont.Weight.Bold))
        painter.setPen(QColor(pal.ink))
        painter.drawText(body_rect.adjusted(0, 3, 0, 0), Qt.AlignmentFlag.AlignCenter, "SQUID")

        if has_issue:
            dot = QPointF(body_rect.right() - 6.0, body_rect.top() + 6.0)
            painter.setPen(QPen(QColor(pal.squid_idle_fill), 1.2))
            painter.setBrush(danger)
            painter.drawEllipse(dot, 4.5, 4.5)

        if daq_on:
            label = "Measuring; check loops" if has_issue else "Measuring"
            bg = danger if has_issue else teal
            self._draw_callout_pill(painter, cx, callout_y, callout_h, label, bg, _on_fill(pal), compact=compact)
        elif has_issue:
            self._draw_callout_pill(
                painter, cx, callout_y, callout_h, "Check SQUID loops",
                QColor(pal.gold_bg), QColor(pal.gold_ink), QColor(pal.gold_border), compact=compact,
            )
        elif not all_uncal and not station.calibrated:
            self._draw_uncal_microtag(painter, cx, callout_y + 3.0, pal)

    def _draw_rail(self, painter: QPainter, rail_rect: QRectF, provenance: Provenance, pal: ThemePalette) -> None:
        painter.save()
        radius = rail_rect.height() / 2.0
        path = QPainterPath()
        path.addRoundedRect(rail_rect, radius, radius)

        if provenance is Provenance.LIVE:
            grad = QLinearGradient(rail_rect.topLeft(), rail_rect.bottomLeft())
            grad.setColorAt(0.0, QColor(pal.rail_live_top))
            grad.setColorAt(0.5, QColor(pal.rail_live_mid))
            grad.setColorAt(1.0, QColor(pal.rail_live_bot))
            painter.fillPath(path, grad)
        elif provenance is Provenance.SIMULATED:
            painter.fillPath(path, QColor(pal.rail_sim))
            painter.setClipPath(path)
            painter.setPen(QPen(QColor(*pal.rail_sim_hatch), 1.4))
            step = 9.0
            x = rail_rect.left() - rail_rect.height()
            while x < rail_rect.right() + rail_rect.height():
                painter.drawLine(
                    QPointF(x, rail_rect.bottom()),
                    QPointF(x + rail_rect.height(), rail_rect.top()),
                )
                x += step
            painter.setClipping(False)
        else:
            painter.fillPath(path, QColor(pal.rail_none))

        # Outline only: a brush left over from the instrument glyphs would flood the rail.
        painter.setPen(QPen(QColor(pal.rail_border), 1.2))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)

        painter.setPen(QPen(QColor(*pal.rail_groove), 1.0))
        painter.drawLine(
            QPointF(rail_rect.left() + 8.0, rail_rect.center().y()),
            QPointF(rail_rect.right() - 8.0, rail_rect.center().y()),
        )
        painter.restore()

    def _draw_switches(
        self,
        painter: QPainter,
        snap: InstrumentState,
        rail_rect: QRectF,
        cm_to_x: Callable[[float], float],
        bits_unverified: bool,
        compact: bool,
        pal: ThemePalette,
    ) -> None:
        geometry = snap.geometry
        inputs = snap.track.last.inputs if snap.track.last else None

        def bit_lit(field_name: str) -> bool | None:
            if field_name not in geometry.calibrated:
                return None
            bit = getattr(geometry, field_name)
            if bit is None or inputs is None:
                return None
            return bool((inputs >> bit) & 1)

        home_x = cm_to_x(
            geometry.home_offset_cm
            if geometry.home_side == "left"
            else geometry.track_length_cm - geometry.home_offset_cm
        )
        left_is_home = geometry.home_side == "left"
        left_field = "cw_limit_bit" if left_is_home else "ccw_limit_bit"
        right_field = "ccw_limit_bit" if left_is_home else "cw_limit_bit"
        left_label = "CW" if left_is_home else "CCW"
        right_label = "CCW" if left_is_home else "CW"

        cy = rail_rect.center().y()
        danger = QColor(pal.danger)
        teal = QColor(pal.teal)
        self._draw_lamp(painter, rail_rect.left() - 14.0, cy, bit_lit(left_field), left_label, danger, compact, pal)
        self._draw_lamp(painter, rail_rect.right() + 14.0, cy, bit_lit(right_field), right_label, danger, compact, pal)

        home_lamp_y = rail_rect.top() - 8.0
        self._draw_lamp(painter, home_x, home_lamp_y, bit_lit("home_switch_bit"), "Home", teal, compact, pal, inline_right=True)
        home_rect = QRectF(home_x - 10.0, home_lamp_y - 9.0, 52.0, 18.0)
        self._add_hit(home_rect, TrayTargetChoice.home(), "Home switch: click to select")
        if self._interactive and self._selected is not None and self._selected.kind == "home":
            self._draw_selection_ring(painter, home_rect, 8.0)

        if bits_unverified:
            font = QFont("Segoe UI", 6.8 if compact else 7.2)
            painter.setFont(font)
            painter.setPen(QColor(pal.muted))
            text = "Switch bits unverified"
            tw = QFontMetricsF(font).horizontalAdvance(text) + 4.0
            tag_x = home_x + 44.0 if left_is_home else home_x - tw - 44.0
            tag_x = max(12.0, min(self.width() - tw - 4.0, tag_x))
            painter.drawText(
                QRectF(tag_x, home_lamp_y - 6.0, tw, 13.0),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                text,
            )

    def _draw_lamp(
        self,
        painter: QPainter,
        x: float,
        y: float,
        lit: bool | None,
        label: str,
        active_color: QColor,
        compact: bool,
        pal: ThemePalette,
        *,
        inline_right: bool = False,
    ) -> None:
        r = 4.2
        muted = QColor(pal.muted)
        if lit is True:
            painter.setPen(QPen(active_color.darker(120), 1.2))
            painter.setBrush(active_color)
        elif lit is False:
            painter.setPen(QPen(muted, 1.1))
            painter.setBrush(QColor(pal.lamp_off_fill))
        else:
            painter.setPen(QPen(muted, 1.1, Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QPointF(x, y), r, r)

        painter.setFont(QFont("Segoe UI", 6.5 if compact else 7.0, QFont.Weight.Bold))
        painter.setPen(muted)
        if inline_right:
            painter.drawText(QRectF(x + r + 3.0, y - 6.5, 34.0, 13.0), Qt.AlignmentFlag.AlignVCenter, label)
        else:
            painter.drawText(QRectF(x - 16.0, y + r + 2.0, 32.0, 11.0), Qt.AlignmentFlag.AlignCenter, label)

    def _tray_band_rects(
        self,
        geometry: TrackGeometry,
        pos_cm: float,
        cm_to_x: Callable[[float], float],
        rail_rect: QRectF,
    ) -> tuple[QRectF, tuple[QRectF, QRectF, QRectF]]:
        sign = geometry.away_sign
        y = rail_rect.top() + 3.0
        h = rail_rect.height() - 6.0

        def span_rect(u0: float, u1: float) -> QRectF:
            x0 = cm_to_x(pos_cm + sign * u0)
            x1 = cm_to_x(pos_cm + sign * u1)
            left, right = (x0, x1) if x0 <= x1 else (x1, x0)
            return QRectF(left, y, max(1.5, right - left), h)

        outer_u0 = -geometry.leader_length_cm
        outer_u1 = outer_u0 + geometry.full_tray_length_cm
        outer = span_rect(outer_u0, outer_u1)
        bands = tuple(span_rect(u0, u1) for u0, u1 in geometry.tray_extents_cm)
        return outer, bands  # type: ignore[return-value]

    def _draw_ghost_tray(
        self,
        painter: QPainter,
        geometry: TrackGeometry,
        pos_cm: float,
        cm_to_x: Callable[[float], float],
        rail_rect: QRectF,
        *,
        label: str,
        color: QColor,
        fill: QColor,
        border: QColor,
        pal: ThemePalette,
    ) -> None:
        outer, _ = self._tray_band_rects(geometry, pos_cm, cm_to_x, rail_rect)
        clipped = outer.intersected(rail_rect.adjusted(0.0, 1.0, 0.0, -1.0))
        if clipped.width() < 2.0:
            return
        painter.save()
        painter.setPen(QPen(border, 1.2, Qt.PenStyle.DashLine))
        painter.setBrush(fill)
        painter.drawRoundedRect(clipped, 5.0, 5.0)
        if label:
            painter.setFont(QFont("Segoe UI", 6.8, QFont.Weight.Bold))
            fm = QFontMetricsF(painter.font())
            badge_w = fm.horizontalAdvance(label) + 10.0
            bx = max(rail_rect.left() + 4.0, clipped.left() + 4.0)
            by = clipped.center().y() - 7.0
            badge = QRectF(bx, by, badge_w, 14.0)
            painter.setPen(QPen(border, 0.9))
            painter.setBrush(QColor(pal.gold_bg))
            painter.drawRoundedRect(badge, 4.0, 4.0)
            painter.setPen(color)
            painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, label)
        painter.restore()

    def _draw_target_marker(
        self,
        painter: QPainter,
        geometry: TrackGeometry,
        readout: TrackReadout,
        cm_to_x: Callable[[float], float],
        rail_rect: QRectF,
        compact: bool,
        pal: ThemePalette,
    ) -> None:
        if readout.target_cm is None:
            return
        tx = max(rail_rect.left(), min(rail_rect.right(), cm_to_x(readout.target_cm)))

        nearest, offset = nearest_visible_station(readout.target_cm, geometry)
        cm_txt = format_cm(readout.target_cm, readout.units_calibrated)
        if abs(offset) <= 0.5:
            label = f"Target: {station_label(nearest)}, {cm_txt}"
        else:
            label = f"Target: {cm_txt}"

        orange = QColor(pal.orange)
        painter.save()
        painter.setPen(QPen(QColor(*pal.target_halo), 3.4))
        painter.drawLine(QPointF(tx, rail_rect.top() - 2.0), QPointF(tx, rail_rect.bottom() + 2.0))
        painter.setPen(QPen(orange, 1.8, Qt.PenStyle.DashLine))
        painter.drawLine(QPointF(tx, rail_rect.top() - 2.0), QPointF(tx, rail_rect.bottom() + 2.0))

        caret = QPolygonF([
            QPointF(tx, rail_rect.top() + 2.0),
            QPointF(tx - 4.5, rail_rect.top() - 4.5),
            QPointF(tx + 4.5, rail_rect.top() - 4.5),
        ])
        painter.setPen(QPen(QColor(*pal.target_halo), 1.0))
        painter.setBrush(orange)
        painter.drawPolygon(caret)

        font = QFont("Segoe UI", 7.0 if compact else 7.4, QFont.Weight.Bold)
        painter.setFont(font)
        fm = QFontMetricsF(font)
        pw = fm.horizontalAdvance(label) + 12.0
        ph = 15.0
        px = max(10.0, min(self.width() - pw - 10.0, tx - pw / 2.0))
        py = rail_rect.top() - ph - 4.5
        pill = QRectF(px, py, pw, ph)
        painter.setPen(QPen(orange, 1.1))
        painter.setBrush(QColor(pal.target_pill_bg))
        painter.drawRoundedRect(pill, 7.0, 7.0)
        painter.setPen(QColor(pal.target_pill_fg))
        painter.drawText(pill, Qt.AlignmentFlag.AlignCenter, label)
        painter.restore()

        self._last_target_x = tx
        self._last_target_pill_rect = pill
        self._last_target_label = label

    def _draw_tray(
        self,
        painter: QPainter,
        geometry: TrackGeometry,
        pos_cm: float,
        cm_to_x: Callable[[float], float],
        rail_rect: QRectF,
        *,
        sample_id: str,
        provenance: Provenance,
        pal: ThemePalette,
        contents: dict[int, str] | None = None,
        active_holder: int | None = None,
        compact: bool = False,
    ) -> None:
        outer, (leader, sample, trailer) = self._tray_band_rects(geometry, pos_cm, cm_to_x, rail_rect)
        cup_xs = [cm_to_x(pos_cm + geometry.away_sign * u) for u in geometry.holder_centers_cm]
        spacing_px = abs(cup_xs[1] - cup_xs[0]) if len(cup_xs) > 1 else rail_rect.height()
        draw_cups = spacing_px >= 6.0
        clip_box = QRectF(rail_rect.left() - 1.0, rail_rect.top() - 7.0, rail_rect.width() + 2.0, rail_rect.height() + 10.0)

        painter.save()
        painter.setClipRect(clip_box)

        tray_path = QPainterPath()
        tray_path.addRoundedRect(outer, 5.5, 5.5)
        painter.fillPath(tray_path, QColor(pal.tray_base))

        painter.save()
        painter.setClipPath(tray_path, Qt.ClipOperation.IntersectClip)
        leader_fill = QColor(pal.leader_fill)
        painter.fillRect(leader, leader_fill)
        painter.fillRect(trailer, leader_fill)
        sample_color = QColor(pal.sample_fill_live if provenance is Provenance.LIVE else pal.sample_fill_sim)
        painter.fillRect(sample, sample_color)

        edge = _on_fill(pal)
        edge.setAlpha(160)
        painter.setPen(QPen(edge, 1.0))
        painter.drawLine(sample.topLeft(), sample.bottomLeft())
        painter.drawLine(sample.topRight(), sample.bottomRight())

        vis_sample = sample.intersected(rail_rect)
        painter.setFont(QFont("Segoe UI", 7.8, QFont.Weight.Bold))
        painter.setPen(_on_fill(pal))
        caption = sample_id if sample_id else "Sample"
        if vis_sample.width() >= 24.0 and not draw_cups:
            painter.drawText(vis_sample.adjusted(4.0, 0.0, -4.0, 0.0), Qt.AlignmentFlag.AlignCenter, caption)

        painter.setFont(QFont("Segoe UI", 6.5, QFont.Weight.DemiBold))
        painter.setPen(QColor(pal.muted))
        vis_leader = leader.intersected(rail_rect)
        vis_trailer = trailer.intersected(rail_rect)
        if vis_leader.width() >= 14.0:
            painter.drawText(vis_leader, Qt.AlignmentFlag.AlignCenter, "L")
        if vis_trailer.width() >= 14.0:
            painter.drawText(vis_trailer, Qt.AlignmentFlag.AlignCenter, "T")
        painter.restore()

        painter.setPen(QPen(QColor(pal.tray_outline), 1.5))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(tray_path)

        ref_x = cm_to_x(pos_cm)
        tri = QPolygonF([
            QPointF(ref_x, outer.top() + 1.0),
            QPointF(ref_x - 4.0, outer.top() - 5.0),
            QPointF(ref_x + 4.0, outer.top() - 5.0),
        ])
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(pal.orange))
        painter.drawPolygon(tri)
        painter.restore()

        if draw_cups:
            self._draw_cups(
                painter, cup_xs, spacing_px, rail_rect, contents or {}, active_holder, provenance, compact, pal,
            )

    def _draw_cups(
        self,
        painter: QPainter,
        cup_xs: list[float],
        spacing_px: float,
        rail_rect: QRectF,
        contents: dict[int, str],
        active_holder: int | None,
        provenance: Provenance,
        compact: bool,
        pal: ThemePalette,
    ) -> None:
        """Cups 1..n on the tray: filled when loaded, numbered, the active one in orange."""
        cy = rail_rect.center().y()
        radius = max(3.0, min(rail_rect.height() * 0.36, spacing_px * 0.42, 10.0))
        number_font = QFont("Segoe UI", 6.6 if radius < 8.0 else 7.4, QFont.Weight.Bold)
        id_font = QFont("Segoe UI", 6.6 if compact else 7.0, QFont.Weight.DemiBold)
        id_metrics = QFontMetricsF(id_font)
        orange = QColor(pal.orange)
        loaded_fill = QColor(pal.sample_fill_live if provenance is Provenance.LIVE else pal.sample_fill_sim)
        visible = rail_rect.adjusted(-radius, -12.0, radius, 0.0)
        painter.save()
        for number, x in enumerate(cup_xs, start=1):
            center = QPointF(x, cy)
            rect = QRectF(x - radius, cy - radius, radius * 2.0, radius * 2.0)
            if not visible.contains(center):
                continue
            self._last_cup_rects[number] = rect
            sample_id = contents.get(number, "")
            active = number == active_holder
            if active:
                glow = QRadialGradient(center, radius * 2.2)
                c0 = QColor(pal.orange_glow)
                c0.setAlpha(150)
                c1 = QColor(pal.orange_glow)
                c1.setAlpha(0)
                glow.setColorAt(0.0, c0)
                glow.setColorAt(1.0, c1)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(glow)
                painter.drawEllipse(center, radius * 2.2, radius * 2.2)
            if active:
                painter.setPen(QPen(orange.darker(115), 1.4))
                painter.setBrush(orange)
                ink = _on_fill(pal)
            elif sample_id:
                painter.setPen(QPen(QColor(pal.tray_outline), 1.2))
                painter.setBrush(loaded_fill.darker(112) if pal.mode == "light" else loaded_fill.lighter(115))
                ink = _on_fill(pal)
            else:
                painter.setPen(QPen(QColor(pal.tray_outline), 1.1))
                painter.setBrush(QColor(pal.tray_base))
                ink = QColor(pal.ink_soft)
            painter.drawEllipse(center, radius, radius)
            if radius >= 5.0:
                painter.setFont(number_font)
                painter.setPen(ink)
                painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, str(number))
            if self._interactive and self._selected is not None and self._selected.kind == "holder" \
                    and self._selected.holder == number:
                accent = QColor(style_token("accent"))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(accent, 2.4))
                painter.drawEllipse(center, radius + 3.0, radius + 3.0)
            # Only the cup being measured is captioned: IDs over every cup run
            # into each other and into the home-lamp labels. The rest are in
            # the tooltips and the Home page's cup table.
            if sample_id and active and spacing_px >= 20.0:
                painter.setFont(id_font)
                painter.setPen(QColor(pal.ink_soft))
                width = max(10.0, min(110.0, spacing_px * 2.4))
                text = id_metrics.elidedText(sample_id, Qt.TextElideMode.ElideRight, width)
                painter.drawText(
                    QRectF(x - width / 2.0, rail_rect.top() - 12.5, width, 11.0),
                    Qt.AlignmentFlag.AlignCenter, text,
                )
            state = f"{sample_id}" if sample_id else "empty"
            if active:
                state += ", being measured"
            self._add_hit(
                rect.adjusted(-4.0, -4.0, 4.0, 4.0), TrayTargetChoice.cup(number),
                f"Cup {number}: {state}. Click to select",
            )
        painter.restore()

    def _draw_squid_sensing_region(
        self,
        painter: QPainter,
        cx: float,
        rail_y: float,
        rail_h: float,
        daq_on: bool,
        compact: bool,
        pal: ThemePalette,
    ) -> None:
        sense_w = 24.0 if compact else 30.0
        sense_rect = QRectF(cx - sense_w / 2.0, rail_y - 4.0, sense_w, rail_h + 8.0)
        painter.save()
        if daq_on:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(_tint(pal.teal, 40))
            painter.drawRoundedRect(sense_rect, 5.0, 5.0)
        painter.setPen(QPen(QColor(pal.teal if daq_on else pal.inst_idle_border), 1.6 if daq_on else 1.2, Qt.PenStyle.DashLine))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(sense_rect, 5.0, 5.0)
        painter.restore()

    def _draw_direction_chevrons(
        self,
        painter: QPainter,
        geometry: TrackGeometry,
        readout: TrackReadout,
        cm_to_x: Callable[[float], float],
        rail_rect: QRectF,
        pal: ThemePalette,
    ) -> None:
        if readout.position_cm is None or not readout.direction:
            return
        screen_dir = geometry.away_sign if readout.direction == "away from home" else -geometry.away_sign
        outer, _ = self._tray_band_rects(geometry, readout.position_cm, cm_to_x, rail_rect)
        # Phase advances strictly from actual physical position (cm), never a timer.
        phase_cm = (readout.position_cm % 4.0) / 4.0
        phase_px = (phase_cm if screen_dir > 0 else 1.0 - phase_cm) * 8.0

        cy = rail_rect.center().y()
        anchor_x = outer.right() + 8.0 if screen_dir > 0 else outer.left() - 8.0
        orange = QColor(pal.orange)

        painter.save()
        painter.setClipRect(rail_rect)
        for i in range(3):
            cx = anchor_x + screen_dir * (i * 8.0 + phase_px)
            alpha = 235 - i * 55
            painter.setPen(QPen(QColor(orange.red(), orange.green(), orange.blue(), alpha), 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            tip_x = cx + screen_dir * 4.0
            painter.drawLine(QPointF(cx, cy - 4.5), QPointF(tip_x, cy))
            painter.drawLine(QPointF(cx, cy + 4.5), QPointF(tip_x, cy))
        painter.restore()

    def _draw_homing_banner(
        self,
        painter: QPainter,
        rail_rect: QRectF,
        home_side: str,
        text: str,
        pal: ThemePalette,
    ) -> None:
        font = QFont("Segoe UI", 7.8, QFont.Weight.Bold)
        painter.setFont(font)
        fm = QFontMetricsF(font)
        bw = fm.horizontalAdvance(text) + 16.0
        bx = rail_rect.left() + 8.0 if home_side == "left" else rail_rect.right() - bw - 8.0
        rect = QRectF(bx, rail_rect.top() - 20.0, bw, 17.0)
        orange = QColor(pal.orange)
        painter.setPen(QPen(orange, 1.0))
        painter.setBrush(QColor(pal.homing_bg))
        painter.drawRoundedRect(rect, 8.0, 8.0)
        painter.setPen(orange)
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)

    def _draw_no_position_notice(self, painter: QPainter, rail_rect: QRectF, pal: ThemePalette) -> None:
        painter.setFont(QFont("Segoe UI", 8.2, QFont.Weight.DemiBold))
        painter.setPen(QColor(pal.muted))
        painter.drawText(rail_rect, Qt.AlignmentFlag.AlignCenter, "No track position yet")

    def _draw_ruler(
        self,
        painter: QPainter,
        geometry: TrackGeometry,
        cm_to_x: Callable[[float], float],
        rail_left: float,
        rail_right: float,
        ruler_y: float,
        compact: bool,
        pal: ThemePalette,
    ) -> None:
        painter.setPen(QPen(QColor(pal.ruler_line), 1.0))
        painter.drawLine(QPointF(rail_left, ruler_y), QPointF(rail_right, ruler_y))

        font = QFont("Consolas", 7.0 if compact else 7.5)
        painter.setFont(font)
        total_cm = int(geometry.track_length_cm)
        px_per_10cm = (rail_right - rail_left) * (10.0 / geometry.track_length_cm)
        label_every = 20 if px_per_10cm < 26.0 else 10

        cm = 0
        while cm <= total_cm:
            x = cm_to_x(float(cm))
            major = cm % label_every == 0
            tick_h = 5.5 if major else 3.2
            painter.setPen(QPen(QColor(pal.ruler_major if major else pal.ruler_minor), 1.0))
            painter.drawLine(QPointF(x, ruler_y), QPointF(x, ruler_y + tick_h))
            if major:
                painter.setPen(QColor(pal.muted))
                suffix = " cm" if cm == total_cm else ""
                painter.drawText(
                    QRectF(x - 20.0, ruler_y + 5.5, 42.0 if suffix else 40.0, 12.0),
                    Qt.AlignmentFlag.AlignCenter,
                    f"{cm}{suffix}",
                )
            cm += 10

    def _draw_station_labels(
        self,
        painter: QPainter,
        geometry: TrackGeometry,
        cm_to_x: Callable[[float], float],
        rail_bottom: float,
        row1_y: float,
        row2_y: float,
        label_h: float,
        widget_w: float,
        all_uncal: bool,
        compact: bool,
        pal: ThemePalette,
    ) -> None:
        waypoints = sorted(
            (s for s in visible_stations(geometry) if s.kind not in _INSTRUMENT_KINDS),
            key=lambda s: cm_to_x(s.position_cm),
        )
        font = QFont("Segoe UI", 7.0 if compact else 7.8, QFont.Weight.DemiBold)
        painter.setFont(font)
        fm = QFontMetricsF(font)
        stem_color = QColor(*pal.stem_rgba)
        dot_cal = QColor(pal.teal)
        dot_uncal = QColor(pal.muted)
        ink_soft = QColor(pal.ink_soft)

        for index, station in enumerate(waypoints):
            x = cm_to_x(station.position_cm)
            y = row1_y if index % 2 == 0 else row2_y
            name = station_label(station)
            text = name if (all_uncal or station.calibrated) else f"{name} (approx.)"
            tw = fm.horizontalAdvance(text) + 6.0
            lx = max(8.0, min(widget_w - tw - 8.0, x - tw / 2.0))

            pen_style = Qt.PenStyle.SolidLine if station.calibrated else Qt.PenStyle.DotLine
            painter.setPen(QPen(stem_color, 0.9, pen_style))
            painter.drawLine(QPointF(x, rail_bottom + 1.0), QPointF(x, y - 1.0))

            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(dot_cal if station.calibrated else dot_uncal)
            painter.drawEllipse(QPointF(x, rail_bottom + 2.0), 2.2, 2.2)

            label_rect = QRectF(lx, y, tw, label_h)
            target = TrayTargetChoice.at_station(station.kind)
            if self._interactive and self._selected == target:
                accent = QColor(style_token("accent"))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(accent.red(), accent.green(), accent.blue(), 40))
                painter.drawRoundedRect(label_rect.adjusted(-3.0, -1.0, 3.0, 1.0), 5.0, 5.0)
                painter.setPen(accent)
            else:
                painter.setPen(ink_soft)
            painter.drawText(label_rect, Qt.AlignmentFlag.AlignCenter, text)
            self._add_hit(
                label_rect.adjusted(-3.0, -2.0, 3.0, 2.0), target,
                f"{name}, {station.position_cm:.1f} cm: click to select",
            )
