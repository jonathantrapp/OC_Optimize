"""Deterministic synthetic GA104-like behavior. No NVIDIA libraries are loaded."""

import random
import time

from .model import Limits, Setting

STOCK_CURVE = {
    mv: mhz for mv, mhz in zip(
        range(700, 1051, 25),
        (1215, 1320, 1425, 1500, 1590, 1665, 1725, 1785, 1830, 1875,
         1905, 1935, 1950, 1965, 1980),
        strict=True,
    )
}
# Relative shader, memory, thermal load and throughput scale by workload.
LOAD = {
    "compute": (1.0, 0.12, 1.02, 109.0),
    "memory": (0.23, 1.0, 0.81, 88.0),
    "graphics": (0.88, 0.68, 1.0, 100.0),
    "mixed": (0.71, 0.76, 0.92, 94.0),
}


class Simulator:
    def __init__(self, limits: dict, seed: int, fault=None):
        self.limits = Limits(**limits)
        self.seed = seed
        self.setting = self.limits.stock
        self.fault = fault
        self.generation = 0

    def dispatch(self, action, payload):
        if action == "read":
            return self.read()
        if action == "apply":
            setting = Setting(*payload)
            self.limits.check(setting)
            if self.fault != "write" or setting == self.limits.stock:
                self.setting = setting
            return None
        if action == "restore":
            self.setting = self.limits.stock
            return self.read()
        if action == "work":
            return self.sample(*payload)
        raise ValueError(f"Unknown operation {action}")

    def read(self):
        return {
            **self.setting._asdict(),
            "voltage_boost_pct": 0,
            "board_limit_w": self.limits.board_w,
            "core_limit_c": self.limits.core_c,
            "hotspot_limit_c": self.limits.hotspot_c,
            "generation": self.generation,
        }

    def sample(self, workload, ambient, repeat, step, steps):
        mv, core, mem = self.setting
        shader, bandwidth, heat_load, scale = LOAD[workload]
        rng = random.Random(f"{self.seed}:{mv}:{core}:{mem}:{workload}:{ambient}:{repeat}:{step}")
        voltage = mv / 925
        nominal = STOCK_CURVE[mv] + core
        demand = (
            43 + 140 * shader * voltage**2 * nominal / 1875
            + (23 + mem * 0.016) * bandwidth + (ambient - 22) * 0.55
        )
        draw = min(self.limits.board_w - 0.35, demand * rng.uniform(0.992, 1.008))
        power_scale = min(1, self.limits.board_w / demand)
        warmup = min(1.0, (step + 3) / (7 if steps <= 5 else 11))
        core_c = ambient + warmup * (18 + draw * 0.152 * heat_load) + rng.uniform(-0.22, .22)
        hotspot_c = core_c + (11 + draw / 38 + core / 95) * warmup
        clock = int(nominal * power_scale**0.55 // 15 * 15)

        # Thermal derating, soft VRAM throughput losses and a small isolated
        # memory hole make repeated checks useful even when error counts are zero.
        diamond = max(0, 1 - abs(mv - 900) / 210)
        core_limit = 65 + 82 * diamond - max(0, core_c - 53) * 1.7 - 11 * shader
        memory_limit = 1360 - max(0, core_c - 48) * 13 - shader * core * 0.8
        compute_errors = int(core > core_limit + rng.uniform(-5, 3))
        memory_errors = int(mem > memory_limit + rng.uniform(-32, 25) and bandwidth > .5)
        soft_loss = max(0, mem - memory_limit + 135) * .00029 * bandwidth
        if mem == 1000 and ambient == 30:
            soft_loss += .035 * bandwidth
        score = scale * (
            1 + (clock / 1875 - 1) * shader * .82 + mem * .000119 * bandwidth - soft_loss
        ) * rng.uniform(.996, 1.004)

        if self.fault == "hang":
            time.sleep(120)
        if self.fault == "reset":
            self.generation += 1
            self.setting = self.limits.stock
        if self.fault == "compute":
            compute_errors = 1
        if self.fault == "memory":
            memory_errors = 1
        if self.fault == "thermal":
            core_c = self.limits.core_c + 1

        return {
            "workload": workload, "ambient_c": ambient, "step": step, "repeat": repeat,
            "voltage_mv": mv, "clock_mhz": clock, "core_c": round(core_c, 2),
            "memory_clock_mhz": 1750 + mem / 4, "hotspot_c": round(hotspot_c, 2),
            "board_w": round(draw, 3), "score": round(score, 5),
            "compute_errors": compute_errors, "memory_errors": memory_errors,
            "generation": self.generation, "power_limited": power_scale < 1,
        }
