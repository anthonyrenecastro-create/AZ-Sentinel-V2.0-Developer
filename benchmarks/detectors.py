"""Conventional drift detectors for AZ Sentinel benchmarking.

Implements the classical baselines the Sentinel engine is compared against,
each exposing the same interface: observe() during warm-up, then score()
per window returning a drift signal in [0, 1].

- ZScoreDetector: window mean z-score vs baseline, mapped through tanh.
- EWMADetector: exponentially weighted moving average chart (each window mean
  updates the EWMA; alarm distance normalized to [0,1]).
- CUSUMDetector: two-sided cumulative sum on window means.
- PSIDetector: population stability index vs the frozen baseline histogram,
  the same statistics family the engine's baseline uses — included so the
  comparison to the engine is apples-to-apples on the statistic itself.
"""

from __future__ import annotations

import math
from typing import Optional


def _mean(xs: list[float]) -> float:
    return sum(xs) / max(1, len(xs))


def _std(xs: list[float], mu: Optional[float] = None) -> float:
    if not xs:
        return 0.0
    m = _mean(xs) if mu is None else mu
    var = sum((x - m) ** 2 for x in xs) / len(xs)
    return math.sqrt(var)


class Detector:
    """Interface shared by all benchmark detectors."""

    name = "base"

    def observe(self, window: list[float]) -> None:
        raise NotImplementedError

    def score(self, window: list[float]) -> float:
        raise NotImplementedError


class ZScoreDetector(Detector):
    name = "z-score"

    def __init__(self) -> None:
        self.samples: list[float] = []
        self.mu = 0.0
        self.sigma = 1.0

    def observe(self, window: list[float]) -> None:
        self.samples.extend(window)
        if self.samples:
            self.mu = _mean(self.samples)
            self.sigma = max(_std(self.samples, self.mu), 1e-6)

    def score(self, window: list[float]) -> float:
        if not window:
            return 0.0
        z = abs(_mean(window) - self.mu) / self.sigma
        return math.tanh(z / 3.0)  # z=3 -> ~0.76, z=6 -> ~0.96


class EWMADetector(Detector):
    name = "ewma"

    def __init__(self, lam: float = 0.2, control_limit: float = 3.0) -> None:
        self.lam = lam
        self.control_limit = control_limit
        self.mu = 0.0
        self.sigma = 1.0
        self.z: Optional[float] = None
        self.n_seen = 0

    def observe(self, window: list[float]) -> None:
        m = _mean(window)
        if self.z is None:
            self.z = m
            self.mu = m
            self.sigma = max(_std(window, m), 1e-6)
            self.n_seen = 1
            return
        self.z = self.lam * m + (1 - self.lam) * self.z
        self.n_seen += 1
        # Re-estimate center/scale from running stats (simple, honest)
        self.mu = 0.9 * self.mu + 0.1 * m

    def score(self, window: list[float]) -> float:
        m = _mean(window)
        if self.z is None:
            self.observe(window)
            return 0.0
        self.z = self.lam * m + (1 - self.lam) * self.z
        # EWMA chart sigma shrinks with sqrt(lam/(2-lam))
        ewma_sigma = self.sigma * math.sqrt(self.lam / (2 - self.lam))
        dist = abs(self.z - self.mu) / max(ewma_sigma, 1e-6)
        return math.tanh(dist / self.control_limit)


class CUSUMDetector(Detector):
    name = "cusum"

    def __init__(self, k: float = 0.5, h: float = 5.0) -> None:
        self.k = k  # slack, in sigma units
        self.h = h  # decision interval, in sigma units
        self.mu = 0.0
        self.sigma = 1.0
        self.s_hi = 0.0
        self.s_lo = 0.0
        self.samples: list[float] = []

    def observe(self, window: list[float]) -> None:
        self.samples.extend(window)
        if self.samples:
            self.mu = _mean(self.samples)
            self.sigma = max(_std(self.samples, self.mu), 1e-6)

    def score(self, window: list[float]) -> float:
        m = _mean(window)
        z = (m - self.mu) / self.sigma
        self.s_hi = max(0.0, self.s_hi + z - self.k)
        self.s_lo = min(0.0, self.s_lo + z + self.k)
        worst = max(self.s_hi, -self.s_lo)
        return math.tanh(worst / self.h)


class PSIDetector(Detector):
    name = "psi"

    EDGES = [-2.0, -1.0, -0.5, 0.0, 0.5, 1.0, 2.0]

    def __init__(self) -> None:
        self.mu = 0.0
        self.sigma = 1.0
        self.ref_bins: Optional[list[float]] = None
        self.samples: list[float] = []

    def _bins(self, window: list[float]) -> list[float]:
        counts = [0] * 8
        for x in window:
            z = (x - self.mu) / self.sigma
            idx = 0
            while idx < 7 and z > self.EDGES[idx]:
                idx += 1
            counts[idx] += 1
        n = max(1, len(window))
        return [(c + 0.5) / (n + 4.0) for c in counts]

    def observe(self, window: list[float]) -> None:
        self.samples.extend(window)
        if self.samples:
            self.mu = _mean(self.samples)
            self.sigma = max(_std(self.samples, self.mu), 1e-6)
            self.ref_bins = self._bins(self.samples)

    def score(self, window: list[float]) -> float:
        if self.ref_bins is None:
            self.observe(window)
            return 0.0
        cur = self._bins(window)
        psi = sum((c - r) * math.log(c / r) for c, r in zip(cur, self.ref_bins))
        psi = max(0.0, psi)
        # Conventional PSI alarm at 0.25; map to [0,1]
        return math.tanh(psi / 0.25)


DETECTORS: dict[str, type[Detector]] = {
    ZScoreDetector.name: ZScoreDetector,
    EWMADetector.name: EWMADetector,
    CUSUMDetector.name: CUSUMDetector,
    PSIDetector.name: PSIDetector,
}
