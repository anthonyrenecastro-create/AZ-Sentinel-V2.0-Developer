"""Cascade drift detection for AZ Sentinel.

Architecture (per the tiered pattern Anthony proposed 2026-10-19, adapted
from his HRM/Gemini ARC solver): cheap deterministic local statistics first,
the expensive engine only on escalation, one arbitration step at the end.

- Tier 0 (fast path, ~0.1 ms/window): a faithful Python port of the Rust
  engine's reference-baseline statistics — level shift, scale shift, and
  bias-corrected PSI against a frozen warm-up reference, combined exactly
  the way the engine combines them into `baseline_drift`
  (max of the components; tanh(psi / 0.25)).
- Escalation gate: fast_score <= green_cap  -> commit green, engine skipped.
                  fast_score >= red_floor   -> commit red, engine skipped.
                  in between                -> escalate.
- Tier 1 (escalation): the full SentinelEngine scores the window; its
  drift_score is the committed score.

Why this is sound: after warm-up the engine's reference baseline is FROZEN
(`Baseline::observe` returns early once ready), so the fast path scores
against the same reference the engine would use. The engine's mesh state
does evolve per call, so escalated windows see a mesh that has not consumed
the skipped windows — the HRM blend on escalated windows therefore differs
from an always-on engine. That is acceptable for detection (Phase 7 showed
detection is driven by the baseline statistics, not the mesh), and it is
disclosed here rather than hidden.

Honest scope: the cascade cuts MEDIAN latency toward the classical range
for streams whose windows are mostly clear-cut. It does not make the
engine itself faster, and it does not improve detection accuracy — parity
with the always-on engine is the goal, measured in benchmarks.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from typing import Optional

PSI_EDGES = (-2.0, -1.0, -0.5, 0.0, 0.5, 1.0, 2.0)
MAX_REF_SAMPLES = 4096


def _stats(values: list[float]) -> tuple[float, float]:
    n = max(1, len(values))
    mean = sum(values) / n
    var = sum((x - mean) ** 2 for x in values) / n
    return mean, math.sqrt(var)


def _bin_fractions(values: list[float], mean: float, scale: float) -> list[float]:
    counts = [0.0] * 8
    for v in values:
        z = (v - mean) / scale
        idx = sum(1 for e in PSI_EDGES if z >= e)
        counts[idx] += 1.0
    n = max(1, len(values))
    return [(c + 0.5) / (n + 4.0) for c in counts]


class FastBaseline:
    """Python port of the Rust engine's reference baseline (engine.rs).

    Mirrors the Rust math term-for-term: same bin edges, same Laplace
    smoothing, same bias corrections, same tanh mappings.
    """

    def __init__(self, target_windows: int = 5) -> None:
        self.target_windows = max(1, target_windows)
        self.windows_seen = 0
        self.samples: list[float] = []
        self.ready = False
        self.mean = 0.0
        self.std = 0.0
        self.scale = 1.0
        self.bins: list[float] = [0.0] * 8
        self.ref_n = 0.0

    def observe(self, window: list[float]) -> None:
        if self.ready:
            return
        for v in window:
            if len(self.samples) < MAX_REF_SAMPLES:
                self.samples.append(v)
        self.windows_seen += 1
        if self.windows_seen >= self.target_windows and self.samples:
            mean, std = _stats(self.samples)
            self.mean = mean
            self.std = std
            self.scale = max(std, 0.05 * abs(mean), 1e-3)
            self.bins = _bin_fractions(self.samples, mean, self.scale)
            self.ref_n = float(len(self.samples))
            self.ready = True
            self.samples = []

    def compare(self, window: list[float]) -> tuple[float, float, float]:
        """Returns (level, scale_shift, psi) exactly as the Rust baseline."""
        mean, std = _stats(window)
        level = math.tanh(abs(mean - self.mean) / self.scale / 3.0)
        n = float(max(2, len(window)))
        floor = self.scale * 0.1
        log_ratio = abs(math.log((std + floor) / (self.std + floor)))
        scale_noise = 2.0 / math.sqrt(2.0 * (n - 1.0))
        scale_shift = math.tanh(max(0.0, log_ratio - scale_noise))
        cur = _bin_fractions(window, self.mean, self.scale)
        psi = sum((a - e) * math.log(a / e) for a, e in zip(cur, self.bins))
        psi = psi - 2.0 * 7.0 * (1.0 / n + 1.0 / self.ref_n)
        return level, scale_shift, max(0.0, psi)

    def score(self, window: list[float]) -> float:
        """baseline_drift equivalent (metric-only; no embedding term)."""
        level, scale_shift, psi = self.compare(window)
        psi_score = math.tanh(psi / 0.25)
        return max(level, scale_shift, psi_score)


@dataclass
class CascadeResult:
    score: float
    tier: str  # "warmup" | "fast" | "escalated"
    escalated: bool
    fast_score: Optional[float]
    latency_ms: float


@dataclass
class CascadeDetector:
    """Tiered detector: fast statistics first, full engine on ambiguity.

    green_cap / red_floor delimit the ambiguity band. Defaults chosen so
    the band brackets the 0.45 alarm threshold with margin on both sides.
    """

    green_cap: float = 0.30
    red_floor: float = 0.60
    warmup_windows: int = 6
    _fast: FastBaseline = field(default_factory=lambda: FastBaseline(5), repr=False)
    _engine: object = field(default=None, repr=False)
    _warm_seen: int = field(default=0, repr=False)
    escalations: int = field(default=0, repr=False)
    fast_commits: int = field(default=0, repr=False)

    def _get_engine(self):
        if self._engine is None:
            from az_sentinel_core import SentinelEngine

            self._engine = SentinelEngine(
                nx=18, ny=18, n_fields=10, seed=7, baseline_windows=5
            )
        return self._engine

    def observe(self, window: list[float]) -> CascadeResult:
        """Warm-up: feeds BOTH the fast reference and the engine, so the
        engine's frozen baseline and the fast reference are identical."""
        t0 = time.perf_counter()
        self._fast.observe(window)
        out = self._get_engine().stabilize(window, None)
        self._warm_seen += 1
        ms = (time.perf_counter() - t0) * 1000
        return CascadeResult(
            score=float(out["drift_score"]),
            tier="warmup",
            escalated=True,
            fast_score=None,
            latency_ms=ms,
        )

    def score(self, window: list[float]) -> CascadeResult:
        t0 = time.perf_counter()
        if not self._fast.ready:
            return self.observe(window)
        fast = self._fast.score(window)
        if fast <= self.green_cap or fast >= self.red_floor:
            self.fast_commits += 1
            return CascadeResult(
                score=fast,
                tier="fast",
                escalated=False,
                fast_score=fast,
                latency_ms=(time.perf_counter() - t0) * 1000,
            )
        # Ambiguity band: escalate to the full engine, once.
        out = self._get_engine().stabilize(window, None)
        self.escalations += 1
        return CascadeResult(
            score=float(out["drift_score"]),
            tier="escalated",
            escalated=True,
            fast_score=fast,
            latency_ms=(time.perf_counter() - t0) * 1000,
        )

    @property
    def escalation_rate(self) -> float:
        total = self.escalations + self.fast_commits
        return self.escalations / total if total else 0.0
