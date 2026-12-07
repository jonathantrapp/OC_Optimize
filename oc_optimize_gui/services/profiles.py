"""Profile files: discovery, backend schema check, comparison data.

Profiles are data files written by the backend (``profiles.write_profile``).
The GUI reads them and runs the backend's own ``check_profile``; it never
applies a profile to a GPU (there is no persistent-apply command by design).
Curve drafts edited in the GUI are exported as ``DRAFT`` files that the
backend refuses to validate, because they carry no evidence.
"""

import csv
import json
import statistics
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from oc_optimize.profiles import check_profile

from ..provenance import Provenance, from_record


@dataclass
class ProfileEntry:
    path: Path
    data: dict
    problems: str = ""
    nvoc_csv: Path | None = None
    extra: dict = field(default_factory=dict)

    @property
    def name(self):
        return self.data.get("name") or self.path.stem

    @property
    def valid(self):
        return not self.problems

    @property
    def tier(self):
        return self.data.get("tier", "—")

    @property
    def last_validation(self):
        history = self.data.get("validation") or []
        return history[-1] if history and isinstance(history[-1], dict) else None

    @property
    def provenance(self):
        last = self.last_validation or {}
        return from_record(self.data.get("mode"), passed=last.get("outcome") == "passed")

    @property
    def points(self):
        rows = [r for r in self.data.get("points") or [] if isinstance(r, dict)]
        return sorted(((float(r["voltage_mv"]), float(r["target_mhz"])) for r in rows
                       if "voltage_mv" in r and "target_mhz" in r))

    @property
    def stock_points(self):
        rows = [r for r in self.data.get("points") or [] if isinstance(r, dict)]
        return sorted(((float(r["voltage_mv"]), float(r["default_mhz"])) for r in rows
                       if "voltage_mv" in r and "default_mhz" in r))

    def marks(self):
        out = {}
        for r in self.data.get("points") or []:
            source = str(r.get("source", ""))
            if source.startswith("measured"):
                out[float(r["voltage_mv"])] = "measured"
            elif source.startswith("interpolated"):
                out[float(r["voltage_mv"])] = "interpolated"
        return out

    def summary(self):
        last = self.last_validation
        return {
            "name": self.name, "tier": self.tier, "mode": self.data.get("mode"),
            "cap": f"{self.data.get('cap_mhz', '—')} MHz @ {self.data.get('cap_mv', '—')} mV",
            "margin": self.data.get("margin_mhz"), "memory": self.data.get("memory_offset_mhz"),
            "gpu": self.data.get("uuid"), "created": self.data.get("created"),
            "validation": f"{last.get('outcome')} ({last.get('at', '')[:10]})" if last else "never validated",
        }


def load_profile(path):
    path = Path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return ProfileEntry(path, {}, f"unreadable: {exc}")
    if not isinstance(data, dict) or "points" not in data:
        return None  # not a profile (for example an Afterburner deltas file)
    problems = ""
    try:
        check_profile(data)
    except Exception as exc:  # ScanError carries the exact backend reason
        problems = str(exc)
    csv_path = path.with_name(path.stem + ".nvoc.csv")
    return ProfileEntry(path, data, problems, csv_path if csv_path.is_file() else None)


def discover(folders):
    entries = []
    for folder in folders:
        folder = Path(folder)
        if not folder.is_dir():
            continue
        for path in sorted(folder.glob("*.json")):
            if path.name.endswith((".deltas.json",)):
                continue
            entry = load_profile(path)
            if entry is not None:
                entries.append(entry)
    return entries


def fits_curve(entry, stock, tolerance_mhz=30):
    """Whether a profile was made on a GPU with this stock V/F table, so it
    can be drawn against this curve. Every voltage bin the profile recorded
    must exist here, and the median stock-frequency difference must be within
    ``tolerance_mhz``: stock frequencies move with temperature (up to ~75 MHz
    on low bins in a hot capture), while another board differs by hundreds."""
    own = entry.stock_points
    if not own or not stock:
        return False
    here = {round(mv, 1): mhz for mv, mhz in stock}
    if any(round(mv, 1) not in here for mv, _ in own):
        return False
    return statistics.median(abs(here[round(mv, 1)] - mhz) for mv, mhz in own) <= tolerance_mhz


def export_draft(points, stock, out_dir, name, uuid, step_mhz=15):
    """Write a curve draft (JSON + NVOC CSV). ``mode: DRAFT`` makes the
    backend refuse it for validation: a hand-edited curve has no evidence."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stock_map = dict(stock)
    rows = []
    for index, (mv, mhz) in enumerate(sorted(points)):
        default = stock_map.get(mv, mhz)
        rows.append({"index": index, "voltage_mv": mv, "default_mhz": default, "target_mhz": mhz,
                     "offset_mhz": int(round(mhz - default)), "source": "draft (hand-edited, untested)"})
    data = {"name": name, "tier": "draft", "mode": "DRAFT", "uuid": uuid, "created": datetime.now(UTC).isoformat(),
            "applicable_at_startup": False, "points": rows, "validation": [],
            "note": "Hand-edited in the OC Optimize GUI. No evidence: not a tested profile."}
    json_path = out_dir / f"{name}.draft.json"
    json_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    with (out_dir / f"{name}.draft.nvoc.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["voltage", "frequency", "delta", "default_frequency"])
        for r in rows:
            writer.writerow([round(r["voltage_mv"] * 1000), round(r["target_mhz"] * 1000), r["offset_mhz"] * 1000,
                             round(r["default_mhz"] * 1000)])
    return json_path


__all__ = ["ProfileEntry", "Provenance", "discover", "export_draft", "load_profile"]
