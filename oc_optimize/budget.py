"""Testing budgets and runtime estimates for hardware campaigns.

Probe counts come from running the real ``Bracket`` algorithm against
boundaries placed at 25 %, 50 % and 75 % of the authorized range, so the
estimate tracks the search actually used. Overhead per trial covers cooldown
to the start threshold, NVOC writes, readback and rollback verification; it is
a planning figure to be replaced by the measured mean after a few trials.
"""

from statistics import mean

from .search import Bracket

# Sudden load drops in whole-curve validation. On 2026-12-07 a curve whose
# points had passed at locked voltages hung the driver whenever load fell and the clock jumped to
# the top of the curve, after 1-11 minutes of play; six short mixed/idle gaps
# never exercised that. Heavy load, straight to a light one, then idle.
LOAD_DROP_CYCLE = (("mixed", 10), ("light", 20), ("idle", 5))
LOAD_DROP_CYCLES = 20

TRIAL_OVERHEAD_S = 75
CLEAN_BASELINE_S = 20 + TRIAL_OVERHEAD_S


def expected_probes(low, high, step, hint=0):
    counts = []
    for fraction in (.25, .5, .75):
        boundary = low + (high - low) * fraction
        bracket = Bracket(low, high, step, hint)
        probes = 0
        while (value := bracket.next()) is not None and probes < 64:
            probes += 1
            bracket.record(value, "pass" if value <= boundary else "fail")
        counts.append(probes)
    return mean(counts)


def estimate(*, voltage_points=8, offset_min_mhz=-150, offset_max_mhz=150, step_mhz=15, screen_seconds=30,
             screen_workloads=1, confirm_seconds=120, confirm_workloads=2, memory_max_mhz=0, memory_step_mhz=50,
             memory_screen_seconds=60, soak_minutes=20, failure_rate=.35):
    vf_probes = expected_probes(offset_min_mhz, offset_max_mhz, step_mhz) * voltage_points
    vf_screen = vf_probes * (screen_seconds * screen_workloads + TRIAL_OVERHEAD_S)
    vf_confirm = voltage_points * 1.2 * (confirm_seconds * confirm_workloads + TRIAL_OVERHEAD_S)
    failures = vf_probes * failure_rate
    phases = {
        "integration_gate": 3 * (20 + TRIAL_OVERHEAD_S) + 4 * TRIAL_OVERHEAD_S + 60,
        "vf_screening": vf_screen,
        "vf_confirmation": vf_confirm,
        "clean_baselines_after_failures": failures * CLEAN_BASELINE_S,
    }
    probes = {"vf_screen_trials": round(vf_probes), "vf_confirm_trials": round(voltage_points * 1.2)}
    if memory_max_mhz >= memory_step_mhz:
        # Same grid as the scan: the stock reference is offset 0, probes start one step above it.
        memory_probes = expected_probes(memory_step_mhz, memory_max_mhz, memory_step_mhz, memory_step_mhz)
        probes["vram_screen_trials"] = round(memory_probes)
        phases["vram_screening"] = memory_probes * (memory_screen_seconds + TRIAL_OVERHEAD_S)
        phases["vram_heat_soak"] = soak_minutes * 60 + 120 + TRIAL_OVERHEAD_S
        phases["clean_baselines_after_failures"] += memory_probes * failure_rate * CLEAN_BASELINE_S
    phases["profile_validation"] = validation_seconds(180, soak_minutes, memory=True) + TRIAL_OVERHEAD_S
    total = sum(phases.values())
    return {"probes": probes, "phases_minutes": {k: round(v / 60, 1) for k, v in phases.items()},
            "total_hours": round(total / 3600, 2),
            "assumptions": {"trial_overhead_s": TRIAL_OVERHEAD_S, "candidate_failure_rate": failure_rate}}


def validation_seconds(seconds, soak_minutes, memory=False):
    """Workload time of ``profiles.validation_plan`` (without process start-up)."""
    drops = LOAD_DROP_CYCLES * sum(length for _, length in LOAD_DROP_CYCLE)
    return (4 if memory else 3) * seconds + drops + soak_minutes * 60


def fits(budget_minutes, spent_s, next_trial_s):
    return budget_minutes is None or spent_s + next_trial_s <= budget_minutes * 60
