"""Visual system for Long Core Control (light and dark themes).

Follows the UPB lab suite (UPbRPy Studio, filament, ID-TIMS Reduction): a cool
wallpaper with soft blue, teal and rose glows, glass panels with 10-16 px
radii, one blue accent for the current task, sentence-case labels, quiet
chips for facts, and a red reserved for stopping the instrument. Token names
are kept from the earlier theme so painters (twin, plots) read the same keys.
Asset URLs are resolved from this file so the stylesheet works regardless of
the working directory.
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
    # Semantic accents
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
    canvas_bg="#EEF2F8",
    canvas_glows=(
        (0.10, -0.10, 0.85, "#C9DBFF", 255),
        (1.00, 0.00, 0.75, "#C7F0E6", 255),
        (0.60, 1.10, 0.65, "#F3D9F7", 255),
    ),
    shadow_rgba=(31, 45, 80, 18),
    ink="#17202E",
    ink_soft="#2A3445",
    muted="#556172",
    faint="#7D8899",
    teal="#2F6FDE",
    teal_light="#DCE7FB",
    orange="#D9822B",
    orange_glow="#F3B36B",
    gold_bg="#FBEBC8",
    gold_ink="#7A4D05",
    gold_border="#E8C677",
    danger="#C2413B",
    danger_soft_bg="#F8DEDC",
    plot_card_bg=(255, 255, 255, 190),
    plot_card_border="#E1E6EE",
    plot_grid="#E6E9EF",
    plot_title="#17202E",
    plot_axis="#556172",
    plot_empty="#7D8899",
    plot_trace_x="#C2413B",
    plot_trace_y="#1D8A5B",
    plot_trace_z="#2F6FDE",
    plot_trace_intensity="#17202E",
    plot_dot_ring=(255, 255, 255, 220),
    rail_live_top="#E3EAF6",
    rail_live_mid="#D6DFEE",
    rail_live_bot="#C5D1E4",
    rail_sim="#EEF1F6",
    rail_sim_hatch=(47, 111, 222, 46),
    rail_none="#ECEFF4",
    rail_border="#9AA6B8",
    rail_groove=(23, 32, 46, 26),
    leader_fill="#DDE3EC",
    sample_fill_live="#2F6FDE",
    sample_fill_sim="#5B8FE6",
    tray_base="#EDF1F7",
    tray_outline="#17202E",
    inst_idle_fill="#F6F8FB",
    inst_idle_border="#9AA6B8",
    inst_idle_rib="#B7C0CE",
    af_active_fill="#FCE6CF",
    squid_active_fill="#D7F0E4",
    squid_idle_fill="#F0F4FA",
    squid_sense_fill=(29, 138, 91, 40),
    irm_done_fill="#E2EEFC",
    af_seg_idle_bg="#EEF1F6",
    af_seg_idle_fg="#556172",
    af_seg_idle_border="#D8DEE8",
    lamp_off_fill="#E6E9EF",
    target_pill_bg="#E4EDFD",
    target_pill_fg="#255FC4",
    target_halo=(255, 255, 255, 210),
    homing_bg="#FDF1DE",
    ruler_line="#BFC7D3",
    ruler_major="#7D8899",
    ruler_minor="#BFC7D3",
    guide_inst=(47, 111, 222, 70),
    guide_way=(125, 136, 153, 60),
    stem_rgba=(85, 97, 114, 100),
)

DARK_PALETTE = ThemePalette(
    mode=DARK_THEME,
    canvas_bg="#0C111B",
    canvas_glows=(
        (0.10, -0.10, 0.85, "#1D3263", 255),
        (1.00, 0.00, 0.75, "#0F4A45", 255),
        (0.60, 1.10, 0.65, "#3D1F4A", 255),
    ),
    shadow_rgba=(0, 0, 0, 70),
    ink="#E7ECF4",
    ink_soft="#CDD5E1",
    muted="#A3AEC0",
    faint="#7A879B",
    teal="#7AA7FF",
    teal_light="#1F2E4A",
    orange="#F0A05A",
    orange_glow="#F3B36B",
    gold_bg="#3E321A",
    gold_ink="#F3D28A",
    gold_border="#7A6330",
    danger="#FF7B72",
    danger_soft_bg="#4A2226",
    plot_card_bg=(22, 29, 43, 220),
    plot_card_border="#263043",
    plot_grid="#263043",
    plot_title="#E7ECF4",
    plot_axis="#A3AEC0",
    plot_empty="#7A879B",
    plot_trace_x="#FF7B72",
    plot_trace_y="#56D364",
    plot_trace_z="#7AA7FF",
    plot_trace_intensity="#E7ECF4",
    plot_dot_ring=(22, 29, 43, 235),
    rail_live_top="#24324A",
    rail_live_mid="#1E2A3F",
    rail_live_bot="#192335",
    rail_sim="#1A2232",
    rail_sim_hatch=(122, 167, 255, 50),
    rail_none="#171F2D",
    rail_border="#4A5A74",
    rail_groove=(231, 236, 244, 28),
    leader_fill="#2E3A50",
    sample_fill_live="#7AA7FF",
    sample_fill_sim="#5F8DE0",
    tray_base="#1C2638",
    tray_outline="#CDD5E1",
    inst_idle_fill="#182131",
    inst_idle_border="#4A5A74",
    inst_idle_rib="#3B4A61",
    af_active_fill="#4A3220",
    squid_active_fill="#17402F",
    squid_idle_fill="#192335",
    squid_sense_fill=(86, 211, 100, 45),
    irm_done_fill="#1D2E4D",
    af_seg_idle_bg="#182131",
    af_seg_idle_fg="#A3AEC0",
    af_seg_idle_border="#2C3A52",
    lamp_off_fill="#222C3E",
    target_pill_bg="#1F2E4A",
    target_pill_fg="#A5C3FF",
    target_halo=(12, 17, 27, 210),
    homing_bg="#3A2A18",
    ruler_line="#3B4A61",
    ruler_major="#7A879B",
    ruler_minor="#3B4A61",
    guide_inst=(122, 167, 255, 85),
    guide_way=(122, 135, 155, 65),
    stem_rgba=(163, 174, 192, 100),
)


_STYLE_TOKENS: dict[str, dict[str, str]] = {
    LIGHT_THEME: {
        "window_bg": "#EEF2F8",
        "ink": "#17202E",
        "ink_strong": "#17202E",
        "ink_secondary": "#556172",
        "ink_muted": "#66727F",
        "ink_disabled": "#9AA3B0",
        "surface_glass": "rgba(255, 255, 255, 140)",
        "surface_card": "rgba(255, 255, 255, 184)",
        "surface_rail": "rgba(255, 255, 255, 150)",
        "surface_input": "rgba(255, 255, 255, 200)",
        "surface_input_disabled": "rgba(255, 255, 255, 110)",
        "surface_hover": "rgba(47, 111, 222, 18)",
        "surface_pressed": "rgba(47, 111, 222, 31)",
        "surface_solid": "#FFFFFF",
        "border": "rgba(23, 32, 46, 26)",
        "border_strong": "rgba(23, 32, 46, 38)",
        "border_glass": "rgba(255, 255, 255, 190)",
        "accent": "#2F6FDE",
        "accent_hover": "#255FC4",
        "accent_soft": "rgba(47, 111, 222, 31)",
        "accent_soft_hover": "rgba(47, 111, 222, 46)",
        "on_accent": "#FFFFFF",
        "accent_disabled_bg": "rgba(47, 111, 222, 70)",
        "accent_disabled_fg": "rgba(255, 255, 255, 210)",
        "focus_ring": "#245FC9",
        "danger": "#C2413B",
        "danger_hover": "#A9352F",
        "danger_soft": "rgba(194, 65, 59, 28)",
        "danger_disabled_bg": "rgba(194, 65, 59, 70)",
        "success": "#1D8A5B",
        "success_soft": "rgba(29, 138, 91, 31)",
        "warning": "#9A6200",
        "warning_soft": "rgba(214, 152, 32, 38)",
        "neutral_soft": "rgba(23, 32, 46, 15)",
        "selection_bg": "rgba(47, 111, 222, 36)",
        "selection_fg": "#17202E",
        "row_hover": "rgba(47, 111, 222, 18)",
        "row_alt": "rgba(47, 111, 222, 8)",
        "table_header_bg": "rgba(255, 255, 255, 220)",
        "scroll_handle": "rgba(47, 111, 222, 46)",
        "scroll_hover": "#556172",
        "tooltip_bg": "#FFFFFF",
        "tooltip_fg": "#17202E",
        "mono_bg": "rgba(255, 255, 255, 170)",
        "dock_title_bg": "rgba(255, 255, 255, 210)",
        "dock_close_icon": "dock-close-light.svg",
        "dock_float_icon": "dock-float-light.svg",
    },
    DARK_THEME: {
        "window_bg": "#0C111B",
        "ink": "#E7ECF4",
        "ink_strong": "#F2F5FA",
        "ink_secondary": "#A3AEC0",
        "ink_muted": "#8D99AC",
        "ink_disabled": "#5F6B7E",
        "surface_glass": "rgba(255, 255, 255, 18)",
        "surface_card": "rgba(22, 29, 43, 200)",
        "surface_rail": "rgba(255, 255, 255, 16)",
        "surface_input": "rgba(22, 29, 43, 200)",
        "surface_input_disabled": "rgba(22, 29, 43, 110)",
        "surface_hover": "rgba(122, 167, 255, 26)",
        "surface_pressed": "rgba(122, 167, 255, 41)",
        "surface_solid": "#161D2B",
        "border": "rgba(255, 255, 255, 26)",
        "border_strong": "rgba(255, 255, 255, 38)",
        "border_glass": "rgba(255, 255, 255, 36)",
        "accent": "#7AA7FF",
        "accent_hover": "#A5C3FF",
        "accent_soft": "rgba(122, 167, 255, 41)",
        "accent_soft_hover": "rgba(122, 167, 255, 61)",
        "on_accent": "#0C111B",
        "accent_disabled_bg": "rgba(122, 167, 255, 60)",
        "accent_disabled_fg": "rgba(12, 17, 27, 170)",
        "focus_ring": "#A5C3FF",
        "danger": "#FF7B72",
        "danger_hover": "#FF968F",
        "danger_soft": "rgba(255, 123, 114, 36)",
        "danger_disabled_bg": "rgba(255, 123, 114, 60)",
        "success": "#56D364",
        "success_soft": "rgba(86, 211, 100, 31)",
        "warning": "#F3C969",
        "warning_soft": "rgba(243, 201, 105, 36)",
        "neutral_soft": "rgba(255, 255, 255, 20)",
        "selection_bg": "rgba(122, 167, 255, 46)",
        "selection_fg": "#F2F5FA",
        "row_hover": "rgba(122, 167, 255, 26)",
        "row_alt": "rgba(255, 255, 255, 8)",
        "table_header_bg": "rgba(22, 29, 43, 230)",
        "scroll_handle": "rgba(122, 167, 255, 61)",
        "scroll_hover": "#A3AEC0",
        "tooltip_bg": "#161D2B",
        "tooltip_fg": "#E7ECF4",
        "mono_bg": "rgba(12, 17, 27, 150)",
        "dock_title_bg": "rgba(28, 37, 54, 232)",
        "dock_close_icon": "dock-close-dark.svg",
        "dock_float_icon": "dock-float-dark.svg",
    },
}


_STYLE_TEMPLATE = r"""
QWidget { color: __ink__; background: transparent; font-family: "Segoe UI"; font-size: 13px; }
QMainWindow, QDialog, QMessageBox { background: __window_bg__; }
QStackedWidget, QLabel, QFrame { background: transparent; }
QScrollArea, QScrollArea > QWidget, QScrollArea > QWidget > QWidget { background: transparent; border: none; }
QWidget:disabled { color: __ink_disabled__; }

