"""Horizontal comparison bars: mean with run range, delta vs a baseline."""

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QBrush, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from .. import theme
from .chart import nice_step


class CompareBars(QWidget):
    """rows: [(label, mean, lo, hi, n, provenance_badge[, flag])], baseline label.
    A non-empty flag ("unstable") draws the bar hatched in the fault colour
    with the flag text, so colour is not the only carrier."""

    ROW = 24

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows, self.baseline, self.unit = [], None, ""
        self.setMinimumHeight(80)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setAccessibleName("Benchmark comparison")

    def set_rows(self, rows, baseline=None, unit=""):
        self.rows, self.baseline, self.unit = list(rows), baseline, unit
        self.setMinimumHeight(max(80, 30 + len(self.rows) * self.ROW))
        self.setAccessibleDescription("; ".join(f"{r[0]} {r[1]:.0f} {unit}" for r in self.rows))
        self.update()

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
        x0 = max(0.0, lo - span * 0.6)
        x1 = hi + span * 0.08
        step = nice_step(x1 - x0, 5)
        v = (x0 // step + 1) * step
        while v < x1:
            x = plot.left() + (v - x0) / (x1 - x0) * plot.width()
            painter.setPen(QPen(p.q("grid"), 1))
            painter.drawLine(int(x), int(plot.top()), int(x), int(plot.bottom()))
            painter.setPen(p.q("text_faint"))
            painter.drawText(QRectF(x - 30, plot.bottom() + 2, 60, 14), Qt.AlignmentFlag.AlignCenter, f"{v:g}")
            v += step
        base = next((r for r in self.rows if r[0] == self.baseline), None)
        for i, row in enumerate(self.rows):
            name, mean, rlo, rhi, n, badge = row[:6]
            flag = row[6] if len(row) > 6 else ""
            y = plot.top() + i * self.ROW
            painter.setPen(p.q("text"))
            painter.drawText(QRectF(4, y, label_w - 50, self.ROW), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                             fm.elidedText(name, Qt.TextElideMode.ElideRight, label_w - 50))
            painter.setPen(p.q("text_dim"))
            painter.drawText(QRectF(label_w - 44, y, 40, self.ROW), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, badge)
            w = (mean - x0) / (x1 - x0) * plot.width()
            bar = QRectF(plot.left(), y + 6, w, self.ROW - 12)
            if flag:
                painter.fillRect(bar, p.q("fault_bg"))
                painter.fillRect(bar, QBrush(p.q("fault"), Qt.BrushStyle.BDiagPattern))
            else:
                painter.fillRect(bar, p.q("trace_stock") if name == self.baseline else p.q("accent"))
            if n > 1:
                a = plot.left() + (rlo - x0) / (x1 - x0) * plot.width()
                b = plot.left() + (rhi - x0) / (x1 - x0) * plot.width()
                painter.setPen(QPen(p.q("text"), 1))
                painter.drawLine(int(a), int(y + self.ROW / 2), int(b), int(y + self.ROW / 2))
                painter.drawLine(int(a), int(y + 8), int(a), int(y + self.ROW - 8))
                painter.drawLine(int(b), int(y + 8), int(b), int(y + self.ROW - 8))
            text = f"{mean:.0f} {self.unit}  n={n}"
            if base and name != self.baseline and base[1]:
                text += f"  {100 * (mean / base[1] - 1):+.1f} %"
            if flag:
                text += f"  {flag}"
            painter.setPen(p.q("text"))
            painter.setFont(theme.font("caption", mono=True))
            painter.drawText(QRectF(plot.right() + 8, y, right_w - 8, self.ROW),
                             Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)
            painter.setFont(font)
