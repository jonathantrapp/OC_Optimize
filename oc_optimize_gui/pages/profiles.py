"""Profile management (Ctrl+6): discover, inspect, compare, validate, export.

OC Optimize never applies a profile (no startup apply, no persistent apply).
Users load the exported NVOC curve or the Afterburner deltas with their own
tool; this page shows what evidence each profile has.
"""

import os
import shutil
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (QFileDialog, QHeaderView, QMessageBox, QPlainTextEdit, QSplitter, QTableView,
                               QVBoxLayout, QWidget)

from .. import theme
from ..services.commands import Commands
from ..services.evidence import collect
from ..services.profiles import discover, fits_curve
from ..widgets.delegates import ProvenanceDelegate, mode_text
from ..widgets.common import Panel, Sheet, button, label
from ..widgets.jobs import confirm_and_run
from ..widgets.vfchart import Curve, VfChart
from .base import Page


COLUMNS = ["Src", "Name", "Tier", "Cap MHz", "Cap mV", "Margin", "Mem", "Stability (holds)", "Schema"]
NUMERIC_COLS = (3, 4, 5, 6)
STABILITY, SCHEMA = 7, 8


class ProfilesPage(Page):
    title = "Profiles"

    def __init__(self, session, window=None):
        super().__init__(session, window)
        self.commands = Commands(session)
        self.subtitle.setText("Data files only: OC Optimize never applies a profile at startup")
        self.add_header_widget(button("Add folder…", self._add_folder))
        self.add_header_widget(button("Refresh", self.reload, tip="Re-read profile folders (F5 refreshes safety)"))
        split = QSplitter(Qt.Orientation.Horizontal)
        list_panel = Panel("Profiles").set_flush()
        self.model = QStandardItemModel(0, len(COLUMNS))
        self.model.setHorizontalHeaderLabels(COLUMNS)
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setItemDelegateForColumn(0, ProvenanceDelegate(self.table))
        self.table.setSortingEnabled(True)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableView.SelectionMode.SingleSelection)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(theme.ROW_H)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.setEditTriggers(QTableView.EditTrigger.NoEditTriggers)
        self.table.setAccessibleName("Profiles")
        self.table.selectionModel().selectionChanged.connect(self._selected)
        list_panel.add(self.table, 1)
        self.folders = label("", "caption", "Caption")
        self.folders.setContentsMargins(theme.SM, theme.XS, theme.SM, theme.XS)
        self.folders.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        list_panel.add(self.folders)
        split.addWidget(list_panel)

        right = QWidget()
        col = QVBoxLayout(right)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(theme.XS)
        detail = Panel("Details")
        self.detail = Sheet([("name", "Name"), ("tier", "Tier"), ("mode", "Evidence mode"), ("cap", "Cap"),
                             ("margin", "Margin", "MHz"), ("memory", "Memory offset", "MHz"), ("gpu", "For GPU"),
                             ("created", "Created"), ("validation", "Backend validation"), ("holds", "Stability"),
                             ("schema", "Schema check"), ("file", "File")], label_width=120)
        detail.add(self.detail)
        self.validate_btn = detail.add_action(button("Validate…", self._validate, tip="Run hardware-validate-profile"))
        self.export_btn = detail.add_action(button("Export NVOC CSV…", self._export))
        self.open_btn = detail.add_action(button("Show file", self._show))
        col.addWidget(detail)
        curve = Panel("Curve vs stock").set_flush()
        self.chart = VfChart()
        top = session.scales()["max_mv"]
        self.chart.set_x_range(top - 400, top)
        self.chart.setMinimumHeight(200)
        curve.add(self.chart, 1)
        col.addWidget(curve, 1)
        self.problems = QPlainTextEdit()
        self.problems.setReadOnly(True)
        self.problems.setMaximumHeight(70)
        self.problems.setPlaceholderText("Schema check messages from the backend")
        col.addWidget(self.problems)
        split.addWidget(right)
        split.setSizes([700, 520])
        self.body.addWidget(split, 1)
        self.entries = []
        self.loaded = False

    def activated(self):
        if not self.loaded:
            self.reload()

    def _dirs(self):
        return [self.session.work / "out" / "profiles", *self.session.profile_dirs]

    def reload(self):
        self.entries = discover(self._dirs())
        self.evidence = collect(self.session.reader(name) for name in self.session.journals)
        self.model.removeRows(0, self.model.rowCount())
        p = theme.current()
        stock = self._stock()
        cap = self.session.capability
        same_model = bool(cap and cap.level == "validated")
        here = (getattr(self.session.device, "uuid", "") or "").casefold()
        self.matches = {}
        for row, e in enumerate(self.entries):
            d = e.data
            ev = self.evidence.get(e.name)
            mine = (d.get("uuid") or "").casefold() == here
            match = mine or (same_model and fits_curve(e, stock))
            self.matches[e.name] = (mine, match)
            num = lambda v, f="{:g}": f.format(v) if isinstance(v, (int, float)) else "—"  # noqa: E731
            cells = [e.provenance.badge, e.name, e.tier, num(d.get("cap_mhz"), "{:.0f}"), num(d.get("cap_mv")),
                     num(d.get("margin_mhz")), f"{d['memory_offset_mhz']:+}" if d.get("memory_offset_mhz") else "0",
                     ev.short() if ev else "—", "ok" if e.valid else "invalid"]
            items = [QStandardItem(c) for c in cells]
            items[0].setData(row, Qt.ItemDataRole.UserRole)
            for col in NUMERIC_COLS:
                items[col].setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                items[col].setFont(theme.font("value"))
            if not e.valid:
                items[SCHEMA].setForeground(p.q("fault"))
            if ev is not None:
                color = {"fail": "fault", "pass": "ok", "warn": "warn"}.get(ev.kind)
                if color:
                    items[STABILITY].setForeground(p.q(color))
                items[STABILITY].setToolTip(ev.summary())
                if ev.verdict == "unstable":
                    items[1].setToolTip(f"{e.name}: {ev.summary()}")
            if not match:
                for item in items[1:STABILITY]:
                    item.setForeground(p.q("text_faint"))
                items[1].setToolTip(f"{e.name}: made on another GPU model; shown for reference only")
            self.model.appendRow(items)
        dirs = [str(d) for d in self._dirs() if Path(d).is_dir()]
        self.folders.setText("Profile folders:\n" + "\n".join(dirs) if dirs else "No profile folders yet. "
                             "Characterization writes profiles to the GUI data folder.")
        self.loaded = True
        if self.entries:
            self.table.selectRow(0)
        self._enable()

    def _stock(self):
        try:
            return [(pt.voltage_mv, pt.frequency_mhz) for pt in self.session.device.curve()]
        except Exception:  # DeviceError: no match without a readable curve
            return []

    def _current(self):
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return None
        index = self.model.item(rows[0].row(), 0).data(Qt.ItemDataRole.UserRole)
        return self.entries[index] if index is not None and index < len(self.entries) else None

    def _selected(self, *_):
        e = self._current()
        self._enable()
        if e is None:
            return
        s = e.summary()
        p = theme.current()
        for key in ("name", "tier", "mode", "cap", "margin", "memory", "gpu", "created", "validation"):
            self.detail.set(key, s.get(key))
        self.detail.set("mode", mode_text(s.get("mode")))
        self.detail.values["mode"].setToolTip(str(s.get("mode") or ""))
        uuid = (e.data.get("uuid") or "")
        here = getattr(self.session.device, "uuid", "") or ""
        mine, match = self.matches.get(e.name, (False, False))
        if mine:
            self.detail.set("gpu", f"This GPU ({uuid[:13]}…)", p.ok)
        elif match:
            self.detail.set("gpu", f"Same model, another card ({uuid[:13]}…)", p.text_dim)
        elif uuid:
            self.detail.set("gpu", f"Another GPU model ({uuid[:13]}…): reference only", p.warn)
        self.detail.values["gpu"].setToolTip(uuid)
        ev = self.evidence.get(e.name)
        color = {"fail": p.fault, "pass": p.ok, "warn": p.warn}.get(ev.kind) if ev else None
        self.detail.set("holds", ev.summary() if ev else "No holds recorded", color)
        self.detail.values["holds"].setWordWrap(True)
        self.detail.set("schema", "ok" if e.valid else "invalid", p.ok if e.valid else p.fault)
        self.detail.set("file", e.path.name)
        self.detail.values["file"].setToolTip(str(e.path))
        self.problems.setPlainText(e.problems or "Backend check_profile: no problems.")
        self.chart.set_curves([Curve("Stock", e.stock_points, "trace_stock", dashed=True),
                               Curve(e.name, e.points, "trace_clock", marks=e.marks())])
        cap = e.data.get("cap_mv")
        self.chart.markers = [(float(cap), f"cap {cap} mV")] if isinstance(cap, (int, float)) else []
        top = self.session.scales()["max_mv"]
        lo = min((mv for mv, _ in e.points if mv >= top - 450), default=top - 400)
        self.chart.set_x_range(max(top - 450, lo), top)

    def _enable(self):
        e = self._current()
        own = e is not None and (e.data.get("uuid") or "").casefold() == self.session.job_gpu.casefold()
        self.validate_btn.setEnabled(bool(e and e.valid and own and self.session.writes_allowed
                                          and not self.session.runner.running))
        tip = ("Validate this profile on its GPU" if own else
               "This profile belongs to another GPU UUID" if e else "Select a profile")
        if not self.session.writes_allowed:
            tip = self.session.write_block_reason()
        self.validate_btn.setToolTip(tip)
        match = self.matches.get(e.name, (False, False))[1] if e else False
        self.export_btn.setEnabled(bool(e and e.nvoc_csv and match))
        self.export_btn.setToolTip("Export the driver curve CSV for this GPU model" if match else
                                   "Made on another GPU model: its curve does not apply to this GPU" if e else "")
        self.open_btn.setEnabled(e is not None)

    def _validate(self):
        e = self._current()
        if e:
            confirm_and_run(self, self.session, self.commands.validate(e.path, memory=bool(e.data.get("memory_offset_mhz"))))

    def _export(self):
        e = self._current()
        if not e or not e.nvoc_csv:
            return
        target, _ = QFileDialog.getSaveFileName(self, "Export NVOC curve CSV", e.nvoc_csv.name, "CSV (*.csv)")
        if target:
            shutil.copyfile(e.nvoc_csv, target)

    def _show(self):
        e = self._current()
        if e and os.name == "nt":
            import subprocess

            subprocess.Popen(["explorer", "/select,", str(e.path)])  # noqa: S603,S607

    def _add_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Profile folder")
        if folder and Path(folder) not in self.session.profile_dirs:
            self.session.profile_dirs.append(Path(folder))
            self.reload()

    def safety_changed(self, _state):
        if self.isVisible():
            self._enable()