/* ---------- shell: menu bar, rail, content, status bar ---------- */
QMenuBar { background: transparent; border: none; padding: 2px 6px; }
QMenuBar::item { background: transparent; padding: 5px 10px; border-radius: 8px; }
QMenuBar::item:selected { background: __accent_soft__; }
QFrame#sidebar { background: __surface_rail__; border: 1px solid __border_glass__; border-radius: 16px; }
QFrame#contentBody { background: __surface_glass__; border: 1px solid __border_glass__; border-radius: 16px; }
QLabel#brand { font-size: 15px; font-weight: 700; }
QLabel#brandCaption { color: __ink_secondary__; font-size: 11px; }
QLabel#navSection { color: __ink_muted__; font-size: 11px; font-weight: 600; padding: 6px 10px 2px 10px; }
QPushButton[kind="nav"] {
    color: __ink_secondary__; background: transparent; border: 1px solid transparent;
    text-align: left; padding: 0 10px; min-height: 34px; border-radius: 10px; font-weight: 600;
}
QPushButton[kind="nav"]:hover { background: __row_hover__; color: __ink__; }
QPushButton[kind="nav"]:checked { background: __accent_soft__; color: __accent__; }
QPushButton[kind="nav"]:pressed { background: __surface_pressed__; }
QPushButton[kind="nav"]:focus:!checked { border: 1px solid __focus_ring__; }
QPushButton[kind="nav"]:checked:focus { border: 1px solid transparent; }
QFrame#sidebarSafety { background: __neutral_soft__; border: 1px solid __border__; border-radius: 12px; }
QFrame#sidebarSafety[hardware="enabled"] { background: __warning_soft__; border-color: __warning_soft__; }
QLabel#sidebarSafetyTitle { color: __ink__; font-size: 12px; font-weight: 700; }
QLabel#sidebarSafetyTitle[hardware="enabled"] { color: __warning__; }
QLabel#sidebarSafetyCopy { color: __ink_secondary__; font-size: 11px; }
QStatusBar { background: __surface_glass__; border: none; border-radius: 10px; color: __ink_secondary__; }
QStatusBar::item { border: none; }
QStatusBar QLabel { color: __ink_secondary__; padding: 0 6px; }

