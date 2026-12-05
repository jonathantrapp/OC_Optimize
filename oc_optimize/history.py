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
    return insert(connection, records)


def insert(connection, records):
    with connection:
        previous = connection.total_changes
        connection.executemany(
            "INSERT INTO historical (fingerprint, payload) VALUES (?,?) ON CONFLICT(fingerprint) DO NOTHING",
            records,
        )
        return connection.total_changes - previous


MAX_XML_BYTES = 5 * 1024 * 1024


def scores_from_3dmark(text):
    """Numeric leaf elements whose tag mentions a score, from a 3DMark XML
    result export. The export schema is not published, so nothing is assumed
    beyond "an element whose tag contains 'score' and holds a number"."""
    import xml.etree.ElementTree as ElementTree

    if "<!DOCTYPE" in text or "<!ENTITY" in text:
        raise ValueError("XML with a DOCTYPE or entities is not accepted")
    root = ElementTree.fromstring(text)
    found = {}
    for node in root.iter():
        tag = node.tag.rsplit("}", 1)[-1]
        if "score" in tag.casefold() and len(node) == 0 and node.text:
            try:
                value = float(node.text.strip())
            except ValueError:
                continue
            if finite_number(value) and value > 0:
                found.setdefault(tag, value)
    return found


def import_3dmark(connection, path, benchmark, configuration, score_tag=None, driver=""):
    data = path.read_bytes()
    if len(data) > MAX_XML_BYTES:
        raise ValueError("3DMark export is larger than 5 MB")
    scores = scores_from_3dmark(data.decode("utf-8-sig"))
    if not scores:
        raise ValueError("No numeric score elements found in the 3DMark export")
    if score_tag is None:
        overall = [tag for tag in scores if "graphics" not in tag.casefold() and "cpu" not in tag.casefold()]
        if len(scores) == 1:
            score_tag = next(iter(scores))
        elif len(overall) == 1:
            score_tag = overall[0]
        else:
            raise ValueError("Several scores found; choose one with --score-tag: " + ", ".join(sorted(scores)))
    if score_tag not in scores:
        raise ValueError(f"--score-tag {score_tag} not found; available: {', '.join(sorted(scores))}")
    from datetime import UTC, datetime

    row = {
        "date": datetime.fromtimestamp(path.stat().st_mtime, UTC).date().isoformat(), "benchmark": benchmark,
        "api": "", "driver": driver, "configuration": configuration, "score": scores[score_tag],
        "board_w": None, "core_c": None, "hotspot_c": None, "provenance": "hardware-measured",
        "notes": f"3DMark XML import; tag {score_tag}; file sha256 {sha256(data).hexdigest()}",
    }
    content = encode(row)
    return insert(connection, [(sha256(content.encode()).hexdigest(), content)]), row


def import_3dmark_command(args):
    from .store import connect

    with connect(args.db) as connection:
        count, row = import_3dmark(connection, args.xml, args.benchmark, args.configuration, args.score_tag,
                                   args.driver)
    print(f"Imported {count} {row['benchmark']} result ({row['score']:g}, {row['notes'].split(';')[1].strip()}) "
          f"for configuration {row['configuration']!r}")
