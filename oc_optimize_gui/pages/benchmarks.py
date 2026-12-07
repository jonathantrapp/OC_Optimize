"""Benchmark comparisons (Ctrl+5).

Two sources, each labelled with its provenance:
- game/benchmark holds recorded in the hardware journal (measured telemetry
  under each configuration: average loaded clock, voltage, power);
- scores entered or imported by the user (3DMark, in-game benchmarks), kept
  in a CSV beside the GUI data and marked as user-reported.
Only same-session results are comparable; the table shows the date.
"""

import csv
import statistics
from datetime import date
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog, QFormLayout,
                               QHeaderView, QInputDialog, QLineEdit, QMessageBox, QSplitter, QTableView, QVBoxLayout,
                               QWidget)

from .. import theme
from ..services.evidence import WorkloadLabels, classify_hold, collect, hold_config
from ..widgets.bars import CompareBars
from ..widgets.delegates import ProvenanceDelegate, mode_text
from ..widgets.common import Panel, button, label
from .base import Page

FIELDS = ("date", "benchmark", "configuration", "score", "unit", "board_w", "source", "notes")


def load_scores(path):
    path = Path(path)
    if not path.is_file():
        return []
    with path.open(encoding="utf-8", newline="") as handle:
        rows = []
        for row in csv.DictReader(handle):
            try:
                row["score"] = float(row["score"])
            except (KeyError, TypeError, ValueError):
                continue
            rows.append(row)
        return rows


def save_score(path, row):
    path = Path(path)
    new = not path.is_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="") as handle:
        w = csv.DictWriter(handle, fieldnames=FIELDS)
        if new:
            w.writeheader()
        w.writerow({k: row.get(k, "") for k in FIELDS})


UNLABELLED = "Hold: workload not recorded"


def hold_rows(reader, labels=None, load_w=120):
    """Benchmark/game holds from the journal as comparable measurements.

    The backend does not record which game or benchmark ran during a hold, so
    holds are grouped by the workload label the operator assigned
    (``WorkloadLabels``); unlabelled holds share one group that is marked as
    possibly mixing workloads."""
    if reader is None:
        return []
    rows = []
    for t in reader.trials():
        config = hold_config(t)
        if config is None:
            continue
        record = reader.trial(t.id) or {}
        samples = [s for s in record.get("samples") or [] if (s.get("power_draw_w") or 0) >= load_w]
        clocks = [s.get("clock_mhz") for s in samples if s.get("clock_mhz")]
        if not clocks:
            continue
        workload = labels.get(t.id) if labels else None
        meaning = classify_hold(t.outcome, t.fault)
        rows.append({"date": t.created[:10], "benchmark": f"Hold: {workload}" if workload else UNLABELLED,
                     "configuration": config, "score": statistics.fmean(clocks), "unit": "MHz",
                     "board_w": statistics.fmean(s.get("power_draw_w") for s in samples),
                     "source": t.provenance.badge, "trial_id": t.id, "meaning": meaning,
                     "notes": f"{t.outcome}, {len(samples)} loaded samples, {t.duration_s or 0:.0f} s",
                     # Only a hold that passed is a result. A hold that ended
                     # in a driver reset or control failure says nothing about
                     # the clock that configuration sustains.
                     "valid": t.outcome == "passed"})
    return rows


class AddScore(QDialog):
    def __init__(self, parent=None, benchmarks=()):
        super().__init__(parent)
        self.setWindowTitle("Add benchmark result")
        f = QFormLayout(self)
        self.benchmark = QComboBox()
        self.benchmark.setEditable(True)
        self.benchmark.addItems(sorted(set(benchmarks) | {"Steel Nomad", "Time Spy", "Forza Horizon (avg FPS)"}))
        self.configuration = QLineEdit()
        self.configuration.setPlaceholderText("Profile or settings, e.g. perf-1050mV-m45")
        self.score = QDoubleSpinBox()
        self.score.setRange(0, 1e7)
        self.score.setDecimals(1)
        self.unit = QLineEdit("points")
        self.power = QDoubleSpinBox()
        self.power.setRange(0, 1000)
        self.power.setSuffix(" W")
        self.notes = QLineEdit()
        for text, w in (("Benchmark", self.benchmark), ("Configuration", self.configuration), ("Score", self.score),
                        ("Unit", self.unit), ("Board power limit", self.power), ("Notes", self.notes)):
            f.addRow(label(text, obj="Dim"), w)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        f.addRow(buttons)

    def row(self):
        return {"date": date.today().isoformat(), "benchmark": self.benchmark.currentText().strip(),
                "configuration": self.configuration.text().strip(), "score": self.score.value(),
                "unit": self.unit.text().strip(), "board_w": self.power.value() or "", "source": "USER",
                "notes": self.notes.text().strip()}


