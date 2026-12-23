"""Job console and the hardware-action confirmation (DESIGN.md 9)."""

import re
import time

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QPlainTextEdit,
                               QProgressBar, QVBoxLayout, QWidget)

from oc_optimize import privilege

from .. import theme
from ..provenance import Provenance
from .common import Badge, StatusChip, button, label

MAX_LINES = 5000
ERROR_PREFIX = "OC Optimize: "  # how the backend prints the reason it stopped
FAIL_WORDS = re.compile(r"\b(fail|failed|error|refused|latched|tripped|aborted|rejected|exceeded)\b", re.I)
PASS_WORDS = re.compile(r"\b(passed|completed|saved|verified)\b", re.I)


def _clock(seconds):
    seconds = max(0, int(seconds))
    h, rest = divmod(seconds, 3600)
    return f"{h}:{rest // 60:02d}:{rest % 60:02d}" if h else f"{rest // 60:02d}:{rest % 60:02d}"


class JobConsole(QWidget):
    """The running backend command: state, current activity, progress with
    elapsed and estimated remaining time, stop controls and the raw output.

    ``collapsible`` puts the raw output behind a Show output toggle so an
    idle console costs one line, not half the page. The output opens by
    itself when a job fails, so the backend's reason is never hidden."""

    expandedChanged = Signal(bool)

    def __init__(self, session, parent=None, filter_commands=None, collapsible=False, collapsed=False):
        super().__init__(parent)
        self.session = session
        self.filter = set(filter_commands or ())
        self.mine = False
        self.spec = None
        self.lines = 0
        self.reason = ""
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(theme.XS)
        top = QHBoxLayout()
        top.setSpacing(theme.SM)
        self.state = StatusChip("pending", "No job running")
        self.stop_btn = button("Stop", self._stop, "Destructive",
                               tip="Ask the backend to stop; it restores and verifies stock (Ctrl+.)")
        self.kill_btn = button("Kill process", self._kill, "Destructive",
                               tip="Last resort: the watchdog rolls back; run Recover afterwards")
        self.stop_btn.setEnabled(False)
        self.kill_btn.hide()
        top.addWidget(self.state, 1)
        top.addWidget(self.stop_btn)
        top.addWidget(self.kill_btn)
        lay.addLayout(top)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setRange(0, 1000)
        self.progress.setValue(0)
        self.progress.setFixedHeight(6)
        self.progress.setAccessibleName("Job progress")
        lay.addWidget(self.progress)
        times = QHBoxLayout()
        times.setSpacing(theme.MD)
        self.elapsed = label("Elapsed  —", "caption_num", "Caption")
        self.remaining = label("", "caption_num", "Caption")
        times.addWidget(self.elapsed)
        times.addWidget(self.remaining)
        times.addStretch(1)
        self.toggle = button("Show output", self._toggle, "Flat", tip="Show or hide the backend's raw output")
        self.toggle.setVisible(collapsible)
        times.addWidget(self.toggle)
        lay.addLayout(times)
        self.activity = label("", obj="Dim")
        self.activity.setWordWrap(True)
        self.activity.setAccessibleName("Current activity")
        self.activity.hide()
        lay.addWidget(self.activity)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(MAX_LINES)
        self.log.setFont(theme.font("caption", mono=True))
        self.log.setAccessibleName("Backend output")
        self.log.setPlaceholderText("Backend output appears here while a command runs.")
        lay.addWidget(self.log, 1)
        self.expanded = not (collapsible and collapsed)
        self.log.setVisible(self.expanded)
        self._label_toggle()
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.VeryCoarseTimer)
        self.timer.timeout.connect(self._tick)
        runner = session.runner
        runner.started.connect(self._started)
        runner.line.connect(self._line)
        runner.finished.connect(self._finished)

    # ---- output disclosure
    def set_expanded(self, on):
        self.expanded = bool(on)
        self.log.setVisible(self.expanded)
        self._label_toggle()
        self.expandedChanged.emit(self.expanded)

    def _toggle(self):
        self.set_expanded(not self.expanded)

    def _label_toggle(self):
        count = f" ({self.lines} lines)" if self.lines else ""
        self.toggle.setText(("Hide output" if self.expanded else "Show output") + count)

    def _relevant(self, spec):
        return not self.filter or spec.command in self.filter

    def _started(self, spec):
        self.mine = self._relevant(spec)
        if not self.mine:
            return
        self.log.clear()
        self.lines = 0
        self.reason = ""
        self._label_toggle()
        self.state.set("running", spec.title)
        self.activity.setText("Starting the backend…")
        self.activity.show()
        self.stop_btn.setEnabled(True)
        self.kill_btn.hide()
        self.spec = spec
        self.progress.setRange(0, 1000 if spec.estimate_s else 0)
        self.progress.setValue(0)
        self.timer.start(1000)
        self._tick()

    def _line(self, text, stream):
        if not self.mine:
            return
        if text.startswith(ERROR_PREFIX):
            self.reason = text.removeprefix(ERROR_PREFIX).strip()
        p = theme.current()
        fmt = QTextCharFormat()
        color = p.text_dim if stream == "host" else p.text
        if FAIL_WORDS.search(text) or stream == "err":
            color = p.fault if FAIL_WORDS.search(text) else p.warn
        elif PASS_WORDS.search(text):
            color = p.ok
        fmt.setForeground(QColor(color))
        cursor = self.log.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.insertText(text + "\n", fmt)
        self.log.setTextCursor(cursor)
        self.log.ensureCursorVisible()
        self.lines += 1
        if stream != "host" and text.strip():
            self.activity.setText(text.strip()[:240])
        if self.lines % 20 == 1:
            self._label_toggle()

    def _tick(self):
        runner = self.session.runner
        if not runner.started_at:
            return
        seconds = time.monotonic() - runner.started_at
        self.elapsed.setText(f"Elapsed  {_clock(seconds)}")
        spec = self.spec
        if spec and spec.estimate_s:
            share = min(0.99, seconds / spec.estimate_s)
            self.progress.setValue(int(share * 1000))
            remaining = spec.estimate_s - seconds
            self.remaining.setText(f"Remaining  ~{_clock(remaining)} (estimate)" if remaining > 0
                                   else "Remaining  past the estimate")
        else:
            self.remaining.setText("Remaining  no estimate for this command")
        if runner.stop_requested_at and time.monotonic() - runner.stop_requested_at > 30:
            self.kill_btn.show()

    def _finished(self, spec, code, seconds):
        if not self.mine:
            return
        self.timer.stop()
        self.stop_btn.setEnabled(False)
        self.kill_btn.hide()
        self.progress.setRange(0, 1000)
        self.progress.setValue(1000 if code == 0 else 0)
        self.elapsed.setText(f"Took  {_clock(seconds)}")
        self.remaining.setText("")
        if code == 0:
            self.state.set("pass", f"{spec.title}: completed")
        elif code == 130:
            self.state.set("inconclusive", f"{spec.title}: stopped; stock restored by the backend")
        else:
            self.state.set("fail", f"{spec.title}: failed (exit {code})")
            self.activity.setText((self.reason or "The backend's reason is in the output below.")
                                  + "\nIf the emergency stop is on, use Diagnostics → Recover.")
            if not self.expanded:
                self.set_expanded(True)
        self._line(f"Exit code {code} after {seconds:.0f} s", "host")
        self._label_toggle()

    def _stop(self):
        self.session.runner.request_stop()

    def _kill(self):
        self.session.runner.kill()


