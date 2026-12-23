"""Builders for backend command lines (``JobSpec``) from GUI parameters.

Every builder maps form fields one-to-one onto documented CLI options; the
backend validates them again. Estimates come from the backend's own
``budget.estimate``.
"""

from dataclasses import dataclass
from pathlib import Path

from oc_optimize import budget
from oc_optimize.profiles import DEFAULT_MARGIN_MHZ

from .jobs import JobSpec

EMULATED_SCALE = 0.1  # oc_optimize.emulator.support.DEMO_TIME_SCALE
FIXED_OVERHEAD_S = 20


@dataclass
class VfParams:
    min_mv: float = 700
    max_mv: float | None = None
    voltage_points: int = 8
    offset_min_mhz: int = -150
    offset_max_mhz: int = 150
    screen_seconds: int = 30
    confirm_seconds: int = 120
    margin_mhz: int = DEFAULT_MARGIN_MHZ
    max_trials: int = 200


@dataclass
class VramParams:
    memory_max_mhz: int = 1000
    memory_step_mhz: int = 50
    screen_seconds: int = 60
    soak_minutes: int = 20
    memtest: Path | None = None


class Commands:
    def __init__(self, session):
        self.s = session

    def _spec(self, title, command, args, bounds=(), estimate_s=None, gpu=True):
        s = self.s
        out = s.work / "out" / f"{command}.json"
        full = list(args)
        if gpu:
            full = ["--gpu", s.job_gpu, *full]
        if command.startswith("hardware-"):
            full += ["--out", str(out)]
        if estimate_s is not None and s.simulated:
            estimate_s = estimate_s * EMULATED_SCALE + FIXED_OVERHEAD_S
        return JobSpec(title=title, command=command, args=full, provenance=s.job_provenance,
                       db=s.job_journal() if command.startswith("hardware-") else None,
                       emulated_dir=s.emulated_dir if s.simulated else None, bounds=list(bounds),
                       estimate_s=estimate_s)

    def gate(self):
        return self._spec("Integration test (gate)", "hardware-integration-test", [],
                          ["Small negative offsets and one ~800 mV lock; watchdog and recovery drills"],
                          estimate_s=budget.estimate(voltage_points=0)["phases_minutes"]["integration_gate"] * 60)

    def vf_scan(self, p: VfParams):
        args = ["--min-mv", f"{p.min_mv:g}", "--voltage-points", str(p.voltage_points),
                "--offset-min-mhz", str(p.offset_min_mhz), "--offset-max-mhz", str(p.offset_max_mhz),
                "--screen-seconds", str(p.screen_seconds), "--confirm-seconds", str(p.confirm_seconds),
                "--margin-mhz", str(p.margin_mhz), "--max-trials", str(p.max_trials)]
        if p.max_mv is not None:
            args += ["--max-mv", f"{p.max_mv:g}"]
        est = budget.estimate(voltage_points=p.voltage_points, offset_min_mhz=p.offset_min_mhz,
                              offset_max_mhz=p.offset_max_mhz, screen_seconds=p.screen_seconds,
                              confirm_seconds=p.confirm_seconds, memory_max_mhz=0)
        seconds = (est["phases_minutes"]["vf_screening"] + est["phases_minutes"]["vf_confirmation"]
                   + est["phases_minutes"]["clean_baselines_after_failures"]) * 60
        bounds = [f"Point offsets {p.offset_min_mhz:+} … {p.offset_max_mhz:+} MHz, {p.voltage_points} voltage bins "
                  f"from {p.min_mv:g} mV to {'the measured stock peak' if p.max_mv is None else f'{p.max_mv:g} mV'}",
                  f"Voltage locks never above the stock loaded peak; profile margin {p.margin_mhz} MHz",
                  f"At most {p.max_trials} trials"]
        return self._spec("V/F characterization", "hardware-vf-scan", args, bounds, seconds)

    def resume_vf(self, campaign, finished=0):
        """Continue an interrupted scan with the settings stored in the journal:
        the backend refuses to resume with any other."""
        stored = campaign["config"]
        p = VfParams(margin_mhz=stored["margin_mhz"], **{k: stored["config"][k] for k in (
            "min_mv", "max_mv", "voltage_points", "offset_min_mhz", "offset_max_mhz", "screen_seconds",
            "confirm_seconds", "max_trials")})
        spec = self.vf_scan(p)
        spec.title = "V/F characterization (resumed)"
        voltages = stored["config"].get("voltages")
        spec.args += ["--resume", campaign["id"], *(["--voltages", *(f"{v:g}" for v in voltages)] if voltages else [])]
        spec.bounds = [f"Continues the scan started {str(campaign.get('created'))[:16].replace('T', ' ')} with its "
                       f"original settings; {finished} finished probes are not repeated", *spec.bounds]
        return spec

    def vram_scan(self, p: VramParams):
        args = ["--memory-max-mhz", str(p.memory_max_mhz), "--memory-step-mhz", str(p.memory_step_mhz),
                "--screen-seconds", str(p.screen_seconds), "--soak-minutes", str(p.soak_minutes)]
        if p.memtest:
            args += ["--memtest-vulkan", str(p.memtest)]
        est = budget.estimate(voltage_points=0, memory_max_mhz=p.memory_max_mhz, memory_step_mhz=p.memory_step_mhz,
                              memory_screen_seconds=p.screen_seconds, soak_minutes=p.soak_minutes)
        seconds = (est["phases_minutes"].get("vram_screening", 0) + est["phases_minutes"].get("vram_heat_soak", 0)) * 60
        bounds = [f"Memory offset 0 … +{p.memory_max_mhz} MHz (NVAPI P0 delta) in {p.memory_step_mhz} MHz steps",
                  "Bandwidth regression judged by memtest_vulkan" if p.memtest else
                  "Integrity only: no memtest_vulkan, so no bandwidth-regression check"]
        return self._spec("VRAM characterization", "hardware-vram-scan", args, bounds, seconds)

    def validate(self, profile_path, seconds=180, soak_minutes=20, memory=False):
        plan_s = budget.validation_seconds(seconds, soak_minutes, memory)
        return self._spec("Profile validation", "hardware-validate-profile",
                          ["--profile", str(profile_path), "--seconds", str(seconds), "--soak-minutes", str(soak_minutes)],
                          [f"Whole curve of {Path(profile_path).name}, no voltage lock",
                           f"CUDA, Vulkan, mixed at {seconds} s each, {budget.LOAD_DROP_CYCLES} load drops, {soak_minutes} min heat soak"],
                          plan_s)

    def stock_test(self, workloads=("cuda", "vram", "vulkan", "mixed"), seconds=20):
        return self._spec("Stock workload reference", "hardware-stock-test",
                          ["--seconds", str(seconds), "--workloads", *workloads],
                          ["Read-only control: stock settings only"], len(workloads) * (seconds + 15))

    def trial(self, domain, offset, workloads=("cuda",), seconds=30):
        return self._spec("Single bounded trial", "hardware-trial",
                          ["--domain", domain, "--offset-mhz", str(offset), "--seconds", str(seconds),
                           "--workloads", *workloads],
                          [f"P0 {domain} offset {offset:+} MHz for {seconds} s ({', '.join(workloads)})"],
                          len(workloads) * (seconds + 15))

    def recover(self):
        return self._spec("Recover (verify stock, clear latch)", "hardware-recover", [],
                          ["Writes zeros only: restores and verifies stock"], 30)

    def doctor(self):
        return JobSpec("Installation check (doctor)", "doctor", ["--json", str(self.s.work / "out" / "doctor.json")],
                       self.s.job_provenance, emulated_dir=self.s.emulated_dir if self.s.simulated else None)

    def selftest(self):
        return JobSpec("Watchdog self-test (no GPU)", "self-test",
                       ["--json", str(self.s.work / "out" / "selftest.json")], self.s.job_provenance,
                       emulated_dir=self.s.emulated_dir if self.s.simulated else None)

    def diagnostic_export(self, out):
        return JobSpec("Diagnostic export (read-only)", "diagnostic-export",
                       ["--gpu", self.s.job_gpu, "--out", str(out)], self.s.job_provenance,
                       emulated_dir=self.s.emulated_dir if self.s.simulated else None)

    def report(self, out):
        return JobSpec("Hardware report", "hardware-report", ["--out", str(out)], self.s.job_provenance,
                       db=self.s.job_journal(), emulated_dir=self.s.emulated_dir if self.s.simulated else None)
