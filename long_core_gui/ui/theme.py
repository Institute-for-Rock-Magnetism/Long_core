"""Visual system for Long Core Control (light and dark themes).

Soft UMN-harmonized palette built on the existing cream-and-teal visual system:
warm ivory / deep slate canvases, translucent glass surfaces, deep teal
navigation, terracotta-orange primary actions, soft gold highlights, and muted
maroon destructive/fault cues. Asset URLs are resolved from this file so the
stylesheet works regardless of the working directory.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QSettings
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication, QWidget

_ASSETS = (Path(__file__).resolve().parent / "assets").as_posix()

LIGHT_THEME = "light"
DARK_THEME = "dark"
SETTINGS_ORG = "IRM"
SETTINGS_APP = "Long Core Control"
THEME_SETTING_KEY = "ui/theme"

_ACTIVE_THEME = LIGHT_THEME


@dataclass(frozen=True)
class ThemePalette:
    """Color tokens shared by QPainter widgets (canvas, plots, twin schematic)."""

    mode: str
    canvas_bg: str
    canvas_glows: tuple[tuple[float, float, float, str, int], ...]
    shadow_rgba: tuple[int, int, int, int]
    # Typography & lines
    ink: str
    ink_soft: str
    muted: str
    faint: str
    # Semantic accents (soft UMN-harmonized)
    teal: str
    teal_light: str
    orange: str
    orange_glow: str
    gold_bg: str
    gold_ink: str
    gold_border: str
    danger: str
    danger_soft_bg: str
    # Plot surfaces & traces
    plot_card_bg: tuple[int, int, int, int]
    plot_card_border: str
    plot_grid: str
    plot_title: str
    plot_axis: str
    plot_empty: str
    plot_trace_x: str
    plot_trace_y: str
    plot_trace_z: str
    plot_trace_intensity: str
    plot_dot_ring: tuple[int, int, int, int]
    # Schematic track & instruments
    rail_live_top: str
    rail_live_mid: str
    rail_live_bot: str
    rail_sim: str
    rail_sim_hatch: tuple[int, int, int, int]
    rail_none: str
    rail_border: str
    rail_groove: tuple[int, int, int, int]
    leader_fill: str
    sample_fill_live: str
    sample_fill_sim: str
    tray_base: str
    tray_outline: str
    inst_idle_fill: str
    inst_idle_border: str
    inst_idle_rib: str
    af_active_fill: str
    squid_active_fill: str
    squid_idle_fill: str
    squid_sense_fill: tuple[int, int, int, int]
    irm_done_fill: str
    af_seg_idle_bg: str
    af_seg_idle_fg: str
    af_seg_idle_border: str
    lamp_off_fill: str
    target_pill_bg: str
    target_pill_fg: str
    target_halo: tuple[int, int, int, int]
    homing_bg: str
    ruler_line: str
    ruler_major: str
    ruler_minor: str
    guide_inst: tuple[int, int, int, int]
    guide_way: tuple[int, int, int, int]
    stem_rgba: tuple[int, int, int, int]


LIGHT_PALETTE = ThemePalette(
    mode=LIGHT_THEME,
    canvas_bg="#F4F1EA",
    canvas_glows=(
        (0.36, 0.12, 0.55, "#E8A878", 58),
        (0.94, 0.65, 0.65, "#82B6B0", 58),
        (0.58, 0.95, 0.45, "#DEC285", 62),
    ),
    shadow_rgba=(16, 42, 54, 22),
    ink="#102A36",
    ink_soft="#17313B",
    muted="#4F646B",
    faint="#859599",
    teal="#246E75",
    teal_light="#D7EAE8",
    orange="#C56231",
    orange_glow="#F2A463",
    gold_bg="#F4DC98",
    gold_ink="#5A3F04",
    gold_border="#D8B663",
    danger="#9B3642",
    danger_soft_bg="#F6DCE0",
    plot_card_bg=(255, 254, 250, 205),
    plot_card_border="#DBD6CB",
    plot_grid="#EAE6DD",
    plot_title="#2D464C",
    plot_axis="#637477",
    plot_empty="#6E7D80",
    plot_trace_x="#C56231",
    plot_trace_y="#246E75",
    plot_trace_z="#B88924",
    plot_trace_intensity="#102A36",
    plot_dot_ring=(255, 254, 250, 220),
    rail_live_top="#DBE5E7",
    rail_live_mid="#CFDADD",
    rail_live_bot="#BDCBD1",
    rail_sim="#ECE6D9",
    rail_sim_hatch=(176, 134, 48, 84),
    rail_none="#E7E4DC",
    rail_border="#8FA2A6",
    rail_groove=(16, 42, 54, 28),
    leader_fill="#DFD9CC",
    sample_fill_live="#246E75",
    sample_fill_sim="#34767E",
    tray_base="#ECE7DC",
    tray_outline="#102A36",
    inst_idle_fill="#F2EFE7",
    inst_idle_border="#8A9BA0",
    inst_idle_rib="#AAB7B9",
    af_active_fill="#FDE3CD",
    squid_active_fill="#D9EFE6",
    squid_idle_fill="#EEF3F3",
    squid_sense_fill=(217, 239, 230, 95),
    irm_done_fill="#E3F0EE",
    af_seg_idle_bg="#EFEAE0",
    af_seg_idle_fg="#677679",
    af_seg_idle_border="#D5D0C4",
    lamp_off_fill="#E7E5DE",
    target_pill_bg="#FFF4E6",
    target_pill_fg="#99441A",
    target_halo=(255, 255, 255, 210),
    homing_bg="#FFF3E2",
    ruler_line="#B8C2C4",
    ruler_major="#7A8C90",
    ruler_minor="#B0BBBD",
    guide_inst=(36, 110, 117, 75),
    guide_way=(125, 145, 148, 65),
    stem_rgba=(82, 102, 109, 105),
)

DARK_PALETTE = ThemePalette(
    mode=DARK_THEME,
    canvas_bg="#121C22",
    canvas_glows=(
        (0.32, 0.10, 0.52, "#4B2630", 56),
        (0.92, 0.68, 0.62, "#1F4F58", 66),
        (0.56, 0.96, 0.45, "#4A3C1E", 48),
    ),
    shadow_rgba=(4, 10, 14, 90),
    ink="#EDF3F5",
    ink_soft="#D6E3E6",
    muted="#9BB0B6",
    faint="#6E848B",
    teal="#429AA4",
    teal_light="#1E3F46",
    orange="#DC7D4A",
    orange_glow="#F2A463",
    gold_bg="#4E3F1C",
    gold_ink="#F4D78B",
    gold_border="#8D7130",
    danger="#C45663",
    danger_soft_bg="#49232B",
    plot_card_bg=(25, 38, 46, 228),
    plot_card_border="#304854",
    plot_grid="#243742",
    plot_title="#CBE0E4",
    plot_axis="#95ACB2",
    plot_empty="#849BA1",
    plot_trace_x="#E38754",
    plot_trace_y="#4BAEB8",
    plot_trace_z="#E5C269",
    plot_trace_intensity="#D9EAEF",
    plot_dot_ring=(25, 38, 46, 235),
    rail_live_top="#29404B",
    rail_live_mid="#223640",
    rail_live_bot="#1B2C35",
    rail_sim="#2E2A20",
    rail_sim_hatch=(220, 178, 86, 72),
    rail_none="#1F2E36",
    rail_border="#52707B",
    rail_groove=(230, 242, 245, 32),
    leader_fill="#3A4B54",
    sample_fill_live="#2D7E87",
    sample_fill_sim="#35868F",
    tray_base="#2A3B44",
    tray_outline="#D6E4E8",
    inst_idle_fill="#20313A",
    inst_idle_border="#506C76",
    inst_idle_rib="#4A636C",
    af_active_fill="#4A2E1E",
    squid_active_fill="#1D444B",
    squid_idle_fill="#1E3039",
    squid_sense_fill=(66, 154, 164, 65),
    irm_done_fill="#1F4247",
    af_seg_idle_bg="#1B2B33",
    af_seg_idle_fg="#93A8AE",
    af_seg_idle_border="#344B56",
    lamp_off_fill="#253640",
    target_pill_bg="#3C271B",
    target_pill_fg="#F6BE8F",
    target_halo=(18, 28, 34, 210),
    homing_bg="#3B271B",
    ruler_line="#445C66",
    ruler_major="#7A949D",
    ruler_minor="#465F69",
    guide_inst=(66, 154, 164, 90),
    guide_way=(120, 148, 156, 70),
    stem_rgba=(140, 168, 176, 110),
)


_STYLE_TOKENS: dict[str, dict[str, str]] = {
    LIGHT_THEME: {
        "window_bg": "#F4F1EA",
        "ink": "#17313B",
        "ink_strong": "#102A36",
        "ink_secondary": "#4F646B",
        "ink_muted": "#66787B",
        "ink_disabled": "#7D8786",
        "surface_glass": "rgba(255, 254, 250, 208)",
        "surface_card": "rgba(255, 254, 250, 220)",
        "surface_topbar": "rgba(255, 254, 250, 192)",
        "surface_input": "rgba(255, 254, 250, 238)",
        "surface_input_disabled": "#EFECE5",
        "surface_tab": "#EAE6DC",
        "surface_hover": "#FAF8F3",
        "surface_pressed": "#EEEAE1",
        "surface_solid": "#FCFAF5",
        "border": "#DDD8CD",
        "border_strong": "#CBC5B8",
        "border_hover": "#B5AEA0",
        "border_glass": "rgba(255, 255, 255, 240)",
        "border_topbar": "rgba(255, 255, 255, 225)",
        "sidebar_bg": "rgba(16, 42, 54, 244)",
        "sidebar_border": "rgba(255, 255, 255, 42)",
        "sidebar_brand": "#FFFFFF",
        "sidebar_caption": "#A9CBC6",
        "sidebar_section": "#83ACA7",
        "sidebar_nav_fg": "#D2E3DF",
        "sidebar_nav_hover": "#1A4A53",
        "sidebar_nav_checked_fg": "#102A36",
        "sidebar_nav_checked_bg": "#EAB562",
        "sidebar_safety_bg": "#153D47",
        "sidebar_safety_border": "#2A606B",
        "sidebar_safety_live_bg": "#1A4852",
        "sidebar_safety_live_border": "#429AA4",
        "sidebar_safety_title": "#F2CA7E",
        "sidebar_safety_live_title": "#8DE0E6",
        "sidebar_safety_copy": "#DAE9E6",
        "accent": "#C56231",
        "accent_hover": "#AD5024",
        "accent_pressed": "#923E17",
        "accent_disabled_bg": "#DFB5A5",
        "accent_disabled_fg": "#F5ECE8",
        "accent_focus": "#E8B772",
        "danger": "#9B3642",
        "danger_hover": "#872B36",
        "danger_pressed": "#73232D",
        "danger_focus": "#E2A6AD",
        "teal": "#246E75",
        "focus_ring": "#246E75",
        "focus_button": "#5C989E",
        "selection_bg": "#D6E9E7",
        "selection_fg": "#102A36",
        "table_bg": "rgba(255, 254, 250, 215)",
        "table_alt": "#F6F3EC",
        "table_grid": "#EAE5DB",
        "table_header_bg": "#ECE8DF",
        "table_header_fg": "#2C454B",
        "table_header_border": "#D8D3C7",
        "table_corner_bg": "#F2EFE8",
        "console_bg": "#153238",
        "console_fg": "#EEF6F3",
        "console_border": "#366B71",
        "console_focus": "#559CA3",
        "progress_bg": "#DDD9CF",
        "scroll_handle": "#C5C0B6",
        "scroll_hover": "#A7A196",
        "splitter_handle": "#D6D1C6",
        "splitter_hover": "#246E75",
        "safety_card_bg": "#FDF6E7",
        "safety_card_border": "#E5CC98",
        "safety_card_accent": "#C6952E",
        "safety_title_fg": "#7C4E0E",
        "pill_live_bg": "#246E75",
        "pill_live_fg": "#FFFFFF",
        "pill_sim_bg": "#F4DC98",
        "pill_sim_fg": "#5A3F04",
        "pill_none_bg": "#E7E4DC",
        "pill_none_fg": "#4F5E61",
        "pill_stale_bg": "#9B3642",
        "pill_stale_fg": "#FFFFFF",
        "pill_good_bg": "#D8EFE5",
        "pill_good_fg": "#164D40",
        "pill_uncal_bg": "#F8E5B3",
        "pill_uncal_fg": "#754704",
        "pill_uncal_border": "#DFBF70",
        "group_title_bg": "#F9F7F1",
        "group_title_fg": "#2D464C",
        "spin_btn_bg": "#F6F4EE",
        "spin_btn_hover": "#EAE7DF",
        "spin_btn_pressed": "#DFDCD2",
        "menu_hover": "#EAF2F0",
        "tooltip_bg": "#182C33",
        "tooltip_fg": "#F4F2EC",
        "checkbox_bg": "#FFFFFF",
        "checkbox_checked_border": "#F2D5C4",
        "state_idle_fg": "#4F646B",
        "state_running_fg": "#246E75",
        "state_paused_fg": "#9A6708",
        "state_completed_fg": "#1B6B56",
        "state_failed_fg": "#9B3642",
        "tone_teal": "#246E75",
        "tone_rust": "#C56231",
        "tone_gold": "#C6952E",
        "tone_slate": "#627675",
    },
    DARK_THEME: {
        "window_bg": "#121C22",
        "ink": "#E5EEF0",
        "ink_strong": "#F3F8F9",
        "ink_secondary": "#A3B8BE",
        "ink_muted": "#879EA5",
        "ink_disabled": "#61757C",
        "surface_glass": "rgba(24, 37, 45, 224)",
        "surface_card": "rgba(26, 40, 49, 232)",
        "surface_topbar": "rgba(22, 35, 43, 226)",
        "surface_input": "#17252E",
        "surface_input_disabled": "#152028",
        "surface_tab": "#1B2B34",
        "surface_hover": "#223642",
        "surface_pressed": "#1B2B35",
        "surface_solid": "#1B2A33",
        "border": "#2C424E",
        "border_strong": "#3B5665",
        "border_hover": "#4E6F80",
        "border_glass": "rgba(182, 212, 218, 34)",
        "border_topbar": "rgba(182, 212, 218, 38)",
        "sidebar_bg": "rgba(11, 23, 30, 248)",
        "sidebar_border": "rgba(185, 215, 220, 32)",
        "sidebar_brand": "#F4F9FA",
        "sidebar_caption": "#92BDB9",
        "sidebar_section": "#6E9896",
        "sidebar_nav_fg": "#C7DCDA",
        "sidebar_nav_hover": "#163540",
        "sidebar_nav_checked_fg": "#10232C",
        "sidebar_nav_checked_bg": "#E5BF68",
        "sidebar_safety_bg": "#132933",
        "sidebar_safety_border": "#284B58",
        "sidebar_safety_live_bg": "#153640",
        "sidebar_safety_live_border": "#429AA4",
        "sidebar_safety_title": "#ECC978",
        "sidebar_safety_live_title": "#7CD8E0",
        "sidebar_safety_copy": "#CBE0E2",
        "accent": "#DC7D4A",
        "accent_hover": "#E68D5C",
        "accent_pressed": "#C26939",
        "accent_disabled_bg": "#5A3F32",
        "accent_disabled_fg": "#A59289",
        "accent_focus": "#F2CF88",
        "danger": "#B84D5A",
        "danger_hover": "#CA5D6A",
        "danger_pressed": "#9E3E4A",
        "danger_focus": "#E8A2AA",
        "teal": "#429AA4",
        "focus_ring": "#4FB1BC",
        "focus_button": "#5AB7C2",
        "selection_bg": "#214A53",
        "selection_fg": "#F3F8F9",
        "table_bg": "#17252E",
        "table_alt": "#1C2D38",
        "table_grid": "#263B46",
        "table_header_bg": "#213440",
        "table_header_fg": "#CBE0E4",
        "table_header_border": "#314B59",
        "table_corner_bg": "#1E303B",
        "console_bg": "#0F1D24",
        "console_fg": "#E6F2F0",
        "console_border": "#2F5660",
        "console_focus": "#4FB1BC",
        "progress_bg": "#233640",
        "scroll_handle": "#3B5562",
        "scroll_hover": "#517180",
        "splitter_handle": "#2C424E",
        "splitter_hover": "#429AA4",
        "safety_card_bg": "#2B2619",
        "safety_card_border": "#685527",
        "safety_card_accent": "#DFB85C",
        "safety_title_fg": "#F0CF7F",
        "pill_live_bg": "#2B7E88",
        "pill_live_fg": "#F3FAFA",
        "pill_sim_bg": "#4D3E1C",
        "pill_sim_fg": "#F4D78B",
        "pill_none_bg": "#243540",
        "pill_none_fg": "#A3B8BE",
        "pill_stale_bg": "#B84D5A",
        "pill_stale_fg": "#FFFFFF",
        "pill_good_bg": "#1D4A42",
        "pill_good_fg": "#9CE5CF",
        "pill_uncal_bg": "#4D3D1A",
        "pill_uncal_fg": "#F4D78B",
        "pill_uncal_border": "#886D2E",
        "group_title_bg": "#1B2B34",
        "group_title_fg": "#CBE0E4",
        "spin_btn_bg": "#1F313C",
        "spin_btn_hover": "#2A414E",
        "spin_btn_pressed": "#324E5E",
        "menu_hover": "#223B46",
        "tooltip_bg": "#0D171C",
        "tooltip_fg": "#EAF3F5",
        "checkbox_bg": "#17252E",
        "checkbox_checked_border": "#66402B",
        "state_idle_fg": "#A3B8BE",
        "state_running_fg": "#53BAC5",
        "state_paused_fg": "#ECC978",
        "state_completed_fg": "#73D2B6",
        "state_failed_fg": "#E07A86",
        "tone_teal": "#429AA4",
        "tone_rust": "#DC7D4A",
        "tone_gold": "#DFB85C",
        "tone_slate": "#799499",
    },
}


_STYLE_TEMPLATE = r"""
QWidget { color: __ink__; background: transparent; font: 13px "Segoe UI"; }
QDialog { background: __window_bg__; }
QMainWindow { background: __window_bg__; }
QStackedWidget, QFrame#contentBody { background: transparent; }
QLabel, QFrame { background: transparent; }
QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; border: none; }
QWidget:disabled { color: __ink_disabled__; }

