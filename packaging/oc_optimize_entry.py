"""PyInstaller entry point for the Windows bundle."""

import multiprocessing
import sys

# The CLI loads these with importlib; import them here so PyInstaller's static
# analysis bundles them.
import oc_optimize.arbiter  # noqa: F401
import oc_optimize.benchmark  # noqa: F401
import oc_optimize.campaigns  # noqa: F401
import oc_optimize.compat  # noqa: F401
import oc_optimize.diagnostics  # noqa: F401
import oc_optimize.history  # noqa: F401
import oc_optimize.hwreport  # noqa: F401
import oc_optimize.hwwatchdog  # noqa: F401
import oc_optimize.native  # noqa: F401
import oc_optimize.selftest  # noqa: F401
from oc_optimize.__main__ import HARDWARE, TOOLS, main

if __name__ == "__main__":
    # The hardware watchdog uses the spawn start method.
    multiprocessing.freeze_support()
    missing = [name for name, _ in TOOLS.values() if f"oc_optimize.{name}" not in sys.modules]
    if missing or "oc_optimize.campaigns" not in sys.modules or not HARDWARE:
        sys.exit(f"Bundle is missing modules: {missing}")
    sys.exit(main())
