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
from ..services.profiles import discover, fits_curve, standing
from ..widgets.delegates import STATUS_ROLE, ProvenanceDelegate, StatusDelegate, mode_text
from ..widgets.common import FitScrollArea, Panel, Sheet, button, chart_actions, label
from ..widgets.jobs import confirm_and_run
from ..widgets.vfchart import Curve, VfChart
from .base import Page


# Name is never elided: "-m30" and "-m45" are the distinguishing part. Tier,
# margin and schema detail live in the side sheet so stability evidence fits
# without horizontal scrolling.
COLUMNS = ["Src", "Name", "Standing", "Cap MHz@mV", "Mem", "Stability evidence"]
NAME, STANDING_COL, CAP, MEM, STABILITY = 1, 2, 3, 4, 5
NUMERIC_COLS = (CAP, MEM)
SORT_ROLE = Qt.ItemDataRole.UserRole + 3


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
        self.table.setItemDelegateForColumn(STANDING_COL, StatusDelegate(self.table))
        self.model.setSortRole(SORT_ROLE)
        self.table.setSortingEnabled(True)
        self.table.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.table.setWordWrap(True)
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableView.SelectionMode.SingleSelection)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(theme.ROW_H)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(STABILITY, QHeaderView.ResizeMode.Stretch)
        header.setMinimumSectionSize(40)
        self.table.setEditTriggers(QTableView.EditTrigger.NoEditTriggers)
        self.table.setAccessibleName("Profiles")
        self.table.selectionModel().selectionChanged.connect(self._selected)
        list_panel.add(self.table, 1)
        self.table.viewport().installEventFilter(self)
        self.folders = label("", "caption", "Caption")
        self.folders.setContentsMargins(theme.SM, theme.XS, theme.SM, theme.XS)
        self.folders.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        list_panel.add(self.folders)
        split.addWidget(list_panel)

        right = QWidget()
        right.setMinimumWidth(360)
        col = QVBoxLayout(right)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(theme.XS)
        detail = Panel("Details")
        self.standing = label("", obj="StandingNote")
        self.standing.setWordWrap(True)
        detail.add(self.standing)
        self.detail = Sheet([("#file", "Profile file"), ("name", "Name"), ("file", "File"), ("created", "Created"),
                             ("schema", "Schema check"), ("tier", "Tier"),
                             ("#hw", "Hardware"), ("gpu", "Source GPU"), ("applies", "On this GPU"),
                             ("cap", "Cap"), ("margin", "Margin", "MHz"), ("memory", "Memory offset", "MHz"),
                             ("#ev", "Stability evidence"), ("mode", "Evidence mode"),
                             ("validation", "Backend validation"), ("holds", "Journal holds"),
                             ("revoked", "Revocations")], label_width=120,
                            wrap=("applies", "holds", "revoked", "schema"))
        detail.add(self.detail)
        self.validate_btn = detail.add_action(button("Validate…", self._validate, tip="Run hardware-validate-profile"))
        self.export_btn = detail.add_action(button("Export NVOC CSV…", self._export))
        self.open_btn = detail.add_action(button("Show file", self._show))
        col.addWidget(detail)
        curve = Panel("Curve vs stock").set_flush()
        self.chart = VfChart()
        chart_actions(curve, self.chart, "profile-curve", lambda: f"Profile curve vs stock · "
                      f"{getattr(self._current(), 'name', '')} · {session.gpu_name()}")
        top = session.scales()["max_mv"]
        self.chart.set_x_range(top - 400, top)
        self.chart.setMinimumHeight(200)
        curve.add(self.chart, 1)
        col.addWidget(curve, 1)
        self.problems = QPlainTextEdit()
        self.problems.setReadOnly(True)
        self.problems.setMaximumHeight(70)
        self.problems.setAccessibleName("Schema check messages")
        self.problems.hide()  # shown only for an invalid file
        col.addWidget(self.problems)
        self.chart.setMinimumHeight(170)
        split.addWidget(FitScrollArea(right))
        split.setStretchFactor(0, 1)
        split.setStretchFactor(1, 0)
        split.setSizes([800, 440])
        self.body.addWidget(split, 1)
        self.entries = []
        self.loaded = False

    def activated(self):
        if not self.loaded:
            self.reload()

    def eventFilter(self, obj, event):
        """Narrow tables drop Cap and Mem (both are in the detail sheet) so
        names and stability evidence stay readable without scrolling."""
        from PySide6.QtCore import QEvent

        if obj is self.table.viewport() and event.type() == QEvent.Type.Resize:
            narrow = event.size().width() < 640
            for col in (CAP, MEM):
                self.table.setColumnHidden(col, narrow)
        return super().eventFilter(obj, event)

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
        self.standings = {}
        for row, e in enumerate(self.entries):
            d = e.data
            ev = self.evidence.get(e.name)
            mine = (d.get("uuid") or "").casefold() == here
            match = mine or (same_model and fits_curve(e, stock))
            self.matches[e.name] = (mine, match)
            rank, kind, text, reason = standing(e, ev, match)
            self.standings[e.name] = (rank, kind, text, reason)
            cap_mhz, cap_mv = d.get("cap_mhz"), d.get("cap_mv")
            cap_text = (f"{cap_mhz:.0f} @ {cap_mv:g}" if isinstance(cap_mhz, (int, float))
                        and isinstance(cap_mv, (int, float)) else "—")
            mem = d.get("memory_offset_mhz")
            cells = [e.provenance.badge, e.name, text, cap_text, f"{mem:+}" if mem else "0",
                     ev.short() if ev else "No holds recorded"]
            items = [QStandardItem(c) for c in cells]
            items[0].setData(row, Qt.ItemDataRole.UserRole)
            sort_keys = [e.provenance.badge, e.name.casefold(), (rank, e.name.casefold()),
                         float(cap_mhz) if isinstance(cap_mhz, (int, float)) else -1.0,
                         float(mem or 0), (ev.short() if ev else "~")]
            for item, key in zip(items, sort_keys):
                item.setData(str(key) if not isinstance(key, (int, float)) else key, SORT_ROLE)
            items[STANDING_COL].setData(f"{rank:02d}{e.name.casefold()}", SORT_ROLE)
            items[STANDING_COL].setData(kind, STATUS_ROLE)
            items[STANDING_COL].setToolTip(reason)
            for col in NUMERIC_COLS:
                items[col].setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                items[col].setFont(theme.font("value"))
            if ev is not None:
                color = {"fail": "fault", "pass": "ok", "warn": "warn"}.get(ev.kind)
                if color:
                    items[STABILITY].setForeground(p.q(color))
                items[STABILITY].setToolTip(ev.summary())
            else:
                items[STABILITY].setForeground(p.q("text_dim"))
            items[NAME].setToolTip(f"{e.name}: {text}. {reason}")
            if not match:
                for item in items[NAME:STABILITY]:
                    if item is not items[STANDING_COL]:
                        item.setForeground(p.q("text_dim"))
            self.model.appendRow(items)
        self.table.sortByColumn(STANDING_COL, Qt.SortOrder.AscendingOrder)
        dirs = [str(d) for d in self._dirs() if Path(d).is_dir()]
        if not self.entries:
            self.folders.setText("No profiles found. Optimize → Find your card's limits writes candidate profiles "
                                 "to the GUI data folder; Add folder… reads profiles saved elsewhere."
                                 + ("\nSearched:\n" + "\n".join(dirs) if dirs else ""))
        else:
            self.folders.setText("Profile folders:\n" + "\n".join(dirs))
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
        rank, kind, text, reason = self.standings.get(e.name, (None, "pending", "", ""))
        color = {"fail": p.fault, "pass": p.ok}.get(kind, p.text)
        self.standing.setText(f"<b>{text}</b> · {reason}")
        self.standing.setStyleSheet(f"color: {color};")
        for key in ("name", "tier", "cap", "margin", "memory", "created", "validation"):
            self.detail.set(key, s.get(key))
        self.detail.set("mode", mode_text(s.get("mode")))
        self.detail.values["mode"].setToolTip(str(s.get("mode") or ""))
        uuid = (e.data.get("uuid") or "")
        here = getattr(self.session.device, "uuid", "") or ""
        mine, match = self.matches.get(e.name, (False, False))
        self.detail.set("gpu", ("This card" if mine else "Another card") + f" · {uuid[:12]}…" if uuid else "Not recorded",
                        p.text if mine else p.text_dim)
        self.detail.values["gpu"].setToolTip(f"Profile UUID {uuid}\nThis GPU {here}")
        if mine:
            self.detail.set("applies", "Yes: made on this card", p.ok)
        elif match:
            self.detail.set("applies", "Same model (stock V/F table matches); not tested on this card", p.text)
        else:
            self.detail.set("applies", "No: its stock V/F table differs from this card's. Reference only", p.warn)
        ev = self.evidence.get(e.name)
        ecolor = {"fail": p.fault, "pass": p.ok, "warn": p.warn}.get(ev.kind) if ev else None
        self.detail.set("holds", ev.summary() if ev else "No holds recorded", ecolor)
        self.detail.values["holds"].setToolTip(ev.summary() if ev else "")
        revoked = [r for r in e.data.get("revoked") or [] if isinstance(r, dict)]
        self.detail.set("revoked", "; ".join(f"{str(r.get('at', ''))[:10]} {r.get('outcome', '')}" for r in revoked)
                        if revoked else "None", p.fault if revoked else p.text_dim)
        self.detail.set("schema", "Valid (backend check_profile)" if e.valid else "Invalid: " + e.problems,
                        p.ok if e.valid else p.fault)
        self.detail.values["schema"].setToolTip(e.problems or "Backend check_profile: no problems")
        self.detail.set("file", e.path.name)
        self.detail.values["file"].setToolTip(str(e.path))
        self.problems.setPlainText(e.problems)
        self.problems.setVisible(not e.valid)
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
