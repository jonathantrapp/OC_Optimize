"""Interactive V/F curve chart (DESIGN.md 8).

x = voltage (mV), y = clock (MHz). The stock curve is dashed; up to three
comparison curves are solid. In edit mode, points of the editable curve can
be dragged; they snap to the architecture's frequency step and the driver's
60 MHz adjacent-step limit is drawn in ``fault``. Editing only changes an
in-memory draft: nothing here can reach a GPU.
"""

import math
from dataclasses import dataclass, field

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from .. import theme
from .chart import nice_step

MAX_STEP_MHZ = 60


@dataclass
class Curve:
    name: str
    points: list  # [(mv, mhz)]
    trace: str = "trace_clock"
    dashed: bool = False
    editable: bool = False
    marks: dict = field(default_factory=dict)  # mv -> role ("measured", "locked", ...)


class VfChart(QWidget):
    pointMoved = Signal(int, float)   # index into editable curve, new MHz
    cursorChanged = Signal(object)    # (mv, {curve name: mhz}) or None

    PAD_L, PAD_R, PAD_T, PAD_B = 50, 14, 10, 26

    def __init__(self, parent=None):
        super().__init__(parent)
        self.curves = []
        self.x_range = (700.0, 1100.0)
        self.y_range = None
        self.step_mhz = 15
        self.edit = False
        self.drag_index = None
        self.hover_index = None
        self.cursor_mv = None
        self.watermark = ""
        self.markers = []  # (mv, label) vertical markers, e.g. voltage cap
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumSize(320, 220)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setAccessibleName("Voltage/frequency curve")

    # ---- data
    def set_curves(self, curves):
        self.curves = list(curves)
        self.update()

    def editable(self):
        return next((c for c in self.curves if c.editable), None)

    def set_x_range(self, lo, hi):
        self.x_range = (float(lo), float(hi))
        self.update()

    def set_edit(self, on):
        self.edit = bool(on)
        self.setCursor(Qt.CursorShape.CrossCursor if on else Qt.CursorShape.ArrowCursor)
        self.update()

    def violations(self, curve=None):
        curve = curve or self.editable()
        if not curve:
            return []
        pts = sorted(curve.points)
        return [i for i in range(1, len(pts)) if pts[i][1] - pts[i - 1][1] > MAX_STEP_MHZ + 0.5]

    # ---- geometry
    def plot_rect(self):
        return QRectF(self.PAD_L, self.PAD_T, max(10, self.width() - self.PAD_L - self.PAD_R),
                      max(10, self.height() - self.PAD_T - self.PAD_B))

    def _y_range(self):
        if self.y_range:
            return self.y_range
        lo_mv, hi_mv = self.x_range
        values = [f for c in self.curves for mv, f in c.points if lo_mv <= mv <= hi_mv]
        if not values:
            return 0.0, 2200.0
        lo, hi = min(values), max(values)
        pad = max(30.0, (hi - lo) * 0.08)
        return math.floor((lo - pad) / 50) * 50, math.ceil((hi + pad) / 50) * 50

    def to_px(self, mv, mhz, rect=None, yr=None):
        rect = rect or self.plot_rect()
        yr = yr or self._y_range()
        x = rect.left() + (mv - self.x_range[0]) / (self.x_range[1] - self.x_range[0]) * rect.width()
        y = rect.bottom() - (mhz - yr[0]) / (yr[1] - yr[0]) * rect.height()
        return QPointF(x, y)

    def from_px(self, point, rect=None, yr=None):
        rect = rect or self.plot_rect()
        yr = yr or self._y_range()
        mv = self.x_range[0] + (point.x() - rect.left()) / rect.width() * (self.x_range[1] - self.x_range[0])
        mhz = yr[0] + (rect.bottom() - point.y()) / rect.height() * (yr[1] - yr[0])
        return mv, mhz

    # ---- painting
    def paintEvent(self, _event):
        p = theme.current()
        painter = QPainter(self)
        painter.fillRect(self.rect(), p.q("surface"))
        rect, yr = self.plot_rect(), self._y_range()
        painter.fillRect(rect, p.q("screen"))
        cap = theme.font("caption")
        painter.setFont(cap)
        fm = QFontMetrics(cap)

        # Grid.
        ystep = nice_step(yr[1] - yr[0], max(3, int(rect.height() / 34)))
        v = math.ceil(yr[0] / ystep) * ystep
        while v <= yr[1]:
            y = self.to_px(self.x_range[0], v, rect, yr).y()
            painter.setPen(QPen(p.q("grid"), 1))
            painter.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
            painter.setPen(p.q("text_dim"))
            painter.drawText(QRectF(0, y - 8, self.PAD_L - 6, 16), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, f"{v:g}")
            v += ystep
        xstep = nice_step(self.x_range[1] - self.x_range[0], max(3, int(rect.width() / 70)))
        v = math.ceil(self.x_range[0] / xstep) * xstep
        while v <= self.x_range[1]:
            x = self.to_px(v, yr[0], rect, yr).x()
            painter.setPen(QPen(p.q("grid"), 1))
            painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
            painter.setPen(p.q("text_dim"))
            painter.drawText(QRectF(x - 30, rect.bottom() + 3, 60, 14), Qt.AlignmentFlag.AlignCenter, f"{v:g}")
            v += xstep
        painter.setPen(p.q("text_faint"))
        painter.drawText(QRectF(rect.right() - 80, rect.bottom() + 12, 80, 14), Qt.AlignmentFlag.AlignRight, "mV")
        painter.drawText(QRectF(2, rect.top() - 2, self.PAD_L, 12), Qt.AlignmentFlag.AlignLeft, "MHz")
        painter.setPen(QPen(p.q("border"), 1))
        painter.drawRect(rect)

        # Provenance band and the key sit top-left: low voltage at high clock
        # is the one corner a V/F curve never reaches.
        key_top = rect.top() + 6
        if self.watermark:
            w = fm.horizontalAdvance(self.watermark) + 14
            band = QRectF(rect.left() + 6, key_top, w, fm.height() + 4)
            painter.fillRect(band, p.q("screen"))
            painter.setPen(QPen(p.q("warn") if "EMULATED" in self.watermark else p.q("text_dim"), 1, Qt.PenStyle.DashLine))
            painter.drawRect(band)
            painter.drawText(band, Qt.AlignmentFlag.AlignCenter, self.watermark)
            key_top = band.bottom() + 4
        self._paint_legend(painter, QPointF(rect.left() + 6, key_top), fm)

        for mv, text in self.markers:
            if self.x_range[0] <= mv <= self.x_range[1]:
                x = self.to_px(mv, yr[0], rect, yr).x()
                painter.setPen(QPen(p.q("trace_limit"), 1, Qt.PenStyle.DashLine))
                painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
                painter.setPen(p.q("trace_limit"))
                if x + 170 < rect.right():
                    painter.drawText(QRectF(x + 4, rect.bottom() - 16, 160, 14), Qt.AlignmentFlag.AlignLeft, text)
                else:
                    painter.drawText(QRectF(x - 164, rect.bottom() - 16, 160, 14), Qt.AlignmentFlag.AlignRight, text)

        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setClipRect(rect.adjusted(-4, -4, 4, 4))
        bad = set(self.violations())
        for curve in self.curves:
            pts = sorted(curve.points)
            path = QPainterPath()
            for i, (mv, f) in enumerate(pts):
                q = self.to_px(mv, f, rect, yr)
                path.lineTo(q) if i else path.moveTo(q)
            pen = QPen(p.q(curve.trace), 1.2 if curve.dashed else 1.6)
            if curve.dashed:
                pen.setStyle(Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(path)
            if curve.editable:
                for i in bad:
                    a, b = self.to_px(*pts[i - 1], rect, yr), self.to_px(*pts[i], rect, yr)
                    painter.setPen(QPen(p.q("fault"), 2.5))
                    painter.drawLine(a, b)
            if curve.editable or curve.marks:
                visible = [(i, mv, f) for i, (mv, f) in enumerate(pts) if self.x_range[0] <= mv <= self.x_range[1]]
                spacing = rect.width() / max(1, len(visible))
                for i, mv, f in visible:
                    role = curve.marks.get(mv)
                    if not curve.editable and not role:
                        continue
                    if curve.editable and spacing < 6 and i != self.hover_index and not role:
                        continue
                    q = self.to_px(mv, f, rect, yr)
                    size = 6 if i == self.hover_index else 4
                    painter.setPen(QPen(p.q(curve.trace), 1.2))
                    if role == "locked":
                        painter.setBrush(Qt.BrushStyle.NoBrush)
                        painter.drawRect(QRectF(q.x() - size / 2 - 1, q.y() - size / 2 - 1, size + 2, size + 2))
                    else:
                        painter.setBrush(p.q(curve.trace) if role != "interpolated" else p.q("surface"))
                        painter.drawRect(QRectF(q.x() - size / 2, q.y() - size / 2, size, size))
        painter.setClipping(False)

        # Cursor readout.
        if self.cursor_mv is not None and rect.contains(QPointF(self.to_px(self.cursor_mv, yr[0], rect, yr).x(), rect.center().y())):
            x = self.to_px(self.cursor_mv, yr[0], rect, yr).x()
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            painter.setPen(QPen(p.q("accent"), 1))
            painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
            lines = [f"{self.cursor_mv:.2f} mV"]
            colors = [p.q("text_dim")]
            for curve in self.curves:
                f = self.value_at(curve, self.cursor_mv)
                if f is not None:
                    lines.append(f"{curve.name}  {f:.0f} MHz")
                    colors.append(p.q(curve.trace))
            width = max(fm.horizontalAdvance(t) for t in lines) + 14
            height = len(lines) * (fm.height() + 1) + 8
            bx = x + 8 if x + 8 + width < rect.right() else x - 8 - width
            box = QRectF(bx, rect.top() + 6, width, height)
            painter.fillRect(box, p.q("surface_raised"))
            painter.setPen(QPen(p.q("border"), 1))
            painter.drawRect(box)
            for i, (t, c) in enumerate(zip(lines, colors, strict=True)):
                painter.setPen(c)
                painter.drawText(QRectF(box.left() + 7, box.top() + 4 + i * (fm.height() + 1), width, fm.height()),
                                 Qt.AlignmentFlag.AlignLeft, t)

    def _paint_legend(self, painter, origin, fm):
        p = theme.current()
        entries = [(c.name, c.trace, c.dashed) for c in self.curves]
        if any(c.marks for c in self.curves):
            entries += [("measured point", None, "measured"), ("interpolated", None, "interpolated")]
        if not entries:
            return
        painter.save()
        line_h = fm.height() + 2
        width = max(fm.horizontalAdvance(name) for name, *_ in entries) + 32
        box = QRectF(origin.x(), origin.y(), width, line_h * len(entries) + 4)
        painter.fillRect(box, p.q("screen"))
        for i, (name, trace, style) in enumerate(entries):
            cy = box.top() + 2 + i * line_h + line_h / 2
            x = box.left() + 4
            if trace is not None:
                painter.setPen(QPen(p.q(trace), 2, Qt.PenStyle.DashLine if style else Qt.PenStyle.SolidLine))
                painter.drawLine(QPointF(x, cy), QPointF(x + 18, cy))
            else:
                color = p.q("trace_clock")
                painter.setPen(QPen(color, 1.2))
                painter.setBrush(color if style == "measured" else p.q("surface"))
                painter.drawRect(QRectF(x + 7, cy - 2, 4, 4))
                painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(p.q("text_dim"))
            painter.drawText(QRectF(x + 24, cy - line_h / 2, width, line_h), Qt.AlignmentFlag.AlignVCenter, name)
        painter.restore()

    @staticmethod
    def value_at(curve, mv):
        pts = sorted(curve.points)
        if not pts or mv < pts[0][0] or mv > pts[-1][0]:
            return None
        best = min(pts, key=lambda q: abs(q[0] - mv))
        return best[1]

    # ---- interaction
    def _nearest_editable(self, pos, radius=10):
        curve = self.editable()
        if not curve:
            return None
        rect, yr = self.plot_rect(), self._y_range()
        best, dist = None, radius
        for i, (mv, f) in enumerate(sorted(curve.points)):
            q = self.to_px(mv, f, rect, yr)
            d = math.hypot(q.x() - pos.x(), q.y() - pos.y())
            if d < dist:
                best, dist = i, d
        return best

    def mousePressEvent(self, event):
        if self.edit and event.button() == Qt.MouseButton.LeftButton:
            self.drag_index = self._nearest_editable(event.position())
            self.hover_index = self.drag_index
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        pos = event.position()
        mv, mhz = self.from_px(pos)
        self.cursor_mv = mv
        if self.edit and self.drag_index is not None:
            snapped = round(mhz / self.step_mhz) * self.step_mhz
            self.pointMoved.emit(self.drag_index, float(snapped))
        elif self.edit:
            self.hover_index = self._nearest_editable(pos)
        self.cursorChanged.emit(mv)
        self.update()

    def mouseReleaseEvent(self, event):
        self.drag_index = None
        super().mouseReleaseEvent(event)

    def leaveEvent(self, _event):
        self.cursor_mv = None
        self.hover_index = None if self.drag_index is None else self.hover_index
        self.update()

    def wheelEvent(self, event):
        """Zoom the voltage axis around the cursor (Ctrl not required)."""
        mv, _ = self.from_px(event.position())
        factor = 0.85 if event.angleDelta().y() > 0 else 1 / 0.85
        lo, hi = self.x_range
        lo = mv - (mv - lo) * factor
        hi = mv + (hi - mv) * factor
        if hi - lo >= 40:
            self.x_range = (max(400.0, lo), min(1300.0, hi))
            self.update()

    def keyPressEvent(self, event):
        curve = self.editable()
        key = event.key()
        if curve and self.edit and key in (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_Down):
            pts = sorted(curve.points)
            if self.hover_index is None:
                self.hover_index = min(range(len(pts)), key=lambda i: abs(pts[i][0] - 900))
            if key == Qt.Key.Key_Left:
                self.hover_index = max(0, self.hover_index - 1)
            elif key == Qt.Key.Key_Right:
                self.hover_index = min(len(pts) - 1, self.hover_index + 1)
            else:
                delta = self.step_mhz if key == Qt.Key.Key_Up else -self.step_mhz
                self.pointMoved.emit(self.hover_index, pts[self.hover_index][1] + delta)
            self.cursor_mv = sorted(curve.points)[self.hover_index][0]
            self.update()
            return
        super().keyPressEvent(event)