class ConfirmJob(QDialog):
    """Plain-language confirmation before any backend command that touches
    the GPU. Physical GPUs also require the supervision tick (the backend's
    ``--supervised``)."""

    def __init__(self, spec, session, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Confirm backend command")
        self.setMinimumWidth(560)
        lay = QVBoxLayout(self)
        lay.setSpacing(theme.SM)
        head = QHBoxLayout()
        head.addWidget(label(spec.title, "section"))
        head.addStretch(1)
        head.addWidget(Badge(spec.provenance))
        lay.addLayout(head)
        physical = spec.provenance in (Provenance.MEASURED, Provenance.VALIDATED)
        what = ("This runs on the physical GPU." if physical else
                "This runs against the emulated GPU. Results are labelled EMULATED and never count as hardware "
                "evidence.")
        intro = QLabel(what)
        intro.setWordWrap(True)
        lay.addWidget(intro)
        rows = [("GPU", session.job_gpu), ("Journal", str(session.job_journal()))]
        rows += [("Bound", line) for line in spec.bounds]
        if spec.estimate_s:
            rows.append(("Estimated time", f"{spec.estimate_s / 60:.0f} min"))
        grid = QVBoxLayout()
        grid.setSpacing(0)
        for key, value in rows:
            r = QHBoxLayout()
            k = label(key, obj="Dim")
            k.setFixedWidth(110)
            v = label(value, "value", "Value")
            v.setWordWrap(True)
            v.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            r.addWidget(k)
            r.addWidget(v, 1)
            grid.addLayout(r)
        lay.addLayout(grid)
        cmd = QPlainTextEdit(spec.display())
        cmd.setReadOnly(True)
        cmd.setFont(theme.font("caption", mono=True))
        cmd.setFixedHeight(64)
        cmd.setAccessibleName("Exact command")
        lay.addWidget(label("Exact command", "caption", "Caption"))
        lay.addWidget(cmd)
        safety = QLabel("The backend's gate, authorization bounds, watchdog process and verified rollback apply. "
                        "Stop asks the backend to restore stock; the e-stop latch blocks further experimental writes "
                        "until Recover.")
        safety.setWordWrap(True)
        safety.setObjectName("Dim")
        lay.addWidget(safety)
        self.supervise = QCheckBox("I am at this PC and supervising this run")
        self.supervise.setVisible(spec.writes or physical)
        self.supervise.setChecked(not physical)
        self.supervise.setEnabled(physical)
        lay.addWidget(self.supervise)
        buttons = QDialogButtonBox()
        self.ok = buttons.addButton("Run", QDialogButtonBox.ButtonRole.AcceptRole)
        self.ok.setObjectName("Primary")
        buttons.addButton(QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)
        self.supervise.toggled.connect(self.ok.setEnabled)
        self.ok.setEnabled(self.supervise.isChecked() or not self.supervise.isVisible())


def confirm_and_run(parent, session, spec):
    """Show the confirmation and start the job. Returns True if started.
    Errors are shown in plain language with the backend's reason."""
    from PySide6.QtWidgets import QMessageBox

    if session.runner.running:
        QMessageBox.information(parent, "A job is already running",
                                "OC Optimize runs one backend command at a time. Stop the current job first.")
        return False
    if spec.writes and not session.writes_allowed:
        QMessageBox.warning(parent, "Writes are disabled", session.write_block_reason())
        return False
    if spec.writes or spec.command == "hardware-recover":
        if not session.simulated and not privilege.is_elevated():
            # Checked before anything starts: NVAPI refuses writes (and the
            # watchdog's restore) from a standard process. Never self-elevate.
            QMessageBox.warning(parent, "Administrator rights required", privilege.ADMIN_REQUIRED)
            return False
        spec.supervise()
    dialog = ConfirmJob(spec, session, parent)
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return False
    try:
        session.runner.start(spec)
    except (ValueError, RuntimeError, OSError) as exc:
        from .common import show_error

        show_error(parent, "Could not start the command", "The backend command did not start; nothing was changed "
                   "on the GPU.", exc, "Check the installation in Diagnostics, then try again.")
        return False
    return True