/* ---------- page headings & typography ---------- */
QLabel#pageTitle { color: __ink_strong__; font-size: 20px; font-weight: 700; }
QLabel#runPageTitle { color: __ink_strong__; font-size: 20px; font-weight: 700; }
QLabel#pageSubtitle { color: __ink_secondary__; font-size: 12px; }
QLabel#panelTitle { color: __ink__; font-size: 13px; font-weight: 600; }
QLabel#eyebrow { color: __ink_secondary__; font-size: 11px; font-weight: 600; }
QLabel#metricValue { color: __ink_strong__; font-size: 22px; font-weight: 700; }
QLabel#metricValue[mono="true"] { font-family: "Segoe UI"; }
QLabel#heroValue { color: __ink_strong__; font-size: 30px; font-weight: 700; }
QLabel#heroUnit { color: __ink_secondary__; font-size: 14px; font-weight: 600; }
QLabel#sectionTitle { color: __ink_strong__; font-size: 15px; font-weight: 700; padding-top: 6px; }
QLabel#fieldLabel { color: __ink_secondary__; font-size: 12px; font-weight: 600; }
QLabel#monoValue { color: __ink_strong__; font-family: "Cascadia Mono", "Consolas"; font-size: 12px; }
QLabel#monoStatus { color: __ink__; font-family: "Cascadia Mono", "Consolas"; font-size: 12px; }
QLabel#mutedNote, QLabel#secondaryText { color: __ink_secondary__; font-size: 12px; }
QLabel#statusLine { color: __ink_secondary__; font-size: 12px; font-weight: 600; }
QLabel#statusLine[level="ready"] { color: __success__; }
QLabel#statusLine[level="working"] { color: __accent__; }
QLabel#statusLine[level="warning"] { color: __warning__; }
QLabel#statusLine[level="error"] { color: __danger__; }
QLabel#stepBadge {
    color: __accent__; background: __accent_soft__; border-radius: 9px;
    min-width: 18px; max-width: 18px; min-height: 18px; max-height: 18px;
    font-size: 11px; font-weight: 700;
}
QLabel#stepPreview {
    color: __ink__; background: __neutral_soft__; border-radius: 8px;
    padding: 5px 9px; font-size: 12px;
}
QLabel#stepPreview[level="warning"] { color: __warning__; background: __warning_soft__; }
QLabel#detailKey { color: __ink_secondary__; font-size: 11px; font-weight: 600; }
QLabel#detailValue { color: __ink__; font-size: 12px; }
QLabel#emptyOverlay { color: __ink_secondary__; font-size: 13px; padding: 18px; background: transparent; }
QLabel#runStateValue { color: __ink__; font-size: 22px; font-weight: 700; }
QLabel#runStateValue[stateKind="running"] { color: __accent__; }
QLabel#runStateValue[stateKind="paused"] { color: __warning__; }
QLabel#runStateValue[stateKind="stopping"] { color: __warning__; }
QLabel#runStateValue[stateKind="completed"] { color: __success__; }
QLabel#runStateValue[stateKind="aborted"] { color: __danger__; }
QLabel#runStateValue[stateKind="failed"] { color: __danger__; }

