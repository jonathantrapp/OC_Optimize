"""Shared components (DESIGN.md section 8): Panel, Sheet, Readout, Badge,
state glyphs and the fault banner."""

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QScrollArea, QSizePolicy, QVBoxLayout,
                               QWidget)

from .. import theme
from ..provenance import Provenance


def label(text="", role="body", obj=None, mono=False, align=None):
    w = QLabel(text)
    if obj:
        w.setObjectName(obj)
    if role != "body" or mono:
        w.setFont(theme.font(role, mono=mono))
    if align is not None:
        w.setAlignment(align)
    return w


class Panel(QFrame):
    """Square panel with a title strip and optional title actions."""

    def __init__(self, title, parent=None, actions=()):
        super().__init__(parent)
        self.setObjectName("Panel")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(1, 1, 1, 1)
        outer.setSpacing(0)
        bar = QWidget()
        bar.setObjectName("PanelTitleBar")
        bar.setFixedHeight(theme.TITLE_H)
        row = QHBoxLayout(bar)
        row.setContentsMargins(theme.SM, 0, theme.XS, 0)
        row.setSpacing(theme.SM)
        self.title = label(title, "section", "PanelTitleText")
        row.addWidget(self.title)
        row.addStretch(1)
        self.title_row = row
        for action in actions:
            row.addWidget(action)
        outer.addWidget(bar)
        self.body = QWidget()
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(theme.SM, theme.SM, theme.SM, theme.SM)
        self.body_layout.setSpacing(theme.XS)
        outer.addWidget(self.body, 1)
        self.setAccessibleName(title)

    def add(self, widget, stretch=0):
        self.body_layout.addWidget(widget, stretch)
        return widget

    def set_title(self, text):
        self.title.setText(text)

    def add_action(self, widget):
        self.title_row.addWidget(widget)
        return widget

    def set_flush(self):
        self.body_layout.setContentsMargins(0, 0, 0, 0)
        return self


def flat_button(text, slot=None, tip=None):
    b = QPushButton(text)
    b.setObjectName("Flat")
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    if slot:
        b.clicked.connect(slot)
    if tip:
        b.setToolTip(tip)
    return b


def button(text, slot=None, kind=None, tip=None):
    b = QPushButton(text)
    if kind:
        b.setObjectName(kind)
    if slot:
        b.clicked.connect(slot)
    if tip:
        b.setToolTip(tip)
        b.setAccessibleDescription(tip)
    return b


class ElideLabel(QLabel):
    """Single-line value that elides in the middle (paths keep their file
    name) and shows the full text as a tooltip when it does not fit."""

    def __init__(self, text=""):
        super().__init__(text)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def minimumSizeHint(self):
        return QSize(0, super().minimumSizeHint().height()) if not self.wordWrap() else super().minimumSizeHint()

    def paintEvent(self, event):
        if self.wordWrap():
            return super().paintEvent(event)
        painter = QPainter(self)
        rect = self.contentsRect()
        text = self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideMiddle, rect.width())
        painter.setPen(self.palette().color(self.foregroundRole()))
        painter.drawText(rect, int(self.alignment()), text)
        self.setToolTip(self.text() if text != self.text() else "")


