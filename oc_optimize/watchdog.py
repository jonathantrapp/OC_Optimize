"""Separate worker so a hung backend cannot stall the scan controller."""

import os
from contextlib import contextmanager
from multiprocessing import get_context

from .model import ScanError
from .sim import Simulator


def _serve(pipe, limits, seed, fault):
    backend = Simulator(limits, seed, fault)
    with pipe:
        while True:
            try:
                action, payload = pipe.recv()
            except EOFError:
                return
            try:
                pipe.send((True, backend.dispatch(action, payload)))
            except (ScanError, ValueError, TypeError) as exc:
                pipe.send((False, str(exc)))


class Watchdog:
    def __init__(self, limits, seed, timeout_s, fault=None):
        context = get_context("spawn")
        self.pipe, child = context.Pipe()
        self.worker = context.Process(target=_serve, args=(child, limits, seed, fault), daemon=True)
        self.worker.start()
        child.close()
        self.timeout_s = timeout_s

    def request(self, action, payload=None):
        try:
            self.pipe.send((action, payload))
            if not self.pipe.poll(self.timeout_s):
                self.worker.kill()
                self.worker.join(2)
                raise ScanError(f"Watchdog timeout: {action}")
            ok, value = self.pipe.recv()
        except (EOFError, OSError) as exc:
            raise ScanError(f"Backend disconnected during {action}") from exc
        if not ok:
            raise ScanError(f"Backend rejected {action}: {value}")
        return value

    def close(self):
        self.pipe.close()
        self.worker.join(0.25)
        if self.worker.is_alive():
            self.worker.kill()
            self.worker.join(2)
        self.worker.close()


@contextmanager
def exclusive_writer(database):
    """OS releases the lock on process exit, including a forced termination."""
    lock_path = database.with_suffix(database.suffix + ".lockfile")
    with lock_path.open("a+b") as handle:
        if os.name == "nt":
            import msvcrt

            def lock():
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            def lock():
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)

        try:
            lock()
        except OSError as exc:
            raise ScanError(f"Another optimizer owns {database}") from exc
        yield
