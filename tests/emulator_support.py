"""Helpers that wire the test-only GPU emulator into real hardware paths.

The emulator lives in ``oc_optimize/emulator`` so the GUI's simulated
session can use it too; this module keeps the tests' import names.
"""

from oc_optimize.emulator.support import (  # noqa: F401
    GPU, MEMTEST, NVOC, PREFIX, STRESSOR, Emulator, FakeEvents, gpu,
)