QTabWidget::pane {
    background: __surface_glass__; border: 1px solid __border_glass__; border-radius: 14px;
}
QTabBar::tab {
    background: __surface_tab__; color: __ink__; padding: 8px 14px;
    border-radius: 10px; margin: 3px; font-weight: 600;
}
QTabBar::tab:selected { background: __sidebar_nav_checked_bg__; color: __sidebar_nav_checked_fg__; }
QTabBar::tab:focus { border: 2px solid __focus_ring__; }

/* ---------- sidebar ---------- */
QFrame#sidebar {
    background: __sidebar_bg__; border: 1px solid __sidebar_border__; border-radius: 22px;
}
QFrame#topbar {
    background: __surface_topbar__; border: 1px solid __border_topbar__; border-radius: 18px;
}
QLabel#brandMark {
    color: __sidebar_nav_checked_fg__; background: __sidebar_nav_checked_bg__;
    border-radius: 12px; font: 800 14px "Segoe UI";
    min-width: 42px; min-height: 42px; max-width: 42px; max-height: 42px;
}
QLabel#brand { color: __sidebar_brand__; font: 750 18px "Segoe UI"; letter-spacing: 1px; }
QLabel#brandCaption { color: __sidebar_caption__; font: 650 9px "Segoe UI"; letter-spacing: 1px; }
QLabel#navSection {
    color: __sidebar_section__; font: 700 9px "Segoe UI";
    letter-spacing: 1px; padding: 0 12px 3px 12px;
}
QFrame#sidebarSafety {
    background: __sidebar_safety_bg__; border: 1px solid __sidebar_safety_border__;
    border-left: 3px solid __sidebar_safety_title__; border-radius: 11px;
}
QFrame#sidebarSafety[hardware="enabled"] {
    background: __sidebar_safety_live_bg__; border: 1px solid __sidebar_safety_live_border__;
    border-left: 3px solid __sidebar_safety_live_title__;
}
QLabel#sidebarSafetyTitle {
    color: __sidebar_safety_title__; font: 750 9px "Segoe UI"; letter-spacing: 0.8px;
}
QLabel#sidebarSafetyTitle[hardware="enabled"] { color: __sidebar_safety_live_title__; }
QLabel#sidebarSafetyCopy { color: __sidebar_safety_copy__; font-size: 11px; }

