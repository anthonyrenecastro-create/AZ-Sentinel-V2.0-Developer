"""Tests for the cascade detector (gateway/core/cascade.py).

The parity test compares the Python fast path against the Rust engine's own
baseline_drift on identical data — the port must be bit-faithful (tolerance
1e-9), because the cascade's correctness claim rests on it.
"""

import random

import pytest

from az_sentinel_core import SentinelEngine
from gateway.core.cascade import CascadeDetector, FastBaseline


def test_fast_path_parity_with_rust_baseline():
    rng = random.Random(42)
    eng = SentinelEngine(nx=6, ny=6, n_fields=2, seed=7, baseline_windows=5)
    fast = FastBaseline(target_windows=5)
    for _ in range(6):
        w = [rng.gauss(0, 1) for _ in range(100)]
        eng.stabilize(w, None)
        fast.observe(w)
    assert fast.ready
    for shift, scale in [(0, 1), (2.0, 1), (0, 3.0), (0.8, 1)]:
        w = [rng.gauss(shift, scale) for _ in range(100)]
        rust = eng.stabilize(w, None)["baseline_drift"]
        py = fast.score(w)
        assert abs(rust - py) < 1e-9, f"shift={shift} scale={scale}: rust={rust} py={py}"


def test_cascade_commits_fast_on_clear_windows():
    casc = CascadeDetector()
    rng = random.Random(3)
    for _ in range(6):
        casc.observe([rng.gauss(0, 1) for _ in range(100)])
    # Clearly stable window -> fast commit, green
    r = casc.score([rng.gauss(0, 1) for _ in range(100)])
    assert r.tier == "fast"
    assert not r.escalated
    assert r.score <= casc.green_cap
    # Clearly shifted window -> fast commit, red
    r = casc.score([rng.gauss(3.0, 1) for _ in range(100)])
    assert r.tier == "fast"
    assert not r.escalated
    assert r.score >= casc.red_floor


def test_cascade_records_fast_score():
    casc = CascadeDetector()
    rng = random.Random(9)
    for _ in range(6):
        casc.observe([rng.gauss(0, 1) for _ in range(100)])
    r = casc.score([rng.gauss(0, 1) for _ in range(100)])
    assert r.fast_score is not None
    assert r.latency_ms >= 0.0
