"""Measured comparison of search strategies on synthetic silicon.

Nothing here assumes the Gaussian process is better. Every strategy gets the
same budget of experiments on the same synthetic chips, and the report states
whatever the numbers say.

Problem: choose (voltage, core offset, memory offset) on a discrete grid.
Each synthetic chip has a hidden stable-headroom curve over voltage, a
memory limit and sometimes an isolated memory hole. An experiment returns a
noisy benchmark and a stability verdict; near the boundary an unstable
setting can pass a short screen (missed detection), as on real hardware.

Strategies:

* ``random``    uniform sampling without replacement.
* ``grid``      a coarse lattice visited in a space-filling (van der Corput) order.
* ``adaptive``  what the hardware campaigns do: bracket the core boundary at
                a subset of voltages, bracket memory once, then test combined
                candidates built from those boundaries, best predicted first.
* ``gp``        the existing multi-objective GP (``search.propose``).

Metrics per run (true values, not the noisy ones a strategy saw):

* performance / efficiency regret of the recommendation (the best *observed*
  passing setting): the percent of the achievable gain over stock that it
  loses; a recommendation that is actually unstable counts as stock (100 %),
* experiments until the recommendation captures 95 % of the achievable
  performance gain ("reached optimum"),
* fraction of experiments that ran a truly unstable candidate,
* Pareto quality: hypervolume of the truly stable observed points in
  (performance, efficiency) over the hypervolume of the true front,
* robustness: the same metrics across noise levels.
"""

import json
import random
import time
from dataclasses import asdict, dataclass
from math import exp
from pathlib import Path

from .model import Setting
from .search import Bracket, propose
from .sim import STOCK_CURVE

VOLTAGES = tuple(range(700, 1051, 50))
CORES = tuple(range(0, 151, 15))
MEMORIES = tuple(range(0, 1201, 200))
POOL = tuple(Setting(v, c, m) for v in VOLTAGES for c in CORES for m in MEMORIES)
BOARD_W = 220.0
FAMILIES = ("mid-peak", "low-voltage-strong", "high-voltage-strong", "flat", "weak")
NOISES = (0.0, 0.005, 0.02)
STRATEGIES = ("random", "grid", "adaptive", "gp")
TRIAL_MINUTES = 1.75       # 30 s screen + overhead (see budget.TRIAL_OVERHEAD_S)
FAILURE_MINUTES = 1.6      # clean stock baseline after an unstable candidate


@dataclass(frozen=True)
class Chip:
    family: str
    seed: int
    headroom: tuple   # MHz per VOLTAGES entry
    memory_limit: int
    memory_hole: int | None

    def stable(self, s):
        index = VOLTAGES.index(s.voltage_mv)
        return (s.core_mhz <= self.headroom[index] and s.memory_mhz <= self.memory_limit
                and s.memory_mhz != self.memory_hole)

    def exceedance(self, s):
        index = VOLTAGES.index(s.voltage_mv)
        core = max(0, s.core_mhz - self.headroom[index])
        memory = max(0, s.memory_mhz - self.memory_limit) / 6
        return max(core, memory, 30 if s.memory_mhz == self.memory_hole else 0)


def make_chip(family, seed):
    rng = random.Random(f"{family}:{seed}")
    scale = rng.uniform(.85, 1.15)
    shapes = {
        "mid-peak": lambda v: 50 + 80 * exp(-((v - 900) / 120) ** 2),
        "low-voltage-strong": lambda v: 135 - (v - 700) * .22,
        "high-voltage-strong": lambda v: 30 + (v - 700) * .3,
        "flat": lambda _v: 90,
        "weak": lambda v: 30 + 10 * exp(-((v - 850) / 150) ** 2),
    }
    headroom = tuple(max(0, int(shapes[family](v) * scale + rng.uniform(-8, 8))) for v in VOLTAGES)
    memory_limit = rng.choice((400, 600)) if family == "weak" else rng.choice((600, 800, 1000, 1200))
    hole = rng.choice((None, None, rng.choice(MEMORIES[1:]))) if family != "weak" else None
    if hole is not None and hole > memory_limit:
        hole = None
    return Chip(family, seed, headroom, memory_limit, hole)


def physics(s):
    """True (performance, efficiency, power) for a setting; power-limited at 220 W."""
    frequency = STOCK_CURVE[s.voltage_mv] + s.core_mhz
    demand = 40 + 150 * (s.voltage_mv / 1000) ** 2 * frequency / 1900 + .012 * s.memory_mhz
    limited = min(1.0, BOARD_W / demand)
    performance = (.85 * frequency / 1875 + .15 * (1 + .00012 * s.memory_mhz)) * limited ** .55
    power = min(demand, BOARD_W)
    return performance, performance / power, power