/* ---------- page headings & typography ---------- */
QLabel#topEyebrow { color: __ink_muted__; font: 700 9px "Segoe UI"; letter-spacing: 1px; }
QLabel#topLocation { color: __ink_strong__; font: 700 16px "Segoe UI"; }
QLabel#pageTitle { color: __ink_strong__; font: 750 28px "Segoe UI"; }
QLabel#runPageTitle { color: __ink_strong__; font: 750 20px "Segoe UI"; }
QLabel#pageSubtitle { color: __ink_secondary__; font-size: 13px; padding-bottom: 2px; }
QLabel#eyebrow { color: __ink_secondary__; font: 700 10px "Segoe UI"; letter-spacing: 1px; }
QLabel#metricValue { color: __ink_strong__; font: 700 26px "Segoe UI"; }
QLabel#metricValue[mono="true"] { font: 700 26px "Consolas"; }
QLabel#sectionTitle { color: __ink_strong__; font: 700 17px "Segoe UI"; padding-top: 8px; }
QLabel#fieldLabel { color: __ink_secondary__; font: 600 12px "Segoe UI"; }
QLabel#monoValue { color: __ink_strong__; font: 600 12px "Consolas"; }
QLabel#monoStatus { color: __ink__; font: 600 12px "Consolas"; }
QLabel#mutedNote { color: __ink_muted__; font: 11px "Segoe UI"; }
QLabel#emptyOverlay {
    color: __ink_muted__; font: 600 13px "Segoe UI"; padding: 18px;
    background: transparent;
}
QLabel#runStateValue { color: __state_idle_fg__; font: 700 22px "Segoe UI"; }
QLabel#runStateValue[stateKind="running"] { color: __state_running_fg__; }
QLabel#runStateValue[stateKind="paused"] { color: __state_paused_fg__; }
QLabel#runStateValue[stateKind="stopping"] { color: __state_paused_fg__; }
QLabel#runStateValue[stateKind="completed"] { color: __state_completed_fg__; }
QLabel#runStateValue[stateKind="aborted"] { color: __state_failed_fg__; }
QLabel#runStateValue[stateKind="failed"] { color: __state_failed_fg__; }

