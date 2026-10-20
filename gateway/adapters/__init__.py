"""AZ Sentinel V2.0 Developer — Model Provider Adapters.

Each adapter wraps a model provider (OpenAI, Gemini, Ollama, generic HTTP, RAG)
behind a uniform interface that captures telemetry for the stabilization pipeline:

    Input → Validation → Monitoring → Drift Detection → Risk Evaluation
        → Corrective Action → Re-evaluation → Response

Adapters do NOT make stabilization decisions. They:
1. Send prompts to the provider and capture completions
2. Record telemetry (latency, token usage, confidence proxies)
3. Expose hooks for corrective actions (retry, fallback, re-rank)

Privacy: adapters respect the gateway's privacy controls. Prompt/completion
logging is opt-in per tenant and never enabled by default.
"""

from gateway.adapters.base import (
    ModelAdapter,
    AdapterConfig,
    CompletionResult,
    TelemetryCapture,
)
from gateway.adapters.openai import OpenAIAdapter
from gateway.adapters.gemini import GeminiAdapter
from gateway.adapters.ollama import OllamaAdapter
from gateway.adapters.http import HttpAdapter
from gateway.adapters.rag import RagAdapter
from gateway.adapters.registry import (
    AdapterRegistry,
    create_adapter,
    create_adapter_from_dict,
    wrap_with_rag,
)

__all__ = [
    "ModelAdapter",
    "AdapterConfig",
    "CompletionResult",
    "TelemetryCapture",
    "OpenAIAdapter",
    "GeminiAdapter",
    "OllamaAdapter",
    "HttpAdapter",
    "RagAdapter",
    "AdapterRegistry",
    "create_adapter",
    "create_adapter_from_dict",
    "wrap_with_rag",
]