STOCK = Setting(1000, 0, 0)


class Bench:
    """One chip, one noise level, one strategy, one budget."""

    def __init__(self, chip, noise, budget, seed):
        self.chip, self.noise, self.budget = chip, noise, budget
        self.rng = random.Random(f"run:{chip.family}:{chip.seed}:{noise}:{seed}")
        self.history = []       # (setting, passed, observed metrics or None)
        self.stock = physics(STOCK)

    def run(self, setting):
        stable = self.chip.stable(setting)
        if stable:
            passed = True
        else:  # a short screen can miss an instability just past the boundary
            passed = self.rng.random() > min(1.0, .55 + self.chip.exceedance(setting) / 25)
        perf, eff, power = physics(setting)
        observed = None
        if passed:
            noise = 1 + self.rng.gauss(0, self.noise) if self.noise else 1
            observed = {"performance": perf * noise / self.stock[0],
                        "efficiency": eff * noise / self.stock[1],
                        "stability": max(.05, (80 - (30 + .2 * power)) / 40)}
        self.history.append((setting, passed, observed, stable))
        return passed, observed

    @property
    def remaining(self):
        return self.budget - len(self.history)

    def tested(self):
        return {s for s, *_ in self.history}


# ----- strategies --------------------------------------------------------------------------
def strategy_random(bench):
    pool = list(POOL)
    bench.rng.shuffle(pool)
    for setting in pool[:bench.budget]:
        bench.run(setting)


def van_der_corput(n):
    value, denominator = 0.0, 1.0
    while n:
        denominator *= 2
        n, remainder = divmod(n, 2)
        value += remainder / denominator
    return value


def strategy_grid(bench):
    lattice = [s for s in POOL if s.core_mhz % 45 == 0 and s.memory_mhz % 400 == 0]
    order = sorted(range(len(lattice)), key=van_der_corput)
    for index in order[:bench.budget]:
        bench.run(lattice[index])
    fine = [s for s in POOL if s not in bench.tested()]
    bench.rng.shuffle(fine)
    for setting in fine[:bench.remaining]:
        bench.run(setting)


def strategy_adaptive(bench):
    bins = VOLTAGES[::2] if bench.budget < 50 else VOLTAGES
    core = {}
    hint = 0
    for voltage in bins:
        bracket = Bracket(0, CORES[-1], 15, hint)
        while bench.remaining > 0 and (value := bracket.next()) is not None:
            passed, _ = bench.run(Setting(voltage, value, 0))
            bracket.record(value, "pass" if passed else "fail")
        core[voltage] = bracket.stable or 0
        hint = core[voltage]
    memory = Bracket(0, MEMORIES[-1], 200, 0)
    while bench.remaining > 0 and (value := memory.next()) is not None:
        passed, _ = bench.run(Setting(STOCK.voltage_mv, 0, value))
        memory.record(value, "pass" if passed else "fail")
    memory_stable = memory.stable or 0

    def interpolated(voltage):
        if voltage in core:
            return core[voltage]
        lower = max((v for v in core if v < voltage), default=None)
        upper = min((v for v in core if v > voltage), default=None)
        known = [core[v] for v in (lower, upper) if v is not None]
        return min(known) // 15 * 15 if known else 0

    candidates = []
    for voltage in VOLTAGES:
        for back_off in (0, 15, 30):
            for mem in sorted({memory_stable, max(0, memory_stable - 200)}, reverse=True):
                setting = Setting(voltage, max(0, interpolated(voltage) - back_off), mem)
                candidates.append(setting)
    candidates.sort(key=lambda s: -physics(s)[0])  # predicted performance only (no hidden truth)
    seen = bench.tested()
    for setting in candidates:
        if bench.remaining <= 0:
            break
        if setting not in seen:
            seen.add(setting)
            bench.run(setting)


def strategy_gp(bench):
    observations = []
    tested = set()
    while bench.remaining > 0:
        pool = [s for s in POOL if s not in tested]
        setting = propose(pool, observations)
        tested.add(setting)
        _, observed = bench.run(setting)
        observations.append((setting, observed))


RUNNERS = {"random": strategy_random, "grid": strategy_grid, "adaptive": strategy_adaptive, "gp": strategy_gp}


