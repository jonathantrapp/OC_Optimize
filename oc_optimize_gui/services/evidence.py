"""Stability evidence per configuration, from journal holds.

A *hold* is a backend trial that keeps a configuration applied while the
operator runs an external load (a game or benchmark). The journal records the
configuration name in the note ("benchmark hold: <name>") and the outcome.
This module turns those records into a per-configuration verdict the pages
share, so a configuration that crashed the driver is never presented as a
plain result.

Holds do not record which external load ran (the backend's workload list is
``idle@<seconds>``). Comparisons across holds are therefore only meaningful
for holds the operator labels with the same workload; see ``WorkloadLabels``.
"""

import json
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

HOLD_PREFIXES = ("benchmark hold", "game hold")
HOLD_PHASES = ("benchmark-hold", "game-hold")

# What a hold outcome says about the configuration.
PASS, CRASH, ENVELOPE, INCONCLUSIVE = "pass", "crash", "envelope", "inconclusive"
_CRASH_TEXT = re.compile(r"driver reset|display-driver|\bTDR\b|LiveKernelEvent|nvlddmkm", re.IGNORECASE)
_ENVELOPE_TEXT = re.compile(r"exceeded the .* envelope|envelope", re.IGNORECASE)

VERDICT_TEXT = {
    "unstable": "Unstable",
    "stable": "Passed",
    "envelope": "Hit envelope",
    "inconclusive": "Inconclusive",
    "untested": "No holds",
}


def classify_hold(outcome, fault=""):
    """One hold's meaning. A driver reset is instability whichever way the
    backend surfaced it (``driver_reset`` or a control failure whose fault
    names a TDR). An envelope stop is the safety limit working, not a crash.
    Tool and readback failures say nothing either way."""
    fault = fault or ""
    if outcome == "passed":
        return PASS
    if outcome in ("driver_reset", "unstable") or _CRASH_TEXT.search(fault):
        return CRASH
    if outcome == "limit" or _ENVELOPE_TEXT.search(fault):
        return ENVELOPE
    return INCONCLUSIVE


def hold_config(trial):
    """Configuration name of a hold trial, or None if it is not a hold."""
    note = trial.note or ""
    if note.startswith(HOLD_PREFIXES) and ":" in note:
        return note.split(":", 1)[1].strip() or None
    if trial.phase in HOLD_PHASES:
        return trial.knob_text() or "stock"
    return None


@dataclass
class Hold:
    trial_id: str
    created: str
    outcome: str
    meaning: str
    duration_s: float | None
    fault: str


@dataclass
class ConfigEvidence:
    name: str
    holds: list = field(default_factory=list)

    @property
    def counts(self):
        return Counter(h.meaning for h in self.holds)

    @property
    def verdict(self):
        c = self.counts
        if c[CRASH]:
            return "unstable"
        if c[PASS]:
            return "stable"
        if c[ENVELOPE]:
            return "envelope"
        if self.holds:
            return "inconclusive"
        return "untested"

    @property
    def kind(self):
        """Status kind for colour and glyph (theme / StatusChip vocabulary).
        Green only when every hold passed: a mix of passes and stops is
        evidence worth reading, not a clean result."""
        if self.verdict == "stable" and self.counts[PASS] < len(self.holds):
            return "warn"
        return {"unstable": "fail", "stable": "pass", "envelope": "warn", "inconclusive": "warn"}.get(self.verdict,
                                                                                                       "none")

    def summary(self):
        c, n = self.counts, len(self.holds)
        if not n:
            return "No holds recorded"
        if c[CRASH]:
            first = next(h for h in sorted(self.holds, key=lambda h: h.created) if h.meaning == CRASH)
            return (f"Unstable: driver reset in {c[CRASH]} of {n} hold{'s' if n > 1 else ''}"
                    f" (first {first.created[:16].replace('T', ' ')})")
        parts = [f"{c[PASS]} of {n} passed"]
        if c[ENVELOPE]:
            parts.append(f"{c[ENVELOPE]} stopped at the power/thermal envelope")
        if c[INCONCLUSIVE]:
            parts.append(f"{c[INCONCLUSIVE]} inconclusive (tool or readback failure)")
        return ", ".join(parts)

    def short(self):
        c, n = self.counts, len(self.holds)
        if not n:
            return "—"
        if c[CRASH]:
            return f"Driver reset in {c[CRASH]} of {n} hold{'s' if n > 1 else ''}"
        text = f"{c[PASS]} of {n} hold{'s' if n > 1 else ''} passed"
        if c[ENVELOPE]:
            text += f", {c[ENVELOPE]} hit envelope"
        if c[INCONCLUSIVE]:
            text += f", {c[INCONCLUSIVE]} inconclusive"
        return text


def collect(readers):
    """name -> ConfigEvidence across every readable journal."""
    out = {}
    seen = set()
    for reader in readers:
        if reader is None:
            continue
        try:
            trials = reader.trials()
        except Exception:  # an unreadable journal contributes nothing; the History page reports it
            continue
        for t in trials:
            name = hold_config(t)
            if name is None or t.id in seen:
                continue
            seen.add(t.id)
            out.setdefault(name, ConfigEvidence(name)).holds.append(
                Hold(t.id, t.created, t.outcome, classify_hold(t.outcome, t.fault), t.duration_s, t.fault or ""))
    return out


class WorkloadLabels:
    """Operator-assigned workload names for holds (trial id -> label), kept in
    the GUI data folder. The journal is never modified."""

    def __init__(self, path):
        self.path = Path(path)
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.labels = {str(k): str(v) for k, v in data.items() if str(v).strip()} if isinstance(data, dict) else {}
        except (OSError, ValueError):
            self.labels = {}

    def get(self, trial_id):
        return self.labels.get(trial_id)

    def set(self, trial_ids, label):
        label = (label or "").strip()
        for trial_id in trial_ids:
            if label:
                self.labels[trial_id] = label
            else:
                self.labels.pop(trial_id, None)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.labels, indent=2, sort_keys=True), encoding="utf-8")
        tmp.replace(self.path)
