"""Adapter registry and factory for AZ Sentinel.

Central registry mapping provider names to adapter classes.
Create adapters from config dicts (e.g. loaded from YAML/env).
"""

from __future__ import annotations

from typing import Any, Callable, Optional

from gateway.adapters.base import AdapterConfig, ModelAdapter
from gateway.adapters.gemini import GeminiAdapter
from gateway.adapters.http import HttpAdapter
from gateway.adapters.ollama import OllamaAdapter
from gateway.adapters.openai import OpenAIAdapter
from gateway.adapters.rag import RagAdapter, RetrieverFn

_ADAPTER_CLASSES: dict[str, type[ModelAdapter]] = {
    "openai": OpenAIAdapter,
    "gemini": GeminiAdapter,
    "ollama": OllamaAdapter,
    "http": HttpAdapter,
}


def create_adapter(config: AdapterConfig) -> ModelAdapter:
    """Create an adapter from an AdapterConfig."""
    cls = _ADAPTER_CLASSES.get(config.provider)
    if cls is None:
        raise ValueError(
            f"Unknown provider '{config.provider}'. "
            f"Available: {sorted(_ADAPTER_CLASSES)}"
        )
    return cls(config)


def create_adapter_from_dict(d: dict[str, Any]) -> ModelAdapter:
    """Create an adapter from a plain dict (e.g. parsed YAML)."""
    config = AdapterConfig(
        name=d["name"],
        provider=d["provider"],
        endpoint=d.get("endpoint"),
        api_key=d.get("api_key"),
        model=d.get("model"),
        timeout_seconds=d.get("timeout_seconds", 30.0),
        max_retries=d.get("max_retries", 2),
        log_prompts=d.get("log_prompts", False),
        log_completions=d.get("log_completions", False),
        cost_per_1k_input_tokens=d.get("cost_per_1k_input_tokens", 0.0),
        cost_per_1k_output_tokens=d.get("cost_per_1k_output_tokens", 0.0),
        fallback_adapter=d.get("fallback_adapter"),
        extra=d.get("extra", {}),
    )
    return create_adapter(config)


def wrap_with_rag(
    base: ModelAdapter,
    retriever: RetrieverFn,
    top_k: int = 5,
    name: Optional[str] = None,
) -> RagAdapter:
    """Wrap an existing adapter with RAG retrieval."""
    config = AdapterConfig(
        name=name or f"{base.name}-rag",
        provider="rag",
        timeout_seconds=base.config.timeout_seconds,
        max_retries=base.config.max_retries,
        log_prompts=base.config.log_prompts,
        log_completions=base.config.log_completions,
        fallback_adapter=base.config.fallback_adapter,
    )
    return RagAdapter(base, retriever, config=config, top_k=top_k)


class AdapterRegistry:
    """Holds named adapters and resolves fallback chains."""

    def __init__(self) -> None:
        self._adapters: dict[str, ModelAdapter] = {}

    def register(self, adapter: ModelAdapter) -> None:
        if adapter.name in self._adapters:
            raise ValueError(f"Adapter '{adapter.name}' already registered")
        self._adapters[adapter.name] = adapter

    def get(self, name: str) -> ModelAdapter:
        adapter = self._adapters.get(name)
        if adapter is None:
            raise KeyError(f"No adapter registered as '{name}'")
        return adapter

    def resolve_fallback(self, adapter: ModelAdapter) -> Optional[ModelAdapter]:
        """Get the fallback adapter for a given adapter, if configured."""
        fb_name = adapter.config.fallback_adapter
        if fb_name:
            return self._adapters.get(fb_name)
        return None

    def names(self) -> list[str]:
        return list(self._adapters.keys())

    def health_check_all(self) -> dict[str, dict[str, Any]]:
        return {name: a.health_check() for name, a in self._adapters.items()}