class BenchmarksPage(Page):
    CHART_TITLE = "Comparison (mean, run range, delta vs baseline)"
    title = "Benchmarks"

    def __init__(self, session, window=None):
        super().__init__(session, window)
        self.subtitle.setText("Same-session comparisons only; scores drift between days")
        self.path = session.work / "benchmarks.csv"
        self.bench = QComboBox()
        self.bench.setMinimumWidth(220)
        self.bench.setAccessibleName("Benchmark")
        self.baseline = QComboBox()
        self.baseline.setMinimumWidth(200)
        self.baseline.setAccessibleName("Baseline configuration")
        self.journal = self.journal_box()
        self.add_header_widget(button("Add result…", self._add))
        self.add_header_widget(button("Import CSV…", self._import))
        bar = self.toolbar()
        for text, w in (("Benchmark", self.bench), ("Baseline", self.baseline), ("Journal holds", self.journal)):
            bar.addWidget(label(text, obj="Dim"))
            bar.addWidget(w)
        bar.addStretch(1)

        split = self.split = QSplitter(Qt.Orientation.Vertical)
        chart_panel = self.chart_panel = Panel(self.CHART_TITLE).set_flush()
        self.bars = CompareBars()
        chart_panel.add(self.bars, 1)
        self.caveat = label("", "caption", "Caption")
        self.caveat.setWordWrap(True)
        self.caveat.setContentsMargins(theme.SM, theme.XS, theme.SM, theme.XS)
        chart_panel.add(self.caveat)
        split.addWidget(chart_panel)
        table_panel = Panel("Results").set_flush()
        self.label_btn = table_panel.add_action(button(
            "Set workload…", self._label, tip="Name the game or benchmark that ran during the selected holds"))
        self.model = QStandardItemModel(0, 7)
        self.model.setHorizontalHeaderLabels(["Src", "Date", "Benchmark", "Configuration", "Score", "Power (W)", "Notes"])
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setItemDelegateForColumn(0, ProvenanceDelegate(self.table))
        self.table.setSortingEnabled(True)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(theme.ROW_H)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        self.table.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.table.setEditTriggers(QTableView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        table_panel.add(self.table, 1)
        split.addWidget(table_panel)
        split.setSizes([260, 300])
        self.body.addWidget(split, 1)
        self.rows = []
        self.labels = WorkloadLabels(session.work / "hold_workloads.json")
        self.evidence = {}
        self.bench.currentIndexChanged.connect(self._draw)
        self.baseline.currentIndexChanged.connect(self._draw)
        self.journal.currentIndexChanged.connect(lambda *_: self.reload())
        self.loaded = False

    def activated(self):
        if not self.loaded:
            self.reload()

    def reload(self):
        reader = self.session.reader(self.journal.currentData()) if self.journal.count() else None
        try:
            holds = hold_rows(reader, self.labels)
            self.evidence = collect([reader])
        except Exception as exc:
            holds = []
            QMessageBox.warning(self, "Journal unreadable", str(exc))
        self.rows = load_scores(self.path) + holds
        self.loaded = True
        names = sorted({r["benchmark"] for r in self.rows})
        current = self.bench.currentText()
        self.bench.blockSignals(True)
        self.bench.clear()
        self.bench.addItems(names)
        if current in names:
            self.bench.setCurrentText(current)
        self.bench.blockSignals(False)
        self.model.removeRows(0, self.model.rowCount())
        for r in sorted(self.rows, key=lambda r: r["date"], reverse=True):
            cells = [r["source"], r["date"], r["benchmark"], r["configuration"], f"{r['score']:.1f} {r.get('unit', '')}",
                     f"{float(r['board_w']):.1f}" if r.get("board_w") not in ("", None) else "—", r.get("notes", "")]
            items = [QStandardItem(str(c)) for c in cells]
            items[0].setData(r.get("trial_id"), Qt.ItemDataRole.UserRole)
            if not r.get("valid", True):
                for item in items:
                    item.setForeground(theme.current().q("text_faint"))
                    item.setToolTip("Not a result: the run did not pass, so it is excluded from the comparison")
            for i in (4, 5):
                items[i].setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                items[i].setFont(theme.font("value"))
            self.model.appendRow(items)
        self._fit_columns()
        self._draw()

    def _fit_split(self):
        """Give the comparison only the height its rows need; the results
        table takes the rest instead of a band of empty chart."""
        total = sum(self.split.sizes())
        if total <= 0:
            return
        caveat = self.caveat.heightForWidth(max(200, self.chart_panel.width() - 2 * theme.SM)) if self.caveat.text() else 0
        need = theme.TITLE_H + self.bars.minimumHeight() + max(0, caveat) + 2 * theme.XS + 4
        want = min(int(total * 0.6), need)
        self.split.setSizes([want, max(120, total - want)])

    def _fit_columns(self):
        """Size columns 0-5 to their text. Measured directly because the item
        padding from the stylesheet is not part of the delegate size hint."""
        from PySide6.QtGui import QFontMetrics

        header = self.table.horizontalHeader()
        body, mono = self.table.fontMetrics(), QFontMetrics(theme.font("value"))
        for col in range(6):
            fm = mono if col in (4, 5) else body
            texts = [self.model.headerData(col, Qt.Orientation.Horizontal) or ""]
            texts += [self.model.item(r, col).text() for r in range(min(self.model.rowCount(), 500))]
            width = max(fm.horizontalAdvance(t) for t in texts) + 3 * theme.SM
            header.resizeSection(col, min(width, 320))

    def _draw(self, *_):
        bench = self.bench.currentText()
        every = [r for r in self.rows if r["benchmark"] == bench]
        rows = [r for r in every if r.get("valid", True)]
        excluded = len(every) - len(rows)
        groups = {}
        for r in rows:
            groups.setdefault(r["configuration"], []).append(r)
        configs = sorted(groups)
        current = self.baseline.currentText()
        self.baseline.blockSignals(True)
        self.baseline.clear()
        self.baseline.addItems(configs)
        guess = next((c for c in configs if c.lower().startswith("stock")), configs[0] if configs else "")
        self.baseline.setCurrentText(current if current in configs else guess)
        self.baseline.blockSignals(False)
        out = []
        for name in configs:
            values = [r["score"] for r in groups[name]]
            badge = "/".join(sorted({r["source"] for r in groups[name]}))
            ev = self.evidence.get(name)
            flag = "unstable" if ev is not None and ev.verdict == "unstable" else ""
            out.append((name, statistics.fmean(values), min(values), max(values), len(values), badge, flag))
        # A configuration with a recorded driver reset is never ranked above a
        # stable one, however fast its passing runs were.
        out.sort(key=lambda r: (bool(r[6]), -r[1]))
        unit = rows[0].get("unit", "") if rows else ""
        self.bars.set_rows(out, self.baseline.currentText(), unit)
        QTimer.singleShot(0, self._fit_split)
        notes = []
        if bench == UNLABELLED:
            notes.append("These holds have no workload label, so they may mix different games and benchmarks. "
                         "Select holds below and use Set workload to compare like with like.")
        unstable = [r[0] for r in out if r[6]]
        if unstable:
            notes.append("Hatched: driver reset recorded in at least one hold (" + ", ".join(unstable)
                         + "). Their passing runs are shown, ranked last.")
        if excluded:
            notes.append(f"{excluded} run(s) that did not pass are listed below but excluded from the averages.")
        self.caveat.setText(" ".join(notes))
        self.caveat.setVisible(bool(notes))

    def _add(self):
        dialog = AddScore(self, [r["benchmark"] for r in self.rows])
        if dialog.exec() == QDialog.DialogCode.Accepted:
            row = dialog.row()
            if not row["benchmark"] or not row["configuration"] or row["score"] <= 0:
                QMessageBox.warning(self, "Result not saved", "Benchmark, configuration and a positive score are required.")
                return
            save_score(self.path, row)
            self.reload()

    def _import(self):
        path, _ = QFileDialog.getOpenFileName(self, "Import results CSV", "", "CSV (*.csv)")
        if not path:
            return
        imported = load_scores(path)
        if not imported:
            QMessageBox.warning(self, "Nothing imported", f"Expected columns: {', '.join(FIELDS)}")
            return
        for row in imported:
            row["source"] = row.get("source") or "USER"
            save_score(self.path, row)
        self.reload()

    def _label(self):
        ids = []
        for index in self.table.selectionModel().selectedRows():
            trial_id = self.model.item(index.row(), 0).data(Qt.ItemDataRole.UserRole)
            if trial_id:
                ids.append(trial_id)
        if not ids:
            QMessageBox.information(self, "Set workload", "Select one or more journal holds in the results table. "
                                    "User-entered scores already name their benchmark.")
            return
        known = sorted({r["benchmark"][6:] for r in self.rows if r.get("trial_id") and r["benchmark"] != UNLABELLED})
        text, ok = QInputDialog.getItem(self, "Set workload", f"Game or benchmark that ran during {len(ids)} hold(s)."
                                        " Holds are only compared with holds under the same workload.\n\n"
                                        "Leave empty to remove the label.", known, 0, True)
        if ok:
            self.labels.set(ids, text)
            self.reload()
