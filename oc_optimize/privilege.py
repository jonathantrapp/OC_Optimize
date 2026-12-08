"""Least-privilege preflight for commands that write to a physical GPU.

Three modes:

* read-only (monitoring, reports, ``hardware-check``, ``hardware-stock-test``,
  simulation): no administrator rights needed or requested;
* emulated (the test-only NVOC emulator): never needs administrator rights;
* physical writes (integration gate, scans, trials, profile validation,
  ``hardware-recover``): NVAPI refuses every write from a standard Windows
  process with ``NVAPI_INVALID_USER_PRIVILEGE`` -- and that includes the
  watchdog's stock restore. Measured on the RTX 3070 FE with driver 617.42.

So a physical write command checks elevation before it starts any workload,
and stops with an explanation instead of running minutes of stock references
that cannot lead anywhere. OC Optimize never elevates itself.
"""
import ctypes
import os

ADMIN_REQUIRED = (
    "Administrator rights are required to change GPU settings. Windows lets only an elevated process make "
    "NVAPI writes, and that includes the safety watchdog's restore to stock, so this command will not start "
    "without them. Open PowerShell with 'Run as administrator' (or start OC Optimize that way) and run the "
    "same command again. Monitoring, reports, hardware-check, stock tests and simulation do not need "
    "administrator rights. OC Optimize never elevates itself."
)
NVAPI_PRIVILEGE = "NVAPI_INVALID_USER_PRIVILEGE"


class PrivilegeError(ValueError):
    """The process lacks the rights a physical GPU write needs."""


def is_elevated():
    """True if this process may make NVAPI writes (an elevated Windows token,
    or root elsewhere). Errors count as not elevated."""
    if os.name == "nt":
        try:
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except (AttributeError, OSError):
            return False
    geteuid = getattr(os, "geteuid", None)
    return bool(geteuid and geteuid() == 0)


def access_mode(args, writes):
    """'emulated', 'read-only' or 'physical-write' for a parsed command."""
    if getattr(args, "_prefix", ()):
        return "emulated"
    return "physical-write" if writes else "read-only"


def require_write_privilege(args, writes=True):
    """Raise PrivilegeError before a physical write command starts without
    administrator rights. Returns the access mode."""
    mode = access_mode(args, writes)
    if mode == "physical-write" and not is_elevated():
        raise PrivilegeError(ADMIN_REQUIRED)
    return mode


def explain_nvoc_failure(detail):
    """Extra sentence for an NVOC failure caused by missing privileges."""
    if NVAPI_PRIVILEGE in (detail or ""):
        return "\n" + ADMIN_REQUIRED
    return ""
