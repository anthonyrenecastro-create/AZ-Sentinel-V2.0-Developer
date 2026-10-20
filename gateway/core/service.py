from typing import Any
from dataclasses import dataclass, field
from threading import Lock

from az_sentinel_core import SentinelEngine

from gateway.core.config import GatewaySettings, load_settings
from gateway.core.policy import actions_for_risk, classify_risk, enforce_circuit_breaker
from gateway.core.schemas import FeedbackRequest, StabilizeRequest, StabilizeResponse
from gateway.core.store import FeedbackRecord


BASELINE_DIAGNOSTIC_KEYS = (
    "baseline_ready",
    "baseline_drift",
    "level_shift",
    "scale_shift",
    "psi",
    "embedding_shift",
    "hrm_score",
    # HRM expansion: data-coupled mesh diagnostics
    "mesh_coherence",
    "persistent_genus",
    "data_plasticity",
)


class TenantLimitError(Exception):
    """Raised when a new tenant would exceed MAX_TENANTS."""


@dataclass
class TenantRuntime:
    engine: SentinelEngine
    spike_streak: int = 0
    lock: Lock = field(default_factory=Lock)


class StabilizationService:
    def __init__(self) -> None:
        self.settings: GatewaySettings = load_settings()
        self._lock = Lock()
        self._tenants: dict[str, TenantRuntime] = {}
        self._store: Any = None  # lazy: make_store(self.settings.db_dsn or None, ...)
        # Bounded registry of recent stabilize predictions so /v1/feedback can
        # join feedback against what was actually predicted (drift_score,
        # risk_level, actions) at feedback time.
        self._predictions: dict[str, dict[str, Any]] = {}

    @property
    def store(self) -> Any:
        if self._store is None:
            from gateway.core.store_pg import make_store

            self._store = make_store(self.settings.db_dsn or None, self.settings.sqlite_path)
        return self._store

    def _register_prediction(self, request_id: str, record: dict[str, Any]) -> None:
        with self._lock:
            if len(self._predictions) >= 4096:
                # FIFO eviction: dicts preserve insertion order.
                self._predictions.pop(next(iter(self._predictions)))
            self._predictions[request_id] = record

    def record_feedback(self, req: FeedbackRequest) -> int:
        """Persist feedback joined against the stabilize prediction registry.

        Outcome taxonomy (per FeedbackRecord: correct / false_positive /
        false_negative / partial):
          - corrected=True and predicted red/yellow -> "correct"
            (the flag led to a needed correction)
          - corrected=True and predicted green   -> "false_negative"
            (drift was missed)
          - corrected=False                      -> "correct"
        When the prediction is not in the registry (service restart, unknown
        ID) the record still persists, flagged in notes; drift_score stays
        0.0 rather than inventing a value — the false-positive rate math only
        aggregates outcomes, so the placeholder cannot corrupt it.
        """
        with self._lock:
            pred = self._predictions.get(req.request_id)
        known = pred is not None and pred.get("tenant_id") == req.tenant_id
        effective_risk = (
            req.observed_risk_level or (pred["risk_level"] if pred else None) or "unknown"
        )
        if req.corrected and effective_risk == "green":
            outcome = "false_negative"
        elif req.corrected and effective_risk == "unknown":
            outcome = "partial"
        else:
            outcome = "correct"
        notes = f"correction_score={req.correction_score}"
        if not known:
            notes += "; prediction_not_registered"
        if req.metadata:
            notes += f"; metadata={req.metadata}"
        record = FeedbackRecord(
            tenant_id=req.tenant_id,
            request_id=req.request_id,
            drift_score=float(pred["drift_score"]) if known else 0.0,
            risk_level=str(pred["risk_level"]) if known else effective_risk,
            actions_taken=list(pred["actions"]) if known else [],
            outcome=outcome,
            reviewer=str(req.metadata.get("reviewer", "api")) if req.metadata else "api",
            notes=notes,
        )
        return self.store.record_feedback(record)

    def _tenant_runtime(self, tenant_id: str) -> TenantRuntime:
        with self._lock:
            runtime = self._tenants.get(tenant_id)
            if runtime is None:
                if len(self._tenants) >= self.settings.max_tenants:
                    raise TenantLimitError(
                        f"tenant limit reached (MAX_TENANTS={self.settings.max_tenants})"
                    )
                runtime = TenantRuntime(
                    engine=SentinelEngine(
                        nx=18,
                        ny=18,
                        n_fields=10,
                        seed=self.settings.default_seed,
                        baseline_windows=self.settings.baseline_windows,
                    ),
                )
                self._tenants[tenant_id] = runtime
            return runtime

    def _bounded_metric_window(self, req: StabilizeRequest) -> list[float]:
        window = req.metric_window
        if len(window) > self.settings.max_metric_window:
            raise ValueError(
                f"metric_window exceeds MAX_METRIC_WINDOW={self.settings.max_metric_window}"
            )

        requested_steps = int(req.metadata.get("step_cap", len(window)))
        requested_steps = max(24, requested_steps)
        budget_steps = int(req.metadata.get("compute_budget_steps", requested_steps))
        capped_steps = min(requested_steps, budget_steps, self.settings.max_compute_steps)

        if capped_steps < 24:
            raise ValueError("compute budget must allow at least 24 steps")

        if len(window) <= capped_steps:
            return list(window)

        # Uniform downsample to honor cost controls while keeping bounded behavior.
        span = len(window) - 1
        out: list[float] = []
        for i in range(capped_steps):
            idx = round(i * span / (capped_steps - 1))
            out.append(float(window[idx]))
        return out

    def stabilize(self, req: StabilizeRequest, tenant_key: str | None = None) -> StabilizeResponse:
        # tenant_key lets the caller namespace engine state (e.g. per workspace) so one
        # caller can't influence another's baseline by reusing its tenant_id.
        runtime = self._tenant_runtime(tenant_key or req.tenant_id)
        metric_window = self._bounded_metric_window(req)

        # The Rust engine is stateful (&mut self); serialize calls per tenant so concurrent
        # requests can't collide inside the extension.
        with runtime.lock:
            out: dict[str, Any] = runtime.engine.stabilize(
                metric_window=metric_window,
                embedding=req.embedding,
            )

            drift_score = float(out["drift_score"])
            if drift_score >= self.settings.drift_spike_threshold:
                runtime.spike_streak += 1
            else:
                runtime.spike_streak = 0
            spike_streak = runtime.spike_streak

        risk = classify_risk(drift_score)
        breaker_open = spike_streak >= self.settings.breaker_trip_count

        actions = actions_for_risk(risk)
        actions = enforce_circuit_breaker(actions, breaker_open)

        self._register_prediction(
            req.request_id,
            {
                "tenant_id": req.tenant_id,
                "drift_score": drift_score,
                "risk_level": str(risk),
                "actions": list(actions),
            },
        )

        return StabilizeResponse(
            request_id=req.request_id,
            stabilized_vector=[float(x) for x in out["stabilized_vector"]],
            drift_score=drift_score,
            risk_level=risk,
            actions=actions,
            diagnostics={
                "euler_chi": float(out.get("euler_chi", 0.0)),
                "genus": float(out.get("genus", 0.0)),
                "beta0": float(out.get("beta0", 0.0)),
                "beta1": float(out.get("beta1", 0.0)),
                "energy_level": float(out.get("energy_level", 0.0)),
                "stress_level": float(out.get("stress_level", 0.0)),
                "drift_ema": float(out.get("drift_ema", drift_score)),
                "drift_trend": float(out.get("drift_trend", 0.0)),
                "topology_volatility": float(out.get("topology_volatility", 0.0)),
                "surgery_rate": float(out.get("surgery_rate", 0.0)),
                "surgery_total": float(out.get("surgery_total", 0.0)),
                "breaker_open": 1.0 if breaker_open else 0.0,
                "spike_streak": float(spike_streak),
                "effective_window": float(len(metric_window)),
                **{key: float(out.get(key, 0.0)) for key in BASELINE_DIAGNOSTIC_KEYS},
            },
        )

    def reset_baseline(self, tenant_id: str) -> bool:
        with self._lock:
            runtime = self._tenants.get(tenant_id)
        if runtime is None:
            return False
        with runtime.lock:
            runtime.engine.reset_baseline()
            runtime.spike_streak = 0
        return True