/* ---------- badges & unified status pills ---------- */
QLabel#modeBadge {
    color: __pill_sim_fg__; background: __pill_sim_bg__;
    border-radius: 12px; padding: 4px 12px; font-weight: 700; font-size: 11px;
}
QLabel#modeBadgeLive {
    color: __pill_live_fg__; background: __pill_live_bg__;
    border-radius: 12px; padding: 4px 12px; font-weight: 700; font-size: 11px;
}
QLabel#statusPill {
    border-radius: 10px; padding: 3px 10px; font: 700 10px "Segoe UI";
    color: __pill_none_fg__; background: __pill_none_bg__;
}
QLabel#statusPill[state="live"] { color: __pill_live_fg__; background: __pill_live_bg__; }
QLabel#statusPill[state="simulated"] { color: __pill_sim_fg__; background: __pill_sim_bg__; }
QLabel#statusPill[state="stale"] { color: __pill_stale_fg__; background: __pill_stale_bg__; }
QLabel#statusPill[state="none"] { color: __pill_none_fg__; background: __pill_none_bg__; }
QLabel#statusGood {
    color: __pill_good_fg__; background: __pill_good_bg__;
    border-radius: 10px; padding: 3px 10px; font-weight: 700;
}
QLabel#statusOff {
    color: __pill_none_fg__; background: __pill_none_bg__;
    border-radius: 10px; padding: 3px 10px; font-weight: 700;
}

