"""Plain-language explanation of a safety check (integration gate) that did not pass.

The guided flow used to say only "Failed". A user who cannot see why the check
stopped has no way forward, so this turns the failing step's recorded reason into
one sentence of what happened and one of what to try. It only explains; it never
changes a limit or unlocks anything.
"""
import re

_PREFIX = re.compile(r"^Gate trial ended [a-z_]+:\s*")
MAX_REASON = 160

INTERRUPTED = "Stopped before it finished, so nothing was unlocked. Run the safety check again."

# (keywords, advice). First match wins, so the more specific entries come first.
_ADVICE = (
    (("not p0",),
     "Open NVIDIA Profile Inspector, set “CUDA - Force P2 State” to Off in the global profile, click Apply, then "
     "run it again. You can set it back afterwards."),
    (("start threshold",),
     "The card was already too warm to start. Let it cool down at idle for a few minutes, then run it again."),
    (("hotspot reached", "core reached"),
     "The card got too hot at stock settings, before any tuning. Improve cooling and run it again: set the "
     "fans to 100 % (for example in MSI Afterburner), improve case airflow, and let the card cool down first."),
    (("power limit", "board power"),
     "The power limit was changed or exceeded. Set any power-limit change in other tuning tools (such as "
     "MSI Afterburner) back to default, then run it again."),
    (("invalid telemetry",),
     "A sensor reading was missing or implausible. Close other monitoring or tuning tools, then run it again."),
    (("display-driver reset", "driver reset"),
     "The display driver reset during the check. Make sure no other tool is changing clocks, then run it "
     "again. If it happens again, report it with your diagnostics."),
)
DEFAULT_ADVICE = "Run it again. If it fails the same way, the full record is on the History page."


def failed_step(gate):
    for step in (gate or {}).get("steps") or ():
        if not step.get("ok"):
            return step
    return None


def gate_failure_note(gate, interrupted=False):
    """One or two sentences for a gate that did not pass."""
    if interrupted:
        return INTERRUPTED
    step = failed_step(gate)
    if step is None:
        return "Failed. " + DEFAULT_ADVICE
    reason = _PREFIX.sub("", str(step.get("error") or "")).strip().rstrip(".")
    if len(reason) > MAX_REASON:
        reason = reason[:MAX_REASON - 1].rstrip() + "…"
    lowered = reason.casefold()
    advice = next((text for keys, text in _ADVICE if any(k in lowered for k in keys)), DEFAULT_ADVICE)
    where = f"Failed at “{step.get('name')}”" if step.get("name") else "Failed"
    return f"{where}: {reason}. {advice}" if reason else f"{where}. {advice}"