class Sheet(QWidget):
    """GPU-Z style label/value sheet with units. ``set(key, value)``."""

    def __init__(self, rows, parent=None, label_width=None, wrap=()):
        super().__init__(parent)
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(theme.MD)
        grid.setVerticalSpacing(0)
        self.values = {}
        for r, row in enumerate(rows):
            key, text, unit = (row + (None,))[:3] if len(row) == 2 else row
            if key.startswith("#"):  # group heading inside one sheet
                head = label(text, "caption", "SheetHeading")
                head.setContentsMargins(0, theme.SM if r else 0, 0, theme.XXS)
                grid.addWidget(head, r, 0, 1, 4)
                continue
            name = label(text, obj="Dim")
            name.setFixedHeight(theme.ROW_H)
            if label_width:
                name.setMinimumWidth(label_width)
            numeric = bool(unit)
            if numeric:
                value = label("—", "value", "Value", align=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            elif key in wrap:  # sentences that must be read whole wrap instead of eliding
                value = label("—", obj="Value")
                value.setWordWrap(True)
                value.setMinimumHeight(theme.ROW_H)
                value.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                name.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
                name.setContentsMargins(0, 3, 0, 0)
            else:
                value = ElideLabel("—")
                value.setObjectName("Value")
                value.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            if numeric:
                value.setMinimumWidth(72)
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            value.setAccessibleName(text)
            grid.addWidget(name, r, 0)
            grid.addWidget(value, r, 1, 1, 1 if numeric else 3)
            if numeric:
                u = label(unit, "caption", "Caption")
                u.setMinimumWidth(28)
                grid.addWidget(u, r, 2)
            self.values[key] = value
        grid.setColumnStretch(3, 1)

    def set(self, key, text, color=None):
        w = self.values[key]
        w.setText("—" if text in (None, "") else str(text))
        p = theme.current()
        w.setStyleSheet(f"color: {color or (p.text if text not in (None, '', '—') else p.text_faint)};")


class Readout(QWidget):
    """Primary live readout: label, large mono value, unit, min/avg/max line,
    with a trace-colored rule linking it to its chart trace."""

    def __init__(self, title, unit, trace, decimals=0, parent=None):
        super().__init__(parent)
        self.trace, self.decimals, self.unit = trace, decimals, unit
        self.setMinimumWidth(132)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(theme.SM + 2, theme.XS, theme.SM, theme.XS)
        lay.setSpacing(0)
        self.title = label(title, "caption", "Caption")
        row = QHBoxLayout()
        row.setSpacing(theme.XS)
        self.value = label("—", "readout", "Value")
        self.unit_label = label(unit, "caption", "Caption")
        row.addWidget(self.value)
        row.addWidget(self.unit_label, 0, Qt.AlignmentFlag.AlignBottom)
        row.addStretch(1)
        self.stats = label("avg —  range —", "caption_num", "Faint")
        lay.addWidget(self.title)
        lay.addLayout(row)
        lay.addWidget(self.stats)
        self.setAccessibleName(title)
        self.limit_state = None

    def set(self, value, lo=None, avg=None, hi=None, state=None):
        p = theme.current()
        text = theme.fmt(value, self._unit_key())
        self.value.setText(text)
        color = {"warn": p.warn, "fault": p.fault}.get(state, p.text if value is not None else p.text_faint)
        self.value.setStyleSheet(f"color: {color};")
        f = lambda v: theme.fmt(v, self._unit_key())  # noqa: E731
        self.stats.setText(f"avg {f(avg)}   {f(lo)}–{f(hi)}")
        self.stats.setToolTip(f"Window minimum {f(lo)}, average {f(avg)}, maximum {f(hi)} {self.unit}")
        self.setAccessibleDescription(f"{self.title.text()} {text} {self.unit}")

    def _unit_key(self):
        return {"MHz": "mhz", "mV": "mv", "W": "w", "°C": "c", "%": "pct"}.get(self.unit, "pct")

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.fillRect(0, theme.XS, 2, self.height() - 2 * theme.XS, theme.current().q(self.trace))


class Badge(QWidget):
    """Provenance or state badge: 16 px, caption text, dashed outline for
    synthetic data, filled for validated."""

    def __init__(self, provenance=Provenance.SIMULATED, parent=None):
        super().__init__(parent)
        self.text, self.style = "", "outline"
        self.color = None
        self.setFixedHeight(16)
        self.set_provenance(provenance)

    def set_provenance(self, provenance):
        p = theme.current()
        self.provenance = provenance
        if provenance is Provenance.SIMULATED:
            self.set("SIM", p.text_dim, "dashed")
        elif provenance is Provenance.EMULATED:
            self.set("EMU", p.warn, "dashed")
        elif provenance is Provenance.MEASURED:
            self.set("MEAS", p.text, "outline")
        else:
            self.set("✓ VALID", p.ok, "filled")
        self.setToolTip(provenance.description)
        self.setAccessibleName(f"Data provenance: {provenance.description}")

    def set(self, text, color, style="outline"):
        self.text, self.color, self.style = text, QColor(color), style
        fm = self.fontMetrics()
        self.setFixedWidth(fm.horizontalAdvance(text) + 12)
        self.update()

    def sizeHint(self):
        return QSize(self.fontMetrics().horizontalAdvance(self.text) + 12, 16)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setFont(theme.font("caption"))
        rect = QRectF(0.5, 0.5, self.width() - 1, self.height() - 1)
        p = theme.current()
        if self.style == "filled":
            painter.setBrush(self.color)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(rect, theme.RADIUS, theme.RADIUS)
            painter.setPen(QColor(p.bg))
        else:
            pen = QPen(self.color, 1)
            if self.style == "dashed":
                pen.setStyle(Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(rect, theme.RADIUS, theme.RADIUS)
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self.text)


GLYPHS = ("pass", "fail", "inconclusive", "running", "pending", "latched", "warn")


def glyph_path(kind, box):
    """Geometric state glyphs (DESIGN.md 6.3) as a painter path in ``box``."""
    x, y, w, h = box.x(), box.y(), box.width(), box.height()
    path = QPainterPath()
    if kind == "pass":
        path.moveTo(x + .15 * w, y + .55 * h)
        path.lineTo(x + .42 * w, y + .8 * h)
        path.lineTo(x + .88 * w, y + .2 * h)
    elif kind == "fail":
        path.moveTo(x + .2 * w, y + .2 * h)
        path.lineTo(x + .8 * w, y + .8 * h)
        path.moveTo(x + .8 * w, y + .2 * h)
        path.lineTo(x + .2 * w, y + .8 * h)
    elif kind == "inconclusive":
        path.moveTo(x + .5 * w, y + .12 * h)
        path.lineTo(x + .88 * w, y + .5 * h)
        path.lineTo(x + .5 * w, y + .88 * h)
        path.lineTo(x + .12 * w, y + .5 * h)
        path.closeSubpath()
    elif kind == "running":
        path.moveTo(x + .25 * w, y + .15 * h)
        path.lineTo(x + .85 * w, y + .5 * h)
        path.lineTo(x + .25 * w, y + .85 * h)
        path.closeSubpath()
    elif kind == "pending":
        path.addEllipse(QRectF(x + .18 * w, y + .18 * h, .64 * w, .64 * h))
    elif kind == "latched":
        path.addRect(QRectF(x + .2 * w, y + .2 * h, .6 * w, .6 * h))
    elif kind == "warn":
        path.moveTo(x + .5 * w, y + .12 * h)
        path.lineTo(x + .9 * w, y + .85 * h)
        path.lineTo(x + .1 * w, y + .85 * h)
        path.closeSubpath()
    return path


def paint_glyph(painter, kind, box, color):
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    path = glyph_path(kind, box)
    filled = kind in ("running", "latched")
    pen = QPen(QColor(color), 1.5)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(QColor(color) if filled else Qt.BrushStyle.NoBrush)
    painter.drawPath(path)
    painter.restore()


def state_color(kind):
    p = theme.current()
    return {"pass": p.ok, "fail": p.fault, "latched": p.fault, "inconclusive": p.warn, "warn": p.warn,
            "running": p.accent, "pending": p.text_dim}.get(kind, p.text_dim)


class StatusChip(QWidget):
    """Glyph + text label (never color alone)."""

    def __init__(self, kind="pending", text="", parent=None):
        super().__init__(parent)
        self.kind, self.text = kind, text
        self.setFixedHeight(theme.ROW_H)
        self.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)

    def set(self, kind, text):
        self.kind, self.text = kind, text
        self.setAccessibleName(text)
        self.setToolTip(text)
        self.updateGeometry()
        self.update()

    def sizeHint(self):
        return QSize(self.fontMetrics().horizontalAdvance(self.text) + 20, theme.ROW_H)

    def minimumSizeHint(self):
        return self.sizeHint()

    def paintEvent(self, _event):
        painter = QPainter(self)
        color = state_color(self.kind)
        box = QRectF(0, (self.height() - 12) / 2, 12, 12)
        paint_glyph(painter, self.kind, box, color)
        painter.setPen(QColor(color if self.kind in ("fail", "latched", "warn", "inconclusive") else theme.current().text))
        painter.drawText(QRectF(17, 0, self.width() - 17, self.height()),
                         Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.text)