/* ---------- chips (facts and states) ---------- */
QLabel#modeBadge, QLabel#modeBadgeLive, QLabel#statusPill, QLabel#statusGood, QLabel#statusOff,
QLabel#chip, QLabel#twinProvChip, QLabel#twinPill, QLabel#twinAlarmChip {
    border-radius: 9px; padding: 3px 10px; font-size: 12px; font-weight: 600;
    color: __ink_secondary__; background: __neutral_soft__;
}
QLabel#modeBadgeLive { color: __warning__; background: __warning_soft__; }
QLabel#statusPill[state="live"], QLabel#chip[tone="accent"], QLabel#twinProvChip[state="live"],
QLabel#twinPill[kind="teal"] { color: __accent__; background: __accent_soft__; }
QLabel#statusPill[state="simulated"], QLabel#chip[tone="warning"], QLabel#twinProvChip[state="simulated"],
QLabel#twinPill[kind="warn"], QLabel#twinPill[kind="uncal"], QLabel#twinAlarmChip[severity="warning"] {
    color: __warning__; background: __warning_soft__;
}
QLabel#statusPill[state="stale"], QLabel#chip[tone="danger"], QLabel#twinProvChip[state="stale"],
QLabel#twinPill[kind="danger"], QLabel#twinAlarmChip[severity="fault"] { color: __danger__; background: __danger_soft__; }
QLabel#statusGood, QLabel#chip[tone="success"], QLabel#twinPill[kind="good"],
QLabel#twinAlarmChip[severity="ok"] { color: __success__; background: __success_soft__; }
QLabel#twinPill[kind="active"] { color: __on_accent__; background: __accent__; }

