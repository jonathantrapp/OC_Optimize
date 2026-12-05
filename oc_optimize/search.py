"""Axis bracketing followed by a multi-objective Gaussian-process search."""

from math import exp, sqrt

from .model import CORE_STEP, MEMORY_STEP, Setting

OBJECTIVES = ("performance", "efficiency", "stability")


def next_boundary(passed, failed, step, ceiling):
    """Expand until a failure, then bisect the remaining discrete bracket."""
    low = max(passed, default=0)
    high = min(failed, default=None)
    if high is None:
        value = min(ceiling // step * step, max(step, 2 * low))
        return value if value > low else None
    if high - low <= step:
        return None
    return ((low + high) // (2 * step)) * step


def joint_grid(core_boundaries, memory_boundary):
    for voltage, max_core in core_boundaries.items():
        for core in range(0, max_core + 1, CORE_STEP):
            for mem in range(0, memory_boundary + 1, MEMORY_STEP):
                yield Setting(voltage, core, mem)


def norm_setting(setting):
    return ((setting.voltage_mv - 700) / 350, setting.core_mhz / 150, setting.memory_mhz / 1200)


def kernel(left, right):
    distance = sum(((a - b) / length)**2 for a, b, length in zip(left, right, (.32, .42, .4)))
    return exp(-0.5 * distance)


def cholesky(matrix):
    factor = [[0.0] * len(matrix) for _ in matrix]
    for i, row in enumerate(matrix):
        for j in range(i + 1):
            value = row[j] - sum(factor[i][k] * factor[j][k] for k in range(j))
            factor[i][j] = sqrt(max(value, 1e-12)) if i == j else value / factor[j][j]
    return factor


def forward(factor, vector):
    result = []
    for i, row in enumerate(factor):
        result.append((vector[i] - sum(row[j] * v for j, v in enumerate(result))) / row[i])
    return result


def dot(left, right):
    return sum(a * b for a, b in zip(left, right))


def propose(pool, observations):
    """GP upper confidence bound with rotating scalarizations and soft feasibility.

    Each observation is (setting, objectives or None). One GP covariance
    matrix serves all objective and feasibility posteriors.
    """
    if not pool:
        return None
    if not observations:
        target = Setting(925, 45, 400)
        return min(pool, key=lambda item: (1 - kernel(norm_setting(item), norm_setting(target)), item))
    points = [norm_setting(item) for item, _ in observations]
    factor = cholesky([
        [kernel(a, b) + (.035 if i == j else 0) for j, b in enumerate(points)]
        for i, a in enumerate(points)
    ])
    weights = (
        (0.75, 0.15, 0.10), (0.15, 0.75, 0.10), (0.20, 0.10, 0.70), (0.34, 0.33, 0.33),
    )[len(observations) % 4]
    priors = (1.0, 1.0, 0.6)
    scales = (.14, .34, .4)
    responses = []
    for i, name in enumerate(OBJECTIVES):
        responses.append(forward(factor, [
            (metrics[name] - priors[i]) / scales[i] if metrics else -1.5
            for _, metrics in observations
        ]))
    feasibility = forward(factor, [(1 if metrics else 0) - .65 for _, metrics in observations])

    def acquisition(setting):
        point = norm_setting(setting)
        z = forward(factor, [kernel(point, previous) for previous in points])
        deviation = sqrt(max(0.0, 1 - dot(z, z)))
        mean = sum(weight * dot(z, values) for weight, values in zip(weights, responses))
        success = max(0, min(1, .65 + dot(z, feasibility)))
        return mean + (.35 + .15 / sqrt(len(observations))) * deviation - .8 * (1 - success)

    return max(pool, key=acquisition)


def pareto(items):
    return [
        (setting, metrics)
        for setting, metrics in items
        if not any(
            all(other[key] >= metrics[key] for key in OBJECTIVES)
            and any(other[key] > metrics[key] for key in OBJECTIVES)
            for _, other in items
        )
    ]


def champions(items):
    if not items:
        return {}
    return {
        "Performance": max(items, key=lambda pair: (pair[1]["performance"], pair[1]["stability"])),
        "Efficiency": max(items, key=lambda pair: (pair[1]["efficiency"], pair[1]["stability"])),
        "Thermal headroom": max(items, key=lambda pair: (pair[1]["stability"], pair[1]["performance"])),
        "Balanced": max(items, key=lambda pair: (
            pair[1]["performance"] ** .45 * pair[1]["efficiency"] ** .35 * pair[1]["stability"] ** .20
        )),
    }


class Bracket:
    """Adaptive bracketing of a pass/fail boundary on a discrete grid.

    ``low``/``high`` are the authorized bounds (snapped inward to the grid),
    ``step`` the resolution and ``hint`` the first probe (for example the
    neighbouring voltage bin's result). Passes expand geometrically toward
    ``high`` until the first failure; failures before any pass descend
    geometrically toward ``low``; once both are known the bracket is bisected
    to one step. An inconclusive probe (operating point not reached) ends the
    search. A failure below a pass caps the stable value conservatively.
    """

    def __init__(self, low, high, step, hint=0):
        if type(step) is not int or step <= 0 or low > high:
            raise ValueError("Invalid bracket")
        self.step = step
        self.low = -((-low) // step) * step
        self.high = high // step * step
        if self.low > self.high:
            # e.g. Bracket(1, 14, 15): no grid value inside the bounds. Never
            # fall back to a value outside them (such as 0).
            raise ValueError(f"No {step} MHz grid value lies within [{low}, {high}]")
        self.hint = min(self.high, max(self.low, hint // step * step))
        self.passed, self.failed, self.inconclusive = set(), set(), set()

    def record(self, value, outcome):
        {"pass": self.passed, "fail": self.failed, "inconclusive": self.inconclusive}[outcome].add(value)

    @property
    def ceiling(self):
        return min(self.failed, default=None)

    @property
    def stable(self):
        """Largest passing value below every observed failure."""
        cap = self.ceiling
        return max((v for v in self.passed if cap is None or v < cap), default=None)

    def next(self):
        if self.inconclusive:
            return None
        lo, hi = self.stable, self.ceiling
        if lo is None and hi is None:
            return self.hint
        if lo is None:
            if hi <= self.low:
                return None
            value = max(self.low, hi - self.step * 2 ** (len(self.failed) - 1))
            return value // self.step * self.step if value not in self.failed else None
        if hi is None:
            if lo >= self.high:
                return None
            streak = sum(1 for v in self.passed if v >= self.hint)
            return min(self.high, lo + self.step * 2 ** max(0, streak - 1))
        if hi - lo <= self.step:
            return None
        return (lo + hi) // 2 // self.step * self.step

    @property
    def status(self):
        if self.inconclusive and self.stable is None:
            return "unreachable"
        if self.inconclusive:
            return "partially reachable"
        if self.stable is None:
            return "failed at lower bound" if self.ceiling is not None else "untested"
        if self.ceiling is None:
            return "passed to authorized maximum" if self.stable >= self.high else "open"
        return "bracketed" if self.ceiling - self.stable <= self.step else "open"
