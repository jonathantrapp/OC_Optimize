"""Stability testing (Ctrl+4).

Three backend tests (profile validation, a single bounded trial, stock
references) and a read-only game-session recorder. The recorder only reads
telemetry and the Windows display-driver event log, the evidence that decided
alpha.7's daily profile: compute stressors passed a curve that crashed in
games within minutes.
"""

import csv
import time
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFormLayout, QHBoxLayout, QLineEdit, QSpinBox, QSplitter,
                               QStackedWidget, QVBoxLayout, QWidget)

from .. import theme
from ..services.commands import Commands
from ..services.profiles import discover
from ..widgets.chart import Series, TraceChart
from ..widgets.common import Panel, Sheet, StatusChip, button, chart_actions, label
from ..widgets.jobs import JobConsole, confirm_and_run
from .base import Page

TESTS = (("validate", "Validate a profile (whole curve)"), ("trial", "Single bounded trial"),
         ("stock", "Stock workload reference"), ("game", "Game session recorder (read-only)"))


def spin(lo, hi, value, step=1, suffix=""):
    w = QSpinBox()
    w.setRange(lo, hi)
    w.setSingleStep(step)
    w.setValue(value)
    w.setSuffix(f" {suffix}" if suffix else "")
    w.setAlignment(Qt.AlignmentFlag.AlignRight)
    return w


