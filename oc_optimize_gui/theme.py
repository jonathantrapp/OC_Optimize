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
    accent_hover: str = "#7BBBEA"
    screen: str = "#141718"  # plot area: one step darker than its panel, like an instrument screen
    title_bar: str = "#1E2225"  # panel title strip
    control: str = "#1E2225"  # button and input fill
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
    border="#2F353A", grid="#24292D", text="#E4E7E5", text_dim="#A3ABAF", text_faint="#80888D",
    accent="#4FA3E0", accent_dim="#1F3A50", ok="#5BBF74", warn="#E0B03E", fault="#E5574F", fault_bg="#3A1C1B",
)
# Light: white instrument panels on a cool paper ground. Title strips are
# the panel's own white with a hairline, not a grey bar; borders are lighter
# and text darker than a stock Windows utility, so hierarchy comes from type
# and spacing rather than from grey fills.
LIGHT = replace(
    DARK, bg="#EEF1F3", surface="#FFFFFF", surface_alt="#F5F7F8", surface_raised="#EAF0F5",
    border="#D3D9DD", grid="#E6EAED", text="#101518", text_dim="#465157", text_faint="#5E686E", screen="#FBFCFD",
    title_bar="#FFFFFF", control="#FFFFFF",
    accent="#1667A8", accent_dim="#DCEAF6", accent_hover="#1F78BF", ok="#1F7536", warn="#875F00", fault="#B3261E", fault_bg="#FBE4E2",
    trace_clock="#A88A10", trace_voltage="#1F8796", trace_power="#A8436F", trace_temp="#B8581C",
    trace_hotspot="#B3261E", trace_memory="#3F8A30", trace_stock="#6E777C", trace_limit="#B3261E",
)

# Spacing (device-independent px).
XXS, XS, SM, MD, LG, XL = 2, 4, 8, 12, 16, 24
ROW_H, CONTROL_H, TOOL_H, TITLE_H, DEVICE_BAR_H = 22, 24, 28, 24, 32
NAV_W = 168
RADIUS = 2

# Type scale (points). Major second on a 9.5 pt base.
CAPTION, BODY, SECTION, PAGE, READOUT = 8.5, 9.5, 10.5, 12.0, 16.0

# Fixed decimals per quantity (DESIGN.md 5).
DECIMALS = {"mhz": 0, "mv": 1, "w": 1, "c": 0, "pct": 1, "gbs": 1, "score": 0}

_current = DARK


def current():
    return _current


def _families():
    return set(QFontDatabase.families())


def ui_family():
    families = _families()
    for name in ("Segoe UI Variable", "Segoe UI Variable Text", "Segoe UI", "Inter", "Noto Sans", "DejaVu Sans"):
        if name in families:
            return name
    return QFont().family()


def mono_family():
    families = _families()
    for name in ("Cascadia Mono", "Consolas", "JetBrains Mono", "DejaVu Sans Mono"):
        if name in families:
            return name
    return QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont).family()


# Optical cut per role: Segoe UI Variable carries Small / Text / Display cuts.
# Offscreen (FreeType) exposes them as styles of "Segoe UI Variable"
# ("Semibold Display"); DirectWrite may expose them as families
# ("Segoe UI Variable Display"). Both are handled.
_ROLE = {  # role: (size pt, weight name, cut)
    "caption": (CAPTION, "Regular", "Small"),
    "caption_num": (CAPTION, "Regular", "Small"),
    "body": (BODY, "Regular", "Text"),
    "value": (BODY, "Regular", "Text"),
    "section": (SECTION, "Semibold", "Text"),
    "page": (PAGE, "Semibold", "Display"),
    "readout": (READOUT, "Semilight", "Display"),
    "brand": (SECTION + 1, "Semibold", "Display"),
}
_WEIGHT = {"Light": QFont.Weight.Light, "Semilight": QFont.Weight.Light, "Regular": QFont.Weight.Normal,
           "Semibold": QFont.Weight.DemiBold, "Bold": QFont.Weight.Bold}
NUMERIC = ("value", "readout", "caption_num")


