"""Rolling trace chart (DESIGN.md 8): up to two y-axes, envelope limit lines,
crosshair readout, keyboard cursor, provenance watermark."""

import math
from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from .. import theme


@dataclass
class Series:
    key: str
    label: str
    unit: str
    trace: str
    axis: str = "left"  # left | right
    lo: float = 0.0
    hi: float = 100.0
    decimals: int = 0


@dataclass
class Limit:
    axis: str
    value: float
    label: str


def nice_step(span, target_ticks=5):
    if span <= 0:
        return 1
    raw = span / target_ticks
    mag = 10 ** math.floor(math.log10(raw))
    for m in (1, 2, 2.5, 5, 10):
        if raw <= m * mag:
            return m * mag
    return 10 * mag


class TraceChart(QWidget):
    PAD_L, PAD_R, PAD_T, PAD_B = 46, 46, 8, 20

    def __init__(self, buffer, series, window_s=60, parent=None, title=""):
        super().__init__(parent)
        self.buffer, self.series, self.window_s = buffer, list(series), window_s
        self.limits = []
        self.watermark = ""
        self.cursor_x = None  # widget x for hover, or None
        self.cursor_index = None  # keyboard cursor (sample index from the end)
        self.title = title
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumHeight(140)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setAccessibleName(title or "Telemetry chart")

    # ---- configuration
    def set_window(self, seconds):
        self.window_s = seconds
        self.update()

    def set_limits(self, limits):
        self.limits = list(limits)
        self.update()

    def set_watermark(self, text):
        self.watermark = text
        self.update()

    # ---- geometry helpers
    def plot_rect(self):
        right = self.PAD_R if any(s.axis == "right" for s in self.series) else 10
        return QRectF(self.PAD_L, self.PAD_T, max(10, self.width() - self.PAD_L - right),
                      max(10, self.height() - self.PAD_T - self.PAD_B))

    def axis_range(self, axis, samples):
        group = [s for s in self.series if s.axis == axis]
        if not group:
            return None
        lo, hi = min(s.lo for s in group), max(s.hi for s in group)
        for s in group:
            for sample in samples:
                v = getattr(sample, s.key, None)
                if v is not None:
                    hi = max(hi, v * 1.05)
                    lo = min(lo, v)
        for limit in self.limits:
            if limit.axis == axis:
                hi = max(hi, limit.value * 1.04)
        return lo, hi

    def visible(self):
        data = self.buffer.snapshot()
        if not data:
            return [], 0.0
        end = data[-1].t
        start = end - self.window_s
        return [s for s in data if s.t >= start], end

    # ---- painting
    def paintEvent(self, _event):
        p = theme.current()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        painter.fillRect(self.rect(), p.q("surface"))
        rect = self.plot_rect()
        samples, end = self.visible()
        caption = theme.font("caption")
        painter.setFont(caption)
        fm = QFontMetrics(caption)
        ranges = {axis: self.axis_range(axis, samples) for axis in ("left", "right")}

        # Grid and axis labels (left axis drives horizontal gridlines).
        for axis in ("left", "right"):
            rng = ranges[axis]
            if not rng:
                continue
            lo, hi = rng
            step = nice_step(hi - lo, max(2, int(rect.height() / 36)))
            first = math.ceil(lo / step) * step
            color = QColor(self._axis_color(axis))
            value = first
            while value <= hi + 1e-9:
                y = rect.bottom() - (value - lo) / (hi - lo) * rect.height()
                if axis == "left":
                    painter.setPen(QPen(p.q("grid"), 1))
                    painter.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
                painter.setPen(color)
                text = f"{value:g}"
                if axis == "left":
                    painter.drawText(QRectF(0, y - 8, self.PAD_L - 6, 16), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, text)
                else:
                    painter.drawText(QRectF(rect.right() + 6, y - 8, self.PAD_R - 6, 16), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)
                value += step
        # Vertical gridlines every 10 s (or a nice step) with time labels.
        tstep = nice_step(self.window_s, max(2, int(rect.width() / 90)))
        painter.setPen(QPen(p.q("grid"), 1))
        k = 0
        while k * tstep <= self.window_s + 1e-9:
            x = rect.right() - k * tstep / self.window_s * rect.width()
            painter.setPen(QPen(p.q("grid"), 1))
            painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
            painter.setPen(p.q("text_faint"))
            painter.drawText(QRectF(x - 30, rect.bottom() + 3, 60, 14), Qt.AlignmentFlag.AlignCenter,
                             "now" if k == 0 else f"−{k * tstep:g}s")
            k += 1
        painter.setPen(QPen(p.q("border"), 1))
        painter.drawRect(rect)

        # Watermark for synthetic data.
        if self.watermark:
            painter.save()
            w = fm.horizontalAdvance(self.watermark) + 16
            band = QRectF(rect.right() - w - 6, rect.top() + 6, w, 18)
            painter.setPen(QPen(p.q("warn") if "EMULATED" in self.watermark else p.q("text_dim"), 1, Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(band)
            painter.drawText(band, Qt.AlignmentFlag.AlignCenter, self.watermark)
            painter.restore()

        if not samples:
            painter.setPen(p.q("text_faint"))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, "No samples yet")
            return

        def xy(sample, s):
            rng = ranges[s.axis]
            v = getattr(sample, s.key)
            x = rect.right() - (end - sample.t) / self.window_s * rect.width()
            y = rect.bottom() - (v - rng[0]) / (rng[1] - rng[0]) * rect.height()
            return QPointF(x, y)

        # Limit lines.
        for limit in self.limits:
            rng = ranges.get(limit.axis)
            if not rng:
                continue
            y = rect.bottom() - (limit.value - rng[0]) / (rng[1] - rng[0]) * rect.height()
            painter.setPen(QPen(p.q("trace_limit"), 1, Qt.PenStyle.DashLine))
            painter.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
            painter.setPen(p.q("trace_limit"))
            if limit.axis == "left":
                painter.drawText(QRectF(rect.left() + 4, y - 15, 220, 14), Qt.AlignmentFlag.AlignLeft, limit.label)
            else:
                painter.drawText(QRectF(rect.right() - 224, y + 2, 220, 14), Qt.AlignmentFlag.AlignRight, limit.label)

        # Traces.
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setClipRect(rect)
        for s in self.series:
            path = QPainterPath()
            started = False
            for sample in samples:
                if getattr(sample, s.key) is None:
                    started = False
                    continue
                point = xy(sample, s)
                if started:
                    path.lineTo(point)
                else:
                    path.moveTo(point)
                    started = True
            painter.setPen(QPen(p.q(s.trace), 1.5))
            painter.drawPath(path)
        painter.setClipping(False)

        # Crosshair.
        target = self._cursor_sample(samples, end, rect)
        if target is not None:
            x = xy(target, self.series[0]).x()
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            painter.setPen(QPen(p.q("accent"), 1))
            painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
            lines = [f"{end - target.t:.1f} s ago"]
            for s in self.series:
                v = getattr(target, s.key)
                lines.append(f"{s.label}  {'—' if v is None else f'{v:.{s.decimals}f}'} {s.unit}")
            width = max(fm.horizontalAdvance(t) for t in lines) + 14
            height = len(lines) * (fm.height() + 1) + 8
            bx = x + 8 if x + 8 + width < rect.right() else x - 8 - width
            box = QRectF(bx, rect.top() + 6, width, height)
            painter.fillRect(box, p.q("surface_raised"))
            painter.setPen(QPen(p.q("border"), 1))
            painter.drawRect(box)
            for i, t in enumerate(lines):
                color = p.q("text_dim") if i == 0 else p.q(self.series[i - 1].trace)
                painter.setPen(color)
                painter.drawText(QRectF(box.left() + 7, box.top() + 4 + i * (fm.height() + 1), width, fm.height()),
                                 Qt.AlignmentFlag.AlignLeft, t)
            for s in self.series:
                if getattr(target, s.key) is None:
                    continue
                pt = xy(target, s)
                painter.setBrush(p.q(s.trace))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawRect(QRectF(pt.x() - 2, pt.y() - 2, 4, 4))

    def _axis_color(self, axis):
        group = [s for s in self.series if s.axis == axis]
        p = theme.current()
        return getattr(p, group[0].trace) if len(group) == 1 else p.text_dim

    def _cursor_sample(self, samples, end, rect):
        if not samples:
            return None
        if self.cursor_index is not None:
            return samples[max(0, len(samples) - 1 - self.cursor_index)]
        if self.cursor_x is None or not rect.contains(QPointF(self.cursor_x, rect.center().y())):
            return None
        t = end - (rect.right() - self.cursor_x) / rect.width() * self.window_s
        return min(samples, key=lambda s: abs(s.t - t))

    # ---- interaction
    def mouseMoveEvent(self, event):
        self.cursor_x = event.position().x()
        self.cursor_index = None
        self.update()

    def leaveEvent(self, _event):
        self.cursor_x = None
        self.update()

    def keyPressEvent(self, event):
        key = event.key()
        if key in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            step = 1 if key == Qt.Key.Key_Left else -1
            self.cursor_index = max(0, (self.cursor_index or 0) + step)
            self.update()
        elif key == Qt.Key.Key_Escape:
            self.cursor_index = None
            self.update()
        else:
            super().keyPressEvent(event)

    def focusOutEvent(self, event):
        self.cursor_index = None
        self.update()
        super().focusOutEvent(event)

    def summary(self):
        samples, _ = self.visible()
        parts = []
        for s in self.series:
            values = [getattr(x, s.key) for x in samples if getattr(x, s.key) is not None]
            if values:
                parts.append(f"{s.label} min {min(values):.{s.decimals}f} avg {sum(values) / len(values):.{s.decimals}f} "
                             f"max {max(values):.{s.decimals}f} {s.unit}")
        return "; ".join(parts) or "no data"