# ----- metrics -----------------------------------------------------------------------------
def hypervolume(points, reference):
    """2-D hypervolume (maximization) above ``reference``."""
    front = sorted({p for p in points if p[0] > reference[0] and p[1] > reference[1]}, key=lambda p: -p[0])
    volume, best_y = 0.0, reference[1]
    for x, y in front:
        if y > best_y:
            volume += (x - reference[0]) * (y - best_y)
            best_y = y
    return volume


def truth(chip):
    stable = [s for s in POOL if chip.stable(s)]
    values = {s: physics(s) for s in stable}
    return {
        "performance": max(v[0] for v in values.values()),
        "efficiency": max(v[1] for v in values.values()),
        "points": [(v[0], v[1]) for v in values.values()],
    }


def evaluate_run(bench, known):
    stock_perf, stock_eff, _ = physics(STOCK)
    reference = (stock_perf * .8, stock_eff * .8)
    true_hv = hypervolume(known["points"], reference)

    def pick(key, upto):
        passed = [(s, o) for s, ok, o, _ in bench.history[:upto] if ok]
        return max(passed, key=lambda pair: pair[1][key])[0] if passed else None

    def regret(key, index, upto):
        """Percent of the achievable gain over stock that the recommendation loses."""
        choice = pick(key, upto)
        base = (stock_perf, stock_eff)[index]
        value = physics(choice)[index] if choice is not None and bench.chip.stable(choice) else base
        gain = known[key] - base
        if gain <= 0:
            return 0.0
        return max(0.0, min(100.0, (known[key] - max(value, base)) / gain * 100))

    def invalid(key):
        choice = pick(key, len(bench.history))
        return choice is not None and not bench.chip.stable(choice)

    final_perf = regret("performance", 0, len(bench.history))
    final_eff = regret("efficiency", 1, len(bench.history))
    to_optimum = next((n for n in range(1, len(bench.history) + 1) if regret("performance", 0, n) <= 5.0), None)
    observed = [physics(s)[:2] for s, ok, _, stable in bench.history if ok and stable]
    unstable = sum(1 for *_, stable in bench.history if not stable)
    missed = sum(1 for _, ok, _, stable in bench.history if ok and not stable)
    return {
        "performance_regret_pct": round(final_perf, 3), "efficiency_regret_pct": round(final_eff, 3),
        "invalid_recommendation": invalid("performance") or invalid("efficiency"),
        "experiments_to_optimum": to_optimum, "unstable_fraction": round(unstable / len(bench.history), 4),
        "missed_instabilities": missed,
        "hypervolume_ratio": round(hypervolume(observed, reference) / true_hv, 4) if true_hv else None,
        "hardware_minutes": round(len(bench.history) * TRIAL_MINUTES + unstable * FAILURE_MINUTES, 1),
    }


def run_benchmark(seeds=6, budget=30, families=FAMILIES, noises=NOISES, strategies=STRATEGIES):
    runs = []
    for family in families:
        for seed in range(seeds):
            chip = make_chip(family, seed)
            known = truth(chip)
            for noise in noises:
                for name in strategies:
                    bench = Bench(chip, noise, budget, seed)
                    started = time.perf_counter()
                    RUNNERS[name](bench)
                    result = evaluate_run(bench, known)
                    result.update(strategy=name, family=family, seed=seed, noise=noise, budget=budget,
                                  cpu_s=round(time.perf_counter() - started, 3))
                    runs.append(result)
    return runs


