import argparse
from importlib import import_module
import signal
import sqlite3
import sys
from dataclasses import asdict
from pathlib import Path

from . import __version__
from .engine import SCAN_VERSION, Scan
from .history import import_csv
from .model import Limits, ScanError, finite_number
from .report import export_report
from .store import Journal, connect
from .hardware import EXPECTED_DRIVER
from .profiles import DEFAULT_MARGIN_MHZ
from .safety import FACTORY_BOARD_W, MAX_VOLTAGE_MV
from .watchdog import exclusive_writer
from .workloads import WORKLOADS


def parser():
    root = argparse.ArgumentParser(description="OC Optimize for NVOC v0.3.1-alpha.1")
    root.add_argument("--version", action="version", version=f"OC Optimize {__version__}")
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

    doctor = commands.add_parser("doctor", help="Check the installation and native bundle (read-only)")
    doctor.add_argument("--json", type=Path)

    selftest = commands.add_parser("self-test", help="GPU-free test of the watchdog process and emergency stop")
    selftest.add_argument("--json", type=Path)

    diag = commands.add_parser("diagnostic-export",
                               help="Sanitized read-only diagnostics of one GPU for validation reports")
    diag.add_argument("--nvoc", type=Path, help="Defaults to the installed bundle")
    diag.add_argument("--gpu", required=True, help="Exact NVIDIA GPU UUID (not included in the export)")
    diag.add_argument("--driver", help="Driver version to classify against (default: the measured one)")
    diag.add_argument("--samples", type=int, default=10, help="Idle telemetry samples, 0.5 s apart")
    diag.add_argument("--out", type=Path, default=Path("oc-optimize-diagnostics.json"))

    compat = commands.add_parser("compat-report",
                                 help="Capability assessment of diagnostic exports (read-only; never enables writes)")
    compat.add_argument("exports", nargs="+", type=Path, help="diagnostic-export JSON files")
    compat.add_argument("--json", type=Path, help="Also write the assessment as JSON")

    estimate = commands.add_parser("estimate", help="Estimate hardware campaign trials and runtime")
    estimate.add_argument("--voltage-points", type=int, default=8)
    estimate.add_argument("--offset-min-mhz", type=int, default=-150)
    estimate.add_argument("--offset-max-mhz", type=int, default=150)
    estimate.add_argument("--screen-seconds", type=int, default=30)
    estimate.add_argument("--confirm-seconds", type=int, default=120)
    estimate.add_argument("--memory-max-mhz", type=int, default=0)
    estimate.add_argument("--soak-minutes", type=int, default=20)

    bench = commands.add_parser("benchmark", help="Compare search algorithms on synthetic silicon")
    bench.add_argument("--out", type=Path, default=Path("out/benchmark"))
    bench.add_argument("--seeds", type=int, default=6)
    bench.add_argument("--budget", type=int, default=30)
    bench.add_argument("--quick", action="store_true", help="Small configuration for CI smoke tests")

    report_hw = commands.add_parser("hardware-report", help="Export hardware characterization reports")
    report_hw.add_argument("--out", type=Path, default=Path("out/hardware"))

    marks = commands.add_parser("import-3dmark", help="Import a 3DMark result export (XML) as hardware evidence")
    marks.add_argument("xml", type=Path)
    marks.add_argument("--configuration", required=True, help="Profile or settings label for this run")
    marks.add_argument("--benchmark", default="Steel Nomad")
    marks.add_argument("--score-tag", help="XML element holding the score, when the export has several scores")
    marks.add_argument("--driver", default="")

    hardware = commands.add_parser("hardware-check", help="Capture Windows NVOC settings, curves and telemetry")
    hardware.add_argument("--nvoc", type=Path)
    hardware.add_argument("--gpu", required=True, help="Exact NVIDIA GPU UUID")
    hardware.add_argument("--out", type=Path, default=Path("local/hardware-check.json"))
    hardware.add_argument("--samples", type=int, default=1)
    hardware.add_argument("--interval-s", type=float, default=1)
    hardware.add_argument("--expect-core-mhz", type=int, default=0)
    hardware.add_argument("--expect-memory-mhz", type=int, default=0)

    units = commands.add_parser("hardware-memory-units",
                                help="Read-only: map an Afterburner memory offset to the NVAPI P0 delta")
    units.add_argument("--nvoc", type=Path)
    units.add_argument("--stressor", type=Path)
    units.add_argument("--gpu", required=True)
    units.add_argument("--afterburner-offset", type=int, required=True)

    for name, help_text in (
        ("hardware-stock-test", "Run bounded stock workload references with read-only GPU control"),
        ("hardware-integration-test", "Supervised integration test that unlocks experimental writes"),
        ("hardware-vf-scan", "Per-voltage-point V/F characterization (supervised)"),
        ("hardware-vram-scan", "Adaptive VRAM characterization within authorized bounds (supervised)"),
        ("hardware-validate-profile", "Validate a whole-curve profile for daily-use candidacy (supervised)"),
        ("hardware-trial", "One bounded P0 offset trial (supervised)"),
        ("hardware-recover", "Verify stock rollback for an interrupted trial"),
    ):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("--nvoc", type=Path, help="Defaults to the installed bundle")
        command.add_argument("--stressor", type=Path, help="Defaults to the installed bundle")
        command.add_argument("--gpu", required=True, help="Exact NVIDIA GPU UUID")
        if name != "hardware-stock-test":
            command.add_argument("--supervised", action="store_true", help="Confirm you are physically supervising")
        command.add_argument("--driver", default=EXPECTED_DRIVER, help="Required NVIDIA driver version")
        command.add_argument("--out", type=Path, default=Path(f"local/{name}.json"))
        command.add_argument("--board-w", type=int, default=FACTORY_BOARD_W, help="Stop above this board draw (<= 220)")
        command.add_argument("--core-c", type=int, default=78)
        command.add_argument("--hotspot-c", type=int, default=93)
        command.add_argument("--max-voltage-mv", type=int, default=MAX_VOLTAGE_MV,
                             help="Telemetry ceiling; also caps voltage locks (<= 1100)")
        if name in ("hardware-vf-scan", "hardware-vram-scan"):
            command.add_argument("--resume", metavar="CAMPAIGN")
            command.add_argument("--max-trials", type=int, default=200 if name == "hardware-vf-scan" else 40)
            command.add_argument("--margin-mhz", type=int, default=DEFAULT_MARGIN_MHZ if name == "hardware-vf-scan" else 50,
                                 help="Safety margin below the highest offset that passed (default: %(default)s)")
        if name == "hardware-vf-scan":
            command.add_argument("--min-mv", type=float, default=700)
            command.add_argument("--max-mv", dest="max_mv_scan", type=float,
                                 help="Highest bin to lock (default: measured stock loaded peak)")
            command.add_argument("--voltage-points", type=int, default=8)
            command.add_argument("--voltages", type=float, nargs="+", help="Explicit voltages; nearest driver bins")
            command.add_argument("--offset-min-mhz", type=int, default=-150)
            command.add_argument("--offset-max-mhz", type=int, default=150)
            command.add_argument("--screen-seconds", type=int, default=30)
            command.add_argument("--confirm-seconds", type=int, default=120)
        if name == "hardware-vram-scan":
            command.add_argument("--memory-max-mhz", type=int, required=True,
                                 help="Explicit authorization, NVAPI P0 MHz (see docs for units)")
            command.add_argument("--memory-min-mhz", type=int, default=0)
            command.add_argument("--memory-step-mhz", type=int, default=50)
            command.add_argument("--screen-seconds", type=int, default=60)
            command.add_argument("--soak-minutes", type=int, default=20)
            command.add_argument("--regression-pct", type=float, default=1.5)
        if name in ("hardware-vram-scan", "hardware-trial", "hardware-stock-test"):
            command.add_argument("--memtest-vulkan", type=Path,
                                 help="Operator-supplied memtest_vulkan executable: VRAM bandwidth and pattern checks")
        if name == "hardware-validate-profile":
            command.add_argument("--profile", type=Path, required=True)
            command.add_argument("--seconds", type=int, default=180)
            command.add_argument("--soak-minutes", type=int, default=20)
        if name == "hardware-trial":
            command.add_argument("--domain", choices=("core", "memory"), default="core")
            command.add_argument("--offset-mhz", type=int, default=0)
            command.add_argument("--seconds", type=int, default=30)
            command.add_argument("--workloads", nargs="+", default=["cuda"], choices=sorted(WORKLOADS))
        if name == "hardware-stock-test":
            command.add_argument("--seconds", type=int, default=20)
            command.add_argument("--workloads", nargs="+", default=["cuda", "vram", "vulkan", "mixed"],
                                 choices=sorted(WORKLOADS))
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