def font(role="body", mono=False):
    """Font for a type role. Numbers ("value", "readout") use tabular
    figures in the UI face so columns align without a monospace face;
    ``mono`` is for logs, commands and JSON only."""
    size, weight, cut = _ROLE[role]
    if mono:
        f = QFont(mono_family())
        f.setStyleHint(QFont.StyleHint.Monospace)
        f.setPointSizeF(size if role != "readout" else BODY)
        return f
    families = _families()
    family = ui_family()
    f = QFont(family)
    f.setPointSizeF(size)
    if family == "Segoe UI Variable":
        styles = set(QFontDatabase.styles(family))
        style = f"{weight} {cut}"
        # Only headings and readouts pin a named cut: a style name overrides
        # later weight changes, and body text must stay boldable by QSS.
        if style in styles and role in ("section", "page", "readout", "brand"):
            f.setStyleName(style)
        else:
            f.setWeight(_WEIGHT[weight])
    elif f"Segoe UI Variable {cut}" in families:
        f = QFont(f"Segoe UI Variable {cut}")
        f.setPointSizeF(size)
        f.setWeight(_WEIGHT[weight])
    else:
        f.setWeight(_WEIGHT[weight])
    if role in NUMERIC and hasattr(QFont, "Tag"):
        f.setFeature(QFont.Tag("tnum"), 1)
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


def _check_image(p):
    """Check-mark image for checked boxes (colour alone is not a state).
    Written once per palette to a temp folder; ``@2x`` for high-DPI."""
    import tempfile
    from pathlib import Path

    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QImage, QPainter, QPainterPath, QPen

    folder = Path(tempfile.gettempdir()) / "oc_optimize_gui_theme"
    folder.mkdir(parents=True, exist_ok=True)
    name = f"check-{p.bg.strip('#')}"
    for scale, suffix in ((1, ""), (2, "@2x")):
        path = folder / f"{name}{suffix}.png"
        if path.exists():
            continue
        size = 13 * scale
        image = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor(p.bg), 1.8 * scale)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        check = QPainterPath(QPointF(3 * scale, 6.8 * scale))
        check.lineTo(5.5 * scale, 9.3 * scale)
        check.lineTo(10 * scale, 3.8 * scale)
        painter.drawPath(check)
        painter.end()
        image.save(str(path))
    return (folder / f"{name}.png").as_posix()