class GameRecorder:
    """Accumulates telemetry while recording and checks the driver-reset
    event cursor. Pure read-only."""

    def __init__(self, events=None):
        self.events = events
        self.rows, self.start_cursor, self.started = [], None, None
        self.event_error = None

    def start(self):
        self.rows, self.started = [], time.time()
        self.event_error = None
        if self.events is not None:
            try:
                self.start_cursor = self.events.cursor()
            except Exception as exc:
                self.start_cursor, self.event_error = None, str(exc)

    def add(self, sample):
        self.rows.append(sample)

    def resets(self):
        if self.events is None or self.start_cursor is None:
            return None
        try:
            return max(0, self.events.cursor() - self.start_cursor)
        except Exception as exc:
            self.event_error = str(exc)
            return None

    def summary(self, threshold_mhz=2000, load_w=120):
        loaded = [s for s in self.rows if s.power_w is not None and s.power_w >= load_w and s.clock_mhz]
        clocks = sorted(s.clock_mhz for s in loaded)

        def avg(key):
            values = [getattr(s, key) for s in loaded if getattr(s, key) is not None]
            return sum(values) / len(values) if values else None

        return {
            "seconds": (self.rows[-1].t - self.rows[0].t) if len(self.rows) > 1 else 0,
            "loaded_share": len(loaded) / len(self.rows) if self.rows else 0,
            "avg_clock": avg("clock_mhz"), "median_clock": clocks[len(clocks) // 2] if clocks else None,
            "at_threshold": sum(c >= threshold_mhz for c in clocks) / len(clocks) if clocks else None,
            "avg_voltage": avg("voltage_mv"), "avg_power": avg("power_w"),
            "max_core": max((s.core_c for s in self.rows if s.core_c is not None), default=None),
            "max_hotspot": max((s.hotspot_c for s in self.rows if s.hotspot_c is not None), default=None),
            "resets": self.resets(),
        }

    def write_csv(self, path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", newline="", encoding="utf-8") as handle:
            w = csv.writer(handle)
            w.writerow(["t_s", "clock_mhz", "target_mhz", "voltage_mv", "power_w", "core_c", "hotspot_c",
                        "memory_mhz", "pstate", "limits"])
            t0 = self.rows[0].t if self.rows else 0
            for s in self.rows:
                w.writerow([f"{s.t - t0:.1f}", s.clock_mhz, s.target_mhz, s.voltage_mv, s.power_w, s.core_c,
                            s.hotspot_c, s.memory_mhz, s.pstate, "|".join(s.limits)])
        return path


class StabilityPage(Page):
    title = "Stability"

    def __init__(self, session, window=None):
        super().__init__(session, window)
        self.commands = Commands(session)
        self.subtitle.setText("Backend stability tests and game-session evidence")
        events = None
        if not session.simulated:
            from oc_optimize.hardware import WindowsDriverEvents

            events = WindowsDriverEvents()
        self.recorder = GameRecorder(events)
        self.recording = False

        split = QSplitter(Qt.Orientation.Horizontal)
        left = QWidget()
        col = QVBoxLayout(left)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(theme.XS)
        choose = Panel("Test")
        self.kind = QComboBox()
        for key, text in TESTS:
            self.kind.addItem(text, key)
        self.kind.setAccessibleName("Stability test type")
        choose.add(self.kind)
        self.forms = QStackedWidget()
        self.forms.addWidget(self._validate_form())
        self.forms.addWidget(self._trial_form())
        self.forms.addWidget(self._stock_form())
        self.forms.addWidget(self._game_form())
        choose.add(self.forms)
        self.block = label("", obj="Dim")
        self.block.setWordWrap(True)
        choose.add(self.block)
        self.run_btn = button("Run test", self._run, "Primary")
        choose.add(self.run_btn)
        col.addWidget(choose)
        result = Panel("Game session summary")
        self.summary = Sheet([("time", "Recorded", "min"), ("loaded", "Under load", "%"), ("avg", "Avg clock", "MHz"),
                              ("median", "Median clock", "MHz"), ("thr", f"≥ {session.scales()['target_mhz']:.0f} MHz", "%"),
                              ("volt", "Avg voltage", "mV"), ("power", "Avg power", "W"), ("core", "Max core", "°C"),
                              ("hot", "Max hotspot", "°C"), ("resets", "Driver resets")], label_width=110)
        result.add(self.summary)
        self.verdict = StatusChip("pending", "No session recorded")
        result.add(self.verdict)
        col.addWidget(result)
        col.addStretch(1)
        left.setMinimumWidth(330)
        split.addWidget(left)

        right = QWidget()
        rcol = QVBoxLayout(right)
        rcol.setContentsMargins(0, 0, 0, 0)
        rcol.setSpacing(theme.XS)
        live = Panel("Live (clock · power)").set_flush()
        self.live_panel = live
        sc = session.scales()
        self.chart = TraceChart(session.buffer, [
            Series("clock_mhz", "Clock", "MHz", "trace_clock", "left", 0, sc["clock_mhz"]),
            Series("power_w", "Power", "W", "trace_power", "right", 0, sc["power_w"], 1),
        ], window_s=300, title="Stability live telemetry")
        self.chart.set_watermark(session.provenance.watermark)
        self.chart.empty_text = "Waiting for telemetry. Clock and power are plotted here during a stability hold."
        chart_actions(live, self.chart, "stability", lambda: f"Stability live telemetry · "
                      f"{session.provenance.watermark or 'measured'} · {session.gpu_name()}", fit=self.chart.set_fit)
        self.chart.setMinimumHeight(180)
        live.add(self.chart, 1)
        rcol.addWidget(live, 2)
        console = Panel("Backend output").set_flush()
        console.body_layout.setContentsMargins(theme.SM, theme.SM, theme.SM, theme.SM)
        self.console = JobConsole(session, filter_commands={"hardware-validate-profile", "hardware-trial",
                                                            "hardware-stock-test"})
        console.add(self.console, 1)
        rcol.addWidget(console, 3)
        split.addWidget(right)
        split.setStretchFactor(1, 1)
        split.setSizes([380, 900])
        self.body.addWidget(split, 1)

        self.kind.currentIndexChanged.connect(self._kind)
        session.poller.sampled.connect(self._sample)
        session.runner.started.connect(lambda *_: self._enable())
        session.runner.finished.connect(lambda *_: self._enable())
        self.tick = QTimer(self)
        self.tick.setTimerType(Qt.TimerType.VeryCoarseTimer)
        self.tick.timeout.connect(self._update_summary)
        self._kind()

    # ---- forms
    def _validate_form(self):
        w = QWidget()
        f = QFormLayout(w)
        f.setContentsMargins(0, 0, 0, 0)
        self.profile = QComboBox()
        self.profile.setAccessibleName("Profile to validate")
        self.profile.currentIndexChanged.connect(lambda *_: self._enable())
        self.v_seconds = spin(30, 900, 180, 30, "s")
        self.v_soak = spin(0, 60, 20, 5, "min")
        f.addRow(label("Profile", obj="Dim"), self.profile)
        f.addRow(label("Per workload", obj="Dim"), self.v_seconds)
        f.addRow(label("Heat soak", obj="Dim"), self.v_soak)
        return w

    def _trial_form(self):
        w = QWidget()
        f = QFormLayout(w)
        f.setContentsMargins(0, 0, 0, 0)
        self.t_domain = QComboBox()
        self.t_domain.addItems(["core", "memory"])
        self.t_offset = spin(-300, 250, 0, 15, "MHz")
        self.t_seconds = spin(10, 600, 30, 10, "s")
        self.t_workloads = QLineEdit("cuda")
        self.t_workloads.setToolTip("Space-separated: cuda vram vulkan mixed")
        self.t_domain.currentTextChanged.connect(
            lambda d: (self.t_offset.setRange(-1000, 1500) if d == "memory" else self.t_offset.setRange(-300, 250),
                       self.t_offset.setSingleStep(50 if d == "memory" else 15)))
        f.addRow(label("Domain", obj="Dim"), self.t_domain)
        f.addRow(label("P0 offset", obj="Dim"), self.t_offset)
        f.addRow(label("Duration", obj="Dim"), self.t_seconds)
        f.addRow(label("Workloads", obj="Dim"), self.t_workloads)
        return w

    def _stock_form(self):
        w = QWidget()
        f = QFormLayout(w)
        f.setContentsMargins(0, 0, 0, 0)
        self.s_seconds = spin(10, 300, 20, 5, "s")
        self.s_workloads = QLineEdit("cuda vram vulkan mixed")
        f.addRow(label("Per workload", obj="Dim"), self.s_seconds)
        f.addRow(label("Workloads", obj="Dim"), self.s_workloads)
        return w

    def _game_form(self):
        w = QWidget()
        f = QVBoxLayout(w)
        f.setContentsMargins(0, 0, 0, 0)
        text = label("Records telemetry while you play and checks the Windows display-driver log for resets. "
                     "It never changes GPU settings. Load the profile with your usual tool first.", obj="Dim")
        text.setWordWrap(True)
        f.addWidget(text)
        self.g_export = QCheckBox("Save CSV when stopped")
        self.g_export.setChecked(True)
        f.addWidget(self.g_export)
        return w

    def activated(self):
        entries = discover([self.session.work / "out" / "profiles", *self.session.profile_dirs])
        current = self.profile.currentText()
        self.profile.clear()
        # Validation runs on this card, so only its own profiles are offered.
        mine = [e for e in entries if e.valid and (e.data.get("uuid") or "").casefold() == self.session.job_gpu.casefold()]
        for e in mine:
            self.profile.addItem(f"{e.name} · {e.tier}", e)
        if not mine:
            self.profile.addItem("No profiles for this GPU", None)
        i = self.profile.findText(current)
        if i >= 0:
            self.profile.setCurrentIndex(i)
        self._enable()

    def _kind(self, *_):
        self.forms.setCurrentIndex(self.kind.currentIndex())
        self._enable()

    def _enable(self):
        key = self.kind.currentData()
        running = self.session.runner.running
        if key == "game":
            self.run_btn.setText("Stop recording" if self.recording else "Start recording")
            self.run_btn.setEnabled(True)
            self.block.setText("")
            return
        self.run_btn.setText("Run test")
        writes = key in ("validate", "trial")
        allowed = self.session.writes_allowed or not writes
        if key == "stock" and not self.session.writes_allowed:
            allowed = False  # stock control still needs the validated identity check in the backend
        needs_profile = key == "validate" and self.profile.currentData() is None
        self.run_btn.setEnabled(allowed and not running and not needs_profile)
        if not allowed:
            self.block.setText(self.session.write_block_reason())
            self.block.setStyleSheet(f"color: {theme.current().warn};")
        else:
            self.block.setText("")

    def safety_changed(self, _state):
        if self.isVisible():
            self._enable()

    # ---- actions
    def _run(self):
        key = self.kind.currentData()
        c = self.commands
        if key == "game":
            self._toggle_recording()
            return
        if key == "validate":
            entry = self.profile.currentData()
            if entry is None:
                return
            spec = c.validate(entry.path, self.v_seconds.value(), self.v_soak.value(),
                              memory=bool(entry.data.get("memory_offset_mhz")))
        elif key == "trial":
            spec = c.trial(self.t_domain.currentText(), self.t_offset.value(),
                           tuple(self.t_workloads.text().split()) or ("cuda",), self.t_seconds.value())
        else:
            spec = c.stock_test(tuple(self.s_workloads.text().split()) or ("cuda",), self.s_seconds.value())
        confirm_and_run(self, self.session, spec)

    def _toggle_recording(self):
        if not self.recording:
            self.recorder.start()
            self.recording = True
            self.verdict.set("running", "Recording…")
            self.tick.start(2000)
        else:
            self.recording = False
            self.tick.stop()
            self._update_summary(final=True)
            if self.g_export.isChecked() and self.recorder.rows:
                path = self.session.work / "out" / f"game-session-{time.strftime('%Y%m%d-%H%M%S')}.csv"
                self.recorder.write_csv(path)
                self.verdict.setToolTip(f"Saved {path}")
        self._enable()

    def _sample(self, sample):
        if self.recording:
            self.recorder.add(sample)
        if self.isVisible():
            self.chart.update()

    def _update_summary(self, final=False):
        sc = self.session.scales()
        s = self.recorder.summary(threshold_mhz=sc["target_mhz"], load_w=sc["load_w"])
        f = theme.fmt
        self.summary.set("time", f"{s['seconds'] / 60:.1f}")
        self.summary.set("loaded", f(100 * s["loaded_share"], "pct"))
        self.summary.set("avg", f(s["avg_clock"], "mhz"))
        self.summary.set("median", f(s["median_clock"], "mhz"))
        self.summary.set("thr", f(None if s["at_threshold"] is None else 100 * s["at_threshold"], "pct"))
        self.summary.set("volt", f(s["avg_voltage"], "mv"))
        self.summary.set("power", f(s["avg_power"], "w"))
        self.summary.set("core", f(s["max_core"], "c"))
        self.summary.set("hot", f(s["max_hotspot"], "c"))
        resets = s["resets"]
        p = theme.current()
        if resets is None:
            self.summary.set("resets", "Not checked (simulated)" if self.session.simulated else
                             "Not checked: the Windows event log could not be read", p.warn)
            self.summary.values["resets"].setToolTip(str(self.recorder.event_error or ""))
        else:
            self.summary.set("resets", resets, p.fault if resets else p.ok)
        if final:
            if resets:
                self.verdict.set("fail", f"{resets} driver reset(s) during the session")
            elif resets == 0:
                self.verdict.set("pass", f"No driver resets in {s['seconds'] / 60:.0f} min (game evidence)")
            else:
                self.verdict.set("inconclusive", "Recorded; driver resets not checked")
