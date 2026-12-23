"""Backend command runner. The GUI's only path to anything that may write.

A ``JobSpec`` is an ordinary ``oc_optimize`` command line. ``JobRunner``
starts it in a child process (``oc_optimize_gui.jobhost``), streams its
output, and can request a stop. It cannot add privileges: authorization
bounds, ``--supervised``, the gate, the watchdog and rollback are all the
backend's, exactly as when the command is typed in a console.
"""

import os
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from ..provenance import Provenance

# Commands that may perform experimental writes (DESIGN.md 9).
WRITE_COMMANDS = {
    "hardware-integration-test", "hardware-vf-scan", "hardware-vram-scan", "hardware-validate-profile",
    "hardware-trial",
}
HOST_EXE = "oc-optimize-host.exe"
# Commands that only write stock (zeros) or nothing.
STOCK_COMMANDS = {"hardware-recover", "hardware-stock-test"}


@dataclass
class JobSpec:
    title: str
    command: str
    args: list
    provenance: Provenance
    db: Path | None = None
    emulated_dir: Path | None = None
    bounds: list = field(default_factory=list)  # plain-language authorization lines
    estimate_s: float | None = None

    @property
    def argv(self):
        """The exact ``oc_optimize`` command line."""
        head = ["--db", str(self.db)] if self.db else []
        return [*head, self.command, *self.args]

    @property
    def writes(self):
        return self.command in WRITE_COMMANDS

    @property
    def touches_gpu(self):
        return self.command in WRITE_COMMANDS | STOCK_COMMANDS

    @property
    def supervised(self):
        return "--supervised" in self.args

    def supervise(self):
        if "--supervised" not in self.args:
            self.args.insert(0, "--supervised")

    def display(self):
        return subprocess.list2cmdline(["oc-optimize", *self.argv])

    def validate(self):
        """Refuse specs the backend would refuse, before starting anything,
        so the error names the GUI field rather than a CLI flag."""
        if not self.command:
            raise ValueError("No command")
        if self.writes and not self.supervised:
            raise ValueError("Write-capable commands require the supervision confirmation")
        if self.provenance is Provenance.EMULATED and self.emulated_dir is None:
            raise ValueError("Emulated jobs need an emulator state directory")
        if self.provenance in (Provenance.MEASURED, Provenance.VALIDATED) and self.emulated_dir is not None:
            raise ValueError("A hardware job cannot use the emulator")


def host_command(spec):
    base = [sys.executable, "-m", "oc_optimize_gui.jobhost"]
    if getattr(sys, "frozen", False):
        # The console-subsystem host next to the windowed app. Started with
        # CREATE_NO_WINDOW it owns a hidden console, which its children
        # (NVOC, the stressor, memtest_vulkan and the watchdog) share: no
        # window flashes, and memtest_vulkan's Ctrl+Break stop works.
        host = Path(sys.executable).with_name(HOST_EXE)
        base = [str(host if host.is_file() else sys.executable), "--jobhost"]
    if spec.emulated_dir is not None:
        base += ["--emulated", str(spec.emulated_dir)]
    return [*base, "--", *spec.argv]


class JobRunner(QObject):
    started = Signal(object)
    line = Signal(str, str)  # text, stream (out|err|host)
    finished = Signal(object, int, float)  # spec, exit code, seconds

    def __init__(self, parent=None, cwd=None):
        super().__init__(parent)
        self.process = None
        self.spec = None
        self.started_at = None
        self.cwd = Path(cwd) if cwd else None
        self.stop_requested_at = None

    @property
    def running(self):
        return self.process is not None and self.process.poll() is None

    def start(self, spec):
        if self.running:
            raise RuntimeError("A job is already running; one backend command at a time")
        spec.validate()
        flags = 0
        if os.name == "nt":
            flags = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS
        env = dict(os.environ)
        env["PYTHONUNBUFFERED"] = "1"
        root = Path(__file__).resolve().parents[2]
        env["PYTHONPATH"] = str(root) + os.pathsep + env.get("PYTHONPATH", "")
        self.process = subprocess.Popen(
            host_command(spec), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            cwd=str(self.cwd) if self.cwd else None, env=env, creationflags=flags,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
        )
        self.spec, self.started_at, self.stop_requested_at = spec, time.monotonic(), None
        self.line.emit(f"$ {spec.display()}", "host")
        pumps = [threading.Thread(target=self._pump, args=(stream, name), daemon=True)
                 for stream, name in ((self.process.stdout, "out"), (self.process.stderr, "err"))]
        for pump in pumps:
            pump.start()
        threading.Thread(target=self._wait, args=(self.process, spec, pumps), daemon=True).start()
        self.started.emit(spec)

    def _pump(self, stream, name):
        for text in iter(stream.readline, ""):
            self.line.emit(text.rstrip("\r\n"), name)
        stream.close()

    def _wait(self, process, spec, pumps=()):
        code = process.wait()
        elapsed = time.monotonic() - (self.started_at or time.monotonic())
        # Deliver every output line (the backend's last words are its verdict)
        # before reporting the exit, then release the stdin pipe.
        for pump in pumps:
            pump.join(timeout=5)
        try:
            process.stdin.close()
        except OSError:
            pass
        self.finished.emit(spec, code, elapsed)

    def wait_stopped(self, timeout_s):
        """Block until the running job exits (after ``request_stop``)."""
        if self.process is None:
            return True
        try:
            self.process.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            return False
        return True

    def request_stop(self):
        """Graceful stop: the backend handles it like Ctrl+C and restores stock."""
        if not self.running:
            return False
        self.stop_requested_at = time.monotonic()
        try:
            self.process.stdin.write("stop\n")
            self.process.stdin.flush()
        except OSError:
            return False
        self.line.emit("Stop requested. Waiting for the backend to restore and verify stock.", "host")
        return True

    def kill(self):
        """Last resort. The independent watchdog process rolls the GPU back
        when the controller stops heartbeating; ``hardware-recover`` clears
        any trial left pending."""
        if self.running:
            self.process.kill()
            self.line.emit("Process killed. The hardware watchdog performs the rollback; run Recover afterwards.",
                           "host")
