"""Complete trial history (Ctrl+7): every journal trial, filterable, with the
trial's own telemetry and the full journal record. Read-only."""

import json

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QSortFilterProxyModel, Qt
from PySide6.QtWidgets import (QComboBox, QHeaderView, QLineEdit, QPlainTextEdit, QSplitter, QTableView, QTabWidget,
                               QVBoxLayout, QWidget)

from .. import theme
from ..services.device import sample_from_status
from ..widgets.chart import Series, TraceChart
from ..widgets.common import Panel, Sheet, explain, label
from ..widgets.delegates import ProvenanceDelegate, mode_text, workload_text
from .base import Page

COLUMNS = ("Src", "Created (UTC)", "Kind", "Phase", "Outcome", "Knobs", "Workloads", "Duration (s)", "Note")
KNOBS, WORKLOADS, NOTE = 5, 6, 8
OUTCOME_KIND = {"passed": "ok", "rejected": "fault", "aborted": "fault", "driver_reset": "fault", "unstable": "fault",
                "inconclusive": "warn", "limit": "warn", "unrepresentable": "warn", "recovered": "warn"}
RAW_LIMIT = 200_000


class TrialModel(QAbstractTableModel):
    def __init__(self):
        super().__init__()
        self.rows = []

    def set_rows(self, rows):
        self.beginResetModel()
        self.rows = list(rows)
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(COLUMNS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return COLUMNS[section]
        return None

    @staticmethod
    def text(t, col):
        return (t.provenance.badge, (t.created or "")[:19].replace("T", " "), t.kind, t.phase, t.outcome,
                t.knob_text(), workload_text(t.workloads, hold=t.phase.endswith("-hold")),
                "" if t.duration_s is None else f"{t.duration_s:.0f}", t.note or "")[col]

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        t, col = self.rows[index.row()], index.column()
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole):
            if role == Qt.ItemDataRole.ToolTipRole:
                if col == 4 and t.fault:
                    return t.fault
                if col not in (KNOBS, WORKLOADS, NOTE):
                    return None
            return self.text(t, col)
        if role == Qt.ItemDataRole.UserRole:
            return t
        if role == Qt.ItemDataRole.EditRole:  # sort key
            return t.duration_s if col == 7 else self.text(t, col)
        if role == Qt.ItemDataRole.ForegroundRole and col == 4:
            kind = OUTCOME_KIND.get(t.outcome)
            return theme.current().q(kind) if kind else None
        if role == Qt.ItemDataRole.TextAlignmentRole and col == 7:
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        return None


class Filter(QSortFilterProxyModel):
    def __init__(self):
        super().__init__()
        self.kind = self.outcome = self.mode = self.text = ""
        self.setSortRole(Qt.ItemDataRole.EditRole)

    def set(self, attr, value):
        setattr(self, attr, value)
        self.invalidate()

    def filterAcceptsRow(self, row, parent):
        t = self.sourceModel().rows[row]
        if self.kind and t.kind != self.kind:
            return False
        if self.outcome and t.outcome != self.outcome:
            return False
        if self.mode and t.provenance.badge != self.mode:
            return False
        if self.text:
            hay = f"{t.id} {t.note} {t.fault} {t.phase} {t.knob_text()} {t.campaign}".lower()
            return self.text.lower() in hay
        return True

    def lessThan(self, left, right):
        a, b = left.data(self.sortRole()), right.data(self.sortRole())
        if a is None or b is None:
            return a is None and b is not None
        return a < b


class _Buffer:
    """Static sample list with the ``snapshot()`` interface TraceChart reads."""

    def __init__(self):
        self.data = []

    def snapshot(self):
        return self.data


