"""SQLite journal. A pending trial is committed before any backend mutation."""

from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
import uuid

SCHEMA = """
CREATE TABLE IF NOT EXISTS experiment (
    id TEXT PRIMARY KEY,
    mode TEXT NOT NULL CHECK (mode = 'SIMULATED'),
    config TEXT NOT NULL,
    state TEXT NOT NULL,
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    detail TEXT
);
CREATE TABLE IF NOT EXISTS trial (
    id INTEGER PRIMARY KEY,
    experiment_id TEXT NOT NULL REFERENCES experiment(id),
    phase TEXT NOT NULL,
    voltage_mv INTEGER NOT NULL,
    core_mhz INTEGER NOT NULL,
    memory_mhz INTEGER NOT NULL,
    state TEXT NOT NULL,
    reason TEXT,
    metrics TEXT,
    restore_to TEXT NOT NULL,
    started TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    finished TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS pending_trial ON trial(experiment_id) WHERE state = 'pending';
CREATE INDEX IF NOT EXISTS trials_by_experiment ON trial(experiment_id, id);
CREATE TABLE IF NOT EXISTS sample (
    trial_id INTEGER NOT NULL REFERENCES trial(id),
    seq INTEGER NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY (trial_id, seq)
);
CREATE TABLE IF NOT EXISTS historical (
    id INTEGER PRIMARY KEY,
    fingerprint TEXT UNIQUE NOT NULL,
    payload TEXT NOT NULL,
    imported TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
PRAGMA user_version = 1;
"""


def encode(value):
    return json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"))


@contextmanager
def connect(path, readonly=False):
    if readonly:
        connection = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
    else:
        connection = sqlite3.connect(path)
    try:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version != 1:
            if readonly or version != 0:
                raise ValueError(f"Unsupported database schema version {version}")
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript("BEGIN IMMEDIATE;" + SCHEMA + "COMMIT;")
        if not readonly:
            connection.execute("PRAGMA synchronous = FULL")
        yield connection
    finally:
        connection.close()


class Journal:
    def __init__(self, connection):
        self.db = connection

    def create(self, config):
        run_id = uuid.uuid4().hex
        with self.db:
            self.db.execute(
                "INSERT INTO experiment (id,mode,config,state) VALUES (?, 'SIMULATED', ?, 'running')",
                (run_id, encode(config)),
            )
        return run_id

    def experiment(self, run_id=None):
        if run_id:
            row = self.db.execute("SELECT * FROM experiment WHERE id=?", (run_id,)).fetchone()
        else:
            row = self.db.execute("SELECT * FROM experiment ORDER BY rowid DESC LIMIT 1").fetchone()
        if row:
            return {**dict(row), "config": json.loads(row["config"])}
        if run_id:
            raise ValueError(f"Experiment {run_id} does not exist")
        return None

    def state(self, run_id, state, detail=None):
        with self.db:
            self.db.execute(
                "UPDATE experiment SET state=?, detail=?, updated=CURRENT_TIMESTAMP WHERE id=?",
                (state, detail, run_id),
            )

    def begin(self, run_id, phase, setting, restore_to):
        with self.db:
            return self.db.execute(
                """INSERT INTO trial (experiment_id, phase, voltage_mv, core_mhz, memory_mhz, state, restore_to)
                   VALUES (?,?,?,?,?,'pending',?)""",
                (run_id, phase, *setting, encode(restore_to)),
            ).lastrowid

    def recover(self, trial_id, reason):
        self.finish(trial_id, "aborted", reason, None)

    def finish(self, trial_id, state, reason, metrics):
        with self.db:
            updated = self.db.execute(
                """UPDATE trial SET state=?, reason=?, metrics=?, finished=CURRENT_TIMESTAMP
                   WHERE id=? AND state='pending'""",
                (state, reason, encode(metrics) if metrics else None, trial_id),
            )
            if updated.rowcount != 1:
                raise ValueError(f"Trial {trial_id} has no pending transaction")

    def sample(self, trial_id, sequence, payload):
        with self.db:
            self.db.execute(
                "INSERT INTO sample (trial_id, seq, payload) VALUES (?,?,?)",
                (trial_id, sequence, encode(payload)),
            )

    def trials(self, run_id):
        return [
            {**dict(row), "metrics": json.loads(row["metrics"]) if row["metrics"] else None}
            for row in self.db.execute(
                "SELECT * FROM trial WHERE experiment_id=? ORDER BY id", (run_id,)
            )
        ]

    def samples(self, trial_id):
        return [
            json.loads(row["payload"])
            for row in self.db.execute("SELECT payload FROM sample WHERE trial_id=? ORDER BY seq", (trial_id,))
        ]

    def historical(self):
        return [
            {**json.loads(row["payload"]), "imported": row["imported"]}
            for row in self.db.execute("SELECT payload, imported FROM historical ORDER BY id")
        ]

    def hardware_trials(self, limit=30):
        if not self.db.execute(
            "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='hardware_trial'"
        ).fetchone():
            return []
        trials = []
        for entry in self.db.execute("SELECT record FROM hardware_trial ORDER BY rowid DESC LIMIT ?", (limit,)):
            row = json.loads(entry["record"])
            samples = row["candidate_samples"] or row["stock_samples"]
            trials.append({
                "id": row["id"],
                "mode": row["mode"],
                "offsets_mhz": row["offsets_mhz"],
                "at": row["created"],
                "phase": row.get("phase"),
                "state": row["state"],
                "peak_core_c": max((s["core_c"] for s in samples if s["core_c"] is not None), default=None),
                "peak_hotspot_c": max((s["hotspot_c"] for s in samples if s["hotspot_c"] is not None), default=None),
                "sample_count": len(samples),
                "fault": row.get("rollback_fault") or row.get("fault"),
            })
        return trials
