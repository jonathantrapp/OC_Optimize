"""PyInstaller entry point for the Windows bundle."""

import multiprocessing
import sys

from oc_optimize.__main__ import main

if __name__ == "__main__":
    # The simulator watchdog uses the spawn start method.
    multiprocessing.freeze_support()
    sys.exit(main())
