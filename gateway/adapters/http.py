"""Generic HTTP model endpoint adapter for AZ Sentinel.

For custom/self-hosted model servers that don't follow OpenAI's API.
Configurable request/response mapping via AdapterConfig.extra:

    extra = {
        "method": "POST",                    # HTTP method (default POST)
        "prompt_field": "prompt",            # JSON field for the prompt
        "system_prompt_field": "system",     # JSON field for system prompt (optional)
        "response_text_path": "text",        # Dot-path to completion text in response
        "headers": {"X-Custom": "value"},     # Extra headers
        "prompt_tokens_path": "usage.prompt_tokens",  # Optional dot-paths
        "completion_tokens_path": "usage.completion_tokens",
    }
"""

from __future__ import annotations

import time
from typing import Any, Optional

import httpx

from gateway.adapters.base import (
    AdapterConfig,
    CompletionResult,
    ModelAdapter,
)


def _get_path(data: dict[str, Any], path: str, default: Any = None) -> Any:
    """Get a value from a nested dict via dot-path (e.g. 'usage.prompt_tokens')."""
    cur: Any = data
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return default
    return cur


class HttpAdapter(ModelAdapter):
    """Adapter for generic HTTP model endpoints."""

    def __init__(self, config: AdapterConfig) -> None:
        super().__init__(config)
        if config.provider != "http":
            raise ValueError(f"HttpAdapter requires provider='http', got '{config.provider}'")
        if not config.endpoint:
            raise ValueError("HttpAdapter requires config.endpoint to be set")
        self.url = config.endpoint
        self.method = config.extra.get("method", "POST").upper()
        self.prompt_field = config.extra.get("prompt_field", "prompt")
        self.system_prompt_field = config.extra.get("system_prompt_field")
        self.response_text_path = config.extra.get("response_text_path", "text")
        self.extra_headers: dict[str, str] = config.extra.get("headers", {})

    def complete(
        self,
        prompt: str,
        *,
        system_prompt: Optional[str] = None,
        max_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
        context_documents: Optional[list[dict[str, Any]]] = None,
    ) -> CompletionResult:
        started_at = time.time()

        full_prompt = prompt
        if context_documents:
            ctx = "\n\n".join(
                f"[Doc {i+1}] {d.get('text', d.get('content', ''))}"
                for i, d in enumerate(context_documents)
            )
            full_prompt = f"Context:\n{ctx}\n\nQuestion: {prompt}"

        payload: dict[str, Any] = {self.prompt_field: full_prompt}
        if system_prompt and self.system_prompt_field:
            payload[self.system_prompt_field] = system_prompt
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        if temperature is not None:
            payload["temperature"] = temperature

        headers = {"Content-Type": "application/json", **self.extra_headers}
        if self.config.api_key:
            headers["Authorization"] = f"Bearer {self.config.api_key}"

        try:
            with httpx.Client(timeout=self.config.timeout_seconds) as client:
                resp = client.request(self.method, self.url, json=payload, headers=headers)
                resp.raise_for_status()
                # Try JSON, fall back to raw text
                try:
                    data = resp.json()
                    text = str(_get_path(data, self.response_text_path, ""))
                    pt = int(_get_path(data, self.config.extra.get("prompt_tokens_path", ""), 0) or 0)
                    ct = int(_get_path(data, self.config.extra.get("completion_tokens_path", ""), 0) or 0)
                except Exception:
                    text = resp.text
                    pt, ct = 0, 0
        except httpx.TimeoutException as e:
            raise TimeoutError(f"HTTP adapter timeout after {self.config.timeout_seconds}s: {e}")
        except httpx.HTTPStatusError as e:
            raise RuntimeError(f"HTTP endpoint error {e.response.status_code}: {e.response.text[:500]}")

        telemetry = self._build_telemetry(
            started_at=started_at,
            prompt=prompt,
            completion_text=text,
            prompt_tokens=pt,
            completion_tokens=ct,
        )

        return CompletionResult(
            text=text,
            telemetry=telemetry,
            retrieved_documents=context_documents or [],
        )

    def health_check(self) -> dict[str, Any]:
        # Generic endpoints rarely have a standard health path; report config
        return {
            "adapter": self.name,
            "provider": self.provider,
            "status": "unknown",
            "endpoint": self.url,
            "note": "Generic HTTP adapter has no standard health endpoint",
        }