/* ---------- buttons ---------- */
QPushButton {
    min-height: 34px; border: 1px solid __border_strong__; border-radius: 17px;
    padding: 0 16px; background: __surface_input__; color: __ink__; font-weight: 600;
}
QPushButton:hover { background: __surface_hover__; border-color: __border_hover__; }
QPushButton:pressed { background: __surface_pressed__; }
QPushButton:focus { border: 2px solid __focus_button__; padding: 0 15px; }
QPushButton[kind="primary"] {
    color: #FFFFFF; background: __accent__; border-color: __accent__;
}
QPushButton[kind="primary"]:hover { background: __accent_hover__; border-color: __accent_hover__; }
QPushButton[kind="primary"]:pressed { background: __accent_pressed__; }
QPushButton[kind="primary"]:focus { border: 2px solid __accent_focus__; padding: 0 15px; }
QPushButton[kind="danger"] {
    color: #FFFFFF; background: __danger__; border-color: __danger__;
}
QPushButton[kind="danger"]:hover { background: __danger_hover__; border-color: __danger_hover__; }
QPushButton[kind="danger"]:pressed { background: __danger_pressed__; }
QPushButton[kind="danger"]:focus { border: 2px solid __danger_focus__; padding: 0 15px; }
QPushButton[kind="nav"] {
    color: __sidebar_nav_fg__; background: transparent; border: 1px solid transparent;
    text-align: left; padding: 0 14px; min-height: 34px; border-radius: 11px; font-weight: 600;
}
QPushButton[kind="nav"]:hover { background: __sidebar_nav_hover__; }
QPushButton[kind="nav"]:checked {
    color: __sidebar_nav_checked_fg__; background: __sidebar_nav_checked_bg__;
    border-color: __sidebar_nav_checked_bg__;
}
QPushButton[kind="nav"]:focus { border: 1px dashed __sidebar_nav_checked_bg__; padding: 0 14px; }
QPushButton#compactButton, QPushButton#themeToggle {
    min-height: 26px; border-radius: 13px; padding: 0 12px; font-size: 12px;
}
QPushButton#compactButton:focus, QPushButton#themeToggle:focus { padding: 0 11px; }
QPushButton:disabled {
    color: __ink_disabled__; background: __surface_input_disabled__; border-color: __border__;
}
QPushButton[kind="primary"]:disabled, QPushButton[kind="danger"]:disabled {
    color: __accent_disabled_fg__; background: __accent_disabled_bg__; border-color: __accent_disabled_bg__;
}