HARDWARE = {
    "hardware-stock-test": "stock_test",
    "hardware-integration-test": "integration_test", "hardware-vf-scan": "vf_scan",
    "hardware-vram-scan": "vram_scan", "hardware-validate-profile": "validate", "hardware-trial": "single_trial",
    "hardware-recover": "recover_command", "hardware-memory-units": "memory_units",
}
TOOLS = {
    "doctor": ("native", "doctor"), "estimate": ("campaigns", "estimate_command"),
    "benchmark": ("benchmark", "command"), "hardware-report": ("hwreport", "command"),
    "import-3dmark": ("history", "import_3dmark_command"), "self-test": ("selftest", "command"),
    "diagnostic-export": ("diagnostics", "command"),
    "compat-report": ("compat", "command"),
}


def stop(_signum, _frame):
    raise KeyboardInterrupt


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        # A legacy Windows console code page must never turn a status line
        # into a crash in the middle of a hardware campaign.
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    args = parser().parse_args(argv)
    try:
        if args.command == "hardware-check":
            from .native import resolve_tools
            from .nvoc import hardware_check

            args.nvoc = args.nvoc or resolve_tools()[0]
            hardware_check(args)
            return 0
        if args.command in HARDWARE:
            from . import campaigns

            signal.signal(signal.SIGTERM, stop)
            getattr(campaigns, HARDWARE[args.command])(args)
            return 0
        if args.command in TOOLS:
            module, function = TOOLS[args.command]
            getattr(import_module(f"oc_optimize.{module}"), function)(args)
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
