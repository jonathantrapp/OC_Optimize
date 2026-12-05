import argparse
from dataclasses import asdict
from pathlib import Path
import signal
import sqlite3
import sys

from .engine import SCAN_VERSION, Scan
from .history import import_csv
from .model import Limits, ScanError, finite_number
from .report import export_report
from .store import Journal, connect
from .watchdog import exclusive_writer


def parser():
    root = argparse.ArgumentParser(description="OC Optimize for NVOC v0.3.1-alpha.1")
    root.add_argument("--db", type=Path, default=Path("experiments.sqlite3"))
    commands = root.add_subparsers(dest="command", required=True)
    scan = commands.add_parser("simulate", help="Run or resume a simulated experiment")
    scan.add_argument("--resume", metavar="ID")
    scan.add_argument("--seed", type=int)
    scan.add_argument("--joint-trials", type=int)
    scan.add_argument("--timeout-s", type=float, default=3)
    scan.add_argument("--quiet", action="store_true")
    scan.add_argument("--inject-fault", choices=("compute", "memory", "thermal", "write", "hang", "reset"),
                      help="Inject a synthetic fault for recovery testing")
    for field in asdict(Limits()):
        scan.add_argument("--" + field.replace("_", "-"), type=int)

    report = commands.add_parser("report", help="Export characterization, profiles, curve and raw telemetry")
    report.add_argument("--id")
    report.add_argument("--out", type=Path, default=Path("out"))

    historical = commands.add_parser("import-history", help="Import a historical benchmark CSV")
    historical.add_argument("csv", type=Path)

    dashboard = commands.add_parser("dashboard", help="Serve the read-only local dashboard")
    dashboard.add_argument("--host", default="127.0.0.1")
    dashboard.add_argument("--port", type=int, default=3000)

    hardware = commands.add_parser("hardware-check", help="Capture Windows NVOC settings, curves and telemetry")
    hardware.add_argument("--nvoc", type=Path, required=True)
    hardware.add_argument("--gpu", required=True, help="Exact NVIDIA GPU UUID")
    hardware.add_argument("--out", type=Path, default=Path("local/hardware-check.json"))
    hardware.add_argument("--samples", type=int, default=1)
    hardware.add_argument("--interval-s", type=float, default=1)
    hardware.add_argument("--expect-core-mhz", type=int, default=0)
    hardware.add_argument("--expect-memory-mhz", type=int, default=0)
    for name, help_text in (
        ("hardware-trial", "Run one bounded supervised Windows offset validation"),
        ("hardware-recover", "Verify stock rollback for an interrupted Windows validation"),
        ("hardware-scan", "Run a bounded supervised Windows optimization campaign"),
    ):
        supervised = commands.add_parser(name, help=help_text)
        supervised.add_argument("--nvoc", type=Path, required=True)
        supervised.add_argument("--gpu", required=True)
        supervised.add_argument("--supervised", action="store_true")
        supervised.add_argument("--out", type=Path, default=Path(f"local/{name}.json"))
        if name != "hardware-recover":
            supervised.add_argument("--stressor", type=Path, required=True)
            supervised.add_argument("--seconds", type=int, default=30)
        if name == "hardware-trial":
            supervised.add_argument("--domain", choices=("core", "memory"), default="core")
            supervised.add_argument("--offset-mhz", type=int, default=0)
        if name == "hardware-scan":
            supervised.add_argument("--joint-trials", type=int, default=2)
            supervised.add_argument("--resume", metavar="ID")
    return root


def simulate(args, journal):
    allowed = {name: getattr(args, name) for name in asdict(Limits()) if getattr(args, name) is not None}
    if not finite_number(args.timeout_s) or not .1 <= args.timeout_s <= 60:
        raise ValueError("Timeout must be between 0.1 and 60 seconds")
    if args.resume:
        if allowed or args.seed is not None or args.joint_trials is not None:
            raise ValueError("A resumed experiment uses its original limits, seed and trial budget")
        experiment = journal.experiment(args.resume)
        run_id, config = experiment["id"], experiment["config"]
        if config["scan_version"] != SCAN_VERSION:
            raise ValueError("This experiment uses a different scan version")
        if experiment["state"] == "completed":
            print(f"SIMULATED experiment {run_id} already completed")
            return
    else:
        joint_trials = 28 if args.joint_trials is None else args.joint_trials
        if not 4 <= joint_trials <= 60:
            raise ValueError("Joint trial budget must be between 4 and 60")
        config = {"seed": 3070 if args.seed is None else args.seed, "joint_trials": joint_trials,
                  "limits": asdict(Limits(**allowed)), "scan_version": SCAN_VERSION}
        run_id = journal.create(config)
    print(f"SIMULATED experiment {run_id}", flush=True)
    Scan(journal, run_id, config, timeout_s=args.timeout_s, fault=args.inject_fault,
         progress=(lambda _: None) if args.quiet else lambda line: print(line, flush=True)).run()
    print(f"SIMULATED experiment {run_id} completed")


def stop(_signum, _frame):
    raise KeyboardInterrupt


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        if args.command == "hardware-check":
            from .nvoc import hardware_check

            hardware_check(args)
            return 0
        if args.command in ("hardware-trial", "hardware-recover", "hardware-scan"):
            from .hardware import hardware_recover, hardware_scan, hardware_trial

            signal.signal(signal.SIGTERM, stop)
            action = {"hardware-trial": hardware_trial, "hardware-recover": hardware_recover,
                      "hardware-scan": hardware_scan}[args.command]
            action(args)
            return 0
        if args.command == "dashboard":
            from .dashboard import serve

            with connect(args.db):
                pass
            serve(args.db, args.host, args.port)
        elif args.command == "simulate":
            signal.signal(signal.SIGTERM, stop)
            with exclusive_writer(args.db), connect(args.db) as connection:
                simulate(args, Journal(connection))
        elif args.command == "report":
            with connect(args.db, readonly=True) as connection:
                connection.execute("BEGIN")
                export_report(Journal(connection), args.out, args.id)
            print(f"Report written to {args.out.resolve()}")
        elif args.command == "import-history":
            with connect(args.db) as connection:
                count = import_csv(connection, args.csv)
            print(f"Imported {count} historical benchmark records")
    except KeyboardInterrupt:
        print("Interrupted", file=sys.stderr)
        return 130
    except (ScanError, ValueError, OSError, sqlite3.Error) as exc:
        print(f"OC Optimize: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