/* ---------- input fields ---------- */
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QPlainTextEdit {
    background: __surface_input__; border: 1px solid __border_strong__; border-radius: 12px;
    padding: 6px 10px; selection-background-color: __teal__;
    selection-color: #FFFFFF; color: __ink__;
}
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox { min-height: 22px; }
QSpinBox, QDoubleSpinBox { font-family: "Consolas"; }
QPlainTextEdit[console="true"] {
    color: __console_fg__; background: __console_bg__; border-color: __console_border__;
    font: 12px "Consolas"; padding: 11px; selection-background-color: __accent__;
}
QPlainTextEdit[console="true"]:focus { border: 2px solid __console_focus__; padding: 10px; }
QLineEdit:hover, QComboBox:hover, QSpinBox:hover, QDoubleSpinBox:hover,
QPlainTextEdit:hover { border-color: __border_hover__; }
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus,
QPlainTextEdit:focus { border: 2px solid __focus_ring__; padding: 5px 9px; }
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled,
QDoubleSpinBox:disabled, QPlainTextEdit:disabled {
    background: __surface_input_disabled__; color: __ink_disabled__; border-color: __border__;
}

/* ---------- combo box (custom chevron, rounded popup) ---------- */
QComboBox::drop-down { border: none; width: 28px; }
QComboBox::down-arrow { image: url(__ASSETS_DIR__/chevron-down.png); width: 12px; height: 8px; }
QComboBox::down-arrow:disabled { image: url(__ASSETS_DIR__/chevron-down-disabled.png); }
QComboBox QAbstractItemView {
    background: __surface_solid__; border: 1px solid __border_strong__; border-radius: 12px;
    padding: 5px; selection-background-color: __selection_bg__; selection-color: __selection_fg__;
    color: __ink__; outline: 0;
}
QComboBox QAbstractItemView::item { min-height: 26px; padding: 0 8px; border-radius: 6px; }

/* ---------- spin boxes ---------- */
QSpinBox::up-button, QDoubleSpinBox::up-button {
    subcontrol-origin: border; subcontrol-position: top right;
    width: 22px; border: none; border-left: 1px solid __border__;
    border-top-right-radius: 8px; background: __spin_btn_bg__;
}
QSpinBox::down-button, QDoubleSpinBox::down-button {
    subcontrol-origin: border; subcontrol-position: bottom right;
    width: 22px; border: none; border-left: 1px solid __border__;
    border-bottom-right-radius: 8px; background: __spin_btn_bg__;
}
QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover,
QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover { background: __spin_btn_hover__; }
QSpinBox::up-button:pressed, QDoubleSpinBox::up-button:pressed,
QSpinBox::down-button:pressed, QDoubleSpinBox::down-button:pressed { background: __spin_btn_pressed__; }
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow { image: url(__ASSETS_DIR__/chevron-up.png); width: 12px; height: 8px; }
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow { image: url(__ASSETS_DIR__/chevron-down.png); width: 12px; height: 8px; }
QSpinBox::up-arrow:disabled, QDoubleSpinBox::up-arrow:disabled,
QSpinBox::down-arrow:disabled, QDoubleSpinBox::down-arrow:disabled { image: none; }

/* ---------- cards, groups, splitters ---------- */
QFrame#metricCard {
    background: __surface_glass__; border: 1px solid __border_glass__;
    border-top: 3px solid __tone_teal__; border-radius: 18px;
}
QFrame#metricCard[tone="rust"] { border-top-color: __tone_rust__; }
QFrame#metricCard[tone="gold"] { border-top-color: __tone_gold__; }
QFrame#metricCard[tone="slate"] { border-top-color: __tone_slate__; }
QFrame#safetyCard {
    background: __safety_card_bg__; border: 1px solid __safety_card_border__;
    border-left: 4px solid __safety_card_accent__; border-radius: 12px;
}
QLabel#safetyTitle { color: __safety_title_fg__; font: 750 11px "Segoe UI"; letter-spacing: 1px; }
QGroupBox {
    background: __surface_glass__; border: 1px solid __border_glass__; border-radius: 16px;
    margin-top: 12px; padding: 16px 14px 12px 14px; font-weight: 700; font-size: 13px;
}
QGroupBox::title {
    subcontrol-origin: margin; left: 14px; padding: 1px 8px; border-radius: 6px;
    color: __group_title_fg__; background: __group_title_bg__;
}
QSplitter::handle {
    background: __splitter_handle__; border-radius: 3px;
}
QSplitter::handle:vertical { height: 4px; }
QSplitter::handle:horizontal { width: 4px; }
QSplitter::handle:hover { background: __splitter_hover__; }

/* ---------- tables ---------- */
QTableWidget {
    background: __table_bg__; border: 1px solid __border__; border-radius: 12px;
    gridline-color: __table_grid__; alternate-background-color: __table_alt__;
    selection-background-color: __selection_bg__; selection-color: __selection_fg__;
    color: __ink__;
}
QTableWidget:focus { border: 2px solid __focus_ring__; }
QTableWidget::item { padding: 4px 8px; }
QHeaderView::section {
    background: __table_header_bg__; color: __table_header_fg__; border: none;
    border-right: 1px solid __table_header_border__; border-bottom: 2px solid __table_header_border__;
    padding: 8px 9px; font-weight: 700; font-size: 12px;
}
QTableCornerButton::section {
    background: __table_corner_bg__; border: none; border-right: 1px solid __table_header_border__;
}
QTableWidget QTableCornerButton::section { border-top-left-radius: 10px; }

/* ---------- progress ---------- */
QProgressBar {
    background: __progress_bg__; border: none; border-radius: 6px; height: 13px;
    text-align: center; color: __ink_strong__; font: 700 10px "Consolas";
}
QProgressBar::chunk { background: __accent__; border-radius: 6px; }

/* ---------- scrollbars ---------- */
QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
QScrollBar::handle:vertical { background: __scroll_handle__; border-radius: 4px; min-height: 30px; }
QScrollBar::handle:vertical:hover { background: __scroll_hover__; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 2px; }
QScrollBar::handle:horizontal { background: __scroll_handle__; border-radius: 4px; min-width: 30px; }
QScrollBar::handle:horizontal:hover { background: __scroll_hover__; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }

