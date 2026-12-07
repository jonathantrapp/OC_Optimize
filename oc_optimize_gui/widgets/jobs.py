"""Job console and the hardware-action confirmation (DESIGN.md 9)."""

import re
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QPlainTextEdit,
                               QProgressBar, QVBoxLayout, QWidget)

from .. import theme
from ..provenance import Provenance
from .common import Badge, StatusChip, button, label

MAX_LINES = 5000
FAIL_WORDS = re.compile(r"\b(fail|failed|error|refused|latched|tripped|aborted|rejected|exceeded)\b", re.I)
PASS_WORDS = re.compile(r"\b(passed|completed|saved|verified)\b", re.I)


class JobConsole(QWidget):
    """Shows the running backend command's output, a progress/ETA bar and
    stop controls. Listens to the session's JobRunner."""

    def __init__(self, session, parent=None, filter_commands=None):
        super().__init__(parent)
        self.session = session
        self.filter = set(filter_commands or ())
        self.mine = False
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(theme.XS)
        top = QHBoxLayout()
        self.state = StatusChip("pending", "No job running")
        self.elapsed = label("", "caption", "Caption", mono=True)
        self.stop_btn = button("Stop", self._stop, "Destructive",
                               tip="Ask the backend to stop; it restores and verifies stock (Ctrl+.)")
        self.kill_btn = button("Kill process", self._kill, "Destructive",
                               tip="Last resort: the watchdog rolls back; run Recover afterwards")
        self.stop_btn.setEnabled(False)
        self.kill_btn.hide()
        top.addWidget(self.state)
        top.addStretch(1)
        top.addWidget(self.elapsed)
        top.addWidget(self.stop_btn)
        top.addWidget(self.kill_btn)
        lay.addLayout(top)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setRange(0, 1000)
        self.progress.setValue(0)
        lay.addWidget(self.progress)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(MAX_LINES)
        self.log.setFont(theme.font("caption", mono=True))
        self.log.setAccessibleName("Backend output")
        self.log.setPlaceholderText("Backend output appears here.")
        lay.addWidget(self.log, 1)
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.VeryCoarseTimer)
        self.timer.timeout.connect(self._tick)
        runner = session.runner
        runner.started.connect(self._started)
        runner.line.connect(self._line)
        runner.finished.connect(self._finished)

    def _relevant(self, spec):
        return not self.filter or spec.command in self.filter

    def _started(self, spec):
        self.mine = self._relevant(spec)
        if not self.mine:
            return
        self.log.clear()
        self.state.set("running", spec.title)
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

    def _tick(self):
        runner = self.session.runner
        if not runner.started_at:
            return
        seconds = time.monotonic() - runner.started_at
        text = f"{int(seconds // 60):02d}:{int(seconds % 60):02d}"
        spec = getattr(self, "spec", None)
        if spec and spec.estimate_s:
            share = min(0.99, seconds / spec.estimate_s)
            self.progress.setValue(int(share * 1000))
            remaining = max(0, spec.estimate_s - seconds)
            text += f" · ~{int(remaining // 60)} min left (estimate)"
        if runner.stop_requested_at and time.monotonic() - runner.stop_requested_at > 30:
            self.kill_btn.show()
        self.elapsed.setText(text)

    def _finished(self, spec, code, seconds):
        if not self.mine:
            return
        self.timer.stop()
        self.stop_btn.setEnabled(False)
        self.kill_btn.hide()
        self.progress.setRange(0, 1000)
        self.progress.setValue(1000 if code == 0 else 0)
        if code == 0:
            self.state.set("pass", f"{spec.title}: completed in {seconds / 60:.1f} min")
        elif code == 130:
            self.state.set("inconclusive", f"{spec.title}: stopped")
        else:
            self.state.set("fail", f"{spec.title}: failed (exit {code})")
        self._line(f"Exit code {code} after {seconds:.0f} s", "host")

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
        spec.supervise()
    dialog = ConfirmJob(spec, session, parent)
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return False
    try:
        session.runner.start(spec)
    except (ValueError, RuntimeError, OSError) as exc:
        QMessageBox.critical(parent, "Could not start the command", str(exc))
        return False
    return True
