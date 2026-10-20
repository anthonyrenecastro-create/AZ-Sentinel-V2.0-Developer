"""AZ Sentinel benchmark: engine vs conventional detectors.

Reproducible comparison on synthetic drift scenarios. Every detector sees the
SAME data (same seeds). Reported per scenario:

- mean score (clean vs drift separation)
- detection rate at threshold 0.45 (recall for drift, false-alarm for clean)
- 95% Wilson interval on the detection rate
- mean per-call latency (ms)

Run:  python -m benchmarks.run_benchmark [--trials N] [--json out.json]

Honest reporting rule: results are written exactly as measured, including
scenarios where a classical detector beats the engine. No cherry-picking.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import sys
import time
from typing import Callable

sys.path.insert(0, ".")  # repo root

from az_sentinel_core import SentinelEngine

from benchmarks.detectors import DETECTORS

THRESHOLD = 0.45
WARMUP_WINDOWS = 6
WINDOW_SIZE = 100


# ── Scenario generators (rng-seeded, reproducible) ──────────────────────

def gen_stable(rng: random.Random) -> list[float]:
    return [rng.gauss(0, 1) for _ in range(WINDOW_SIZE)]


def gen_level(rng: random.Random) -> list[float]:
    return [rng.gauss(2.0, 1) for _ in range(WINDOW_SIZE)]


def gen_scale(rng: random.Random) -> list[float]:
    return [rng.gauss(0, 3.0) for _ in range(WINDOW_SIZE)]


def gen_gradual(rng: random.Random) -> list[float]:
    return [rng.gauss(0.8, 1) for _ in range(WINDOW_SIZE)]


def gen_ar_stable(rng: random.Random) -> list[float]:
    out, x = [], 0.0
    for _ in range(WINDOW_SIZE):
        x = 0.7 * x + rng.gauss(0, 1)
        out.append(x)
    return out


def gen_ar_shift(rng: random.Random) -> list[float]:
    out, x = [], 0.0
    for _ in range(WINDOW_SIZE):
        x = 0.95 * x + rng.gauss(0, 0.7)
        out.append(x)
    return out


SCENARIOS: dict[str, tuple[Callable, Callable, bool]] = {
    "control": (gen_stable, gen_stable, False),
    "level_shift": (gen_stable, gen_level, True),
    "scale_shift": (gen_stable, gen_scale, True),
    "gradual_shift": (gen_stable, gen_gradual, True),
    "ar_control": (gen_ar_stable, gen_ar_stable, False),
    "ar_dynamics_shift": (gen_ar_stable, gen_ar_shift, True),
}


def wilson_interval(successes: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (0.0, 0.0)
    p = successes / n
    denom = 1 + z * z / n
    center = (p + z * z / (2 * n)) / denom
    margin = z * math.sqrt((p * (1 - p) + z * z / (4 * n)) / n) / denom
    return (max(0.0, center - margin), min(1.0, center + margin))


def run_engine_trial(warm: Callable, test: Callable, seed: int) -> tuple[float, float, float, float]:
    """One trial of the Sentinel engine. Returns (full, stats_only, coherence, ms)."""
    rng = random.Random(seed)
    eng = SentinelEngine(nx=18, ny=18, n_fields=10, seed=7, baseline_windows=5)
    t0 = time.perf_counter()
    for _ in range(WARMUP_WINDOWS):
        eng.stabilize(warm(rng), None)
    out = eng.stabilize(test(rng), None)
    ms = (time.perf_counter() - t0) * 1000 / (WARMUP_WINDOWS + 1)
    return out["drift_score"], out["baseline_drift"], out["mesh_coherence"], ms


def run_detector_trial(cls, warm: Callable, test: Callable, seed: int) -> tuple[float, float]:
    """One trial of a conventional detector. Returns (score, ms_per_window)."""
    rng = random.Random(seed)
    det = cls()
    t0 = time.perf_counter()
    for _ in range(WARMUP_WINDOWS):
        det.observe(warm(rng))
    score = det.score(test(rng))
    ms = (time.perf_counter() - t0) * 1000 / (WARMUP_WINDOWS + 1)
    return score, ms


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--trials", type=int, default=12)
    ap.add_argument("--json", type=str, default=None)
    args = ap.parse_args()

    trials = args.trials
    report: dict = {"threshold": THRESHOLD, "trials": trials, "scenarios": {}}

    header = f"{'scenario':<20} {'detector':<16} {'mean':>7} {'detect':>8} {'95% CI':>16} {'ms/win':>8}"
    print(header)
    print("-" * len(header))

    for name, (warm, test, is_drift) in SCENARIOS.items():
        scen_report: dict = {"is_drift": is_drift, "detectors": {}}

        # Engine: two scoring paths
        for label, idx in (("sentinel-full", 0), ("sentinel-stats", 1)):
            scores, times, coherences = [], [], []
            for t in range(trials):
                full, stats, coh, ms = run_engine_trial(warm, test, 5000 + t)
                scores.append(full if idx == 0 else stats)
                coherences.append(coh)
                times.append(ms)
            det = sum(1 for s in scores if s >= THRESHOLD)
            lo, hi = wilson_interval(det, trials)
            mean = sum(scores) / trials
            mean_ms = sum(times) / trials
            scen_report["detectors"][label] = {
                "mean_score": round(mean, 4),
                "detection_rate": round(det / trials, 4),
                "ci95": [round(lo, 4), round(hi, 4)],
                "mean_ms_per_window": round(mean_ms, 3),
                "mean_coherence": round(sum(coherences) / trials, 4),
            }
            print(f"{name:<20} {label:<16} {mean:>7.3f} {det / trials:>7.0%}  [{lo:.2f}, {hi:.2f}]   {mean_ms:>8.1f}")

        # Conventional detectors
        for det_name, cls in DETECTORS.items():
            scores, times = [], []
            for t in range(trials):
                s, ms = run_detector_trial(cls, warm, test, 5000 + t)
                scores.append(s)
                times.append(ms)
            det = sum(1 for s in scores if s >= THRESHOLD)
            lo, hi = wilson_interval(det, trials)
            mean = sum(scores) / trials
            mean_ms = sum(times) / trials
            scen_report["detectors"][det_name] = {
                "mean_score": round(mean, 4),
                "detection_rate": round(det / trials, 4),
                "ci95": [round(lo, 4), round(hi, 4)],
                "mean_ms_per_window": round(mean_ms, 3),
            }
            print(f"{name:<20} {det_name:<16} {mean:>7.3f} {det / trials:>7.0%}  [{lo:.2f}, {hi:.2f}]   {mean_ms:>8.3f}")

        report["scenarios"][name] = scen_report
        print()

    if args.json:
        with open(args.json, "w") as f:
            json.dump(report, f, indent=2)
        print(f"Wrote {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
