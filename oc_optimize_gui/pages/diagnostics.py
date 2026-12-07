"""Diagnostics (Ctrl+8): safety state, recover, installation check, watchdog
self-test, event log, environment."""

import json
import platform
import sys

from PySide6 import __version__ as pyside_version
from PySide6.QtCore import Qt, qVersion
from PySide6.QtGui import QStandardItem, QStandardItemModel
from PySide6.QtWidgets import QHeaderView, QMessageBox, QSplitter, QTableView, QVBoxLayout, QWidget

from .. import theme
from ..services.commands import Commands
from ..widgets.common import Panel, Sheet, StatusChip, button
from ..widgets.jobs import JobConsole, confirm_and_run
from .base import Page


class DiagnosticsPage(Page):
    title = "Diagnostics"

    def __init__(self, session, window=None):
        super().__init__(session, window)
        self.commands = Commands(session)
        split = QSplitter(Qt.Orientation.Horizontal)
        left = QWidget()
        col = QVBoxLayout(left)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(theme.XS)

        safety = Panel("Safety state")
        self.latch = StatusChip()
        self.gate = StatusChip()
        self.pending = StatusChip()
        for w in (self.latch, self.gate, self.pending):
            safety.add(w)
        self.safety_sheet = Sheet([("lock", "Lock directory"), ("journal", "Journal"), ("binding", "Gate binding"),
                                   ("expires", "Gate age")], label_width=110)
        safety.add(self.safety_sheet)
        self.recover_btn = safety.add_action(button("Recover…", self._recover,
                                                    tip="hardware-recover: restore and verify stock, clear the latch"))
        col.addWidget(safety)

        tools = Panel("Checks")
        self.doctor_btn = tools.add(button("Installation check (doctor)", self._doctor,
                                           tip="Verifies the native bundle manifest and interface (read-only)"))
        self.selftest_btn = tools.add(button("Watchdog self-test (no GPU)", self._selftest,
                                             tip="Drills the watchdog process and the emergency-stop latch"))
        self.result = Sheet([("doctor", "Last doctor"), ("selftest", "Last self-test")], label_width=110)
        tools.add(self.result)
        col.addWidget(tools)

        env = Panel("Environment")
        self.env = Sheet([("app", "OC Optimize"), ("python", "Python"), ("qt", "Qt / PySide6"), ("os", "Windows"),
                          ("device", "Device source"), ("support", "Support"), ("work", "GUI data")], label_width=110)
        env.add(self.env)
        col.addWidget(env)
        col.addStretch(1)
        left.setMinimumWidth(360)
        left.setMaximumWidth(460)
        split.addWidget(left)

        right = QWidget()
        rcol = QVBoxLayout(right)
        rcol.setContentsMargins(0, 0, 0, 0)
        rcol.setSpacing(theme.XS)
        events = Panel("Watchdog, controller and recovery events").set_flush()
        self.events = QStandardItemModel(0, 4)
        self.events.setHorizontalHeaderLabels(["At (UTC)", "Source", "Trial", "Detail"])
        table = QTableView()
        table.setModel(self.events)
        table.setAlternatingRowColors(True)
        table.verticalHeader().hide()
        table.verticalHeader().setDefaultSectionSize(theme.ROW_H)
        table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        table.setEditTriggers(QTableView.EditTrigger.NoEditTriggers)
        table.setWordWrap(False)
        table.setAccessibleName("Events")
        events.add(table, 1)
        rcol.addWidget(events, 3)
        console = Panel("Backend output").set_flush()
        console.body_layout.setContentsMargins(theme.SM, theme.SM, theme.SM, theme.SM)
        self.console = JobConsole(session, filter_commands={"hardware-recover", "doctor", "self-test"})
        console.add(self.console, 1)
        rcol.addWidget(console, 2)
        split.addWidget(right)
        split.setStretchFactor(1, 1)
        self.body.addWidget(split, 1)

        cap = session.capability
        self.env.set("app", session.version)
        self.env.set("python", platform.python_version())
        self.env.set("qt", f"{qVersion()} / {pyside_version}")
        self.env.set("os", platform.version())
        self.env.set("device", session.provenance.description)
        self.env.set("support", cap.summary() if cap else "unknown")
        self.env.values["support"].setWordWrap(True)
        self.env.set("work", str(session.work))
        session.runner.finished.connect(lambda *_: self.refresh())

    def activated(self):
        self.refresh()

    def safety_changed(self, state):
        if self.isVisible():
            self._show_state(state)

    def refresh(self):
        self._show_state(self.session.safety())
        reader = self.session.reader()
        self.events.removeRows(0, self.events.rowCount())
        if reader is not None:
            try:
                for e in reader.events(300):
                    items = [QStandardItem(e["at"][:19].replace("T", " ")), QStandardItem(e["source"]),
                             QStandardItem((e["trial"] or "")[:8]), QStandardItem(e["detail"])]
                    items[3].setToolTip(e["detail"])
                    self.events.appendRow(items)
            except Exception as exc:
                self.events.appendRow([QStandardItem("—"), QStandardItem("gui"), QStandardItem(""),
                                       QStandardItem(f"Journal unreadable: {exc}")])
        for key, name in (("doctor", "doctor.json"), ("selftest", "selftest.json")):
            path = self.session.work / "out" / name
            if not path.is_file():
                self.result.set(key, "not run")
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except ValueError:
                self.result.set(key, "unreadable", theme.current().fault)
                continue
            ok = data.get("passed", data.get("native", {}).get("manifest_ok"))
            self.result.set(key, "passed" if ok else "failed", theme.current().ok if ok else theme.current().fault)

    def _show_state(self, state):
        if state.error:
            self.latch.set("fail", state.error)
        elif state.latched:
            self.latch.set("latched", f"E-stop latched: {state.latched.get('reason', 'no reason')}")
        else:
            self.latch.set("pass", "Emergency stop clear")
        gate = state.gate
        if gate:
            self.gate.set("pass" if gate["passed"] else "fail",
                          f"Integration gate {'passed' if gate['passed'] else 'FAILED'} {gate['created'][:16].replace('T', ' ')}")
            binding = gate.get("binding") or {}
            self.safety_sheet.set("binding", f"driver {binding.get('driver_version', '—')}, "
                                             f"nvoc {str(binding.get('nvoc_sha256', '—'))[:12]}…")
            self.safety_sheet.set("expires", f"{gate['created'][:10]} (valid 30 days)")
        else:
            self.gate.set("pending", "No integration gate for this GPU")
            self.safety_sheet.set("binding", None)
            self.safety_sheet.set("expires", None)
        self.pending.set("warn" if state.pending else "pass",
                         f"{len(state.pending)} trial(s) pending rollback verification" if state.pending
                         else "No pending trials")
        self.safety_sheet.set("lock", str(self.session.lock_dir()))
        self.safety_sheet.set("journal", str(self.session.job_journal()))
        running = self.session.runner.running
        recoverable = self.session.writes_allowed and not running
        self.recover_btn.setEnabled(recoverable)
        self.recover_btn.setToolTip("Restore and verify stock, clear the latch" if recoverable else
                                    (self.session.write_block_reason() or "A job is running"))
        self.doctor_btn.setEnabled(not running)
        self.selftest_btn.setEnabled(not running)

    def _recover(self):
        confirm_and_run(self, self.session, self.commands.recover())

    def _doctor(self):
        self._run_tool(self.commands.doctor())

    def _selftest(self):
        self._run_tool(self.commands.selftest())

    def _run_tool(self, spec):
        if self.session.runner.running:
            QMessageBox.information(self, "A job is running", "Wait for the current backend command to finish.")
            return
        try:
            self.session.runner.start(spec)
        except (ValueError, RuntimeError, OSError) as exc:
            QMessageBox.critical(self, "Could not start", str(exc))
