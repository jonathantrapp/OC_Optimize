"""Benchmark comparison as dot-and-whisker rows: mean dot, run range
whisker, and a vertical reference line at the baseline mean.

Dots (position on a common scale) rather than bars: a bar on an axis that
does not start at zero exaggerates small differences, and a zero-based bar
would hide the 1–3 % deltas that matter here."""

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from .. import theme
from .chart import nice_step


class CompareBars(QWidget):
    """rows: [(label, mean, lo, hi, n, provenance_badge[, flag])], baseline label.
    A non-empty flag ("unstable") hatches the row in the fault colour, draws
    the dot as a cross and prints the flag, so colour is not the only carrier.
    Fewer than three runs draw a hollow dot marked "indicative"."""

    ROW = 24

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows, self.baseline, self.unit = [], None, ""
        self.setMinimumHeight(80)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setAccessibleName("Benchmark comparison")

    def set_rows(self, rows, baseline=None, unit=""):
        self.rows, self.baseline, self.unit = list(rows), baseline, unit
        self.setMinimumHeight(max(80, 44 + len(self.rows) * self.ROW))
        self.setAccessibleDescription("; ".join(f"{r[0]} {r[1]:.0f} {unit}" for r in self.rows))
        self.update()

    def sizeHint(self):
        from PySide6.QtCore import QSize
        return QSize(400, self.minimumHeight())

    def paintEvent(self, _event):
        p = theme.current()
        painter = QPainter(self)
        painter.fillRect(self.rect(), p.q("surface"))
        font = theme.font("caption")
        painter.setFont(font)
        fm = QFontMetrics(font)
        if not self.rows:
            painter.setPen(p.q("text_faint"))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "No results for this benchmark")
            return
        label_w = min(240, max(fm.horizontalAdvance(r[0]) for r in self.rows) + 46)
        right_w = 210
        plot = QRectF(label_w, 6, max(40, self.width() - label_w - right_w), len(self.rows) * self.ROW)
        hi = max(r[3] for r in self.rows)
        lo = min(r[2] for r in self.rows)
        span = max(1.0, hi - lo)
        x0 = max(0.0, lo - span * 0.15)
        x1 = hi + span * 0.15
        step = nice_step(x1 - x0, 5)
        v = (x0 // step + 1) * step
        while v < x1:
            x = plot.left() + (v - x0) / (x1 - x0) * plot.width()
            painter.setPen(QPen(p.q("grid"), 1))
            painter.drawLine(int(x), int(plot.top()), int(x), int(plot.bottom()))
            painter.setPen(p.q("text_faint"))
            painter.drawText(QRectF(x - 30, plot.bottom() + 2, 60, 14), Qt.AlignmentFlag.AlignCenter, f"{v:g}")
            v += step
        def px(value):
            return plot.left() + (value - x0) / (x1 - x0) * plot.width()

        base = next((r for r in self.rows if r[0] == self.baseline), None)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        for i, row in enumerate(self.rows):
            name, mean, rlo, rhi, n, badge = row[:6]
            flag = row[6] if len(row) > 6 else ""
            y = plot.top() + i * self.ROW
            cy = y + self.ROW / 2
            if flag:
                band = QRectF(plot.left(), y + 3, plot.width(), self.ROW - 6)
                painter.fillRect(band, p.q("fault_bg"))
                painter.fillRect(band, QBrush(p.q("fault"), Qt.BrushStyle.BDiagPattern))
            painter.setPen(p.q("text"))
            painter.drawText(QRectF(4, y, label_w - 50, self.ROW), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                             fm.elidedText(name, Qt.TextElideMode.ElideRight, label_w - 50))
            painter.setPen(p.q("text_dim"))
            painter.drawText(QRectF(label_w - 44, y, 40, self.ROW), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, badge)
            # Leader from the axis start so rows stay easy to follow.
            painter.setPen(QPen(p.q("grid"), 1, Qt.PenStyle.DotLine))
            painter.drawLine(QPointF(plot.left(), cy), QPointF(px(mean), cy))
            color = p.q("fault") if flag else (p.q("trace_stock") if name == self.baseline else p.q("accent"))
            if n > 1:
                painter.setPen(QPen(color, 1.5))
                painter.drawLine(QPointF(px(rlo), cy), QPointF(px(rhi), cy))
                for v in (rlo, rhi):
                    painter.drawLine(QPointF(px(v), cy - 4), QPointF(px(v), cy + 4))
            c = QPointF(px(mean), cy)
            if flag:
                painter.setPen(QPen(color, 2))
                painter.drawLine(c + QPointF(-4, -4), c + QPointF(4, 4))
                painter.drawLine(c + QPointF(-4, 4), c + QPointF(4, -4))
            else:
                painter.setPen(QPen(color, 1.5))
                painter.setBrush(p.q("surface") if n < 3 else color)
                painter.drawEllipse(c, 4.5, 4.5)
                painter.setBrush(Qt.BrushStyle.NoBrush)
            text = f"{mean:.0f} {self.unit}  n={n}"
            if base and name != self.baseline and base[1]:
                text += f"  {100 * (mean / base[1] - 1):+.1f} %"
            if flag:
                text += f"  {flag}"
            elif n < 3:
                text += "  indicative"
            painter.setPen(p.q("text"))
            painter.setFont(theme.font("caption_num"))
            painter.drawText(QRectF(plot.right() + 8, y, right_w - 8, self.ROW),
                             Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)
            painter.setFont(font)
        if base:
            x = px(base[1])
            painter.setPen(QPen(p.q("trace_stock"), 1, Qt.PenStyle.DashLine))
            painter.drawLine(QPointF(x, plot.top()), QPointF(x, plot.bottom()))
            painter.setPen(p.q("text_dim"))
            painter.drawText(QRectF(x - 60, plot.bottom() + 14, 120, 14), Qt.AlignmentFlag.AlignCenter, "baseline")