/* ---------- buttons ---------- */
QPushButton, QToolButton {
    min-height: 32px; border: 1px solid __border__; border-radius: 10px;
    padding: 0 14px; background: __surface_input__; color: __ink__; font-weight: 600;
}
QPushButton:hover, QToolButton:hover { background: __row_hover__; border-color: __accent__; }
QPushButton:pressed, QToolButton:pressed { background: __accent_soft__; }
QPushButton:focus, QToolButton:focus { border: 1px solid __focus_ring__; }
QPushButton:checked, QToolButton:checked { background: __accent_soft__; color: __accent__; border-color: __accent_soft__; }
QPushButton[kind="primary"] { color: __on_accent__; background: __accent__; border-color: __accent__; }
QPushButton[kind="primary"]:hover { background: __accent_hover__; border-color: __accent_hover__; }
QPushButton[kind="primary"]:focus { border: 2px solid __focus_ring__; }
QPushButton[kind="danger"], QPushButton[kind="stop"] { color: #FFFFFF; background: __danger__; border-color: __danger__; }
QPushButton[kind="danger"]:hover, QPushButton[kind="stop"]:hover { background: __danger_hover__; border-color: __danger_hover__; }
QPushButton[kind="stop"] { min-height: 44px; border-radius: 12px; font-size: 15px; font-weight: 700; padding: 0 22px; }
QPushButton[kind="dangerOutline"] { color: __danger__; border-color: __danger_soft__; }
QPushButton[kind="dangerOutline"]:hover { background: __danger_soft__; border-color: __danger__; }
QPushButton[kind="tertiary"] { background: transparent; border-color: transparent; color: __ink_secondary__; }
QPushButton[kind="tertiary"]:hover { background: __row_hover__; color: __ink__; }
QPushButton[kind="segment"] { border-radius: 8px; min-height: 28px; padding: 0 12px; background: transparent; border-color: transparent; color: __ink_secondary__; }
QPushButton[kind="segment"]:checked { background: __accent_soft__; color: __accent__; }
QPushButton[kind="segment"]:hover { background: __row_hover__; }
QFrame#segmentGroup { background: __surface_input__; border: 1px solid __border__; border-radius: 10px; }
QPushButton#compactButton, QPushButton#themeToggle { min-height: 26px; border-radius: 9px; padding: 0 10px; font-size: 12px; }
QPushButton#panelsButton { padding-right: 26px; }
QPushButton#panelsButton::menu-indicator {
    image: url(__ASSETS_DIR__/chevron-down.png);
    subcontrol-origin: padding;
    subcontrol-position: right center;
    right: 9px;
    width: 10px;
    height: 6px;
}
QPushButton:disabled, QToolButton:disabled { color: __ink_disabled__; background: __surface_input_disabled__; border-color: __border__; }
QPushButton[kind="primary"]:disabled { color: __accent_disabled_fg__; background: __accent_disabled_bg__; border-color: transparent; }
QPushButton[kind="danger"]:disabled, QPushButton[kind="stop"]:disabled { color: rgba(255,255,255,200); background: __danger_disabled_bg__; border-color: transparent; }

