"""Base adapter interface for AZ Sentinel model providers.

All adapters implement ModelAdapter. The stabilization pipeline calls
adapter.complete() and receives a CompletionResult with telemetry attached.
Corrective actions (retry, fallback, re-rank) are executed through the
adapter's own methods, not as strings in a JSON response.
"""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Optional


@dataclass
class AdapterConfig:
    """Configuration for a model adapter."""

    name: str                          # Unique adapter name (e.g. "openai-primary")
    provider: str                      # Provider type: openai, gemini, ollama, http, rag
    # Connection
    endpoint: Optional[str] = None     # Base URL (defaults per provider)
    api_key: Optional[str] = None      # Never logged; read from env/secret store
    model: Optional[str] = None        # Model identifier
    timeout_seconds: float = 30.0
    max_retries: int = 2               # Bounded retry (prevents uncontrolled loops)
    # Privacy controls (explicit opt-in)
    log_prompts: bool = False          # Log prompt text (default OFF)
    log_completions: bool = False      # Log completion text (default OFF)
    # Cost tracking
    cost_per_1k_input_tokens: float = 0.0
    cost_per_1k_output_tokens: float = 0.0
    # Fallback chain
    fallback_adapter: Optional[str] = None  # Name of fallback adapter
    # Extra provider-specific settings
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class TelemetryCapture:
    """Telemetry captured from a single completion."""

    latency_ms: float
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    # Confidence proxies (provider-dependent, may be 0 if unavailable)
    logprob_mean: float = 0.0          # Mean token logprob (when available)
    # Cost
    estimated_cost_usd: float = 0.0
    # Raw provider response metadata (no prompt/completion text unless opted in)
    provider: str = ""
    model: str = ""
    finish_reason: str = ""
    # Timestamps
    started_at: float = 0.0
    completed_at: float = 0.0


@dataclass
class CompletionResult:
    """Result of a model completion with telemetry."""

    text: str
    telemetry: TelemetryCapture
    # For RAG adapters
    retrieved_documents: list[dict[str, Any]] = field(default_factory=list)
    # Raw provider response (for debugging, subject to privacy controls)
    raw: Optional[dict[str, Any]] = None
    # Whether this result came from a fallback adapter
    from_fallback: bool = False
    # Attempt count (1 = first try)
    attempt: int = 1


class ModelAdapter(ABC):
    """Abstract base for all model provider adapters."""

    def __init__(self, config: AdapterConfig) -> None:
        self.config = config
        self._validate_config()

    def _validate_config(self) -> None:
        if self.config.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        if self.config.max_retries < 0:
            raise ValueError("max_retries cannot be negative")
        if self.config.max_retries > 5:
            raise ValueError("max_retries capped at 5 to prevent runaway loops")

    @property
    def name(self) -> str:
        return self.config.name

    @property
    def provider(self) -> str:
        return self.config.provider

    @abstractmethod
    def complete(
        self,
        prompt: str,
        *,
        system_prompt: Optional[str] = None,
        max_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
        context_documents: Optional[list[dict[str, Any]]] = None,
    ) -> CompletionResult:
        """Send a prompt and return the completion with telemetry.

        This is the single entry point. Implementations must:
        - Enforce timeout_seconds
        - Capture latency, token usage, and confidence proxies
        - Respect log_prompts/log_completions privacy flags
        - NOT retry internally (retry is a pipeline-level corrective action)
        """
        ...

    def estimate_tokens(self, text: str) -> int:
        """Rough token estimate (4 chars/token). Override for accuracy."""
        return max(1, len(text) // 4)

    def health_check(self) -> dict[str, Any]:
        """Lightweight connectivity check. Returns status dict."""
        return {"adapter": self.name, "provider": self.provider, "status": "unknown"}

    def _build_telemetry(
        self,
        started_at: float,
        prompt: str,
        completion_text: str,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        logprob_mean: float = 0.0,
        finish_reason: str = "",
    ) -> TelemetryCapture:
        completed_at = time.time()
        pt = prompt_tokens or self.estimate_tokens(prompt)
        ct = completion_tokens or self.estimate_tokens(completion_text)
        cost = (
            pt / 1000 * self.config.cost_per_1k_input_tokens
            + ct / 1000 * self.config.cost_per_1k_output_tokens
        )
        return TelemetryCapture(
            latency_ms=(completed_at - started_at) * 1000,
            prompt_tokens=pt,
            completion_tokens=ct,
            total_tokens=pt + ct,
            logprob_mean=logprob_mean,
            estimated_cost_usd=cost,
            provider=self.provider,
            model=self.config.model or "",
            finish_reason=finish_reason,
            started_at=started_at,
            completed_at=completed_at,
        )
