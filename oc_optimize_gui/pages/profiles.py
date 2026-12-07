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
from ..services.profiles import discover
from ..widgets.common import Panel, Sheet, button, label
from ..widgets.jobs import confirm_and_run
from ..widgets.vfchart import Curve, VfChart
from .base import Page


def hold_evidence(reader):
    """name -> (passed, failed) game/benchmark holds recorded in the journal."""
    out = {}
    if reader is None:
        return out
    for t in reader.trials():
        if not t.note.startswith(("benchmark hold", "game hold")) or ":" not in t.note:
            continue
        name = t.note.split(":", 1)[1].strip()
        passed, failed = out.get(name, (0, 0))
        out[name] = (passed + (t.outcome == "passed"), failed + (t.outcome in ("rejected", "aborted")))
    return out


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
        self.model = QStandardItemModel(0, 8)
        self.model.setHorizontalHeaderLabels(["Src", "Name", "Tier", "Cap", "Margin", "Mem", "Evidence", "Schema"])
        self.table = QTableView()
        self.table.setModel(self.model)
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
        self.folders.setWordWrap(True)
        list_panel.add(self.folders)
        split.addWidget(list_panel)

        right = QWidget()
        col = QVBoxLayout(right)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(theme.XS)
        detail = Panel("Details")
        self.detail = Sheet([("name", "Name"), ("tier", "Tier"), ("mode", "Evidence mode"), ("cap", "Cap"),
                             ("margin", "Margin", "MHz"), ("memory", "Memory offset", "MHz"), ("gpu", "For GPU"),
                             ("created", "Created"), ("validation", "Backend validation"), ("holds", "Game holds"),
                             ("schema", "Schema check"), ("file", "File")], label_width=120)
        detail.add(self.detail)
        self.validate_btn = detail.add_action(button("Validate…", self._validate, tip="Run hardware-validate-profile"))
        self.export_btn = detail.add_action(button("Export NVOC CSV…", self._export))
        self.open_btn = detail.add_action(button("Show file", self._show))
        col.addWidget(detail)
        curve = Panel("Curve vs stock").set_flush()
        self.chart = VfChart()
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
        evidence = {}
        for name in self.session.journals:
            reader = self.session.reader(name)
            try:
                for key, (ok, bad) in hold_evidence(reader).items():
                    a, b = evidence.get(key, (0, 0))
                    evidence[key] = (a + ok, b + bad)
            except Exception:
                continue
        self.evidence = evidence
        self.model.removeRows(0, self.model.rowCount())
        p = theme.current()
        for row, e in enumerate(self.entries):
            d = e.data
            passed, failed = evidence.get(e.name, (0, 0))
            hold = f"{passed} pass / {failed} fail" if passed or failed else "—"
            cap = (f"{d['cap_mhz']:.0f} @ {d['cap_mv']:g}" if isinstance(d.get("cap_mhz"), (int, float))
                   and isinstance(d.get("cap_mv"), (int, float)) else "—")
            cells = [e.provenance.badge, e.name, e.tier, cap,
                     str(d.get("margin_mhz", "—")), f"{d.get('memory_offset_mhz', 0):+}" if d.get("memory_offset_mhz") else "0",
                     hold, "ok" if e.valid else "INVALID"]
            items = [QStandardItem(c) for c in cells]
            items[0].setData(row, Qt.ItemDataRole.UserRole)
            if not e.valid:
                items[7].setForeground(theme.current().q("fault"))
            if failed:
                items[6].setForeground(theme.current().q("fault"))
            elif passed:
                items[6].setForeground(theme.current().q("ok"))
            self.model.appendRow(items)
        self.folders.setText("Folders: " + " · ".join(str(d) for d in self._dirs() if Path(d).is_dir()))
        self.loaded = True
        if self.entries:
            self.table.selectRow(0)
        self._enable()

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
        passed, failed = self.evidence.get(e.name, (0, 0))
        self.detail.set("holds", f"{passed} passed, {failed} failed" if passed or failed else "none recorded",
                        p.fault if failed else (p.ok if passed else None))
        self.detail.set("schema", "ok" if e.valid else "invalid", p.ok if e.valid else p.fault)
        self.detail.set("file", e.path.name)
        self.detail.values["file"].setToolTip(str(e.path))
        self.problems.setPlainText(e.problems or "Backend check_profile: no problems.")
        self.chart.set_curves([Curve("Stock", e.stock_points, "trace_stock", dashed=True),
                               Curve(e.name, e.points, "trace_clock", marks=e.marks())])
        cap = e.data.get("cap_mv")
        self.chart.markers = [(float(cap), f"cap {cap} mV")] if isinstance(cap, (int, float)) else []
        lo = min((mv for mv, _ in e.points if mv >= 650), default=700)
        self.chart.set_x_range(max(650, lo), 1100)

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
        self.export_btn.setEnabled(bool(e and e.nvoc_csv))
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
