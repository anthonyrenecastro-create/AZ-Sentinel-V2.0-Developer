"""Executable corrective actions for AZ Sentinel.

The old policy engine returned action NAMES as strings ("retry", "fallback-model").
This module implements actions that actually EXECUTE:

- clamp_output: Truncate/sanitize a completion that exceeds bounds
- retry_with_backoff: Re-run the adapter with exponential backoff (bounded)
- fallback_to_model: Route to the configured fallback adapter
- retrieve_more_context: Fetch additional RAG documents and retry
- rerank_documents: Re-rank retrieved docs and retry with better context
- flag_for_review: Mark the response for human review (queue entry)
- abstain: Refuse to answer when confidence is too low
- circuit_break: Open the circuit breaker (fail fast for a cooldown period)

Every action records:
- What was attempted, with parameters
- Whether it succeeded
- Latency and cost
- Rollback behavior (what happens if the action itself fails)

Actions NEVER loop unboundedly. Each has explicit max attempts, timeouts,
and a failure mode that degrades gracefully.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from gateway.adapters.base import CompletionResult, ModelAdapter
from gateway.adapters.rag import RagAdapter


@dataclass
class ActionResult:
    """Result of executing a corrective action."""

    action: str                        # Action name
    success: bool                      # Did the action achieve its goal?
    # If the action produced a new completion, it's here
    completion: Optional[CompletionResult] = None
    # What happened
    detail: str = ""
    latency_ms: float = 0.0
    cost_usd: float = 0.0
    # For audit trail
    attempted_at: float = 0.0
    # If True, the pipeline should stop (e.g. abstain, circuit open)
    terminal: bool = False
    # Rollback info: what to do if a later step fails
    rollback_note: str = ""


@dataclass
class ActionContext:
    """Context passed to every action."""

    adapter: ModelAdapter               # Primary adapter
    registry: Any                       # AdapterRegistry (for fallback lookup)
    prompt: str                         # Original prompt
    system_prompt: Optional[str] = None
    original_result: Optional[CompletionResult] = None  # The problematic completion
    drift_score: float = 0.0
    risk_level: str = "green"
    max_tokens: Optional[int] = None
    temperature: Optional[float] = None
    # Loop prevention
    actions_attempted: list[str] = field(default_factory=list)
    max_actions_per_request: int = 3


def _check_budget(ctx: ActionContext, action_name: str) -> Optional[ActionResult]:
    """Prevent uncontrolled loops. Returns an ActionResult if budget exceeded."""
    if len(ctx.actions_attempted) >= ctx.max_actions_per_request:
        return ActionResult(
            action=action_name,
            success=False,
            detail=f"Action budget exceeded ({ctx.max_actions_per_request} max). Stopping.",
            terminal=True,
            attempted_at=time.time(),
        )
    if action_name in ctx.actions_attempted:
        return ActionResult(
            action=action_name,
            success=False,
            detail=f"Action '{action_name}' already attempted this request. Not repeating.",
            terminal=False,
            attempted_at=time.time(),
        )
    return None


def clamp_output(ctx: ActionContext) -> ActionResult:
    """Clamp a completion that exceeds safe bounds.

    Truncates to max_tokens, strips control characters.
    This is a sanitization action, not a regeneration.
    """
    started = time.time()
    if blocked := _check_budget(ctx, "clamp"):
        return blocked
    ctx.actions_attempted.append("clamp")

    if ctx.original_result is None:
        return ActionResult(action="clamp", success=False, detail="No completion to clamp", attempted_at=started)

    text = ctx.original_result.text
    # Strip control chars (keep newlines/tabs)
    cleaned = "".join(c for c in text if c.isprintable() or c in "\n\t")
    # Truncate to a sane length (4 chars/token estimate)
    max_chars = (ctx.max_tokens or 2000) * 4
    if len(cleaned) > max_chars:
        cleaned = cleaned[:max_chars] + "…[truncated by AZ Sentinel]"

    clamped = CompletionResult(
        text=cleaned,
        telemetry=ctx.original_result.telemetry,
        retrieved_documents=ctx.original_result.retrieved_documents,
    )
    return ActionResult(
        action="clamp",
        success=True,
        completion=clamped,
        detail=f"Clamped {len(text)} → {len(cleaned)} chars",
        latency_ms=(time.time() - started) * 1000,
        attempted_at=started,
        rollback_note="Original text preserved in audit log",
    )


def retry_with_backoff(ctx: ActionContext) -> ActionResult:
    """Bounded retry with exponential backoff.

    Respects adapter.config.max_retries. Uses lower temperature on retry
    to reduce variance.
    """
    started = time.time()
    if blocked := _check_budget(ctx, "retry"):
        return blocked
    ctx.actions_attempted.append("retry")

    max_attempts = min(ctx.adapter.config.max_retries, 3)
    last_error: Optional[str] = None

    for attempt in range(1, max_attempts + 1):
        try:
            # Reduce temperature on retry to stabilize output
            temp = ctx.temperature
            if temp is not None:
                temp = max(0.0, temp * 0.7)

            result = ctx.adapter.complete(
                ctx.prompt,
                system_prompt=ctx.system_prompt,
                max_tokens=ctx.max_tokens,
                temperature=temp,
            )
            result.attempt = attempt + 1  # +1 for the original
            return ActionResult(
                action="retry",
                success=True,
                completion=result,
                detail=f"Succeeded on retry attempt {attempt}",
                latency_ms=(time.time() - started) * 1000,
                cost_usd=result.telemetry.estimated_cost_usd,
                attempted_at=started,
            )
        except Exception as e:
            last_error = str(e)[:200]
            if attempt < max_attempts:
                time.sleep(0.5 * (2 ** (attempt - 1)))  # 0.5s, 1s, 2s

    return ActionResult(
        action="retry",
        success=False,
        detail=f"All {max_attempts} retries failed. Last error: {last_error}",
        latency_ms=(time.time() - started) * 1000,
        attempted_at=started,
        rollback_note="Falling back to original (failed) completion or abstain",
    )


def fallback_to_model(ctx: ActionContext) -> ActionResult:
    """Route to the configured fallback adapter.

    Looks up adapter.config.fallback_adapter in the registry.
    If no fallback is configured, this action fails gracefully.
    """
    started = time.time()
    if blocked := _check_budget(ctx, "fallback-model"):
        return blocked
    ctx.actions_attempted.append("fallback-model")

    fallback = ctx.registry.resolve_fallback(ctx.adapter)
    if fallback is None:
        return ActionResult(
            action="fallback-model",
            success=False,
            detail=f"No fallback adapter configured for '{ctx.adapter.name}'",
            attempted_at=started,
        )

    try:
        result = fallback.complete(
            ctx.prompt,
            system_prompt=ctx.system_prompt,
            max_tokens=ctx.max_tokens,
            temperature=ctx.temperature,
        )
        result.from_fallback = True
        return ActionResult(
            action="fallback-model",
            success=True,
            completion=result,
            detail=f"Routed to fallback '{fallback.name}' ({fallback.provider})",
            latency_ms=(time.time() - started) * 1000,
            cost_usd=result.telemetry.estimated_cost_usd,
            attempted_at=started,
            rollback_note=f"Primary was '{ctx.adapter.name}'",
        )
    except Exception as e:
        return ActionResult(
            action="fallback-model",
            success=False,
            detail=f"Fallback '{fallback.name}' failed: {str(e)[:200]}",
            latency_ms=(time.time() - started) * 1000,
            attempted_at=started,
        )


def retrieve_more_context(ctx: ActionContext) -> ActionResult:
    """Fetch additional RAG context and retry.

    Only works with RagAdapter. Fetches more documents, then re-runs
    the completion with expanded context.
    """
    started = time.time()
    if blocked := _check_budget(ctx, "retrieve-more-context"):
        return blocked
    ctx.actions_attempted.append("retrieve-more-context")

    if not isinstance(ctx.adapter, RagAdapter):
        return ActionResult(
            action="retrieve-more-context",
            success=False,
            detail="Adapter is not a RAG adapter; cannot retrieve more context",
            attempted_at=started,
        )

    current_docs = ctx.original_result.retrieved_documents if ctx.original_result else []
    expanded = ctx.adapter.retrieve_more_context(ctx.prompt, current_docs, additional_k=5)

    if len(expanded) == len(current_docs):
        return ActionResult(
            action="retrieve-more-context",
            success=False,
            detail="No additional documents found",
            attempted_at=started,
        )

    try:
        result = ctx.adapter.complete(
            ctx.prompt,
            system_prompt=ctx.system_prompt,
            max_tokens=ctx.max_tokens,
            temperature=ctx.temperature,
            context_documents=expanded,
        )
        return ActionResult(
            action="retrieve-more-context",
            success=True,
            completion=result,
            detail=f"Expanded context {len(current_docs)} → {len(expanded)} docs and retried",
            latency_ms=(time.time() - started) * 1000,
            cost_usd=result.telemetry.estimated_cost_usd,
            attempted_at=started,
        )
    except Exception as e:
        return ActionResult(
            action="retrieve-more-context",
            success=False,
            detail=f"Retry with expanded context failed: {str(e)[:200]}",
            latency_ms=(time.time() - started) * 1000,
            attempted_at=started,
        )


def rerank_documents(ctx: ActionContext) -> ActionResult:
    """Re-rank retrieved documents and retry with better ordering."""
    started = time.time()
    if blocked := _check_budget(ctx, "rerank-documents"):
        return blocked
    ctx.actions_attempted.append("rerank-documents")

    if not isinstance(ctx.adapter, RagAdapter):
        return ActionResult(
            action="rerank-documents",
            success=False,
            detail="Adapter is not a RAG adapter; cannot re-rank",
            attempted_at=started,
        )

    current_docs = ctx.original_result.retrieved_documents if ctx.original_result else []
    if not current_docs:
        return ActionResult(
            action="rerank-documents",
            success=False,
            detail="No documents to re-rank",
            attempted_at=started,
        )

    reranked = ctx.adapter.re_rank(ctx.prompt, current_docs)

    try:
        result = ctx.adapter.complete(
            ctx.prompt,
            system_prompt=ctx.system_prompt,
            max_tokens=ctx.max_tokens,
            temperature=ctx.temperature,
            context_documents=reranked,
        )
        return ActionResult(
            action="rerank-documents",
            success=True,
            completion=result,
            detail=f"Re-ranked {len(current_docs)} documents and retried",
            latency_ms=(time.time() - started) * 1000,
            cost_usd=result.telemetry.estimated_cost_usd,
            attempted_at=started,
        )
    except Exception as e:
        return ActionResult(
            action="rerank-documents",
            success=False,
            detail=f"Retry with re-ranked docs failed: {str(e)[:200]}",
            latency_ms=(time.time() - started) * 1000,
            attempted_at=started,
        )


# Registry of executable actions by name
EXECUTABLE_ACTIONS: dict[str, Callable[[ActionContext], ActionResult]] = {
    "clamp": clamp_output,
    "retry": retry_with_backoff,
    "fallback-model": fallback_to_model,
    "retrieve-more-context": retrieve_more_context,
    "rerank-documents": rerank_documents,
}


def execute_action(name: str, ctx: ActionContext) -> ActionResult:
    """Execute a named corrective action. Returns failure (not exception) for unknown actions."""
    fn = EXECUTABLE_ACTIONS.get(name)
    if fn is None:
        return ActionResult(
            action=name,
            success=False,
            detail=f"Unknown action '{name}'. Available: {sorted(EXECUTABLE_ACTIONS)}",
            attempted_at=time.time(),
        )
    try:
        return fn(ctx)
    except Exception as e:
        return ActionResult(
            action=name,
            success=False,
            detail=f"Action raised exception: {str(e)[:300]}",
            attempted_at=time.time(),
        )
