"""Cascade evaluation: tiered detector vs always-on engine.

Same scenarios and seeds as run_benchmark. Reports, per scenario:

- detection rate at threshold 0.45 for cascade, sentinel-full, sentinel-stats
- decision agreement between cascade and sentinel-full
- cascade escalation rate (share of scored windows that ran the engine)
- mean latency per scored window for cascade vs sentinel-full

Honest reporting rule applies: results written exactly as measured.
The cascade is a latency optimization; parity, not superiority, is the bar.
"""

from __future__ import annotations

import json
import random
import sys

sys.path.insert(0, ".")

from az_sentinel_core import SentinelEngine

from benchmarks.run_benchmark import SCENARIOS, WARMUP_WINDOWS, wilson_interval
from gateway.core.cascade import CascadeDetector

THRESHOLD = 0.45
TRIALS = 12


def main() -> int:
    report: dict = {"threshold": THRESHOLD, "trials": TRIALS, "scenarios": {}}
    header = f"{'scenario':<20} {'cascade':>8} {'full':>8} {'stats':>8} {'agree':>7} {'esc%':>6} {'casc ms':>9} {'full ms':>9}"
    print(header)
    print("-" * len(header))

    for name, (warm, test, is_drift) in SCENARIOS.items():
        casc_det = full_det = stats_det = agree = 0
        esc_rates, casc_ms, full_ms = [], [], []

        for t in range(TRIALS):
            seed = 5000 + t

            # Cascade
            rng = random.Random(seed)
            casc = CascadeDetector()
            for _ in range(WARMUP_WINDOWS):
                casc.observe(warm(rng))
            r = casc.score(test(rng))
            casc_det += r.score >= THRESHOLD
            esc_rates.append(1.0 if r.escalated else 0.0)
            casc_ms.append(r.latency_ms)

            # Always-on engine (same seed => same data)
            rng = random.Random(seed)
            eng = SentinelEngine(nx=18, ny=18, n_fields=10, seed=7, baseline_windows=5)
            for _ in range(WARMUP_WINDOWS):
                eng.stabilize(warm(rng), None)
            import time

            t0 = time.perf_counter()
            out = eng.stabilize(test(rng), None)
            full_ms.append((time.perf_counter() - t0) * 1000)
            full_det += out["drift_score"] >= THRESHOLD
            stats_det += out["baseline_drift"] >= THRESHOLD
            agree += (r.score >= THRESHOLD) == (out["drift_score"] >= THRESHOLD)

        esc = sum(esc_rates) / TRIALS
        report["scenarios"][name] = {
            "is_drift": is_drift,
            "cascade_detection": round(casc_det / TRIALS, 4),
            "full_detection": round(full_det / TRIALS, 4),
            "stats_detection": round(stats_det / TRIALS, 4),
            "agreement_with_full": round(agree / TRIALS, 4),
            "escalation_rate": round(esc, 4),
            "cascade_mean_ms": round(sum(casc_ms) / TRIALS, 3),
            "full_mean_ms": round(sum(full_ms) / TRIALS, 3),
        }
        print(
            f"{name:<20} {casc_det / TRIALS:>7.0%} {full_det / TRIALS:>7.0%} "
            f"{stats_det / TRIALS:>7.0%} {agree / TRIALS:>6.0%} {esc:>5.0%} "
            f"{sum(casc_ms) / TRIALS:>8.2f} {sum(full_ms) / TRIALS:>8.1f}"
        )

    overall_esc = sum(s["escalation_rate"] for s in report["scenarios"].values()) / len(
        report["scenarios"]
    )
    report["overall_escalation_rate"] = round(overall_esc, 4)
    print(f"\nOverall escalation rate: {overall_esc:.0%}")
    with open("benchmarks/results_cascade.json", "w") as f:
        json.dump(report, f, indent=2)
    print("Wrote benchmarks/results_cascade.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
