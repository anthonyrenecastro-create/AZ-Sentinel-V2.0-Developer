# Benchmark Report — AZ Sentinel (Phase 7, corrected & extended)

All numbers measured on the **release build** (`maturin develop --release`,
LTO, opt-level 3) of the Rust extension, on this VM (JAX-free, Rust CPU).
Reproduce: `python -m benchmarks.run_benchmark --trials 12 --json out.json`
and `python -m benchmarks.cascade_eval`.

## Correction record

The first Phase 7 run (3 trials) was measured against a **debug build** of
the extension and reported ~993 ms/window for the engine. Root cause: local
`maturin develop` defaults to the debug profile. The release profile was
already configured in `rust/Cargo.toml`. CI now builds `--release` only, and
the CI workflow carries a comment explaining why. Detection numbers were
identical between builds (build profile does not change the math); only
latency changed. We are restoring the corrected framing everywhere the old
figure appeared (this report and the GUI's Benchmark Lab page).

## Detector comparison (30 trials, shared threshold 0.45)

A 12-trial run first (its conclusions were identical); the canonical
figures below are the 30-trial run, `results_release_30.json`.

| Detector | Control FP | Level | Scale | Gradual | AR control FP | AR shift | ms/window |
|---|---|---|---|---|---|---|---|
| Sentinel (full) | 0% | 100% | 100% | 100% | 7% | 67% | 71–91 |
| Sentinel (stats) | 0% | 100% | 100% | 100% | 10% | 67% | 72–83 |
| PSI | 17% | 100% | 100% | 100% | 50% | 100% | 0.20 |
| z-score | 0% | 100% | 0% | 0% | 0% | 17% | 0.09 |
| EWMA | 0% | 7% | 0% | 0% | 0% | 0% | 0.05 |
| CUSUM | 0% | 0% | 0% | 0% | 0% | 0% | 0.09 |

Findings:
- Nobody dominates. Sentinel ≈ PSI on iid drift.
- PSI wins AR dynamics shift (100% vs 67%) but false-alarms on stable data
  (17% iid, 50% AR control).
- The engine also false-alarms on stable AR data (7–10%). Autocorrelation
  inflates baseline statistics; nobody is immune, PSI is worst.
- EWMA/CUSUM detect essentially nothing at the shared threshold — their
  scores move directionally (means rise on drift) but never cross 0.45.
  This is a calibration artifact of one shared threshold and is reported
  as such.
- Latency gap vs classical methods is ~700×, not 10,000× (the debug-build
  error). Release figures: 71–91 ms/window at the default config. Steps
  scale linearly with window length (clamped 24–220).

## HRM ablation (same run; `results_release.json`)

Full (`drift_score`) vs statistics-only (`baseline_drift`): detection ties
in the iid scenarios and near-ties on AR (both 67% on AR dynamics shift).
Score separation favors statistics: control 0.139 vs 0.033; level shift
0.723 vs 1.000; gradual 0.696 vs 0.915. Conclusion recorded 2026-10-19 and
unchanged: **the HRM blend compresses the clean/drift margin; it does not
improve detection.** Mesh coherence stayed low (0.06 iid, ≤0.21 AR). The
mesh remains an experimental toggle.

## Cascade evaluation (`results_cascade.json`)

Design: Tier-0 pure-Python statistics (fast_score = max(level, scale,
tanh(psi/0.25))) commit clear windows; only the 0.30–0.60 band escalates to
the full engine once. The fast path is a bit-faithful port of the engine
baseline: parity vs the Rust `baseline_drift` max deviation was 3.5e-17
over the test windows, and the parity check is now a permanent test
(`tests/test_cascade.py`).

Measured (12 trials/scenario): **100% decision agreement** with the
always-on engine in all 6 scenarios; **6% overall escalation** (0% on iid
scenarios, 17% on AR scenarios); fast-commit latency **0.12 ms** vs 72 ms
always-on. Interpretation: median latency ~classical with engine parity for
clear decisions; worst-case per-window cost stays at the engine cost. The
cascade cancels nothing about the ~700× engine overhead — it contains its
operational impact for streams dominated by clear cases, and its quality
does not exceed the engine it mirrors.

## Not measured (documented per the honest-reporting rule)

- Detection delay (windows from onset to alarm crossing).
- Real-world streams — everything here is synthetic Gaussian / AR(1).
- Intervention outcome / unsupported-claim rates (pipeline records the
  needed data now; the study itself is future work).
- Per-detector threshold calibration for EWMA/CUSUM.