/* ---------- inputs ---------- */
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QPlainTextEdit, QTextEdit {
    background: __surface_input__; border: 1px solid __border__; border-radius: 10px;
    padding: 5px 9px; selection-background-color: __selection_bg__; selection-color: __selection_fg__; color: __ink__;
}
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox { min-height: 22px; }
QComboBox { padding-right: 26px; }
QSpinBox, QDoubleSpinBox { padding-right: 24px; }
QPlainTextEdit[console="true"] {
    background: __mono_bg__; font-family: "Cascadia Mono", "Consolas"; font-size: 12px; padding: 8px 10px;
}
QLineEdit:hover, QComboBox:hover, QSpinBox:hover, QDoubleSpinBox:hover, QPlainTextEdit:hover { border-color: __border_strong__; }
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QPlainTextEdit:focus { border-color: __accent__; }
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled, QPlainTextEdit:disabled {
    background: __surface_input_disabled__; color: __ink_disabled__;
}
QComboBox::drop-down { border: none; width: 24px; subcontrol-origin: padding; subcontrol-position: top right; }
QComboBox::down-arrow { image: url(__ASSETS_DIR__/chevron-down.png); width: 11px; height: 7px; }
QComboBox::down-arrow:disabled { image: url(__ASSETS_DIR__/chevron-down-disabled.png); }
QComboBox QAbstractItemView {
    background: __surface_solid__; border: 1px solid __border__; border-radius: 10px; padding: 5px;
    selection-background-color: __accent_soft__; selection-color: __accent__; color: __ink__; outline: 0;
}
QComboBox QAbstractItemView::item { min-height: 26px; padding: 0 8px; border-radius: 6px; }
QSpinBox::up-button, QDoubleSpinBox::up-button {
    subcontrol-origin: border; subcontrol-position: top right; width: 22px; margin: 2px 2px 0 0; border: none; border-radius: 6px;
}
QSpinBox::down-button, QDoubleSpinBox::down-button {
    subcontrol-origin: border; subcontrol-position: bottom right; width: 22px; margin: 0 2px 2px 0; border: none; border-radius: 6px;
}
QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover,
QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover { background: __accent_soft__; }
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow { image: url(__ASSETS_DIR__/chevron-up.png); width: 10px; height: 6px; }
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow { image: url(__ASSETS_DIR__/chevron-down.png); width: 10px; height: 6px; }
QSpinBox::up-arrow:disabled, QDoubleSpinBox::up-arrow:disabled,
QSpinBox::down-arrow:disabled, QDoubleSpinBox::down-arrow:disabled { image: none; }
QCheckBox, QRadioButton { spacing: 8px; color: __ink__; background: transparent; }
QCheckBox::indicator, QRadioButton::indicator {
    width: 16px; height: 16px; border: 1px solid __border_strong__; border-radius: 5px; background: __surface_input__;
}
QRadioButton::indicator { border-radius: 8px; }
QCheckBox::indicator:hover, QRadioButton::indicator:hover { border-color: __accent__; }
QCheckBox::indicator:checked { image: url(__ASSETS_DIR__/check-white.png); background: __accent__; border-color: __accent__; }
QRadioButton::indicator:checked { background: __accent__; border: 4px solid __surface_solid__; }

/* ---------- panels, cards, groups, tabs, splitters ---------- */
QFrame#workPanel, QFrame#metricCard, QFrame#twinCard, QFrame#twinSchematicCard, QFrame#twinAlarmBar {
    background: __surface_card__; border: 1px solid __border_glass__; border-radius: 12px;
}
QFrame#metricCard[tone="rust"], QFrame#metricCard[tone="gold"], QFrame#metricCard[tone="slate"],
QFrame#twinCard[tone="rust"], QFrame#twinCard[tone="gold"], QFrame#twinCard[tone="slate"] { border-top: 1px solid __border_glass__; }
QFrame#safetyCard, QFrame#noticeCard { background: __warning_soft__; border: none; border-radius: 12px; }
QFrame#noticeCard[tone="danger"] { background: __danger_soft__; }
QFrame#noticeCard[tone="accent"] { background: __accent_soft__; }
QFrame#noticeCard[tone="success"] { background: __success_soft__; }
QLabel#safetyTitle { color: __warning__; font-size: 12px; font-weight: 700; }
QFrame#divider { background: __border__; border: none; max-height: 1px; min-height: 1px; }
QGroupBox {
    background: __surface_card__; border: 1px solid __border_glass__; border-radius: 12px;
    margin-top: 20px; padding: 12px 12px 10px 12px; font-weight: 600; font-size: 13px;
}
QGroupBox::title { subcontrol-origin: margin; left: 6px; padding: 0 4px; color: __ink__; background: transparent; }
QTabWidget::pane { background: __surface_card__; border: 1px solid __border_glass__; border-radius: 12px; top: -1px; }
QTabBar { background: transparent; }
QTabBar::tab {
    background: transparent; color: __ink_secondary__; border: none; border-radius: 9px;
    padding: 6px 12px; margin: 2px 2px 6px 0; font-weight: 600;
}
QTabBar::tab:selected { background: __accent_soft__; color: __accent__; }
QTabBar::tab:hover:!selected { background: __row_hover__; color: __ink__; }
QSplitter::handle { background: transparent; border-radius: 3px; }
QSplitter::handle:vertical { height: 6px; }
QSplitter::handle:horizontal { width: 6px; }
QSplitter::handle:hover { background: __accent_soft__; }

