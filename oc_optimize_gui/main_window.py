"""Main window: device bar, fault banner, navigation rail, pages, status bar
(DESIGN.md 7)."""

import functools
import os
import time

from PySide6.QtCore import QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QAction, QKeySequence, QPainter
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMainWindow, QPushButton, QStackedWidget,
                               QStatusBar, QVBoxLayout, QWidget)

from . import brand, theme
from .pages.benchmarks import BenchmarksPage
from .pages.curve import CurvePage
from .pages.diagnostics import DiagnosticsPage
from .pages.history import HistoryPage
from .pages.monitor import MonitorPage
from .pages.optimize import OptimizePage
from .pages.profiles import ProfilesPage
from .pages.stability import StabilityPage
from .widgets.common import Badge, FaultBanner, StatusChip, label

PAGES = (
    ("Monitor", MonitorPage), ("History", HistoryPage), ("Benchmarks", BenchmarksPage),
    ("Optimize", OptimizePage), ("Curve", CurvePage), ("Profiles", ProfilesPage), ("Stability", StabilityPage),
    ("Diagnostics", DiagnosticsPage),
)
# Nav groups (sentence case): what you watch, what you change, the app itself.
GROUPS = (("Observe", ("Monitor", "History", "Benchmarks")),
          ("Tune", ("Optimize", "Curve", "Profiles", "Stability")),
          ("System", ("Diagnostics",)))


class BrandHeader(QWidget):
    """Mark and wordmark at the top of the navigation rail."""

    def __init__(self, version, parent=None):
        super().__init__(parent)
        self.version = version
        self.setFixedHeight(48)
        self.setAccessibleName(f"{brand.NAME} {version}")

    def paintEvent(self, _event):
        p = theme.current()
        painter = QPainter(self)
        painter.fillRect(self.rect(), p.q("bg"))
        size = 22
        brand.paint_mark(painter, QRectF(theme.MD, (self.height() - size) / 2, size, size), plate=True, small=True)
        x = theme.MD + size + theme.SM
        painter.setPen(p.q("text"))
        painter.setFont(theme.font("brand"))
        painter.drawText(QRectF(x, 7, self.width() - x, 20), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                         brand.NAME)
        painter.setPen(p.q("text_faint"))
        painter.setFont(theme.font("caption"))
        painter.drawText(QRectF(x, 25, self.width() - x, 16), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                         self.version)