def summarize(runs, key=("strategy",)):
    groups = {}
    for run in runs:
        groups.setdefault(tuple(run[k] for k in key), []).append(run)
    rows = []
    for group, items in sorted(groups.items()):
        reached = [r["experiments_to_optimum"] for r in items if r["experiments_to_optimum"] is not None]
        hv = [r["hypervolume_ratio"] for r in items if r["hypervolume_ratio"] is not None]
        rows.append({
            **dict(zip(key, group)), "runs": len(items),
            "mean_performance_regret_pct": round(sum(r["performance_regret_pct"] for r in items) / len(items), 2),
            "mean_efficiency_regret_pct": round(sum(r["efficiency_regret_pct"] for r in items) / len(items), 2),
            "reached_optimum": f"{len(reached)}/{len(items)}",
            "median_experiments_to_optimum": sorted(reached)[len(reached) // 2] if reached else None,
            "mean_unstable_fraction": round(sum(r["unstable_fraction"] for r in items) / len(items), 3),
            "invalid_recommendations": sum(r["invalid_recommendation"] for r in items),
            "mean_hypervolume_ratio": round(sum(hv) / len(hv), 3) if hv else None,
            "mean_hardware_minutes": round(sum(r["hardware_minutes"] for r in items) / len(items), 1),
        })
    return rows


def conclusions(overall, by_noise):
    lines = []
    best_perf = min(overall, key=lambda r: r["mean_performance_regret_pct"])
    best_pareto = max(overall, key=lambda r: r["mean_hypervolume_ratio"] or 0)
    safest = min(overall, key=lambda r: r["mean_unstable_fraction"])
    lines.append(f"Lowest mean performance regret: {best_perf['strategy']} "
                 f"({best_perf['mean_performance_regret_pct']} %).")
    lines.append(f"Best mean Pareto hypervolume ratio: {best_pareto['strategy']} "
                 f"({best_pareto['mean_hypervolume_ratio']}).")
    lines.append(f"Fewest unstable experiments: {safest['strategy']} ({safest['mean_unstable_fraction']:.1%}).")
    gp = next((r for r in overall if r["strategy"] == "gp"), None)
    if gp:
        better = [r["strategy"] for r in overall
                  if r["strategy"] != "gp" and r["mean_performance_regret_pct"] < gp["mean_performance_regret_pct"]]
        lines.append("The GP had the lowest performance regret." if not better else
                     f"The GP was beaten on performance regret by: {', '.join(better)}.")
    noisiest = max(r["noise"] for r in by_noise)
    worst = sorted((r for r in by_noise if r["noise"] == noisiest), key=lambda r: r["mean_performance_regret_pct"])
    lines.append(f"At {noisiest:.1%} benchmark noise the ranking was: "
                 + ", ".join(f"{r['strategy']} {r['mean_performance_regret_pct']} %" for r in worst) + ".")
    return lines


def table(rows, columns):
    head = "| " + " | ".join(columns) + " |"
    rule = "|" + "|".join("---" for _ in columns) + "|"
    body = ["| " + " | ".join("" if r.get(c) is None else str(r.get(c)) for c in columns) + " |" for r in rows]
    return "\n".join([head, rule, *body])


def command(args):
    seeds, budget = args.seeds, args.budget
    families, noises = FAMILIES, NOISES
    if args.quick:
        seeds, budget, families, noises = min(seeds, 2), min(budget, 20), FAMILIES[:3], (0.0, 0.02)
    started = time.perf_counter()
    runs = run_benchmark(seeds, budget, families, noises)
    overall = summarize(runs)
    by_family = summarize(runs, ("family", "strategy"))
    by_noise = summarize(runs, ("noise", "strategy"))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    payload = {"mode": "SIMULATED", "seeds": seeds, "budget": budget, "families": list(families),
               "noises": list(noises), "pool_size": len(POOL), "overall": overall, "by_family": by_family,
               "by_noise": by_noise, "conclusions": conclusions(overall, by_noise), "runs": runs,
               "chips": [asdict(make_chip(f, s)) for f in families for s in range(seeds)],
               "elapsed_s": round(time.perf_counter() - started, 1)}
    (out / "benchmark.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    columns = ["strategy", "runs", "mean_performance_regret_pct", "mean_efficiency_regret_pct", "reached_optimum",
               "median_experiments_to_optimum", "mean_unstable_fraction", "invalid_recommendations",
               "mean_hypervolume_ratio", "mean_hardware_minutes"]
    markdown = [
        "# Search strategy benchmark (SIMULATED)", "",
        f"Synthetic silicon only: {len(families)} families × {seeds} seeds × noise {list(noises)}, "
        f"budget {budget} experiments, {len(POOL)} candidate settings. Not hardware data.", "",
        "Regret = percent of the achievable gain over stock (1000 mV, +0, +0) lost by the recommended "
        "setting (the best observed passing setting); an actually-unstable recommendation counts as 100 %. "
        "Reached optimum = recommendation captured at least 95 % of the achievable performance gain.", "",
        "## Overall", "", table(overall, columns), "",
        "## By silicon family", "", table(by_family, ["family", *columns]), "",
        "## By benchmark noise", "", table(by_noise, ["noise", *columns]), "",
        "## Measured conclusions", "", *[f"- {line}" for line in payload["conclusions"]], "",
    ]
    (out / "benchmark.md").write_text("\n".join(markdown), encoding="utf-8")
    print("\n".join(markdown))
    print(f"Saved {out / 'benchmark.json'} ({payload['elapsed_s']} s)")
    return payload