class FaultBanner(QWidget):
    """Full-width, non-dismissable while the condition holds."""

    action = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("FaultBanner")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        row = QHBoxLayout(self)
        row.setContentsMargins(theme.MD, theme.XS, theme.MD, theme.XS)
        row.setSpacing(theme.SM)
        self.chip = StatusChip("latched", "")
        self.title = label("", obj="FaultText")
        self.detail = label("", obj="FaultDetail")
        self.detail.setWordWrap(True)
        self.detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.button = button("", self.action.emit)
        row.addWidget(self.chip)
        row.addWidget(self.title)
        row.addWidget(self.detail, 1)
        row.addWidget(self.button)
        self.hide()

    def show_fault(self, title, detail, action_text=None, kind="latched"):
        self.chip.set(kind, "")
        self.chip.setFixedWidth(14)
        self.title.setText(title)
        self.detail.setText(detail)
        self.button.setVisible(bool(action_text))
        self.button.setText(action_text or "")
        self.setAccessibleName(f"{title}. {detail}")
        self.show()

    def clear(self):
        self.hide()


class FitScrollArea(QScrollArea):
    """Vertical-only scroll area whose content always fits the viewport
    width, so wrapped text, buttons and the scrollbar never overlap. (A plain
    resizable QScrollArea can leave word-wrapped content wider than the
    viewport once the scrollbar appears.)"""

    def __init__(self, widget=None, parent=None):
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setFrameShape(QScrollArea.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.verticalScrollBar().rangeChanged.connect(lambda *_: self._fit())
        if widget is not None:
            self.setWidget(widget)

    def _fit(self):
        w = self.widget()
        if w is not None:
            w.setMaximumWidth(max(1, self.viewport().width()))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit()


def chart_image(widget, footer):
    """The widget as an image with a one-line footer (what it shows and
    where the data came from), so an exported chart keeps its provenance."""
    from PySide6.QtGui import QImage

    shot = widget.grab().toImage()
    dpr = shot.devicePixelRatio() or 1.0
    band = int(22 * dpr)
    image = QImage(shot.width(), shot.height() + band, QImage.Format.Format_ARGB32_Premultiplied)
    image.setDevicePixelRatio(dpr)
    p = theme.current()
    image.fill(QColor(p.surface))
    painter = QPainter(image)
    painter.drawImage(0, 0, shot)
    painter.setPen(QColor(p.text_dim))
    painter.setFont(theme.font("caption"))
    height = shot.height() / dpr
    painter.drawText(QRectF(8, height, shot.width() / dpr - 16, 22), Qt.AlignmentFlag.AlignVCenter, footer)
    painter.end()
    return image


def chart_actions(panel, chart, name, footer, fit_text="Fit to data", fit=None):
    """Title-strip actions for a chart panel: an axis toggle and Save PNG.
    ``footer`` is a callable returning the provenance line for the export."""
    from datetime import datetime

    from PySide6.QtWidgets import QFileDialog

    if fit is not None:
        toggle = button(fit_text, None, "Flat", tip="Switch between axes fitted to the data and axes that start at "
                                                    "their floor (zero for clock and power)")
        toggle.setCheckable(True)
        toggle.toggled.connect(fit)
        panel.add_action(toggle)
    else:
        toggle = None

    def save():
        stamp = datetime.now().strftime("%Y%m%d-%H%M")
        path, _ = QFileDialog.getSaveFileName(panel, "Save chart as PNG", f"oc-optimize-{name}-{stamp}.png",
                                              "PNG image (*.png)")
        if path:
            chart_image(chart, f"OC Optimize · {footer()} · {datetime.now():%Y-%m-%d %H:%M}").save(path, "PNG")

    panel.add_action(button("Save PNG…", save, "Flat", tip="Save this chart with its data-source footer"))
    return toggle


def explain(exc):
    """A plain-language cause for an exception; the exact text stays
    available as detail. Never shows a bare exception string as the message."""
    import sqlite3

    name = type(exc).__name__
    text = str(exc)
    if isinstance(exc, PermissionError):
        return "Windows denied access to the file (another program may have it open)."
    if isinstance(exc, FileNotFoundError):
        return "The file no longer exists at that location."
    if isinstance(exc, sqlite3.DatabaseError) or "database" in text.lower():
        return "The journal could not be read: it may be locked by a running job or damaged."
    if isinstance(exc, (ValueError, KeyError)) and ("JSON" in text or name == "JSONDecodeError"):
        return "A record in the file is not valid JSON."
    if isinstance(exc, OSError):
        return "The operating system refused the operation."
    return "The backend reported a problem."


def show_error(parent, title, what, exc, next_step=""):
    """Error dialog: what failed, why (in plain words), what to do next; the
    backend's exact message behind Show Details."""
    from PySide6.QtWidgets import QMessageBox

    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Warning)
    box.setWindowTitle(title)
    box.setText(what)
    box.setInformativeText(" ".join(x for x in (explain(exc), next_step) if x))
    detail = getattr(exc, "detail", "")
    box.setDetailedText(f"{type(exc).__name__}: {exc}" + (f"\n\n{detail}" if detail else ""))
    box.exec()
