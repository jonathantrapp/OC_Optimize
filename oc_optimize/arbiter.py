"""Per-GPU interprocess write arbitration and the emergency-stop latch.

Three files per GPU UUID live in the lock directory (``OC_OPTIMIZE_LOCK_DIR``,
else ``%LOCALAPPDATA%\\OC_Optimize\\locks`` or ``~/.local/state/oc-optimize/locks``):

``<uuid>.session.lock``
    OS lock held by the single controller of this GPU for a whole command,
    whatever database it uses. A second controller is refused.
``<uuid>.write.lock``
    OS lock held around every native write, by the controller and by the
    watchdog, and by the watchdog for its whole rollback and verification.
``<uuid>.estop``
    The emergency-stop latch. While it exists every experimental write is
    refused, in every process. Only a verified ``hardware-recover`` (or the
    integration test's own watchdog drill, after verifying stock) clears it.

Ordering guarantee: the watchdog sets the latch *before* it takes the write
lock; every writer checks the latch *after* it takes the write lock. An
experimental write therefore either finished before the watchdog's rollback
started (and the rollback undoes it) or is refused. No polling interval is
involved. OS file locks are released when a process dies, so a killed
controller cannot leave the write lock held.
"""

import json
import os
import re
import threading
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from .model import ScanError
from .safety import ControlFailure, EmergencyStop

# A controller waits this long for the watchdog to finish a rollback.
WRITE_WAIT_S = 120.0
SAFE_GPU = re.compile(r"gpu-[0-9a-f-]{36}")


class LockTimeout(ControlFailure):
    pass


def default_lock_dir():
    if env := os.environ.get("OC_OPTIMIZE_LOCK_DIR"):
        return Path(env)
    if os.name == "nt" and (local := os.environ.get("LOCALAPPDATA")):
        return Path(local) / "OC_Optimize" / "locks"
    state = os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state"
    return Path(state) / "oc-optimize" / "locks"


class _FileLock:
    """Non-blocking exclusive OS lock on one byte of a file."""

    def __init__(self, path):
        self.path = Path(path)
        self.handle = None

    def try_acquire(self):
        handle = self.path.open("a+b")
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return False
        self.handle = handle
        return True

    def release(self):
        handle, self.handle = self.handle, None
        if handle is None:
            return
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle, fcntl.LOCK_UN)
        finally:
            handle.close()


class GpuArbiter:
    """One process's handle on the per-GPU locks and latch. Reentrant within
    an instance, so the watchdog's rollback writes run under the write lock it
    already holds; exclusive between instances, threads and processes."""

    def __init__(self, gpu, lock_dir=None):
        gpu = str(gpu).casefold()
        if not SAFE_GPU.fullmatch(gpu):
            raise ValueError("Supply one exact GPU UUID")
        self.gpu = gpu
        self.database = None
        self.folder = Path(lock_dir) if lock_dir is not None else default_lock_dir()
        self.folder.mkdir(parents=True, exist_ok=True)
        self.estop_path = self.folder / f"{gpu}.estop"
        self._write_lock = _FileLock(self.folder / f"{gpu}.write.lock")
        self._mutex = threading.RLock()
        self._depth = 0

    # ----- write arbitration ------------------------------------------------------------------
    @contextmanager
    def write(self, timeout_s=WRITE_WAIT_S):
        """Hold the per-GPU write lock (waiting up to ``timeout_s``)."""
        deadline = time.monotonic() + timeout_s
        if not self._mutex.acquire(timeout=max(0.0, timeout_s)):
            raise LockTimeout(f"Timed out waiting {timeout_s:.0f} s for the GPU write lock")
        try:
            if self._depth == 0:
                while not self._write_lock.try_acquire():
                    if time.monotonic() >= deadline:
                        raise LockTimeout(f"Timed out waiting {timeout_s:.0f} s for the GPU write lock")
                    time.sleep(.01)
            self._depth += 1
            try:
                yield
            finally:
                self._depth -= 1
                if self._depth == 0:
                    self._write_lock.release()
        finally:
            self._mutex.release()

    @contextmanager
    def forced(self):
        """Act as the lock holder without the OS lock: only for a watchdog
        rollback when a hung controller never releases the write lock."""
        with self._mutex:
            self._depth += 1
            try:
                yield
            finally:
                self._depth -= 1

    @contextmanager
    def writing(self, experimental, timeout_s=WRITE_WAIT_S):
        """Write lock plus the latch check. Experimental writes (non-zero
        offsets, voltage locks) are refused while the emergency stop is
        latched; writes that return knobs to stock are always allowed."""
        with self.write(timeout_s):
            if experimental and (latch := self.latched()):
                raise EmergencyStop(f"Emergency stop is latched ({latch.get('reason')}); experimental writes are "
                                    "refused until hardware-recover verifies stock")
            yield

    # ----- emergency stop ---------------------------------------------------------------------
    def latched(self):
        """The latch record, or None. An unreadable latch counts as latched."""
        try:
            text = self.estop_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except OSError as exc:
            return {"reason": f"emergency-stop file unreadable: {exc}"}
        try:
            value = json.loads(text)
        except ValueError:
            return {"reason": "emergency-stop file unreadable"}
        return value if isinstance(value, dict) else {"reason": "emergency-stop file unreadable"}

    def latch(self, reason, trial=None, source="watchdog"):
        """Set the latch (the first reason wins). Durable before returning."""
        if (existing := self.latched()) is not None:
            return existing
        record = {"at": datetime.now(UTC).isoformat(), "reason": str(reason), "trial": trial, "source": source,
                  "pid": os.getpid(), "gpu": self.gpu, "database": self.database}
        temp = self.folder / f"{self.gpu}.estop.{os.getpid()}.{threading.get_ident()}.tmp"
        with temp.open("w", encoding="utf-8") as handle:
            json.dump(record, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, self.estop_path)
        return record

    def clear(self, note):
        """Remove the latch. Callers must have verified stock first."""
        with self.write():
            latch = self.latched()
            self.estop_path.unlink(missing_ok=True)
        if latch is not None:
            latch["cleared"] = {"at": datetime.now(UTC).isoformat(), "note": note}
        return latch

    # ----- one controller per GPU -------------------------------------------------------------
    @contextmanager
    def session(self):
        lock = _FileLock(self.folder / f"{self.gpu}.session.lock")
        if not lock.try_acquire():
            raise ScanError("Another OC Optimize process controls this GPU (any database). Wait for it to finish.")
        try:
            yield self
        finally:
            lock.release()