/* ---------- menus and tooltips ---------- */
QMenu {
    background: __surface_solid__; border: 1px solid __border__; border-radius: 10px;
    padding: 6px; color: __ink__;
}
QMenu::item { padding: 7px 28px 7px 14px; border-radius: 7px; }
QMenu::item:selected { background: __menu_hover__; color: __ink_strong__; }
QMenu::separator { height: 1px; background: __border__; margin: 5px 8px; }
QToolTip {
    background: __tooltip_bg__; color: __tooltip_fg__; border: none; border-radius: 6px;
    padding: 6px 10px; font-size: 12px;
}

/* ---------- updates & checkboxes ---------- */
QToolButton#CheckUpdatesButton {
    background: __surface_input__; border: 1px solid __border_strong__;
    border-radius: 14px; padding: 0;
}
QToolButton#CheckUpdatesButton:hover { background: __surface_hover__; border-color: __border_hover__; }
QToolButton#CheckUpdatesButton:pressed { background: __surface_pressed__; }
QToolButton#CheckUpdatesButton:focus { border: 2px solid __focus_button__; }
UpdatePopover, QFrame#UpdatePopover, QFrame#WhatsNewCard {
    background: __surface_solid__; color: __ink__; border: 1px solid __border_strong__;
}
QCheckBox { spacing: 8px; color: __ink__; }
QCheckBox::indicator {
    width: 15px; height: 15px; border: 1px solid __border_hover__; border-radius: 4px;
    background: __checkbox_bg__;
}
QCheckBox::indicator:hover { border-color: __teal__; }
QCheckBox::indicator:focus { border: 2px solid __focus_ring__; }
QCheckBox::indicator:checked { background: __accent__; border: 2px solid __checkbox_checked_border__; }

/* ---------- misc ---------- */
QMessageBox { background: __window_bg__; }
QMessageBox QLabel { color: __ink__; background: transparent; }
QStatusBar { background: transparent; color: __ink_secondary__; }
QListWidget, QListView {
    background: __surface_input__; border: 1px solid __border__; border-radius: 11px; color: __ink__;
}

