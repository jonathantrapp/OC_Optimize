"""Design tokens (DESIGN.md sections 3, 5 and 6) and the Qt style sheet.

Every color, font and spacing value used by the GUI comes from here.
"""

from dataclasses import dataclass, replace

from PySide6.QtGui import QColor, QFont, QFontDatabase, QPalette


@dataclass(frozen=True)
class Palette:
    bg: str
    surface: str
    surface_alt: str
    surface_raised: str
    border: str
    grid: str
    text: str
    text_dim: str
    text_faint: str
    accent: str
    accent_dim: str
    ok: str
    warn: str
    fault: str
    fault_bg: str
    trace_clock: str = "#E8C547"
    trace_voltage: str = "#4FC8D9"
    trace_power: str = "#D9739F"
    trace_temp: str = "#EE8A4A"
    trace_hotspot: str = "#E5574F"
    trace_memory: str = "#7CC96A"
    trace_stock: str = "#7A8388"
    trace_limit: str = "#E5574F"

    def q(self, name):
        return QColor(getattr(self, name))


DARK = Palette(
    bg="#121415", surface="#181B1D", surface_alt="#1E2225", surface_raised="#252A2E",
    border="#2F353A", grid="#24292D", text="#E4E7E5", text_dim="#A0A8AC", text_faint="#737B80",
    accent="#4FA3E0", accent_dim="#1F3A50", ok="#5BBF74", warn="#E0B03E", fault="#E5574F", fault_bg="#3A1C1B",
)
LIGHT = replace(
    DARK, bg="#E9ECEC", surface="#F7F8F8", surface_alt="#EEF0F1", surface_raised="#E2E6E8",
    border="#C5CCD0", grid="#E1E5E7", text="#15191B", text_dim="#4C565B", text_faint="#6E777C",
    accent="#1C6FB0", accent_dim="#CFE2F2", ok="#237A3B", warn="#8A6100", fault="#B3261E", fault_bg="#F6DCDA",
    trace_clock="#A88A10", trace_voltage="#1F8796", trace_power="#A8436F", trace_temp="#B8581C",
    trace_hotspot="#B3261E", trace_memory="#3F8A30", trace_stock="#6E777C", trace_limit="#B3261E",
)

# Spacing (device-independent px).
XXS, XS, SM, MD, LG, XL = 2, 4, 8, 12, 16, 24
ROW_H, CONTROL_H, TOOL_H, TITLE_H, DEVICE_BAR_H = 22, 24, 28, 24, 32
NAV_W = 132
RADIUS = 2

# Type scale (points). Major second on a 9.5 pt base.
CAPTION, BODY, SECTION, PAGE, READOUT = 8.5, 9.5, 10.5, 12.0, 16.0

# Fixed decimals per quantity (DESIGN.md 5).
DECIMALS = {"mhz": 0, "mv": 1, "w": 1, "c": 0, "pct": 1, "gbs": 1, "score": 0}

_current = DARK


def current():
    return _current


def ui_family():
    families = set(QFontDatabase.families())
    for name in ("Segoe UI Variable Text", "Segoe UI", "Inter", "Noto Sans", "DejaVu Sans"):
        if name in families:
            return name
    return QFont().family()


def mono_family():
    families = set(QFontDatabase.families())
    for name in ("Cascadia Mono", "Consolas", "JetBrains Mono", "DejaVu Sans Mono"):
        if name in families:
            return name
    return QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont).family()


def font(role="body", mono=False):
    size = {"caption": CAPTION, "body": BODY, "value": BODY, "section": SECTION, "page": PAGE,
            "readout": READOUT}[role]
    f = QFont(mono_family() if mono or role in ("value", "readout") else ui_family())
    f.setPointSizeF(size)
    if role in ("section", "page"):
        f.setWeight(QFont.Weight.DemiBold)
    if mono or role in ("value", "readout"):
        f.setStyleHint(QFont.StyleHint.Monospace)
        f.setFeature(QFont.Tag("tnum"), 1) if hasattr(QFont, "Tag") else None
    return f


def fmt(value, unit, missing="—"):
    if value is None:
        return missing
    try:
        number = float(value)
    except (TypeError, ValueError):
        return missing
    if number != number:  # NaN
        return missing
    return f"{number:.{DECIMALS.get(unit, 1)}f}"


