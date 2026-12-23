"""PyInstaller entry point for the desktop app.

Built twice from this one script into the same folder:

* ``OC Optimize.exe``        windowed: the GUI.
* ``oc-optimize-host.exe``   console: the job host the GUI starts (hidden console)
                             for every backend command, and the emulator's tools.

Neither performs hardware writes itself; the host runs the unmodified backend.
"""

import multiprocessing
import runpy
import sys


def _bundled_modules():
    """Never called. The backend loads these with importlib; naming them here
    lets PyInstaller's static analysis bundle them without importing them at
    start-up (the emulator's tools start through this executable many times
    per job, so start-up time matters)."""
    import oc_optimize.arbiter  # noqa: F401
    import oc_optimize.benchmark  # noqa: F401
    import oc_optimize.campaigns  # noqa: F401
    import oc_optimize.compat  # noqa: F401
    import oc_optimize.diagnostics  # noqa: F401
    import oc_optimize.emulator.support  # noqa: F401
    import oc_optimize.history  # noqa: F401
    import oc_optimize.hwreport  # noqa: F401
    import oc_optimize.hwwatchdog  # noqa: F401
    import oc_optimize.native  # noqa: F401
    import oc_optimize.selftest  # noqa: F401
    import oc_optimize_gui.__main__  # noqa: F401
    import oc_optimize_gui.jobhost  # noqa: F401


def emulator_tool(argv):
    """``--emulator-tool SCRIPT ARGS``: run one of the emulator's fake tools
    (fake_nvoc.py, fake_stressor.py, fake_memtest.py) as ``__main__``. Only
    reachable for scripts inside the bundled emulator folder."""
    from pathlib import Path

    # The bundled emulator folder, without importing the emulator package.
    here = (Path(sys._MEIPASS) / "oc_optimize" / "emulator").resolve()
    script = Path(argv[0]).resolve()
    if script.parent != here or not script.name.startswith("fake_"):
        sys.exit(f"--emulator-tool only runs the bundled emulator scripts, not {script}")
    sys.argv = [str(script), *argv[1:]]
    sys.path.insert(0, str(here))  # the tools import gpu.py from their folder
    runpy.run_path(str(script), run_name="__main__")
    return 0


if __name__ == "__main__":
    # The backend's watchdog process uses the spawn start method.
    multiprocessing.freeze_support()
    if len(sys.argv) > 2 and sys.argv[1] == "--emulator-tool":
        sys.exit(emulator_tool(sys.argv[2:]))
    from oc_optimize_gui.__main__ import main

    sys.exit(main())
