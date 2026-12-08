"""Child-process host for backend commands started from the GUI.

    python -m oc_optimize_gui.jobhost [--emulated STATE_DIR] -- <oc_optimize CLI arguments>

The GUI never performs hardware operations itself. It starts this host,
which runs the unmodified backend command (``oc_optimize.__main__.main``)
with its gate, authorization, per-GPU arbitration, watchdog process, journal
and rollback. A ``stop`` line on stdin is turned into ``KeyboardInterrupt``
in the backend's main thread, the same as Ctrl+C in a console: the backend's
own interrupt path restores and verifies stock. If the host is killed
instead, the independent watchdog process rolls the GPU back.

``--emulated`` runs the same backend command against the test-only NVOC
emulator (``oc_optimize.emulator``). Its records are labelled EMULATED by the
backend itself, it uses its own journal and lock directory, and it cannot
reach a physical GPU.
"""

import _thread
import argparse
import os
import sys
import threading
from pathlib import Path


def _detach_stdin():
    """Move the GUI's stdin pipe to a private descriptor and point the
    process's standard input at NUL.

    On Windows a blocking read pending on the stdin pipe serializes every
    other operation on that pipe, including the handle duplication
    ``subprocess`` does when the backend starts NVOC, the stressor or the
    watchdog: those starts hang until a line arrives and NVOC calls time out.
    Children therefore inherit NUL, and only the stop listener holds the pipe.
    """
    private = os.dup(0)  # non-inheritable
    null = os.open(os.devnull, os.O_RDONLY)
    os.dup2(null, 0)  # also updates the Win32 standard input handle
    os.close(null)
    sys.stdin = open(0, encoding="utf-8", errors="replace", closefd=False)
    return open(private, encoding="utf-8", errors="replace")


def _watch_stdin(stream):
    """A ``stop`` line, or the GUI going away (end of file: the GUI exited or
    crashed and its pipe closed), interrupts the backend like Ctrl+C. A
    supervised hardware job must not keep running with no one watching it."""
    reason = "GUI closed or lost; stopping"
    try:
        with stream:
            for line in stream:
                if line.strip() == "stop":
                    reason = "stop requested"
                    break
    except (OSError, ValueError):
        pass  # a broken pipe is the same as the GUI going away
    print(f"OC Optimize GUI: {reason}; the backend restores stock before exiting", flush=True)
    _thread.interrupt_main()


def run_emulated(state_dir, argv):
    """Backend campaign against the emulator, through the same functions the
    CLI dispatches to. Only the emulator hooks (``_prefix`` etc.) differ."""
    from oc_optimize import __main__ as cli
    from oc_optimize import campaigns
    from oc_optimize.emulator import support

    args = cli.parser().parse_args(argv)
    if args.command not in cli.HARDWARE:
        return cli.main(argv)
    scale = os.environ.get("OC_OPTIMIZE_EMULATOR_TIME_SCALE", support.DEMO_TIME_SCALE)
    emulator = support.Emulator.persistent(Path(state_dir), time_scale=scale)
    for key, value in emulator.hooks().items():
        setattr(args, key, value)
    args.nvoc, args.stressor = support.NVOC, support.STRESSOR
    try:
        getattr(campaigns, cli.HARDWARE[args.command])(args)
    except KeyboardInterrupt:
        print("Interrupted", file=sys.stderr)
        return 130
    except Exception as exc:  # same reporting contract as the CLI
        print(f"OC Optimize: {exc}", file=sys.stderr)
        return 1
    return 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--" not in argv:
        print("usage: python -m oc_optimize_gui.jobhost [--emulated DIR] -- <command> ...", file=sys.stderr)
        return 2
    split = argv.index("--")
    options = argparse.ArgumentParser(prog="jobhost")
    options.add_argument("--emulated", type=Path)
    host = options.parse_args(argv[:split])
    backend = argv[split + 1:]
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace", line_buffering=True)
    threading.Thread(target=_watch_stdin, args=(_detach_stdin(),), name="stop-listener", daemon=True).start()
    if host.emulated:
        return run_emulated(host.emulated, backend)
    from oc_optimize.__main__ import main as backend_main

    return backend_main(backend)


if __name__ == "__main__":
    sys.exit(main())
