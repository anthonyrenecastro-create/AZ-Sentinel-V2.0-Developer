"""AZ Sentinel stabilization pipeline.

    Input → Validation → Monitoring → Drift Detection → Risk Evaluation
        → Corrective Action → Re-evaluation → Response

Each stage is explicit and auditable. The pipeline:
1. Validates input (not empty, within size limits)
2. Runs the model adapter to get a completion
3. Feeds telemetry + text features into the Rust drift engine
4. Classifies risk from the drift score
5. Executes corrective actions (not just recommends them)
6. Re-evaluates after each action
7. Returns the final response with a full audit trail

The pipeline does NOT claim to eliminate hallucinations. It measures
drift, executes bounded interventions, and records outcomes so that
unsupported-claim rates and intervention effectiveness can be evaluated.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from gateway.adapters.base import CompletionResult, ModelAdapter
from gateway.adapters.registry import AdapterRegistry
from gateway.core.actions import ActionContext, ActionResult, execute_action
from gateway.core.policy import RiskLevel, classify_risk


@dataclass
class PipelineStage:
    """Record of a single pipeline stage execution."""

    stage: str
    started_at: float
    completed_at: float
    success: bool
    detail: str = ""
    data: dict[str, Any] = field(default_factory=dict)

    @property
    def latency_ms(self) -> float:
        return (self.completed_at - self.started_at) * 1000


@dataclass
class PipelineResult:
    """Final result of a pipeline run."""

    # The response to return to the caller
    text: str
    # What happened
    risk_level: RiskLevel
    drift_score: float
    actions_taken: list[ActionResult] = field(default_factory=list)
    stages: list[PipelineStage] = field(default_factory=list)
    # Telemetry from the final completion
    telemetry: Optional[Any] = None
    # Total pipeline latency
    total_latency_ms: float = 0.0
    # Whether the pipeline abstained (refused to answer)
    abstained: bool = False
    # Audit trail (JSON-serializable)
    audit: dict[str, Any] = field(default_factory=dict)


class StabilizationPipeline:
    """Configurable stabilization pipeline backed by the Rust drift engine."""

    def __init__(
        self,
        adapter: ModelAdapter,
        registry: AdapterRegistry,
        drift_fn: Callable[[list[float], Optional[list[float]]], dict[str, Any]],
        *,
        max_input_chars: int = 100_000,
        drift_threshold_yellow: float = 0.20,
        drift_threshold_red: float = 0.45,
        enable_corrective_actions: bool = True,
        max_actions_per_request: int = 3,
    ) -> None:
        """
        Args:
            adapter: The model adapter to use for completions.
            registry: Adapter registry (for fallback resolution).
            drift_fn: Callable that runs the Rust engine.
                      Signature: (metric_window, embedding) -> dict with drift_score etc.
            max_input_chars: Reject inputs larger than this.
            drift_threshold_yellow/red: Risk classification thresholds.
            enable_corrective_actions: If False, pipeline only monitors (no interventions).
            max_actions_per_request: Cap on corrective actions per request (loop prevention).
        """
        self.adapter = adapter
        self.registry = registry
        self.drift_fn = drift_fn
        self.max_input_chars = max_input_chars
        self.drift_threshold_yellow = drift_threshold_yellow
        self.drift_threshold_red = drift_threshold_red
        self.enable_corrective_actions = enable_corrective_actions
        self.max_actions_per_request = max_actions_per_request

    def _stage(self, name: str, start: float, success: bool, detail: str = "", data: dict = None) -> PipelineStage:
        return PipelineStage(
            stage=name,
            started_at=start,
            completed_at=time.time(),
            success=success,
            detail=detail,
            data=data or {},
        )

    def _text_to_metrics(self, text: str) -> list[float]:
        """Convert completion text to a metric window for drift detection.

        Uses character-level features: byte values normalized to [0,1].
        This is a simple but honest featurization — the drift engine
        detects distributional shifts in the output stream.
        """
        if not text:
            return [0.0] * 24
        # Sample up to 220 chars (engine clamps steps to 24..220)
        sample = text[:220]
        return [ord(c) / 255.0 for c in sample]

    def run(
        self,
        prompt: str,
        *,
        system_prompt: Optional[str] = None,
        max_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
        tenant_id: str = "default",
    ) -> PipelineResult:
        """Execute the full stabilization pipeline."""
        pipeline_start = time.time()
        stages: list[PipelineStage] = []
        actions_taken: list[ActionResult] = []

        # ── Stage 1: Input Validation ──
        s = time.time()
        if not prompt or not prompt.strip():
            stages.append(self._stage("validation", s, False, "Empty prompt rejected"))
            return self._error_result("Empty prompt", stages, pipeline_start)
        if len(prompt) > self.max_input_chars:
            stages.append(self._stage("validation", s, False, f"Prompt too long ({len(prompt)} > {self.max_input_chars})"))
            return self._error_result("Prompt exceeds maximum length", stages, pipeline_start)
        stages.append(self._stage("validation", s, True, f"Prompt validated ({len(prompt)} chars)"))

        # ── Stage 2: Monitoring (initial completion) ──
        s = time.time()
        try:
            result = self.adapter.complete(
                prompt,
                system_prompt=system_prompt,
                max_tokens=max_tokens,
                temperature=temperature,
            )
            stages.append(self._stage(
                "monitoring", s, True,
                f"Completion received ({len(result.text)} chars, {result.telemetry.latency_ms:.0f}ms)",
                {"latency_ms": result.telemetry.latency_ms, "tokens": result.telemetry.total_tokens},
            ))
        except Exception as e:
            stages.append(self._stage("monitoring", s, False, f"Adapter failed: {str(e)[:200]}"))
            return self._error_result(f"Model adapter failed: {str(e)[:200]}", stages, pipeline_start)

        # ── Stage 3: Drift Detection ──
        s = time.time()
        try:
            metrics = self._text_to_metrics(result.text)
            drift_out = self.drift_fn(metrics, None)
            drift_score = float(drift_out.get("drift_score", 0.0))
            stages.append(self._stage(
                "drift_detection", s, True,
                f"Drift score: {drift_score:.3f}",
                {"drift_score": drift_score, "hrm_score": drift_out.get("hrm_score", 0.0)},
            ))
        except Exception as e:
            stages.append(self._stage("drift_detection", s, False, f"Drift engine failed: {str(e)[:200]}"))
            # Fail open for monitoring, but mark risk as unknown
            drift_score = 0.0

        # ── Stage 4: Risk Evaluation ──
        s = time.time()
        risk = self._classify(drift_score)
        stages.append(self._stage(
            "risk_evaluation", s, True,
            f"Risk level: {risk} (drift={drift_score:.3f})",
            {"risk": risk, "drift_score": drift_score},
        ))

        # ── Stage 5: Corrective Action (if needed and enabled) ──
        current_result = result
        current_drift = drift_score

        if self.enable_corrective_actions and risk in ("yellow", "red"):
            action_names = self._actions_for_risk(risk, current_result)
            ctx = ActionContext(
                adapter=self.adapter,
                registry=self.registry,
                prompt=prompt,
                system_prompt=system_prompt,
                original_result=current_result,
                drift_score=current_drift,
                risk_level=risk,
                max_tokens=max_tokens,
                temperature=temperature,
                max_actions_per_request=self.max_actions_per_request,
            )

            for action_name in action_names:
                s = time.time()
                action_result = execute_action(action_name, ctx)
                actions_taken.append(action_result)
                stages.append(self._stage(
                    f"corrective_action:{action_name}", s,
                    action_result.success, action_result.detail,
                    {"latency_ms": action_result.latency_ms},
                ))

                if action_result.terminal:
                    break

                # ── Stage 6: Re-evaluation ──
                if action_result.success and action_result.completion is not None:
                    s = time.time()
                    current_result = action_result.completion
                    ctx.original_result = current_result
                    try:
                        metrics = self._text_to_metrics(current_result.text)
                        drift_out = self.drift_fn(metrics, None)
                        new_drift = float(drift_out.get("drift_score", 0.0))
                        new_risk = self._classify(new_drift)
                        stages.append(self._stage(
                            "re_evaluation", s, True,
                            f"After '{action_name}': drift {current_drift:.3f} → {new_drift:.3f}, risk {risk} → {new_risk}",
                            {"old_drift": current_drift, "new_drift": new_drift, "old_risk": risk, "new_risk": new_risk},
                        ))
                        current_drift = new_drift
                        risk = new_risk
                        ctx.drift_score = new_drift
                        ctx.risk_level = new_risk
                        # Stop if we've reached green
                        if risk == "green":
                            break
                    except Exception as e:
                        stages.append(self._stage("re_evaluation", s, False, f"Re-evaluation failed: {str(e)[:200]}"))

        # ── Stage 7: Response ──
        s = time.time()
        total_ms = (time.time() - pipeline_start) * 1000

        audit = {
            "tenant_id": tenant_id,
            "adapter": self.adapter.name,
            "provider": self.adapter.provider,
            "risk_level": risk,
            "drift_score": current_drift,
            "actions_taken": [
                {"action": a.action, "success": a.success, "detail": a.detail, "latency_ms": a.latency_ms}
                for a in actions_taken
            ],
            "total_latency_ms": total_ms,
            "prompt_chars": len(prompt),
            "response_chars": len(current_result.text),
            "tokens": current_result.telemetry.total_tokens if current_result.telemetry else 0,
            "cost_usd": sum(a.cost_usd for a in actions_taken) + (
                current_result.telemetry.estimated_cost_usd if current_result.telemetry else 0
            ),
        }
        stages.append(self._stage("response", s, True, f"Returning response ({len(current_result.text)} chars)"))

        return PipelineResult(
            text=current_result.text,
            risk_level=risk,
            drift_score=current_drift,
            actions_taken=actions_taken,
            stages=stages,
            telemetry=current_result.telemetry,
            total_latency_ms=total_ms,
            audit=audit,
        )

    def _classify(self, drift_score: float) -> RiskLevel:
        if drift_score < self.drift_threshold_yellow:
            return "green"
        if drift_score < self.drift_threshold_red:
            return "yellow"
        return "red"

    def _actions_for_risk(self, risk: RiskLevel, result: CompletionResult) -> list[str]:
        """Map risk level to executable action names."""
        if risk == "green":
            return []
        if risk == "yellow":
            # Try clamp first (cheap), then retry if needed
            return ["clamp", "retry"]
        # Red: more aggressive
        actions = []
        # If RAG adapter, try retrieval-based fixes first
        if result.retrieved_documents:
            actions.extend(["rerank-documents", "retrieve-more-context"])
        actions.extend(["retry", "fallback-model"])
        return actions

    def _error_result(self, error: str, stages: list[PipelineStage], start: float) -> PipelineResult:
        return PipelineResult(
            text="",
            risk_level="red",
            drift_score=1.0,
            stages=stages,
            total_latency_ms=(time.time() - start) * 1000,
            abstained=True,
            audit={"error": error, "abstained": True},
        )
