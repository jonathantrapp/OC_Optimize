"""Automatic optimization workflow (Ctrl+3).

The workflow is the backend's supervised sequence: integration gate → VRAM
characterization (optional) → per-voltage V/F characterization (writes
candidate profiles) → whole-curve profile validation. Each step is one
backend command; the GUI only sets its documented bounds and shows state.
"""

from pathlib import Path

from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout, QGridLayout,
                               QButtonGroup, QHBoxLayout, QLineEdit, QPushButton, QSpinBox, QSplitter,
                               QStackedWidget, QVBoxLayout, QWidget)

from oc_optimize import budget
from oc_optimize.profiles import DEFAULT_MARGIN_MHZ

from .. import theme
from ..services.commands import Commands, VfParams, VramParams
from ..services.journal import resumable_scan
from ..services.profiles import discover, validation_state
from ..widgets.common import FitScrollArea, Panel, Sheet, StatusChip, button, label
from ..widgets.jobs import JobConsole, confirm_and_run
from .base import Page
from .optimize_guided import GuidedFlow

GOALS = {
    "performance": ("Maximum performance", "Full voltage range up to the measured stock peak; flat cap at the top bin.",
                    VfParams(min_mv=700, voltage_points=8, offset_min_mhz=-150, offset_max_mhz=150)),
    "efficiency": ("Efficiency (lower voltage cap)",
                   "Characterize the 800–975 mV region where power-limited games run; candidates cap lower.",
                   VfParams(min_mv=800, max_mv=975, voltage_points=6, offset_min_mhz=-90, offset_max_mhz=150)),
    "quick": ("Quick screen", "Four bins, short screens. Finds the region, not a daily profile.",
              VfParams(min_mv=700, voltage_points=4, offset_min_mhz=-60, offset_max_mhz=90, screen_seconds=20,
                       confirm_seconds=60)),
}


def spin(lo, hi, value, step=1, suffix=""):
    w = QSpinBox()
    w.setRange(lo, hi)
    w.setSingleStep(step)
    w.setValue(value)
    if suffix:
        w.setSuffix(" " + suffix)
    w.setAlignment(Qt.AlignmentFlag.AlignRight)
    w.setFont(theme.font("value"))
    return w