/* ---------- dockable page panels ---------- */
DockArea { background: transparent; }
DockArea::separator, QMainWindow::separator {
    background: transparent; width: 8px; height: 8px; border-radius: 4px;
}
DockArea::separator:hover, QMainWindow::separator:hover { background: __accent_soft__; }
QDockWidget {
    color: __ink__; font-size: 13px; font-weight: 600;
    titlebar-close-icon: url(__ASSETS_DIR__/__dock_close_icon__);
    titlebar-normal-icon: url(__ASSETS_DIR__/__dock_float_icon__);
}
QDockWidget::title {
    text-align: left;
    background: __dock_title_bg__;
    border: 1px solid __border_glass__;
    border-bottom: 1px solid __border__;
    border-top-left-radius: 12px;
    border-top-right-radius: 12px;
    padding: 6px 52px 6px 12px;
}
QDockWidget::close-button, QDockWidget::float-button {
    border: none;
    border-radius: 6px;
    background: transparent;
    padding: 0px;
    icon-size: 14px;
}
QDockWidget::close-button:hover, QDockWidget::float-button:hover { background: __row_hover__; }
QDockWidget::close-button:pressed, QDockWidget::float-button:pressed { background: __accent_soft__; }
QFrame#dockBody {
    background: __surface_card__;
    border: 1px solid __border_glass__;
    border-top: none;
    border-bottom-left-radius: 12px;
    border-bottom-right-radius: 12px;
}
DockArea QTabBar { qproperty-drawBase: 0; }
DockArea QTabBar::tab {
    background: __neutral_soft__; color: __ink_secondary__; border: none; border-radius: 8px;
    padding: 5px 12px; margin: 0 4px 4px 0; font-weight: 600; font-size: 12px;
}
DockArea QTabBar::tab:selected { background: __accent_soft__; color: __accent__; }
DockArea QTabBar::tab:hover:!selected { background: __row_hover__; color: __ink__; }

/* ---------- tables and lists ---------- */
QTableWidget, QTableView, QListWidget, QListView, QTreeView {
    background: __surface_input__; border: 1px solid __border__; border-radius: 10px;
    gridline-color: __border__; alternate-background-color: __row_alt__;
    selection-background-color: __selection_bg__; selection-color: __selection_fg__; color: __ink__; outline: 0;
}
QTableWidget::item, QTableView::item { padding: 3px 8px; border: none; }
QTableWidget::item:hover, QListWidget::item:hover { background: __row_hover__; }
/* Paint selected cells here: left to the native Windows 11 style, every cell of a
   selected row gets a short accent bar at its left edge. */
QTableWidget::item:selected, QTableView::item:selected { background: __selection_bg__; color: __selection_fg__; }
QListWidget::item { padding: 6px 8px; border-radius: 8px; }
QListWidget::item:selected { background: __accent_soft__; color: __accent__; }
QHeaderView { background: transparent; }
QHeaderView::section {
    background: __table_header_bg__; color: __ink_secondary__; border: none;
    border-bottom: 1px solid __border__; padding: 6px 8px; font-weight: 600; font-size: 12px;
}
QTableCornerButton::section { background: __table_header_bg__; border: none; }

/* ---------- progress ---------- */
QProgressBar {
    background: __accent_soft__; border: none; border-radius: 4px; max-height: 8px; min-height: 8px;
    text-align: center; color: transparent;
}
QProgressBar::chunk { background: __accent__; border-radius: 4px; }

