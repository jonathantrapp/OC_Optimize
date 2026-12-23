"""Read-only access to the backend hardware journal (SQLite, WAL).

The GUI opens the journal with ``mode=ro`` and never writes to it. Summary
columns are extracted inside SQLite (``json_extract``) so the trial list does
not parse every record (records carry up to thousands of samples).
"""

import json
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from ..provenance import Provenance, from_record

TRIAL_SUMMARY = """
SELECT id, gpu, state,
       json_extract(record, '$.created'), json_extract(record, '$.kind'), json_extract(record, '$.phase'),
       json_extract(record, '$.outcome'), json_extract(record, '$.mode'), json_extract(record, '$.duration_s'),
       json_extract(record, '$.note'), json_extract(record, '$.knobs'), json_extract(record, '$.fault'),
       json_extract(record, '$.campaign'), json_extract(record, '$.workloads'), json_extract(record, '$.app_version')
FROM hardware_trial ORDER BY json_extract(record, '$.created') DESC
"""


@dataclass(frozen=True)
class TrialRow:
    id: str
    gpu: str
    state: str
    created: str
    kind: str
    phase: str
    outcome: str
    mode: str
    duration_s: float | None
    note: str
    knobs: dict
    fault: str
    campaign: str
    workloads: list
    app_version: str

    @property
    def provenance(self) -> Provenance:
        # A single trial passing is not a validation: only gates and profile
        # validations promote evidence to VALIDATED.
        return from_record(self.mode, passed=False)

    def knob_text(self):
        k = self.knobs or {}
        parts = []
        if k.get("lock_point") is not None:
            parts.append(f"lock pt {k['lock_point']}")
        points = k.get("points") or {}
        if points:
            values = sorted(set(points.values()))
            parts.append(f"{len(points)} pts {'+' if values[-1] >= 0 else ''}{values[-1]}" if len(values) == 1
                         else f"{len(points)} pts {values[0]:+}…{values[-1]:+}")
        if k.get("core_mhz"):
            parts.append(f"core {k['core_mhz']:+} MHz")
        if k.get("memory_mhz"):
            parts.append(f"mem {k['memory_mhz']:+} MHz")
        return ", ".join(parts) or "stock"


def _json(text, default):
    if text is None:
        return default
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return default


class JournalReader:
    def __init__(self, path):
        self.path = Path(path)

    @contextmanager
    def _connect(self):
        if not self.path.is_file():
            raise FileNotFoundError(f"Journal not found: {self.path}")
        connection = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
        try:
            connection.execute("PRAGMA query_only = ON")
            yield connection
        finally:
            connection.close()

    def trials(self, limit=None):
        sql = TRIAL_SUMMARY + (f" LIMIT {int(limit)}" if limit else "")
        with self._connect() as c:
            rows = c.execute(sql).fetchall()
        out = []
        for r in rows:
            out.append(TrialRow(
                id=r[0], gpu=r[1], state=r[2], created=r[3] or "", kind=r[4] or "", phase=r[5] or "",
                outcome=r[6] or r[2] or "", mode=r[7] or "", duration_s=r[8], note=r[9] or "",
                knobs=_json(r[10], {}), fault=r[11] or "", campaign=r[12] or "", workloads=_json(r[13], []),
                app_version=r[14] or "",
            ))
        return out

    def trial(self, trial_id):
        with self._connect() as c:
            row = c.execute("SELECT record FROM hardware_trial WHERE id = ?", (trial_id,)).fetchone()
        return _json(row[0], {}) if row else None

    def gates(self):
        with self._connect() as c:
            rows = c.execute("SELECT gpu, created, passed, record FROM hardware_gate ORDER BY created DESC").fetchall()
        result = []
        for gpu, created, passed, record in rows:
            data = _json(record, {})
            # A gate row exists from its start; ``finished`` is written only
            # when it ends (passed or failed). Unfinished: running or killed.
            result.append({"gpu": gpu, "created": created, "passed": bool(passed), "mode": data.get("mode"),
                           "finished": bool(data.get("finished")),
                           "binding": data.get("binding") or {}, "id": data.get("id"),
                           "steps": [{k: st.get(k) for k in ("name", "ok", "error")}
                                     for st in data.get("steps") or () if isinstance(st, dict)],
                           "provenance": from_record(data.get("mode"), passed=bool(passed))})
        return result

    def results(self):
        with self._connect() as c:
            # The backend creates this table when it saves its first result.
            if not c.execute("SELECT 1 FROM sqlite_master WHERE name = 'hardware_result'").fetchone():
                return []
            rows = c.execute("SELECT id, campaign, kind, created, payload FROM hardware_result ORDER BY created DESC").fetchall()
        return [{"id": r[0], "campaign": r[1], "kind": r[2], "created": r[3], "payload": _json(r[4], {})} for r in rows]

    def events(self, limit=500):
        with self._connect() as c:
            rows = c.execute("SELECT at, trial_id, source, detail FROM hardware_event ORDER BY id DESC LIMIT ?",
                             (int(limit),)).fetchall()
        return [{"at": r[0], "trial": r[1], "source": r[2], "detail": r[3]} for r in rows]

    def campaigns(self):
        with self._connect() as c:
            rows = c.execute("SELECT id, config FROM hardware_campaign").fetchall()
        out = []
        for cid, config in rows:
            data = _json(config, {})
            cfg = data.get("config") or {}
            out.append({"id": cid, "created": data.get("created"), "kind": cfg.get("kind"), "mode": cfg.get("mode"),
                        "gpu": cfg.get("gpu"), "driver": cfg.get("driver_version"), "config": cfg})
        return sorted(out, key=lambda c: c.get("created") or "", reverse=True)

    def finished_probes(self, campaign):
        """Trials of a campaign that a resume replays instead of running again."""
        with self._connect() as c:
            return c.execute("SELECT COUNT(*) FROM hardware_trial WHERE json_extract(record, '$.campaign') = ? "
                             "AND json_extract(record, '$.phase') IN ('vf-screen', 'vf-confirm') "
                             "AND state IN ('completed', 'rejected', 'inconclusive')", (campaign,)).fetchone()[0]

    def pending(self):
        with self._connect() as c:
            return [r[0] for r in c.execute("SELECT id FROM hardware_trial WHERE state = 'pending'").fetchall()]


def resumable_scan(campaigns, results, gate, gpu):
    """The newest V/F campaign on this GPU, if it never produced a result and
    the backend would still accept it: the current gate has passed with the
    exact binding (driver, binaries, app version, limits) it was started under."""
    if not gate or not gate.get("passed"):
        return None
    mine = [c for c in campaigns if c.get("kind") == "vf" and (c.get("gpu") or "").casefold() == gpu.casefold()]
    if not mine:
        return None
    newest = max(mine, key=lambda c: c.get("created") or "")
    if any(r.get("campaign") == newest["id"] and r.get("kind") == "vf" for r in results):
        return None
    return newest if newest["config"].get("binding") == gate.get("binding") else None
