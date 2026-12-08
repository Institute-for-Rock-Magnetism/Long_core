"""Visual system for the desktop application.

ASC Oven Control palette with translucent glass surfaces over a diffused canvas. Asset URLs are resolved from this file so the
stylesheet works regardless of the working directory.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtGui import QColor, QPalette

_ASSETS = (Path(__file__).resolve().parent / "assets").as_posix()

APP_STYLE = r"""
/* ---------- palette ----------
   window bg        #f5f4f1
   surface          #ffffff
   border           #e2e0da / strong #d3d0c8
   ink              #17313B
   ink-secondary    #52666D   (7.6:1 on white)
   sidebar          #102A36
   sidebar ink      #b9d5d0   (7.1:1 on sidebar)
   accent           #C76532
   teal             #2d6970
   danger           #b3422f
   selection        #d7e8e6
*/

QWidget { color: #17313B; background: transparent; font: 13px "Segoe UI"; }
QDialog { background: #F3F0E8; }
QTabWidget::pane { background: rgba(255, 254, 250, 190); border: 1px solid white; border-radius: 14px; }
QTabBar::tab { background: #E9E5DA; padding: 9px 14px; border-radius: 10px; margin: 3px; }
QTabBar::tab:selected { background: #F4A261; }
QMainWindow { background: #F3F0E8; }
QStackedWidget, QFrame#contentBody { background: transparent; }
QLabel, QFrame { background: transparent; }
QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; border: none; }
QWidget:disabled { color: #79817f; }

/* ---------- sidebar ---------- */
QFrame#sidebar { background: rgba(16, 42, 54, 242); border: 1px solid rgba(255, 255, 255, 40); border-radius: 22px; }
QFrame#topbar { background: rgba(255, 254, 250, 170); border: 1px solid rgba(255, 255, 255, 220); border-radius: 18px; }
QLabel#brandMark { color: #102A36; background: #F4A261; border-radius: 12px; font: 800 14px "Segoe UI"; min-width: 42px; min-height: 42px; max-width: 42px; max-height: 42px; }
QLabel#brand { color: #ffffff; font: 750 18px "Segoe UI"; letter-spacing: 1px; }
QLabel#brandCaption { color: #a9cbc6; font: 650 9px "Segoe UI"; letter-spacing: 1px; }
QLabel#navSection { color: #78a39e; font: 700 9px "Segoe UI"; letter-spacing: 1px; padding: 0 12px 3px 12px; }
QLabel#sidebarSafetyTitle { color: #f0c47e; font: 750 9px "Segoe UI"; letter-spacing: 1px; }
QLabel#sidebarSafetyCopy { color: #d8e7e4; font-size: 11px; }
QFrame#sidebarSafety { background: #174951; border: 1px solid #286069; border-radius: 11px; }
QLabel#topEyebrow { color: #6a7977; font: 700 9px "Segoe UI"; letter-spacing: 1px; }
QLabel#topLocation { color: #193b40; font: 700 16px "Segoe UI"; }
QLabel#pageTitle { color: #102A36; font: 750 31px "Segoe UI"; }
QLabel#pageSubtitle { color: #4d605d; font-size: 13px; padding-bottom: 2px; }
QLabel#eyebrow { color: #52666D; font: 700 10px "Segoe UI"; letter-spacing: 1px; }
QLabel#metricValue { color: #102A36; font: 700 27px "Segoe UI"; }
QLabel#sectionTitle { color: #102A36; font: 700 18px "Segoe UI"; padding-top: 8px; }

/* ---------- badges ---------- */
QLabel#modeBadge { color: #5c4100; background: #f6d98a; border-radius: 12px; padding: 4px 12px; font-weight: 700; font-size: 11px; }
QLabel#modeBadgeLive { color: #ffffff; background: #b3422f; border-radius: 12px; padding: 4px 12px; font-weight: 700; font-size: 11px; }
QLabel#statusGood { color: #174d40; background: #d9efe6; border-radius: 10px; padding: 3px 10px; font-weight: 700; }
QLabel#statusOff { color: #525d5c; background: #e9e8e3; border-radius: 10px; padding: 3px 10px; font-weight: 700; }

/* ---------- buttons ---------- */
QPushButton {
    min-height: 34px; border: 1px solid #d3d0c8; border-radius: 17px;
    padding: 0 16px; background: rgba(255, 254, 250, 230); font-weight: 600;
}
QPushButton:hover { background: #faf9f6; border-color: #bfbbb1; }
QPushButton:pressed { background: #f0eee8; }
QPushButton:focus { border: 2px solid #8fb5b3; }
QPushButton[kind="primary"] { color: #ffffff; background: #C76532; border-color: #C76532; }
QPushButton[kind="primary"]:hover { background: #AE5226; border-color: #AE5226; }
QPushButton[kind="primary"]:pressed { background: #963c10; }
QPushButton[kind="primary"]:focus { border: 2px solid #f2b596; }
QPushButton[kind="danger"] { color: #ffffff; background: #b3422f; border-color: #b3422f; }
QPushButton[kind="danger"]:hover { background: #a03727; }
QPushButton[kind="danger"]:pressed { background: #8d2d1f; }
QPushButton[kind="nav"] {
    color: #cfe0dc; background: transparent; border: 1px solid transparent; text-align: left;
    padding: 0 14px; min-height: 35px; border-radius: 11px; font-weight: 600;
}
QPushButton[kind="nav"]:hover { background: #17454c; }
QPushButton[kind="nav"]:checked { color: #102A36; background: #F4A261; border-color: #F4A261; }
QPushButton:disabled { color: #79817f; background: #ecebe6; border-color: #dedcd5; }
QPushButton[kind="primary"]:disabled, QPushButton[kind="danger"]:disabled {
    color: #f3e9e4; background: #dfb3a3; border-color: #dfb3a3;
}

/* ---------- input fields ---------- */
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QPlainTextEdit {
    background: rgba(255, 254, 250, 230); border: 1px solid #d3d0c8; border-radius: 12px;
    padding: 6px 10px; selection-background-color: #2d6970;
    selection-color: #ffffff;
}
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox { color: #17313B; }
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox { min-height: 23px; }
QPlainTextEdit[console="true"] {
    color: #edf5f2; background: #17383e; border-color: #3d777b;
    font: 12px "Consolas"; padding: 11px; selection-background-color: #C76532;
}
QPlainTextEdit[console="true"]:focus { border: 2px solid #4a8588; padding: 10px; }
QLineEdit:hover, QComboBox:hover, QSpinBox:hover, QDoubleSpinBox:hover,
QPlainTextEdit:hover { border-color: #b9b5ab; }
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus,
QPlainTextEdit:focus { border: 2px solid #2d6970; padding: 5px 9px; }
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled,
QDoubleSpinBox:disabled, QPlainTextEdit:disabled {
    background: #f1f0ec; color: #8d9492; border-color: #e2e0da;
}

/* ---------- combo box (custom chevron, rounded popup) ---------- */
QComboBox::drop-down { border: none; width: 28px; }
QComboBox::down-arrow { image: url(__ASSETS_DIR__/chevron-down.png); width: 12px; height: 8px; }
QComboBox::down-arrow:disabled { image: url(__ASSETS_DIR__/chevron-down-disabled.png); }
QComboBox QAbstractItemView {
    background: rgba(255, 254, 250, 230); border: 1px solid #d3d0c8; border-radius: 12px;
    padding: 5px; selection-background-color: #d7e8e6; selection-color: #102A36;
    outline: 0;
}
QComboBox QAbstractItemView::item { min-height: 26px; padding: 0 8px; border-radius: 6px; }

/* ---------- spin boxes (macOS-style stepper) ---------- */
QSpinBox::up-button, QDoubleSpinBox::up-button {
    subcontrol-origin: border; subcontrol-position: top right;
    width: 22px; border: none; border-left: 1px solid #e2e0da;
    border-top-right-radius: 8px; background: #f7f6f2;
}
QSpinBox::down-button, QDoubleSpinBox::down-button {
    subcontrol-origin: border; subcontrol-position: bottom right;
    width: 22px; border: none; border-left: 1px solid #e2e0da;
    border-bottom-right-radius: 8px; background: #f7f6f2;
}
QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover,
QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover { background: #ecebe6; }
QSpinBox::up-button:pressed, QDoubleSpinBox::up-button:pressed,
QSpinBox::down-button:pressed, QDoubleSpinBox::down-button:pressed { background: #e0dfd9; }
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow { image: url(__ASSETS_DIR__/chevron-up.png); width: 12px; height: 8px; }
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow { image: url(__ASSETS_DIR__/chevron-down.png); width: 12px; height: 8px; }
QSpinBox::up-arrow:disabled, QDoubleSpinBox::up-arrow:disabled,
QSpinBox::down-arrow:disabled, QDoubleSpinBox::down-arrow:disabled { image: none; }

/* ---------- cards and groups ---------- */
QFrame#metricCard {
    background: rgba(255, 254, 250, 190); border: 1px solid rgba(255, 255, 255, 240); border-top: 3px solid #247078; border-radius: 18px;
}
QFrame#metricCard[tone="rust"] { border-top-color: #C76532; }
QFrame#metricCard[tone="gold"] { border-top-color: #c38b20; }
QFrame#metricCard[tone="slate"] { border-top-color: #637673; }
QFrame#safetyCard { background: #fff8ea; border: 1px solid #e8cf9f; border-left: 4px solid #c38b20; border-radius: 12px; }
QLabel#safetyTitle { color: #8a5314; font: 750 11px "Segoe UI"; letter-spacing: 1px; }
QGroupBox {
    background: rgba(255, 254, 250, 190); border: 1px solid rgba(255, 255, 255, 245); border-radius: 18px;
    margin-top: 12px; padding: 18px 14px 14px 14px; font-weight: 700; font-size: 13px;
}
QGroupBox::title { subcontrol-origin: margin; left: 14px; padding: 0 6px; color: #30484c; background: rgba(255, 254, 250, 190); }

/* ---------- tables ---------- */
QTableWidget {
    background: rgba(255, 254, 250, 190); border: 1px solid #ddd9cf; border-radius: 11px;
    gridline-color: #ebe7de; alternate-background-color: #f5f3ed;
    selection-background-color: #d7e8e6; selection-color: #102A36;
}
QTableWidget::item { padding: 4px 8px; }
QHeaderView::section {
    background: #e9e6de; color: #3f5659; border: none;
    border-right: 1px solid #e5e2db; border-bottom: 1px solid #e2e0da;
    padding: 9px 8px; font-weight: 700; font-size: 12px;
}
QTableCornerButton::section { background: #f2f0eb; border: none; border-right: 1px solid #e5e2db; }
QTableWidget QTableCornerButton::section { border-top-left-radius: 10px; }

/* ---------- progress ---------- */
QProgressBar {
    background: #dedbd3; border: none; border-radius: 7px; height: 14px;
    text-align: center; color: #17313B; font-size: 10px; font-weight: 700;
}
QProgressBar::chunk { background: #C76532; border-radius: 7px; }

/* ---------- scrollbars ---------- */
QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
QScrollBar::handle:vertical { background: #c6c3bb; border-radius: 4px; min-height: 30px; }
QScrollBar::handle:vertical:hover { background: #a9a69d; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 2px; }
QScrollBar::handle:horizontal { background: #c6c3bb; border-radius: 4px; min-width: 30px; }
QScrollBar::handle:horizontal:hover { background: #a9a69d; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }

/* ---------- menus and tooltips ---------- */
QMenu {
    background: rgba(255, 254, 250, 230); border: 1px solid #e2e0da; border-radius: 10px;
    padding: 6px; color: #17313B;
}
QMenu::item { padding: 7px 28px 7px 14px; border-radius: 7px; }
QMenu::item:selected { background: #eef4f2; color: #102A36; }
QMenu::separator { height: 1px; background: #e8e6e0; margin: 5px 8px; }
QToolTip {
    background: #1f2d30; color: #f4f2ec; border: none; border-radius: 6px;
    padding: 6px 10px; font-size: 12px;
}

/* ---------- updates ---------- */
QToolButton#CheckUpdatesButton {
    background: rgba(255, 254, 250, 220); border: 1px solid #d3d0c8;
    border-radius: 14px; padding: 0;
}
QToolButton#CheckUpdatesButton:hover { background: #faf9f6; border-color: #bfbbb1; }
QToolButton#CheckUpdatesButton:pressed { background: #eceae3; }
QToolButton#CheckUpdatesButton:focus { border: 2px solid #8fb5b3; }
UpdatePopover, QFrame#UpdatePopover, QFrame#WhatsNewCard {
    background: #FCFAF5; color: #17313B; border: 1px solid #d3d0c8;
}
QCheckBox { spacing: 8px; }
QCheckBox::indicator {
    width: 15px; height: 15px; border: 1px solid #b9b5ab; border-radius: 4px;
    background: #ffffff;
}
QCheckBox::indicator:hover { border-color: #2d6970; }
QCheckBox::indicator:checked { background: #C76532; border: 2px solid #f4d8c8; }

/* ---------- misc ---------- */
QMessageBox { background: #f5f4f1; }
QMessageBox QLabel { color: #17313B; background: transparent; }
QStatusBar { background: transparent; color: #52666D; }
QListWidget, QListView { background: rgba(255, 254, 250, 230); border: 1px solid #e2e0da; border-radius: 11px; }

/* ---------- instrument twin ---------- */
QLabel#twinTitle { color: #102A36; font: 750 25px "Segoe UI"; }
QLabel#twinSubtitle { color: #4d605d; font: 12px "Segoe UI"; }
QFrame#twinSchematicCard {
    background: rgba(255, 254, 250, 210);
    border: 1px solid rgba(255, 255, 255, 245);
    border-radius: 18px;
}
QFrame#twinCard {
    background: rgba(255, 254, 250, 195);
    border: 1px solid rgba(255, 255, 255, 240);
    border-top: 3px solid #2d6970;
    border-radius: 16px;
}
QFrame#twinCard[tone="rust"] { border-top-color: #C76532; }
QFrame#twinCard[tone="gold"] { border-top-color: #c38b20; }
QFrame#twinCard[tone="slate"] { border-top-color: #637673; }
QLabel#twinHeroValue { color: #102A36; font: 700 21px "Segoe UI"; }
QLabel#twinKey { color: #52666D; font: 600 11px "Segoe UI"; }
QLabel#twinVal { color: #17313B; font: 600 11px "Segoe UI"; }
QLabel#twinValStrong { color: #102A36; font: 700 12px "Segoe UI"; }
QLabel#twinMono { color: #102A36; font: 600 11px "Consolas"; }
QLabel#twinSecondary { color: #63767a; font: 10px "Consolas"; }
QLabel#twinNote { color: #63767a; font: 10px "Segoe UI"; }
QLabel#twinProvChip {
    border-radius: 10px; padding: 3px 9px; font: 700 10px "Segoe UI";
    color: #525d5c; background: #e9e8e3;
}
QLabel#twinProvChip[state="live"] { color: #ffffff; background: #2d6970; }
QLabel#twinProvChip[state="simulated"] { color: #5c4100; background: #f6d98a; }
QLabel#twinProvChip[state="stale"] { color: #ffffff; background: #b3422f; }
QLabel#twinProvChip[state="none"] { color: #525d5c; background: #e9e8e3; }
QLabel#twinPill {
    border-radius: 8px; padding: 2px 7px; font: 700 10px "Segoe UI";
    color: #525d5c; background: #e9e8e3;
}
QLabel#twinPill[kind="good"] { color: #174d40; background: #d9efe6; }
QLabel#twinPill[kind="teal"] { color: #ffffff; background: #2d6970; }
QLabel#twinPill[kind="active"] { color: #ffffff; background: #C76532; }
QLabel#twinPill[kind="warn"] { color: #5c4100; background: #f6d98a; }
QLabel#twinPill[kind="danger"] { color: #ffffff; background: #b3422f; }
QLabel#twinPill[kind="uncal"] { color: #7a4b00; background: #f9e6b3; border: 1px solid #e3c274; }
QFrame#twinAlarmBar {
    background: rgba(255, 254, 250, 195);
    border: 1px solid rgba(255, 255, 255, 240);
    border-radius: 14px;
}
QLabel#twinAlarmChip {
    border-radius: 9px; padding: 3px 9px; font: 700 11px "Segoe UI";
    color: #52666D; background: #eceae4;
}
QLabel#twinAlarmChip[severity="ok"] { color: #174d40; background: #d9efe6; }
QLabel#twinAlarmChip[severity="fault"] { color: #ffffff; background: #b3422f; }
QLabel#twinAlarmChip[severity="warning"] { color: #5c4100; background: #f6d98a; }
QLabel#twinAlarmChip[severity="info"] { color: #4d5f64; background: #eae8e1; }
"""

APP_STYLE = APP_STYLE.replace("__ASSETS_DIR__", _ASSETS)


def update_control_palette() -> QPalette:
    """Opaque light-surface palette for the vendored update button and popover."""
    palette = QPalette()
    surface = QColor("#FCFAF5")
    ink = QColor("#17313B")
    hover = QColor("#EFECE4")
    border = QColor("#B9B5AB")
    accent = QColor("#C76532")
    teal = QColor("#2D6970")
    for group in (QPalette.ColorGroup.Active, QPalette.ColorGroup.Inactive, QPalette.ColorGroup.Disabled):
        palette.setColor(group, QPalette.ColorRole.Window, surface)
        palette.setColor(group, QPalette.ColorRole.WindowText, ink)
        palette.setColor(group, QPalette.ColorRole.Base, QColor("#FFFFFF"))
        palette.setColor(group, QPalette.ColorRole.Text, ink)
        palette.setColor(group, QPalette.ColorRole.Button, surface)
        palette.setColor(group, QPalette.ColorRole.ButtonText, ink)
        palette.setColor(group, QPalette.ColorRole.Midlight, hover)
        palette.setColor(group, QPalette.ColorRole.Mid, border)
        palette.setColor(group, QPalette.ColorRole.Highlight, accent)
        palette.setColor(group, QPalette.ColorRole.HighlightedText, QColor("#FFFFFF"))
        palette.setColor(group, QPalette.ColorRole.Link, teal)
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, QColor("#79817F"))
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.WindowText, QColor("#79817F"))
    return palette