class HistoryPage(Page):
    title = "Trial history"

    def __init__(self, session, window=None):
        super().__init__(session, window)
        self.reader = None
        self.loaded = False
        self.source = self.journal_box()
        self.kind, self.outcome, self.mode = QComboBox(), QComboBox(), QComboBox()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search id, note, fault, knobs")
        self.search.setClearButtonEnabled(True)
        self.search.setMinimumWidth(200)
        self.search.setAccessibleName("Search trials")
        row = self.toolbar()
        for text, w in (("Journal", self.source), ("Kind", self.kind), ("Outcome", self.outcome),
                        ("Source", self.mode)):
            w.setAccessibleName(f"{text} filter")
            w.setMinimumWidth(96)
            row.addWidget(label(text, obj="Dim"))
            row.addWidget(w)
        row.addWidget(self.search)
        row.addStretch(1)

        split = QSplitter(Qt.Orientation.Vertical)
        split.setChildrenCollapsible(False)
        table_panel = Panel("Trials").set_flush()
        self.model = TrialModel()
        self.proxy = Filter()
        self.proxy.setSourceModel(self.model)
        self.table = QTableView()
        self.table.setModel(self.proxy)
        self.table.setItemDelegateForColumn(0, ProvenanceDelegate(self.table))
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(1, Qt.SortOrder.DescendingOrder)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableView.SelectionMode.SingleSelection)
        self.table.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.table.setWordWrap(False)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(theme.ROW_H)
        self.table.setAccessibleName("Trial history")
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(KNOBS, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(WORKLOADS, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(NOTE, QHeaderView.ResizeMode.Stretch)
        header.resizeSection(KNOBS, 200)
        header.resizeSection(WORKLOADS, 150)
        self.table.selectionModel().currentRowChanged.connect(self._selected)
        table_panel.add(self.table, 1)
        self.count = label("", "caption", "Caption")
        self.count.setContentsMargins(theme.SM, theme.XS, theme.SM, theme.XS)
        table_panel.add(self.count)
        split.addWidget(table_panel)

        self.detail = QTabWidget()
        summary = QWidget()
        col = QVBoxLayout(summary)
        col.setContentsMargins(theme.SM, theme.SM, theme.SM, theme.SM)
        self.sheet = Sheet([("id", "Trial"), ("outcome", "Outcome"), ("fault", "Fault"), ("mode", "Evidence mode"),
                            ("campaign", "Campaign"), ("rollback", "Rollback verified"), ("gpu", "GPU"),
                            ("app", "App version"), ("samples", "Samples")], label_width=120, wrap=("fault",))
        col.addWidget(self.sheet)
        col.addStretch(1)
        self.detail.addTab(summary, "Summary")
        self.trace = _Buffer()
        sc = session.scales()
        self.chart = TraceChart(self.trace, [
            Series("clock_mhz", "Clock", "MHz", "trace_clock", "left", 0, sc["clock_mhz"]),
            Series("power_w", "Power", "W", "trace_power", "right", 0, sc["power_w"], 1),
        ], window_s=60, title="Trial telemetry")
        self.chart.empty_text = "Select a trial to plot its recorded clock and power. Trials without telemetry stay empty."
        self.detail.addTab(self.chart, "Telemetry")
        self.raw = QPlainTextEdit()
        self.raw.setReadOnly(True)
        self.raw.setFont(theme.font("caption", mono=True))
        self.raw.setAccessibleName("Journal record")
        self.detail.addTab(self.raw, "Record (JSON)")
        split.addWidget(self.detail)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        self.body.addWidget(split, 1)

        self.source.currentIndexChanged.connect(lambda *_: self.reload())
        for box, attr in ((self.kind, "kind"), (self.outcome, "outcome"), (self.mode, "mode")):
            box.currentIndexChanged.connect(lambda _i, b=box, a=attr: self._filter(a, b.currentData() or ""))
        self.search.textChanged.connect(lambda text: self._filter("text", text.strip()))

    def activated(self):
        if not self.loaded:
            self.reload()

    def reload(self):
        self.loaded = True
        self.reader = self.session.reader(self.source.currentData()) if self.source.count() else None
        rows, error = [], None
        if self.reader is not None:
            try:
                rows = self.reader.trials()
            except FileNotFoundError:
                self.reader = None
            except Exception as exc:  # sqlite3.Error, malformed JSON: show, don't crash
                error = f"Journal could not be read. {explain(exc)} ({type(exc).__name__}: {exc})"
        self.model.set_rows(rows)
        for box, values in ((self.kind, {r.kind for r in rows}), (self.outcome, {r.outcome for r in rows}),
                            (self.mode, {r.provenance.badge for r in rows})):
            box.blockSignals(True)
            box.clear()
            box.addItem("All", "")
            for v in sorted(v for v in values if v):
                box.addItem(v, v)
            box.blockSignals(False)
        self.proxy.kind = self.proxy.outcome = self.proxy.mode = ""
        self.proxy.invalidate()
        self._clear_detail()
        self._count(error)

    def _filter(self, attr, value):
        self.proxy.set(attr, value)
        self._count()

    def _count(self, error=None):
        if error:
            self.count.setText(error)
            return
        if self.reader is None:
            self.count.setText("No journal yet. Backend jobs create it on first run.")
            return
        modes = {}
        for r in self.model.rows:
            modes[r.provenance.badge] = modes.get(r.provenance.badge, 0) + 1
        split = " · ".join(f"{k} {v}" for k, v in sorted(modes.items()))
        if self.model.rows and not self.proxy.rowCount():
            self.count.setText(f"No trials match these filters (0 of {len(self.model.rows)}). "
                               "Clear the search box or set the filters back to All.")
            return
        if not self.model.rows:
            self.count.setText(f"No trials recorded yet. Optimize and Stability runs add them · {self.reader.path}")
            return
        self.count.setText(f"{self.proxy.rowCount()} of {len(self.model.rows)} trials"
                           + (f" · {split}" if split else "") + f" · {self.reader.path}")

    def _clear_detail(self):
        for key in self.sheet.values:
            self.sheet.set(key, None)
        self.trace.data = []
        self.chart.update()
        self.raw.clear()

    def _selected(self, current, _previous=None):
        if not current.isValid() or self.reader is None:
            self._clear_detail()
            return
        t = self.proxy.data(current, Qt.ItemDataRole.UserRole)
        try:
            record = self.reader.trial(t.id) or {}
        except Exception as exc:
            self._clear_detail()
            self.sheet.set("id", t.id)
            self.sheet.set("fault", f"This record could not be read. {explain(exc)}", theme.current().fault)
            self.sheet.values["fault"].setToolTip(f"{type(exc).__name__}: {exc}")
            return
        p = theme.current()
        kind = OUTCOME_KIND.get(t.outcome)
        raw_samples = [s for s in record.get("samples") or [] if isinstance(s, dict)]
        self.sheet.set("id", t.id)
        self.sheet.set("outcome", t.outcome, getattr(p, kind) if kind else None)
        self.sheet.set("fault", record.get("fault") or "none")
        self.sheet.set("mode", mode_text(record.get("mode") or t.mode))
        self.sheet.values["mode"].setToolTip(record.get("mode") or t.mode)
        self.sheet.set("campaign", record.get("campaign") or t.campaign)
        self.sheet.set("rollback", record.get("rollback_verified_at") or "not recorded")
        self.sheet.set("gpu", record.get("uuid") or t.gpu)
        self.sheet.set("app", record.get("app_version") or t.app_version)
        self.sheet.set("samples", len(raw_samples))
        # Older records carry no per-sample time; fall back to sample order at
        # the backend's 0.5 s cadence and say so on the chart.
        timed = all(isinstance(s.get("t"), (int, float)) for s in raw_samples)
        samples = [sample_from_status(s, float(s["t"]) if timed else i * 0.5) for i, s in enumerate(raw_samples)]
        samples.sort(key=lambda s: s.t)
        self.trace.data = samples
        if samples:
            self.chart.set_window(max(10.0, samples[-1].t - samples[0].t))
        marks = [t.provenance.watermark] + ([] if timed else ["time axis from sample order"])
        self.chart.set_watermark(" · ".join(m for m in marks if m))
        self.chart.update()
        slim = {k: v for k, v in record.items() if k != "samples"}
        slim["samples"] = f"{len(raw_samples)} samples (Telemetry tab)"
        text = json.dumps(slim, indent=2, default=str)
        self.raw.setPlainText(text if len(text) <= RAW_LIMIT else text[:RAW_LIMIT] + "\n… truncated")