class DeviceBar(QWidget):
    def __init__(self, session, parent=None):
        super().__init__(parent)
        self.setObjectName("DeviceBar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedHeight(theme.DEVICE_BAR_H)
        row = QHBoxLayout(self)
        row.setContentsMargins(theme.MD, 0, theme.MD, 0)
        row.setSpacing(theme.LG)
        cap = session.capability
        self.name = label(cap.name if cap else "No device", "section")
        self.name.setAccessibleName("GPU")
        self.support = StatusChip()
        self.driver = label("", obj="Dim")
        self.gate = StatusChip()
        self.estop = StatusChip()
        self.job = StatusChip()
        self.badge = Badge(session.provenance)
        for w in (self.name, self.support, self.driver, self.gate, self.estop, self.job):
            row.addWidget(w)
        row.addStretch(1)
        self.session_label = label("", obj="Caption")
        row.addWidget(self.session_label)
        row.addWidget(self.badge)
        self.session = session
        self.refresh_identity()

    def refresh_identity(self):
        s, cap = self.session, self.session.capability
        if cap is None:
            self.support.set("fail", "Unreadable device")
        elif cap.writes_allowed:
            self.support.set("pass", "Validated target")
        elif cap.level == "read-only":
            self.support.set("warn", "Read-only")
        else:
            self.support.set("fail", "Unsupported")
        if cap is not None:
            self.support.setToolTip(cap.summary() + ("\n" + "\n".join(cap.warnings) if cap.warnings else ""))
        self.driver.setText(f"Driver {cap.driver or '—'}" if cap else "")
        self.session_label.setText("SIMULATED SESSION" if s.simulated else
                                   ("EMULATED SESSION" if s.provenance.synthetic else "PHYSICAL GPU"))
        p = theme.current()
        self.session_label.setStyleSheet(f"color: {p.warn if s.provenance.synthetic else p.text_dim};")

    def set_safety(self, state, job_running):
        if state.error:
            self.estop.set("fail", "Safety state unknown")
        elif state.latched:
            self.estop.set("latched", "E-stop LATCHED")
        else:
            self.estop.set("pass", "E-stop clear")
        gate = state.gate
        if gate is None:
            self.gate.set("pending", "No gate")
        elif gate["passed"]:
            self.gate.set("pass", f"Gate passed {gate['created'][:10]}")
        elif not gate.get("finished", True):
            self.gate.set(*(("running", "Gate running") if job_running else ("warn", "Gate interrupted")))
        else:
            self.gate.set("fail", "Gate failed")
        self.job.set("running" if job_running else "pending", "Job running" if job_running else "Idle")


class MainWindow(QMainWindow):
    def __init__(self, session, parent=None):
        super().__init__(parent)
        self.session = session
        cap = session.capability
        self.setWindowTitle(f"OC Optimize {session.version} — {cap.name if cap else 'no device'}"
                            + (" — SIMULATED" if session.simulated else ""))
        self.setMinimumSize(1100, 680)
        root = QWidget()
        root.setObjectName("Root")
        outer = QVBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.device_bar = DeviceBar(session)
        self.banner = FaultBanner()
        self.banner.action.connect(self._banner_action)
        outer.addWidget(self.device_bar)
        outer.addWidget(self.banner)

        middle = QHBoxLayout()
        middle.setContentsMargins(0, 0, 0, 0)
        middle.setSpacing(0)
        rail = QWidget()
        rail.setObjectName("NavRail")
        rail.setFixedWidth(theme.NAV_W)
        rail_col = QVBoxLayout(rail)
        rail_col.setContentsMargins(0, 0, 0, 0)
        rail_col.setSpacing(0)
        rail_col.addWidget(BrandHeader(session.version))
        self.nav = QListWidget()
        self.nav.setObjectName("Nav")
        self.nav.setAccessibleName("Pages")
        self.nav.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        rail_col.addWidget(self.nav, 1)
        hint = QPushButton("Shortcuts  F1")
        hint.setObjectName("Flat")
        hint.setToolTip("Show keyboard shortcuts")
        hint.clicked.connect(self.show_shortcuts)
        hint_row = QHBoxLayout()
        hint_row.setContentsMargins(theme.SM, theme.XS, theme.SM, theme.SM)
        hint_row.addWidget(hint)
        hint_row.addStretch(1)
        rail_col.addLayout(hint_row)
        self.stack = QStackedWidget()
        self.pages = {}
        names = [n for n, _ in PAGES]
        self.page_rows = {}
        for group, members in GROUPS:
            head = QListWidgetItem(group)
            head.setFlags(Qt.ItemFlag.NoItemFlags)
            head.setSizeHint(QSize(theme.NAV_W, theme.ROW_H + theme.XS))
            head.setFont(theme.font("caption"))
            head.setForeground(theme.current().q("text_faint"))
            self.nav.addItem(head)
            for name in members:
                index = names.index(name)
                item = QListWidgetItem(name)
                item.setData(Qt.ItemDataRole.UserRole, index)
                item.setToolTip(f"{name} (Ctrl+{index + 1})")
                item.setSizeHint(QSize(theme.NAV_W, theme.TOOL_H))
                item.setToolTip(f"{name}  ·  Ctrl+{index + 1}")
                self.nav.addItem(item)
                self.page_rows[index] = self.nav.count() - 1
        for index, (name, cls) in enumerate(PAGES):
            page = cls(session, self)
            self.pages[name] = page
            self.stack.addWidget(page)
            action = QAction(self)
            action.setShortcut(QKeySequence(f"Ctrl+{index + 1}"))
            action.triggered.connect(lambda _=False, i=index: self.select_page(i))
            self.addAction(action)
        self.nav.currentRowChanged.connect(self._nav_row)
        middle.addWidget(rail)
        middle.addWidget(self.stack, 1)
        outer.addLayout(middle, 1)
        self.setCentralWidget(root)

        status = QStatusBar()
        status.setSizeGripEnabled(True)
        self.status_job = QLabel("No job")
        self.status_sample = QLabel("No samples")
        self.status_journal = QLabel("")
        self.status_res = QLabel("")
        for w in (self.status_job, self.status_sample, self.status_journal):
            status.addWidget(w)
        status.addPermanentWidget(self.status_res)
        self.setStatusBar(status)

        stop = QAction("Stop job", self)
        stop.setShortcut(QKeySequence("Ctrl+."))
        stop.triggered.connect(self.stop_job)
        self.addAction(stop)
        refresh = QAction("Refresh", self)
        refresh.setShortcut(QKeySequence("F5"))
        refresh.triggered.connect(self.refresh_safety)
        self.addAction(refresh)
        keys = QAction("Keyboard shortcuts", self)
        keys.setShortcuts([QKeySequence("F1"), QKeySequence("Ctrl+/")])
        keys.triggered.connect(self.show_shortcuts)
        self.addAction(keys)

        session.poller.failed.connect(self._telemetry_failed)
        session.poller.sampled.connect(self._telemetry_ok)
        session.runner.started.connect(lambda spec: self._job_changed(spec, None))
        session.runner.finished.connect(lambda spec, code, secs: self._job_changed(spec, code))
        self.telemetry_lost = None
        self.pending_before_job = set()

        self.slow = QTimer(self)
        self.slow.setTimerType(Qt.TimerType.VeryCoarseTimer)
        self.slow.timeout.connect(self.refresh_safety)
        self.slow.start(3000)
        self.cpu_mark = (time.process_time(), time.monotonic())
        self.select_page(0)
        self.refresh_safety()

    # ---- navigation
    SHORTCUTS = (
        ("Ctrl+1 … Ctrl+8", "Go to a page (in navigation order)"),
        ("Ctrl+.", "Stop the running job (verified return to stock)"),
        ("F5", "Refresh safety state and journals"),
        ("Ctrl+Z / Ctrl+Y", "Undo / redo a curve draft edit (Curve)"),
        ("← → on a chart", "Move the readout cursor; Esc clears it"),
        ("F1 or Ctrl+/", "This list"),
    )

    def show_shortcuts(self):
        from PySide6.QtWidgets import QMessageBox

        rows = "".join(f"<tr><td style='padding:2px 16px 2px 0'><b>{k}</b></td><td>{v}</td></tr>"
                       for k, v in self.SHORTCUTS)
        box = QMessageBox(self)
        box.setWindowTitle("Keyboard shortcuts")
        box.setTextFormat(Qt.TextFormat.RichText)
        box.setText(f"<table>{rows}</table>")
        box.exec()

    def select_page(self, index):
        self.nav.setCurrentRow(self.page_rows[index])

    def _nav_row(self, row):
        item = self.nav.item(row)
        index = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        if index is not None:
            self._switch(index)

    def _switch(self, index):
        self.stack.setCurrentIndex(index)
        for i in range(self.stack.count()):
            page = self.stack.widget(i)
            if hasattr(page, "set_active"):
                page.set_active(i == index)

    def show_page(self, name):
        self.select_page([n for n, _ in PAGES].index(name))

    # ---- safety state
    def refresh_safety(self):
        state = self.session.safety()
        self.safety_state = state
        self.device_bar.set_safety(state, self.session.runner.running)
        self.status_journal.setText(f"Journal: {self.session.job_journal()}")
        self._update_banner()
        self._update_resources()
        for page in self.pages.values():
            if hasattr(page, "safety_changed"):
                page.safety_changed(state)

    def _update_banner(self):
        state = self.safety_state
        if state.error:
            self.banner.show_fault("Safety state unknown.", state.error, "Open Diagnostics", "fail")
        elif state.latched:
            reason = state.latched.get("reason", "no reason recorded")
            self.banner.show_fault("Emergency stop latched.",
                                   f"{reason}. Experimental writes are refused until Recover verifies stock.",
                                   "Open Diagnostics")
        elif self.telemetry_lost:
            self.banner.show_fault("Telemetry lost.", self.telemetry_lost, "Open Diagnostics", "fail")
        elif left := self._left_pending(state):
            self.banner.show_fault("Trial left pending.",
                                   f"{len(left)} trial(s) have no verified rollback. Run Recover before any "
                                   "other hardware command.", "Open Diagnostics", "warn")
        else:
            self.banner.clear()

    def _banner_action(self):
        self.show_page("Diagnostics")

    def _telemetry_failed(self, message, detail, lost):
        if lost:
            self.telemetry_lost = f"{message}: {detail}" if detail else message
            self._update_banner()

    def _telemetry_ok(self, sample):
        if self.telemetry_lost:
            self.telemetry_lost = None
            self._update_banner()
        self.status_sample.setText(f"Sample {time.strftime('%H:%M:%S')} · 2 Hz")

    def _left_pending(self, state):
        """Pending trials that need Recover. While a job runs, its own
        in-flight trial is pending by design and is not shown; a trial that
        was already pending when the job started stays visible."""
        if not self.session.runner.running:
            return list(state.pending)
        return [trial for trial in state.pending if trial in self.pending_before_job]

    def _job_changed(self, spec, code):
        if code is None:
            state = getattr(self, "safety_state", None)
            self.pending_before_job = set(state.pending) if state else set()
            self.status_job.setText(f"Running: {spec.title}")
        else:
            self.status_job.setText(f"{spec.title}: {'completed' if code == 0 else f'exit {code}'}")
        self.refresh_safety()

    def _update_resources(self):
        cpu, wall = time.process_time(), time.monotonic()
        last_cpu, last_wall = self.cpu_mark
        self.cpu_mark = (cpu, wall)
        share = 100 * (cpu - last_cpu) / max(1e-6, wall - last_wall) / (os.cpu_count() or 1)
        rss = _rss_mb()
        self.status_res.setText(f"App CPU {share:.1f} % · RAM {rss:.0f} MB" if rss else f"App CPU {share:.1f} %")

    def stop_job(self):
        if self.session.runner.running:
            self.session.runner.request_stop()

    # ---- lifecycle
    def changeEvent(self, event):
        if event.type() == event.Type.WindowStateChange:
            if self.isMinimized():
                self.session.poller.pause()
            else:
                self.session.poller.start()
        super().changeEvent(event)

    CLOSE_WAIT_S = 120

    def _stop_before_close(self):
        """Request the stop and wait (visibly) for the backend to restore and
        verify stock, so the result is not lost with the window. If it takes
        longer, the job host still finishes the rollback on its own and the
        journal records it."""
        from PySide6.QtCore import QCoreApplication, QEventLoop
        from PySide6.QtWidgets import QProgressDialog

        runner = self.session.runner
        runner.request_stop()
        dialog = QProgressDialog("Waiting for the backend to restore and verify stock…", None, 0, 0, self)
        dialog.setWindowTitle("Stopping")
        dialog.setMinimumDuration(0)
        dialog.show()
        deadline = time.monotonic() + self.CLOSE_WAIT_S
        while runner.running and time.monotonic() < deadline:
            QCoreApplication.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 100)
            runner.wait_stopped(0.1)
        dialog.close()

    def _settings(self):
        from PySide6.QtCore import QSettings

        return QSettings(str(self.session.work / "gui.ini"), QSettings.Format.IniFormat)

    def restore_window(self):
        """Size, position and page from the last session (a geometry that no
        longer fits any screen is ignored by Qt and the default size kept)."""
        settings = self._settings()
        geometry = settings.value("window/geometry")
        if geometry is None or not self.restoreGeometry(geometry):
            self.resize(1360, 840)
        try:
            page = int(settings.value("window/page", 0))
        except (TypeError, ValueError):
            page = 0
        if 0 <= page < self.stack.count():
            self.select_page(page)

    def closeEvent(self, event):
        if self.session.runner.running:
            from PySide6.QtWidgets import QMessageBox

            answer = QMessageBox.warning(
                self, "A backend job is running",
                "Closing sends a stop request. The backend restores and verifies stock before it exits.\n\n"
                "Close anyway?", QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            self._stop_before_close()
        self._settings().setValue("window/geometry", self.saveGeometry())
        self._settings().setValue("window/page", self.stack.currentIndex())
        self.slow.stop()
        self.session.close()
        super().closeEvent(event)


def _rss_mb():
    if os.name != "nt":
        try:
            import resource

            return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
        except Exception:
            return None
    import ctypes

    try:
        counters_type, get_info, current_process = _memory_api()
    except OSError:
        return None
    counters = counters_type()
    counters.cb = ctypes.sizeof(counters_type)
    if get_info(current_process(), ctypes.byref(counters), counters.cb):
        return counters.WorkingSetSize / (1024 * 1024)
    return None


@functools.lru_cache(maxsize=1)
def _memory_api():
    """The Windows memory-counter types, built once. Defining the Structure
    (and its POINTER type, which ctypes caches forever) on every status-bar
    update grew the app by about 10 MB an hour."""
    import ctypes
    from ctypes import wintypes

    class Counters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]

    psapi = ctypes.WinDLL("psapi")
    kernel = ctypes.WinDLL("kernel32")
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
    return Counters, psapi.GetProcessMemoryInfo, kernel.GetCurrentProcess