class OptimizePage(Page):
    title = "Optimize"

    def __init__(self, session, window=None):
        super().__init__(session, window)
        self.commands = Commands(session)
        self.resumable, self.resumable_probes = None, 0
        self.subtitle.setText("Supervised characterization → candidate profiles → validation")
        split = QSplitter(Qt.Orientation.Horizontal)

        left = QWidget()
        col = QVBoxLayout(left)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(theme.XS)

        goal = Panel("Goal")
        self.goal = QComboBox()
        for key, (text, _d, _p) in GOALS.items():
            self.goal.addItem(text, key)
        self.goal.setAccessibleName("Optimization goal")
        self.goal_text = label("", obj="Dim")
        self.goal_text.setWordWrap(True)
        goal.add(self.goal)
        goal.add(self.goal_text)
        col.addWidget(goal)

        bounds = Panel("Authorization bounds (V/F)")
        form = QFormLayout()
        form.setHorizontalSpacing(theme.MD)
        form.setVerticalSpacing(theme.XS)
        self.min_mv = spin(600, 1100, 700, 25, "mV")
        self.max_auto = QCheckBox("Stock peak")
        self.max_auto.setToolTip("Lock no higher than the stock loaded peak measured by the gate")
        self.max_auto.setChecked(True)
        self.max_mv = spin(650, 1100, 1050, 25, "mV")
        self.points = spin(2, 16, 8)
        self.off_min = spin(-300, 0, -150, 15, "MHz")
        self.off_max = spin(0, 250, 150, 15, "MHz")
        self.screen = spin(10, 300, 30, 5, "s")
        self.confirm = spin(30, 600, 120, 10, "s")
        self.margin = spin(0, 300, DEFAULT_MARGIN_MHZ, 15, "MHz")
        self.margin.setToolTip("Taken off every tested offset. Curves with 30 and 45 MHz passed validation on the "
                               "RTX 3070 FE and still hung the driver in real use.")
        max_row = QHBoxLayout()
        max_row.addWidget(self.max_auto)
        max_row.addWidget(self.max_mv)
        for text, widget in (("Lowest bin", self.min_mv), ("Highest bin", max_row), ("Voltage bins", self.points),
                             ("Offset floor", self.off_min), ("Offset ceiling", self.off_max),
                             ("Screen per probe", self.screen), ("Confirmation", self.confirm),
                             ("Profile margin", self.margin)):
            form.addRow(label(text, obj="Dim"), widget)
        bounds.body_layout.addLayout(form)
        col.addWidget(bounds)

        mem = Panel("Memory (optional step)")
        mform = QFormLayout()
        mform.setVerticalSpacing(theme.XS)
        self.mem_on = QCheckBox("Characterize VRAM before V/F")
        self.mem_max = spin(50, 1500, 1000, 50, "MHz")
        self.memtest = QLineEdit()
        self.memtest.setPlaceholderText("memtest_vulkan.exe (bandwidth regression check)")
        browse = button("Browse…", self._browse_memtest, tip="Choose memtest_vulkan")
        mrow = QHBoxLayout()
        mrow.addWidget(self.memtest, 1)
        mrow.addWidget(browse)
        mform.addRow(self.mem_on)
        mform.addRow(label("Offset ceiling", obj="Dim"), self.mem_max)
        mform.addRow(label("memtest_vulkan", obj="Dim"), mrow)
        mem.body_layout.addLayout(mform)
        col.addWidget(mem)
        col.addStretch(1)
        left.setMinimumWidth(330)
        split.addWidget(left)

        right = QWidget()
        rcol = QVBoxLayout(right)
        rcol.setContentsMargins(0, 0, 0, 0)
        rcol.setSpacing(theme.XS)
        steps = Panel("Workflow")
        grid = QGridLayout()
        grid.setHorizontalSpacing(theme.MD)
        grid.setVerticalSpacing(theme.XS)
        self.step_state, self.step_buttons = {}, {}
        rows = (("gate", "1  Integration gate", "Unlocks experimental writes for this GPU, driver and binaries (30 days)"),
                ("vram", "2  VRAM characterization", "Memory offset bracket with integrity and bandwidth checks"),
                ("vf", "3  V/F characterization", "Per-voltage point offsets under a voltage lock; writes candidate profiles"),
                ("validate", "4  Validate a candidate", "Whole curve, no lock, CUDA/Vulkan/mixed, load drops, heat soak"))
        for r, (key, title, text) in enumerate(rows):
            chip = StatusChip("pending", "not run")
            run = button("Run", lambda _=False, k=key: self._run(k))
            grid.addWidget(label(title, "section"), r * 2, 0)
            grid.addWidget(chip, r * 2, 1)
            grid.addWidget(run, r * 2, 2)
            desc = label(text, obj="Dim")
            grid.addWidget(desc, r * 2 + 1, 0, 1, 2)
            self.step_state[key], self.step_buttons[key] = chip, run
            if key == "vf":
                self.resume_button = button("Resume", lambda: self._run("vf-resume"),
                                            tip="Continue the interrupted scan with its original settings")
                self.resume_button.hide()
                grid.addWidget(self.resume_button, r * 2 + 1, 2)
        grid.setColumnStretch(0, 1)
        steps.body_layout.addLayout(grid)
        self.candidate = QComboBox()
        self.candidate.setAccessibleName("Candidate profile to validate")
        cand_row = QHBoxLayout()
        cand_row.addWidget(label("Candidate", obj="Dim"))
        cand_row.addWidget(self.candidate, 1)
        steps.body_layout.addLayout(cand_row)
        self.block = label("", obj="Dim")
        self.block.setWordWrap(True)
        steps.add(self.block)
        rcol.addWidget(steps)

        est = Panel("Estimate (backend budget model)")
        self.estimate = Sheet([("probes", "V/F screen probes", "runs"), ("confirm", "Confirmations", "runs"),
                               ("vram", "VRAM probes", "runs"),
                               ("hours", "Full workflow", "h"), ("emulated", "Emulated run time", "min")], label_width=140)
        est.add(self.estimate)
        rcol.addWidget(est)
        console = Panel("Backend output").set_flush()
        self.console = JobConsole(session, filter_commands={"hardware-integration-test", "hardware-vf-scan",
                                                            "hardware-vram-scan", "hardware-validate-profile"},
                                  collapsible=True, collapsed=True)
        console.body_layout.setContentsMargins(theme.SM, theme.SM, theme.SM, theme.SM)
        console.add(self.console, 1)
        self._advanced_console = console
        rcol.addWidget(console, 1)
        split.addWidget(right)
        split.setStretchFactor(1, 1)
        split.setSizes([380, 900])

        # Guided | Advanced. Both views drive this one controller; the choice
        # is remembered in the GUI data folder (default Guided).
        self.settings = QSettings(str(session.work / "gui.ini"), QSettings.Format.IniFormat)
        self.mode_group = QButtonGroup(self)
        self.mode_buttons = {}
        seg = QHBoxLayout()
        seg.setSpacing(0)
        for i, (key, text) in enumerate((("guided", "Guided"), ("advanced", "Advanced"))):
            b = QPushButton(text)
            b.setObjectName("Segment")
            b.setCheckable(True)
            b.setAccessibleName(f"{text} view")
            self.mode_group.addButton(b, i)
            self.mode_buttons[key] = b
            seg.addWidget(b)
        self.header.addLayout(seg)
        self.stack = QStackedWidget()
        guided = QSplitter(Qt.Orientation.Horizontal)
        self.guided = GuidedFlow(self)
        # Scroll instead of squeezing: wrapped step text must never overlap
        # at the 1100 x 680 minimum window or at large text scaling.
        scroll = self.guided_scroll = FitScrollArea(self.guided)
        guided.addWidget(scroll)
        # Run status: one compact panel while idle (state, progress, elapsed,
        # remaining, current activity); the raw output opens on demand.
        side = QWidget()
        self.guided_side = QVBoxLayout(side)
        self.guided_side.setContentsMargins(0, 0, 0, 0)
        self.guided_side.setSpacing(theme.XS)
        self.guided_console = Panel("Run status").set_flush()
        self.guided_console.body_layout.setContentsMargins(theme.SM, theme.SM, theme.SM, theme.SM)
        self.guided_next = label("", obj="Dim")
        self.guided_next.setWordWrap(True)
        self.guided_console.add(self.guided_next)
        self.guided_side.addWidget(self.guided_console)
        self.guided_side.addStretch(1)
        side.setMinimumWidth(300)
        guided.addWidget(side)
        guided.setStretchFactor(0, 1)
        guided.setStretchFactor(1, 0)
        guided.setSizes([820, 360])
        self.guided_expanded = False
        self.console.expandedChanged.connect(self._console_expanded)
        self.stack.addWidget(guided)
        self.stack.addWidget(split)
        self.advanced_split, self.guided_split = split, guided
        self.body.addWidget(self.stack, 1)
        self.mode_group.idClicked.connect(self._set_mode)

        for w in (self.min_mv, self.max_mv, self.points, self.off_min, self.off_max, self.screen, self.confirm,
                  self.margin, self.mem_max):
            w.valueChanged.connect(self._update_estimate)
        self.max_auto.toggled.connect(lambda on: (self.max_mv.setEnabled(not on), self._update_estimate()))
        self.mem_on.toggled.connect(self._update_estimate)
        self.goal.currentIndexChanged.connect(self._apply_goal)
        session.runner.finished.connect(lambda *_: self.refresh_state())
        session.runner.started.connect(lambda *_: self._enable())
        self._apply_goal()
        self.refresh_state()
        self._set_mode(1 if self.settings.value("optimize/mode", "guided") == "advanced" else 0, save=False)

    def _set_mode(self, index, save=True):
        """Show Guided (0) or Advanced (1). The single console moves with the
        view so a running job's output is never hidden."""
        self.mode_group.button(index).setChecked(True)
        self.stack.setCurrentIndex(index)
        host = self.guided_console if index == 0 else self._advanced_console
        host.body_layout.addWidget(self.console, 1)
        self.console.show()
        self.console.toggle.setVisible(index == 0)
        self.console.set_expanded(self.guided_expanded if index == 0 else True)
        if save:
            self.settings.setValue("optimize/mode", "advanced" if index else "guided")
        self.subtitle.setText("Six steps from a stock card to a tested profile" if index == 0 else
                              "Supervised characterization → candidate profiles → validation")

    def _console_expanded(self, on):
        """Guided: the run-status panel takes the column's height only while
        its output is open."""
        if self.stack.currentIndex() == 0:
            self.guided_expanded = on
            self.guided_side.setStretch(0, 1 if on else 0)
            self.guided_side.setStretch(1, 0 if on else 1)

    # ---- parameters
    def _apply_goal(self, *_):
        _t, text, p = GOALS[self.goal.currentData()]
        self.goal_text.setText(text)
        self.min_mv.setValue(int(p.min_mv))
        self.max_auto.setChecked(p.max_mv is None)
        if p.max_mv:
            self.max_mv.setValue(int(p.max_mv))
        self.max_mv.setEnabled(p.max_mv is not None)
        self.points.setValue(p.voltage_points)
        self.off_min.setValue(p.offset_min_mhz)
        self.off_max.setValue(p.offset_max_mhz)
        self.screen.setValue(p.screen_seconds)
        self.confirm.setValue(p.confirm_seconds)
        self.margin.setValue(p.margin_mhz)
        self._update_estimate()

    def vf_params(self):
        return VfParams(min_mv=self.min_mv.value(), max_mv=None if self.max_auto.isChecked() else self.max_mv.value(),
                        voltage_points=self.points.value(), offset_min_mhz=self.off_min.value(),
                        offset_max_mhz=self.off_max.value(), screen_seconds=self.screen.value(),
                        confirm_seconds=self.confirm.value(), margin_mhz=self.margin.value())

    def vram_params(self):
        path = self.memtest.text().strip()
        return VramParams(memory_max_mhz=self.mem_max.value(), memtest=Path(path) if path else None)

    def _browse_memtest(self):
        path, _ = QFileDialog.getOpenFileName(self, "memtest_vulkan executable", "", "Executables (*.exe)")
        if path:
            self.memtest.setText(path)

    def _update_estimate(self, *_):
        p = self.vf_params()
        try:
            est = budget.estimate(voltage_points=p.voltage_points, offset_min_mhz=p.offset_min_mhz,
                                  offset_max_mhz=p.offset_max_mhz, screen_seconds=p.screen_seconds,
                                  confirm_seconds=p.confirm_seconds,
                                  memory_max_mhz=self.mem_max.value() if self.mem_on.isChecked() else 0)
        except (ValueError, ZeroDivisionError) as exc:
            self.estimate.set("hours", "Bounds out of range")
            self.estimate.values["hours"].setToolTip(f"The budget model rejected these bounds: {exc}")
            return
        self.estimate.set("probes", est["probes"]["vf_screen_trials"])
        self.estimate.set("confirm", est["probes"]["vf_confirm_trials"])
        self.estimate.set("vram", est["probes"].get("vram_screen_trials", "—"))
        self.estimate.set("hours", f"{est['total_hours']:.1f}")
        self.estimate_hours = est["total_hours"]
        if hasattr(self, "guided"):
            self.guided.refresh()
        self.estimate.set("emulated", f"{est['total_hours'] * 60 * 0.1:.0f}" if self.session.simulated else "—")

    # ---- state
    def refresh_state(self):
        reader = self.session.reader()
        state = self.session.safety()
        gate = state.gate
        self.step_state["gate"].set(*(("pass", f"passed {gate['created'][:16].replace('T', ' ')}") if gate and gate["passed"]
                                      else ("running", "running") if gate and not gate.get("finished", True)
                                      and self.session.runner.running
                                      else ("warn", "interrupted") if gate and not gate.get("finished", True)
                                      else ("fail", "failed") if gate else ("pending", "not run")))
        results = reader.results() if reader else []
        mine = [r for r in results if (r["payload"].get("mode") or "") in ("EMULATED", "HARDWARE_MEASURED")]
        for key, kind in (("vram", "vram"), ("vf", "vf")):
            found = [r for r in mine if r["kind"] == kind]
            self.step_state[key].set(*(("pass", f"result {found[0]['created'][:16].replace('T', ' ')}") if found
                                       else ("pending", "no result")))
        self.step_state["validate"].set(*validation_state(
            [r for r in mine if r["kind"] == "profile-validation"
             and str((r["payload"].get("profile") or {}).get("uuid")).casefold() == self.session.job_gpu.casefold()]))
        self.resumable = (resumable_scan(reader.campaigns(), results, gate, self.session.job_gpu)
                          if reader and self.session.writes_allowed else None)
        self.resumable_probes = reader.finished_probes(self.resumable["id"]) if self.resumable else 0
        profiles = discover([self.session.work / "out" / "profiles", *self.session.profile_dirs])
        own = [e for e in profiles if (e.data.get("uuid") or "").casefold() == self.session.job_gpu.casefold()]
        self.candidate.clear()
        for entry in own:
            self.candidate.addItem(f"{entry.name} · {entry.tier}" + ("" if entry.valid else " · INVALID"), entry)
        if not own:
            self.candidate.addItem("No candidates for this GPU yet", None)
        self._enable()

    def _enable(self):
        running = self.session.runner.running
        allowed = self.session.writes_allowed
        reason = self.session.write_block_reason()
        gate_ok = bool(self.session.safety().gate and self.session.safety().gate["passed"])
        for key, b in self.step_buttons.items():
            enabled = allowed and not running and (key == "gate" or gate_ok)
            if key == "validate":
                enabled = enabled and self.candidate.currentData() is not None
            b.setEnabled(enabled)
        self.resume_button.setVisible(self.resumable is not None)
        self.resume_button.setEnabled(self.step_buttons["vf"].isEnabled())
        # Bounds are meaningless on a card that may not be written: lock the
        # form so nobody tunes numbers that can never run.
        for w in (self.goal, self.min_mv, self.max_auto, self.max_mv, self.points, self.off_min, self.off_max,
                  self.screen, self.confirm, self.margin, self.mem_on, self.mem_max, self.memtest):
            w.setEnabled(allowed and not running and (w is not self.max_mv or not self.max_auto.isChecked()))
        if not allowed:
            self.block.setText(reason)
            self.block.setStyleSheet(f"color: {theme.current().warn};")
        elif not gate_ok:
            self.block.setText("Steps 2–4 unlock after the integration gate passes for this GPU, driver and binaries.")
            self.block.setStyleSheet("")
        else:
            self.block.setText("")
        if hasattr(self, "guided"):
            self.guided.refresh()

    def safety_changed(self, _state):
        if self.isVisible():
            self._enable()

    def activated(self):
        self.refresh_state()
        row = self.guided.rows.get(self.guided.current)
        if row is not None and self.stack.currentIndex() == 0:
            self.guided_scroll.ensureWidgetVisible(row, 0, theme.LG)

    def _run(self, key):
        c = self.commands
        if key == "gate":
            spec = c.gate()
        elif key == "vram":
            spec = c.vram_scan(self.vram_params())
        elif key == "vf":
            spec = c.vf_scan(self.vf_params())
        elif key == "vf-resume":
            if self.resumable is None:
                return
            spec = c.resume_vf(self.resumable, self.resumable_probes)
        else:
            entry = self.candidate.currentData()
            if entry is None:
                return
            spec = c.validate(entry.path, memory=bool(entry.data.get("memory_offset_mhz")))
        confirm_and_run(self, self.session, spec)
