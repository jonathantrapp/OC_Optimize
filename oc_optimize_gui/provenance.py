"""Data provenance classes (DESIGN.md section 4).

The GUI never upgrades a value's class. ``from_record`` maps backend labels
(``mode`` fields written by the backend) to a class; only records the backend
marked as passed validations become ``VALIDATED``.
"""

from enum import Enum


class Provenance(Enum):
    SIMULATED = ("SIM", "Simulated data", "SIMULATED DATA")
    EMULATED = ("EMU", "Emulated hardware (test-only NVOC emulator)", "EMULATED HARDWARE")
    MEASURED = ("MEAS", "Measured on the physical GPU", "")
    VALIDATED = ("VALID", "Measured and passed a backend validation", "")

    def __init__(self, badge, description, watermark):
        self.badge = badge
        self.description = description
        self.watermark = watermark

    @property
    def synthetic(self):
        return self in (Provenance.SIMULATED, Provenance.EMULATED)


def from_mode(mode):
    """Backend ``mode`` string to a provenance class. Unknown labels are
    treated as simulated, never as measured."""
    text = str(mode or "").upper()
    if text == "HARDWARE_MEASURED":
        return Provenance.MEASURED
    if text == "EMULATED":
        return Provenance.EMULATED
    return Provenance.SIMULATED


def from_record(mode, passed=False):
    base = from_mode(mode)
    if base is Provenance.MEASURED and passed is True:
        return Provenance.VALIDATED
    return base