def stylesheet(p):
    ui = ui_family()
    return f"""
QMainWindow, QWidget#Root {{ background: {p.bg}; }}
QToolTip {{ background: {p.surface_raised}; color: {p.text}; border: 1px solid {p.border}; padding: 4px; }}

/* Panels */
QFrame#Panel {{ background: {p.surface}; border: 1px solid {p.border}; }}
QLabel#PanelTitle {{ background: {p.surface_alt}; color: {p.text}; font-size: {SECTION}pt; font-weight: 600;
  padding: 0 {SM}px; border-bottom: 1px solid {p.border}; min-height: {TITLE_H}px; max-height: {TITLE_H}px; }}
QWidget#PanelTitleBar {{ background: {p.title_bar}; border-bottom: 1px solid {p.border}; }}
QLabel#PanelTitleText {{ color: {p.text}; font-size: {SECTION}pt; font-weight: 600; background: transparent; }}
QLabel#PageTitle {{ color: {p.text}; font-size: {PAGE}pt; font-weight: 600; }}
QLabel#Dim, QLabel#Unit {{ color: {p.text_dim}; }}
QLabel#Caption {{ color: {p.text_dim}; font-size: {CAPTION}pt; }}
QLabel#Faint {{ color: {p.text_faint}; }}
QLabel#Value {{ color: {p.text}; }}
QLabel#SheetHeading {{ color: {p.text_dim}; font-size: {CAPTION}pt; font-weight: 600; border-bottom: 1px solid {p.grid}; }}

/* Navigation rail */
QWidget#NavRail {{ background: {p.bg}; border-right: 1px solid {p.border}; }}
QListWidget#Nav {{ background: {p.bg}; border: none; outline: 0; padding-top: 0; }}
QListWidget#Nav::item {{ height: {TOOL_H}px; padding-left: {MD}px; color: {p.text_dim}; margin: 0 {XS}px; border-radius: {RADIUS}px; }}
QListWidget#Nav::item:hover {{ background: {p.surface_alt}; color: {p.text}; }}
QListWidget#Nav::item:selected {{ background: {p.accent_dim}; color: {p.text}; font-weight: 600; }}
QListWidget#Nav::item:disabled {{ color: {p.text_faint}; padding-left: {MD}px; padding-top: {SM}px; }}
QListWidget#Nav:focus {{ background: {p.bg}; }}

/* Device bar and fault banner */
QWidget#DeviceBar {{ background: {p.surface}; border-bottom: 1px solid {p.border}; }}
QWidget#FaultBanner {{ background: {p.fault_bg}; border-bottom: 1px solid {p.fault}; }}
QLabel#FaultText {{ color: {p.fault}; font-weight: 600; }}
QLabel#FaultDetail {{ color: {p.text}; }}

/* Buttons */
QPushButton {{ background: {p.control}; color: {p.text}; border: 1px solid {p.border}; border-radius: {RADIUS}px;
  min-height: {CONTROL_H - 2}px; padding: 0 {MD}px; }}
QPushButton:hover {{ background: {p.surface_raised}; }}
QPushButton:pressed {{ background: {p.border}; }}
QPushButton:focus {{ border: 1px solid {p.accent}; }}
QPushButton:disabled {{ color: {p.text_faint}; background: {p.surface}; border-color: {p.grid}; }}
QPushButton#Segment {{ padding: 3px 12px; min-width: 64px; }}
QPushButton#Segment:checked {{ background: {p.surface_raised}; color: {p.text}; border-color: {p.accent}; }}
QPushButton#Primary {{ background: {p.accent}; color: {p.bg}; border: 1px solid {p.accent}; font-weight: 600; }}
QPushButton#Primary:hover {{ background: {p.accent_hover}; border-color: {p.accent_hover}; }}
QPushButton#Primary:focus {{ border: 1px solid {p.text}; }}
QPushButton#Primary:disabled {{ background: {p.surface}; color: {p.text_faint}; border-color: {p.grid}; font-weight: 400; }}
QPushButton#Destructive {{ color: {p.fault}; }}
QPushButton#Destructive:disabled {{ color: {p.text_faint}; }}
QPushButton#Flat {{ background: transparent; border: none; color: {p.accent}; padding: 0 {XS}px; }}
QPushButton#Flat:hover {{ text-decoration: underline; }}
QPushButton#Flat:disabled {{ color: {p.text_faint}; background: transparent; }}

/* Guided steps */
QFrame#StepRow {{ background: transparent; border: 1px solid transparent; }}
QFrame#StepRow[state="current"] {{ background: {p.surface_raised}; border: 1px solid {p.accent}; }}
QFrame#Rule {{ background: {p.grid}; border: none; }}
QLabel#StepTag {{ color: {p.text_dim}; border: 1px solid {p.border}; border-radius: {RADIUS}px; padding: 0 {XS}px;
  font-size: {CAPTION}pt; }}
QLabel#StepNote {{ color: {p.text}; }}
QLabel#StepTag[state="current"] {{ color: {p.accent}; border-color: {p.accent}; font-weight: 600; }}
QLabel#StepTag[state="done"] {{ color: {p.ok}; border-color: {p.ok}; }}
QLabel#StepTag[state="blocked"] {{ color: {p.warn}; border-color: {p.warn}; }}
QPushButton:checked {{ background: {p.accent_dim}; border-color: {p.accent}; }}

/* Inputs */
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QPlainTextEdit, QTextEdit {{
  background: {p.control}; color: {p.text}; border: 1px solid {p.border}; border-radius: {RADIUS}px;
  min-height: {CONTROL_H - 2}px; padding: 0 {XS}px; selection-background-color: {p.accent_dim}; selection-color: {p.text}; }}
QPlainTextEdit, QTextEdit {{ padding: {XS}px; }}
QAbstractSpinBox::up-button, QAbstractSpinBox::down-button {{ width: 0; border: none; }}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus, QPlainTextEdit:focus {{ border: 1px solid {p.accent}; }}
QLineEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled, QComboBox:disabled {{ color: {p.text_faint}; background: {p.surface}; }}
QComboBox QAbstractItemView {{ background: {p.surface_raised}; border: 1px solid {p.border}; selection-background-color: {p.accent_dim}; }}
QCheckBox {{ color: {p.text}; spacing: {SM}px; }}
QCheckBox:disabled {{ color: {p.text_faint}; }}
QCheckBox::indicator {{ width: 13px; height: 13px; border: 1px solid {p.text_dim}; background: {p.surface_alt}; border-radius: {RADIUS}px; }}
QCheckBox::indicator:checked {{ background: {p.accent}; border-color: {p.accent}; image: url({_check_image(p)}); }}
QCheckBox::indicator:checked:disabled {{ background: {p.text_faint}; border-color: {p.text_faint}; }}
QCheckBox:focus {{ color: {p.text}; }}
QCheckBox::indicator:focus {{ border-color: {p.accent}; }}

/* Tables */
QTableView, QTreeView, QListView {{ background: {p.surface}; alternate-background-color: {p.surface_alt}; color: {p.text};
  border: none; gridline-color: {p.grid}; selection-background-color: {p.accent_dim}; selection-color: {p.text}; outline: 0; }}
QTableView:focus, QTreeView:focus {{ border: 1px solid {p.accent}; }}
QHeaderView::section {{ background: {p.title_bar}; color: {p.text_dim}; border: none; border-bottom: 1px solid {p.border};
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
    from . import brand

    app.setWindowIcon(brand.app_icon())
    return _current