/* ---------- instrument twin ---------- */
QLabel#twinTitle { color: __ink_strong__; font: 750 24px "Segoe UI"; }
QLabel#twinCompactTitle { color: __ink_strong__; font: 750 15px "Segoe UI"; }
QLabel#twinSubtitle { color: __ink_secondary__; font: 12px "Segoe UI"; }
QLabel#twinMonoSummary { color: __ink_secondary__; font: 600 11px "Consolas"; }
QFrame#twinSchematicCard {
    background: __surface_card__;
    border: 1px solid __border_glass__;
    border-radius: 18px;
}
QFrame#twinCard {
    background: __surface_glass__;
    border: 1px solid __border_glass__;
    border-top: 3px solid __tone_teal__;
    border-radius: 16px;
}
QFrame#twinCard[tone="rust"] { border-top-color: __tone_rust__; }
QFrame#twinCard[tone="gold"] { border-top-color: __tone_gold__; }
QFrame#twinCard[tone="slate"] { border-top-color: __tone_slate__; }
QLabel#twinHeroValue { color: __ink_strong__; font: 700 20px "Consolas"; }
QLabel#twinKey { color: __ink_secondary__; font: 600 11px "Segoe UI"; }
QLabel#twinVal { color: __ink__; font: 600 11px "Segoe UI"; }
QLabel#twinValStrong { color: __ink_strong__; font: 700 12px "Segoe UI"; }
QLabel#twinMono { color: __ink_strong__; font: 600 11px "Consolas"; }
QLabel#twinSecondary { color: __ink_muted__; font: 10px "Consolas"; }
QLabel#twinNote { color: __ink_muted__; font: 10px "Segoe UI"; }
QLabel#twinProvChip {
    border-radius: 10px; padding: 3px 9px; font: 700 10px "Segoe UI";
    color: __pill_none_fg__; background: __pill_none_bg__;
}
QLabel#twinProvChip[state="live"] { color: __pill_live_fg__; background: __pill_live_bg__; }
QLabel#twinProvChip[state="simulated"] { color: __pill_sim_fg__; background: __pill_sim_bg__; }
QLabel#twinProvChip[state="stale"] { color: __pill_stale_fg__; background: __pill_stale_bg__; }
QLabel#twinProvChip[state="none"] { color: __pill_none_fg__; background: __pill_none_bg__; }
QLabel#twinPill {
    border-radius: 8px; padding: 2px 7px; font: 700 10px "Segoe UI";
    color: __pill_none_fg__; background: __pill_none_bg__;
}
QLabel#twinPill[kind="good"] { color: __pill_good_fg__; background: __pill_good_bg__; }
QLabel#twinPill[kind="teal"] { color: __pill_live_fg__; background: __pill_live_bg__; }
QLabel#twinPill[kind="active"] { color: #FFFFFF; background: __accent__; }
QLabel#twinPill[kind="warn"] { color: __pill_sim_fg__; background: __pill_sim_bg__; }
QLabel#twinPill[kind="danger"] { color: __pill_stale_fg__; background: __pill_stale_bg__; }
QLabel#twinPill[kind="uncal"] {
    color: __pill_uncal_fg__; background: __pill_uncal_bg__;
    border: 1px solid __pill_uncal_border__;
}
QFrame#twinAlarmBar {
    background: __surface_glass__;
    border: 1px solid __border_glass__;
    border-radius: 14px;
}
QLabel#twinAlarmChip {
    border-radius: 9px; padding: 3px 9px; font: 700 11px "Segoe UI";
    color: __pill_none_fg__; background: __pill_none_bg__;
}
QLabel#twinAlarmChip[severity="ok"] { color: __pill_good_fg__; background: __pill_good_bg__; }
QLabel#twinAlarmChip[severity="fault"] { color: __pill_stale_fg__; background: __pill_stale_bg__; }
QLabel#twinAlarmChip[severity="warning"] { color: __pill_sim_fg__; background: __pill_sim_bg__; }
QLabel#twinAlarmChip[severity="info"] { color: __pill_none_fg__; background: __pill_none_bg__; }
"""


def normalize_theme(value: object) -> str:
    """Return 'dark' or 'light' for any persisted setting value."""
    return DARK_THEME if str(value or "").strip().lower() == DARK_THEME else LIGHT_THEME


def build_stylesheet(theme: str = LIGHT_THEME) -> str:
    """Render the full application stylesheet for the requested theme."""
    mode = normalize_theme(theme)
    qss = _STYLE_TEMPLATE
    for key, value in _STYLE_TOKENS[mode].items():
        qss = qss.replace(f"__{key}__", value)
    return qss.replace("__ASSETS_DIR__", _ASSETS)


APP_STYLE = build_stylesheet(LIGHT_THEME)
DARK_APP_STYLE = build_stylesheet(DARK_THEME)


def palette_for(theme: str | None = None) -> ThemePalette:
    """Return the ThemePalette for *theme* (or the active theme when None)."""
    mode = _ACTIVE_THEME if theme is None else normalize_theme(theme)
    return DARK_PALETTE if mode == DARK_THEME else LIGHT_PALETTE


def active_theme() -> str:
    """Return the currently active theme identifier ('light' or 'dark')."""
    return _ACTIVE_THEME


def active_palette() -> ThemePalette:
    """Return the ThemePalette for the currently active theme."""
    return palette_for(_ACTIVE_THEME)


def theme_settings(settings: QSettings | None = None) -> QSettings:
    """Return the injected QSettings or the default IRM settings store."""
    return settings if settings is not None else QSettings(SETTINGS_ORG, SETTINGS_APP)


def load_saved_theme(settings: QSettings | None = None) -> str:
    """Read the persisted theme without writing to the settings store."""
    store = theme_settings(settings)
    return normalize_theme(store.value(THEME_SETTING_KEY, LIGHT_THEME))


def save_theme(theme: str, settings: QSettings | None = None) -> str:
    """Persist the normalized theme preference and return it."""
    mode = normalize_theme(theme)
    store = theme_settings(settings)
    store.setValue(THEME_SETTING_KEY, mode)
    store.sync()
    return mode


def apply_theme(theme: str = LIGHT_THEME, target: QWidget | None = None) -> str:
    """Activate *theme* on the running QApplication (or *target* widget)."""
    global _ACTIVE_THEME
    mode = normalize_theme(theme)
    _ACTIVE_THEME = mode
    qss = DARK_APP_STYLE if mode == DARK_THEME else APP_STYLE
    app = QApplication.instance()
    if app is not None:
        # Re-setting an identical application stylesheet re-polishes every
        # live widget; each new window would get slower than the last.
        if app.styleSheet() != qss:
            app.setStyleSheet(qss)
    elif target is not None:
        target.setStyleSheet(qss)
    if target is not None:
        target.update()
        for child in target.findChildren(QWidget):
            child.update()
    return mode


def update_control_palette(theme: str | None = None) -> QPalette:
    """Opaque surface palette for the vendored update button and popover."""
    mode = _ACTIVE_THEME if theme is None else normalize_theme(theme)
    palette = QPalette()
    if mode == DARK_THEME:
        surface = QColor("#1B2A33")
        base = QColor("#142129")
        ink = QColor("#E5EEF0")
        hover = QColor("#243946")
        border = QColor("#3B5665")
        accent = QColor("#DC7D4A")
        teal = QColor("#4FB1BC")
        disabled = QColor("#6C8289")
    else:
        surface = QColor("#FCFAF5")
        base = QColor("#FFFFFF")
        ink = QColor("#17313B")
        hover = QColor("#EFECE4")
        border = QColor("#B9B5AB")
        accent = QColor("#C56231")
        teal = QColor("#246E75")
        disabled = QColor("#79817F")
    for group in (QPalette.ColorGroup.Active, QPalette.ColorGroup.Inactive, QPalette.ColorGroup.Disabled):
        palette.setColor(group, QPalette.ColorRole.Window, surface)
        palette.setColor(group, QPalette.ColorRole.WindowText, ink)
        palette.setColor(group, QPalette.ColorRole.Base, base)
        palette.setColor(group, QPalette.ColorRole.Text, ink)
        palette.setColor(group, QPalette.ColorRole.Button, surface)
        palette.setColor(group, QPalette.ColorRole.ButtonText, ink)
        palette.setColor(group, QPalette.ColorRole.Midlight, hover)
        palette.setColor(group, QPalette.ColorRole.Mid, border)
        palette.setColor(group, QPalette.ColorRole.Highlight, accent)
        palette.setColor(group, QPalette.ColorRole.HighlightedText, QColor("#FFFFFF"))
        palette.setColor(group, QPalette.ColorRole.Link, teal)
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, disabled)
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.WindowText, disabled)
    return palette
