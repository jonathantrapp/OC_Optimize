"""Historical records are segregated from both simulation and scan decisions."""

import csv
from hashlib import sha256

from .model import finite_number
from .store import encode

FIELDS = (
    "date", "benchmark", "api", "driver", "configuration", "score", "board_w",
    "core_c", "hotspot_c", "provenance", "notes",
)
SOURCES = {"historical-reported", "hardware-measured"}


def import_csv(connection, path):
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if len(reader.fieldnames or []) != len(FIELDS) or set(reader.fieldnames) != set(FIELDS):
            raise ValueError(f"Expected CSV fields {', '.join(FIELDS)}")
        records = []
        for row in reader:
            try:
                if None in row or any(row[key] is None for key in FIELDS):
                    raise ValueError("wrong number of columns")
                row = {key: value.strip() for key, value in row.items()}
                if row["provenance"] not in SOURCES or not row["benchmark"] or not row["configuration"]:
                    raise ValueError("provenance, benchmark and configuration are required")
                for key in ("score", "board_w", "core_c", "hotspot_c"):
                    row[key] = float(row[key]) if row[key] else None
                    if row[key] is not None and (not finite_number(row[key]) or row[key] <= 0):
                        raise ValueError(f"{key} must be positive and finite")
                if row["score"] is None:
                    raise ValueError("missing score")
                content = encode(row)
                records.append((sha256(content.encode()).hexdigest(), content))
            except ValueError as exc:
                raise ValueError(f"CSV line {reader.line_num}: {exc}") from exc
    with connection:
        previous = connection.total_changes
        connection.executemany(
            "INSERT INTO historical (fingerprint, payload) VALUES (?,?) ON CONFLICT(fingerprint) DO NOTHING",
            records,
        )
        return connection.total_changes - previous