/* ---------- scrollbars ---------- */
QScrollBar:vertical { background: transparent; width: 9px; margin: 4px 1px; }
QScrollBar:horizontal { background: transparent; height: 9px; margin: 1px 4px; }
QScrollBar::handle { background: __scroll_handle__; border-radius: 3px; }
QScrollBar::handle:vertical { min-height: 28px; }
QScrollBar::handle:horizontal { min-width: 28px; }
QScrollBar::handle:hover { background: __scroll_hover__; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; border: none; background: transparent; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }

/* ---------- menus and tooltips ---------- */
QMenu { background: __surface_solid__; border: 1px solid __border__; border-radius: 10px; padding: 6px; color: __ink__; }
QMenu::item { padding: 7px 28px 7px 12px; border-radius: 7px; }
QMenu::item:selected { background: __accent_soft__; color: __accent__; }
QMenu::item:disabled { color: __ink_disabled__; }
QMenu::separator { height: 1px; background: __border__; margin: 5px 8px; }
QToolTip { background: __tooltip_bg__; color: __tooltip_fg__; border: 1px solid __border__; border-radius: 8px; padding: 6px 9px; font-size: 12px; }

/* ---------- updates ---------- */
QToolButton#CheckUpdatesButton { min-height: 0; background: __surface_input__; border: 1px solid __border__; border-radius: 13px; padding: 0; }
QToolButton#CheckUpdatesButton:hover { background: __row_hover__; border-color: __accent__; }
UpdatePopover, QFrame#UpdatePopover, QFrame#WhatsNewCard { background: __surface_solid__; color: __ink__; border: 1px solid __border__; }
QMessageBox QLabel { color: __ink__; background: transparent; }

/* ---------- instrument twin ---------- */
QLabel#twinTitle { color: __ink_strong__; font-size: 20px; font-weight: 700; }
QLabel#twinCompactTitle { color: __ink_strong__; font-size: 14px; font-weight: 700; }
QLabel#twinSubtitle { color: __ink_secondary__; font-size: 12px; }
QLabel#twinMonoSummary { color: __ink_secondary__; font-size: 12px; }
QLabel#twinHeroValue { color: __ink_strong__; font-size: 20px; font-weight: 700; }
QLabel#twinKey { color: __ink_secondary__; font-size: 12px; }
QLabel#twinVal { color: __ink__; font-size: 12px; font-weight: 600; }
QLabel#twinValStrong { color: __ink_strong__; font-size: 13px; font-weight: 700; }
QLabel#twinMono { color: __ink_strong__; font-family: "Cascadia Mono", "Consolas"; font-size: 12px; }
QLabel#twinSecondary, QLabel#twinNote { color: __ink_secondary__; font-size: 11px; }
"""


def normalize_theme(value: object) -> str:
    """Return 'dark' or 'light' for any persisted setting value."""
    return DARK_THEME if str(value or "").strip().lower() == DARK_THEME else LIGHT_THEME


def style_token(name: str, theme: str | None = None) -> str:
    """Return one stylesheet token (for widgets that paint with QPainter)."""
    mode = _ACTIVE_THEME if theme is None else normalize_theme(theme)
    return _STYLE_TOKENS[mode][name]


def build_stylesheet(theme: str = LIGHT_THEME) -> str:
    """Render the full application stylesheet for the requested theme."""
    mode = normalize_theme(theme)
    qss = _STYLE_TEMPLATE
    # Longest keys first so a token never matches inside a longer one.
    for key, value in sorted(_STYLE_TOKENS[mode].items(), key=lambda item: -len(item[0])):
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
        surface, base, ink = QColor("#161D2B"), QColor("#121926"), QColor("#E7ECF4")
        hover, border, accent = QColor("#1F2A3D"), QColor("#2C3A52"), QColor("#7AA7FF")
        link, disabled = QColor("#A5C3FF"), QColor("#5F6B7E")
    else:
        surface, base, ink = QColor("#FFFFFF"), QColor("#F8FAFD"), QColor("#17202E")
        hover, border, accent = QColor("#EEF3FC"), QColor("#D5DBE5"), QColor("#2F6FDE")
        link, disabled = QColor("#255FC4"), QColor("#9AA3B0")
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
        palette.setColor(group, QPalette.ColorRole.Link, link)
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, disabled)
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.WindowText, disabled)
    return palette