def qpalette(p):
    pal = QPalette()
    roles = QPalette.ColorRole
    for role, color in (
        (roles.Window, p.bg), (roles.WindowText, p.text), (roles.Base, p.surface),
        (roles.AlternateBase, p.surface_alt), (roles.ToolTipBase, p.surface_raised), (roles.ToolTipText, p.text),
        (roles.Text, p.text), (roles.Button, p.surface_alt), (roles.ButtonText, p.text),
        (roles.Highlight, p.accent_dim), (roles.HighlightedText, p.text), (roles.Link, p.accent),
        (roles.PlaceholderText, p.text_faint), (roles.Mid, p.border), (roles.Dark, p.bg), (roles.Light, p.surface_raised),
    ):
        pal.setColor(role, QColor(color))
    for role in (roles.Text, roles.WindowText, roles.ButtonText):
        pal.setColor(QPalette.ColorGroup.Disabled, role, QColor(p.text_faint))
    return pal


def stylesheet(p):
    ui = ui_family()
    return f"""
QMainWindow, QWidget#Root {{ background: {p.bg}; }}
QToolTip {{ background: {p.surface_raised}; color: {p.text}; border: 1px solid {p.border}; padding: 4px; }}

/* Panels */
QFrame#Panel {{ background: {p.surface}; border: 1px solid {p.border}; }}
QLabel#PanelTitle {{ background: {p.surface_alt}; color: {p.text}; font-size: {SECTION}pt; font-weight: 600;
  padding: 0 {SM}px; border-bottom: 1px solid {p.border}; min-height: {TITLE_H}px; max-height: {TITLE_H}px; }}
QWidget#PanelTitleBar {{ background: {p.surface_alt}; border-bottom: 1px solid {p.border}; }}
QLabel#PanelTitleText {{ color: {p.text}; font-size: {SECTION}pt; font-weight: 600; background: transparent; }}
QLabel#PageTitle {{ color: {p.text}; font-size: {PAGE}pt; font-weight: 600; }}
QLabel#Dim, QLabel#Unit {{ color: {p.text_dim}; }}
QLabel#Caption {{ color: {p.text_dim}; font-size: {CAPTION}pt; }}
QLabel#Faint {{ color: {p.text_faint}; }}
QLabel#Value {{ color: {p.text}; }}

/* Navigation rail */
QListWidget#Nav {{ background: {p.bg}; border: none; border-right: 1px solid {p.border}; outline: 0; padding-top: {XS}px; }}
QListWidget#Nav::item {{ height: {TOOL_H}px; padding-left: {MD}px; color: {p.text_dim}; border-left: 2px solid transparent; }}
QListWidget#Nav::item:hover {{ background: {p.surface}; color: {p.text}; }}
QListWidget#Nav::item:selected {{ background: {p.accent_dim}; color: {p.text}; border-left: 2px solid {p.accent}; }}
QListWidget#Nav:focus {{ border-right: 1px solid {p.accent}; }}

/* Device bar and fault banner */
QWidget#DeviceBar {{ background: {p.surface}; border-bottom: 1px solid {p.border}; }}
QWidget#FaultBanner {{ background: {p.fault_bg}; border-bottom: 1px solid {p.fault}; }}
QLabel#FaultText {{ color: {p.fault}; font-weight: 600; }}
QLabel#FaultDetail {{ color: {p.text}; }}

/* Buttons */
QPushButton {{ background: {p.surface_alt}; color: {p.text}; border: 1px solid {p.border}; border-radius: {RADIUS}px;
  min-height: {CONTROL_H - 2}px; padding: 0 {MD}px; }}
QPushButton:hover {{ background: {p.surface_raised}; }}
QPushButton:pressed {{ background: {p.border}; }}
QPushButton:focus {{ border: 1px solid {p.accent}; }}
QPushButton:disabled {{ color: {p.text_faint}; background: {p.surface}; border-color: {p.grid}; }}
QPushButton#Primary {{ background: {p.accent}; color: {p.bg}; border: 1px solid {p.accent}; font-weight: 600; }}
QPushButton#Primary:hover {{ background: {p.text}; border-color: {p.text}; }}
QPushButton#Primary:disabled {{ background: {p.surface}; color: {p.text_faint}; border-color: {p.grid}; font-weight: 400; }}
QPushButton#Destructive {{ color: {p.fault}; }}
QPushButton#Flat {{ background: transparent; border: none; color: {p.accent}; padding: 0 {XS}px; }}
QPushButton#Flat:hover {{ text-decoration: underline; }}
QPushButton:checked {{ background: {p.accent_dim}; border-color: {p.accent}; }}

/* Inputs */
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QPlainTextEdit, QTextEdit {{
  background: {p.surface_alt}; color: {p.text}; border: 1px solid {p.border}; border-radius: {RADIUS}px;
  min-height: {CONTROL_H - 2}px; padding: 0 {XS}px; selection-background-color: {p.accent_dim}; }}
QPlainTextEdit, QTextEdit {{ padding: {XS}px; }}
QAbstractSpinBox::up-button, QAbstractSpinBox::down-button {{ width: 0; border: none; }}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus, QPlainTextEdit:focus {{ border: 1px solid {p.accent}; }}
QLineEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled, QComboBox:disabled {{ color: {p.text_faint}; background: {p.surface}; }}
QComboBox QAbstractItemView {{ background: {p.surface_raised}; border: 1px solid {p.border}; selection-background-color: {p.accent_dim}; }}
QCheckBox {{ color: {p.text}; spacing: {SM}px; }}
QCheckBox:disabled {{ color: {p.text_faint}; }}
QCheckBox::indicator {{ width: 13px; height: 13px; border: 1px solid {p.text_dim}; background: {p.surface_alt}; border-radius: {RADIUS}px; }}
QCheckBox::indicator:checked {{ background: {p.accent}; border-color: {p.accent}; }}
QCheckBox:focus {{ color: {p.text}; }}
QCheckBox::indicator:focus {{ border-color: {p.accent}; }}

/* Tables */
QTableView, QTreeView, QListView {{ background: {p.surface}; alternate-background-color: {p.surface_alt}; color: {p.text};
  border: none; gridline-color: {p.grid}; selection-background-color: {p.accent_dim}; selection-color: {p.text}; outline: 0; }}
QTableView:focus, QTreeView:focus {{ border: 1px solid {p.accent}; }}
QHeaderView::section {{ background: {p.surface_alt}; color: {p.text_dim}; border: none; border-bottom: 1px solid {p.border};
  border-right: 1px solid {p.grid}; padding: 0 {XS + 2}px; font-size: {CAPTION}pt; min-height: {ROW_H}px; }}
QTableCornerButton::section {{ background: {p.surface_alt}; border: none; }}

/* Tabs (segmented, used sparingly) */
QTabWidget::pane {{ border: 1px solid {p.border}; top: -1px; background: {p.surface}; }}
QTabBar::tab {{ background: {p.bg}; color: {p.text_dim}; border: 1px solid {p.border}; border-bottom: none;
  padding: 0 {MD}px; min-height: {CONTROL_H}px; margin-right: -1px; }}
QTabBar::tab:selected {{ background: {p.surface}; color: {p.text}; border-top: 2px solid {p.accent}; }}
QTabBar::tab:hover {{ color: {p.text}; }}

/* Scrollbars: thin, flat */
QScrollBar:vertical {{ background: {p.surface}; width: 10px; margin: 0; }}
QScrollBar:horizontal {{ background: {p.surface}; height: 10px; margin: 0; }}
QScrollBar::handle {{ background: {p.border}; min-height: 24px; min-width: 24px; }}
QScrollBar::handle:hover {{ background: {p.text_faint}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: none; }}

QProgressBar {{ background: {p.surface_alt}; border: none; max-height: 4px; min-height: 4px; }}
QProgressBar::chunk {{ background: {p.accent}; }}
QStatusBar {{ background: {p.surface}; border-top: 1px solid {p.border}; color: {p.text_dim}; font-size: {CAPTION}pt; }}
QStatusBar QLabel {{ color: {p.text_dim}; font-size: {CAPTION}pt; padding: 0 {SM}px; }}
QSplitter::handle {{ background: {p.bg}; }}
QMenu {{ background: {p.surface_raised}; border: 1px solid {p.border}; }}
QMenu::item {{ padding: {XS}px {LG}px; }}
QMenu::item:selected {{ background: {p.accent_dim}; }}
QDialog {{ background: {p.surface}; }}
"""


def apply(app, dark=True):
    global _current
    _current = DARK if dark else LIGHT
    app.setStyle("Fusion")
    app.setPalette(qpalette(_current))
    app.setFont(font("body"))
    app.setStyleSheet(stylesheet(_current))
    return _current
