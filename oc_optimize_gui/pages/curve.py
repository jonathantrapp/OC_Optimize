"""V/F curve viewer and draft editor (Ctrl+2)."""

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction, QKeySequence, QStandardItem, QStandardItemModel, QUndoCommand, QUndoStack
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFileDialog, QHeaderView, QInputDialog, QMessageBox, QSplitter,
                               QTableView, QVBoxLayout, QWidget)

from .. import theme
from ..services.device import DeviceError
from ..services.evidence import collect
from ..services.profiles import discover, export_draft, fits_curve
from ..widgets.common import Panel, Sheet, button, chart_actions, label, show_error
from ..widgets.vfchart import MAX_STEP_MHZ, Curve, VfChart
from .base import Page

COMPARE_TRACES = ("trace_clock", "trace_voltage", "trace_power")


class MovePoint(QUndoCommand):
    def __init__(self, page, index, old, new):
        super().__init__(f"Move point {index}")
        self.page, self.index, self.old, self.new = page, index, old, new

    def redo(self):
        self.page._set_point(self.index, self.new)

    def undo(self):
        self.page._set_point(self.index, self.old)

    def id(self):
        return 7

    def mergeWith(self, other):
        if other.index != self.index:
            return False
        self.new = other.new
        return True


class CurvePage(Page):
    title = "V/F curve"

    def __init__(self, session, window=None):
        super().__init__(session, window)
        self.stock = []
        self.draft = None
        self.profiles = []
        self.undo = QUndoStack(self)

        self.compare = [QComboBox() for _ in range(2)]
        for i, box in enumerate(self.compare):
            box.setMinimumWidth(200)
            box.setAccessibleName(f"Comparison profile {i + 1}")
            box.currentIndexChanged.connect(self._redraw)
            self.add_header_widget(label(f"Compare {i + 1}", obj="Dim"))
            self.add_header_widget(box)
        self.edit_toggle = QCheckBox("Edit draft")
        self.edit_toggle.setToolTip("Drag points or use ← → ↑ ↓. Drafts are exported as files and never applied.")
        self.edit_toggle.toggled.connect(self._edit)
        self.add_header_widget(self.edit_toggle)
        self.reload = button("Read curve", self.refresh, tip="Read the driver's V/F table (read-only)")
        self.add_header_widget(self.reload)

        split = QSplitter(Qt.Orientation.Horizontal)
        left = Panel("Voltage / frequency (driver table)").set_flush()
        self.chart = VfChart()
        top = session.scales()["max_mv"]
        self.chart.set_x_range(top - 400, top)
        self.chart.watermark = session.provenance.watermark
        cap = session.capability
        if cap and cap.core_step_mhz:
            self.chart.step_mhz = cap.core_step_mhz
        envelope = (cap.envelope if cap else {}) or {}
        if envelope.get("max_voltage_mv"):
            self.chart.markers = [(float(envelope["max_voltage_mv"]), f"{envelope['max_voltage_mv']} mV ceiling")]
        self.chart.pointMoved.connect(self._moved)
        left.add(self.chart, 1)
        self.undo_btn = left.add_action(button("Undo", self.undo.undo, tip="Ctrl+Z"))
        self.redo_btn = left.add_action(button("Redo", self.undo.redo, tip="Ctrl+Y"))
        self.export_btn = left.add_action(button("Export draft…", self._export, tip="Write the draft as JSON + NVOC CSV"))
        chart_actions(left, self.chart, "vf-curve", lambda: f"V/F curve · {session.provenance.watermark or 'measured'}")
        for b in (self.undo_btn, self.redo_btn, self.export_btn):
            b.setEnabled(False)
        self.undo.canUndoChanged.connect(self.undo_btn.setEnabled)
        self.undo.canRedoChanged.connect(self.redo_btn.setEnabled)
        for key, slot in (("Ctrl+Z", self.undo.undo), ("Ctrl+Y", self.undo.redo)):
            action = QAction(self)
            action.setShortcut(QKeySequence(key))
            action.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            action.triggered.connect(slot)
            self.addAction(action)
        split.addWidget(left)

        side = QWidget()
        col = QVBoxLayout(side)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(theme.XS)
        info = Panel("Curve facts")
        self.facts = Sheet([("points", "Driver points"), ("step", "Frequency step", "MHz"), ("range", "Voltage range", "mV"),
                            ("stock_top", "Stock at ceiling", "MHz"), ("semantics", "Normalization model"),
                            ("violations", "Step-limit violations")], label_width=130)
        info.add(self.facts)
        col.addWidget(info)
        table_panel = Panel("Points (visible range)").set_flush()
        self.model = QStandardItemModel(0, 5)
        self.model.setHorizontalHeaderLabels(["#", "mV", "Stock", "Compare", "Δ MHz"])
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(theme.ROW_H)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.setEditTriggers(QTableView.EditTrigger.NoEditTriggers)
        self.table.setAccessibleName("Curve points")
        table_panel.add(self.table, 1)
        col.addWidget(table_panel, 1)
        side.setMinimumWidth(340)
        side.setMaximumWidth(440)
        split.addWidget(side)
        split.setStretchFactor(0, 1)
        self.body.addWidget(split, 1)
        self.loaded = False

    def activated(self):
        if not self.loaded:
            self.refresh()

    def refresh(self):
        try:
            curve = self.session.device.curve()
        except DeviceError as exc:
            show_error(self, "Could not read the V/F table", "The driver's V/F table could not be read.", exc,
                       "Check that the NVIDIA driver is running, then Read curve again. Diagnostics has more.")
            return
        self.stock = [(p.voltage_mv, p.frequency_mhz) for p in curve]
        found = discover(self.session.profile_dirs)
        cap = self.session.capability
        same_model = bool(cap and cap.level == "validated")
        uuid = getattr(self.session.device, "uuid", None)
        self.profiles = [e for e in found
                         if e.data.get("uuid") == uuid or (same_model and fits_curve(e, self.stock))]
        hidden = len(found) - len(self.profiles)
        tip = (f"{hidden} profile(s) made on another GPU model are not listed." if hidden
               else "Profiles made on this GPU model.")
        evidence = collect(self.session.reader(name) for name in self.session.journals)
        for box in self.compare:
            box.setToolTip(tip)
            current = box.currentText()
            box.blockSignals(True)
            box.clear()
            box.addItem("— none —", None)
            for entry in self.profiles:
                ev = evidence.get(entry.name)
                tag = " · unstable" if ev is not None and ev.verdict == "unstable" else ""
                box.addItem(f"{entry.name} ({entry.provenance.badge}{tag})", entry)
                if tag:
                    box.setItemData(box.count() - 1, ev.summary(), Qt.ItemDataRole.ToolTipRole)
            index = box.findText(current)
            box.setCurrentIndex(index if index >= 0 else 0)
            box.blockSignals(False)
        if self.compare[0].currentIndex() == 0 and self.profiles:
            # Default to the most recent profile that passed backend validation,
            # else the most recent one without a recorded driver reset. An
            # unstable profile is never preselected; with only those, show none.
            usable = [i for i, e in enumerate(self.profiles)
                      if getattr(evidence.get(e.name), "verdict", "") != "unstable"]
            validated = [i for i in usable if self.profiles[i].provenance.badge == "VALID"]
            if validated or usable:
                best = max(validated or usable, key=lambda i: str(self.profiles[i].data.get("created") or ""))
                self.compare[0].setCurrentIndex(best + 1)
        self.loaded = True
        cap = self.session.capability
        self.facts.set("points", len(curve))
        self.facts.set("step", cap.core_step_mhz if cap else None)
        self.facts.set("range", f"{curve[0].voltage_mv:.1f}–{curve[-1].voltage_mv:.1f}" if curve else None)
        env = (cap.envelope if cap else {}) or {}
        ceiling = env.get("max_voltage_mv", 1100)
        top = [f for mv, f in self.stock if mv <= ceiling]
        self.facts.set("stock_top", f"{top[-1]:.0f}" if top else None)
        self.facts.set("semantics", cap.semantics if cap and cap.semantics else "unmeasured (read-only)")
        self._redraw()

    def _selected(self):
        return [box.currentData() for box in self.compare if box.currentData() is not None]

    def _redraw(self, *_):
        curves = [Curve("Stock", self.stock, "trace_stock", dashed=True)]
        for i, entry in enumerate(self._selected()):
            curves.append(Curve(entry.name, entry.points, COMPARE_TRACES[i], marks=entry.marks()))
        if self.draft is not None:
            curves.append(Curve("Draft", self.draft, "trace_memory", editable=True))
        self.chart.set_curves(curves)
        self.chart.set_edit(self.draft is not None and self.edit_toggle.isChecked())
        violations = self.chart.violations()
        p = theme.current()
        self.facts.set("violations", f"{len(violations)} (> {MAX_STEP_MHZ} MHz)" if violations else "none",
                       p.fault if violations else None)
        self.export_btn.setEnabled(self.draft is not None and not violations)
        self._fill_table(curves)

    def _fill_table(self, curves):
        self.model.removeRows(0, self.model.rowCount())
        lo, hi = self.chart.x_range
        first = curves[1] if len(curves) > 1 else None
        self.model.setHeaderData(3, Qt.Orientation.Horizontal, "Compare")
        lookup = dict(first.points) if first else {}
        for index, (mv, f) in enumerate(self.stock):
            if not lo <= mv <= hi:
                continue
            other = lookup.get(mv)
            cells = [str(index), f"{mv:.2f}", f"{f:.0f}", "—" if other is None else f"{other:.0f}",
                     "—" if other is None else f"{other - f:+.0f}"]
            items = []
            for c in cells:
                item = QStandardItem(c)
                item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                item.setFont(theme.font("value"))
                items.append(item)
            self.model.appendRow(items)

    # ---- draft editing
    def _edit(self, on):
        if on and self.draft is None:
            base = self._selected()[0].points if self._selected() else self.stock
            self.draft = list(base)
            self.undo.clear()
        self._redraw()

    def _moved(self, index, mhz):
        if self.draft is None:
            return
        pts = sorted(self.draft)
        old = pts[index][1]
        if mhz != old:
            self.undo.push(MovePoint(self, index, old, mhz))

    def _set_point(self, index, mhz):
        pts = sorted(self.draft)
        mv, _ = pts[index]
        pts[index] = (mv, mhz)
        self.draft = pts
        self._redraw()

    def _export(self):
        name, ok = QInputDialog.getText(self, "Export curve draft", "Draft name (letters, digits, - and _):",
                                        text="draft-curve")
        if not ok or not name.strip():
            return
        folder = QFileDialog.getExistingDirectory(self, "Export folder", str(self.session.work))
        if not folder:
            return
        safe = "".join(c for c in name.strip() if c.isalnum() or c in "-_")[:60] or "draft-curve"
        path = export_draft(self.draft, self.stock, folder, safe, self.session.device.uuid)
        QMessageBox.information(self, "Draft exported",
                                f"Wrote {path.name} and its NVOC CSV.\n\nA draft carries no test evidence. "
                                "OC Optimize will not validate or apply it.")
