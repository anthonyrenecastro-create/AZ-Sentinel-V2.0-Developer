"""Ollama local model adapter for AZ Sentinel.

Connects to a local Ollama instance (default http://localhost:11434).
No API key required. Ideal for offline/air-gapped deployments.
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


class OllamaAdapter(ModelAdapter):
    """Adapter for local Ollama models."""

    def __init__(self, config: AdapterConfig) -> None:
        super().__init__(config)
        if config.provider != "ollama":
            raise ValueError(f"OllamaAdapter requires provider='ollama', got '{config.provider}'")
        self.endpoint = (config.endpoint or "http://localhost:11434").rstrip("/")
        self.model = config.model or "llama3.2"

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
        if system_prompt:
            full_prompt = f"System: {system_prompt}\n\n{prompt}"
        if context_documents:
            ctx = "\n\n".join(
                f"[Doc {i+1}] {d.get('text', d.get('content', ''))}"
                for i, d in enumerate(context_documents)
            )
            full_prompt = f"Context:\n{ctx}\n\nQuestion: {full_prompt}"

        payload: dict[str, Any] = {
            "model": self.model,
            "prompt": full_prompt,
            "stream": False,
        }
        options: dict[str, Any] = {}
        if max_tokens is not None:
            options["num_predict"] = max_tokens
        if temperature is not None:
            options["temperature"] = temperature
        if options:
            payload["options"] = options

        try:
            with httpx.Client(timeout=self.config.timeout_seconds) as client:
                resp = client.post(f"{self.endpoint}/api/generate", json=payload)
                resp.raise_for_status()
                data = resp.json()
        except httpx.TimeoutException as e:
            raise TimeoutError(f"Ollama adapter timeout after {self.config.timeout_seconds}s: {e}")
        except httpx.ConnectError as e:
            raise ConnectionError(
                f"Cannot connect to Ollama at {self.endpoint}. Is Ollama running? ({e})"
            )
        except httpx.HTTPStatusError as e:
            raise RuntimeError(f"Ollama API error {e.response.status_code}: {e.response.text[:500]}")

        text = data.get("response", "")
        finish_reason = data.get("done_reason", "stop" if data.get("done") else "")

        # Ollama reports token counts
        prompt_tokens = data.get("prompt_eval_count", 0)
        completion_tokens = data.get("eval_count", 0)

        telemetry = self._build_telemetry(
            started_at=started_at,
            prompt=prompt,
            completion_text=text,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            finish_reason=finish_reason,
        )

        return CompletionResult(
            text=text,
            telemetry=telemetry,
            retrieved_documents=context_documents or [],
        )

    def health_check(self) -> dict[str, Any]:
        try:
            with httpx.Client(timeout=5.0) as client:
                resp = client.get(f"{self.endpoint}/api/tags")
                if resp.status_code == 200:
                    models = [m.get("name", "") for m in resp.json().get("models", [])]
                    return {
                        "adapter": self.name,
                        "provider": self.provider,
                        "status": "ok",
                        "models_available": models,
                        "model_configured": self.model in models,
                    }
                return {"adapter": self.name, "provider": self.provider, "status": "error", "http_status": resp.status_code}
        except Exception as e:
            return {"adapter": self.name, "provider": self.provider, "status": "error", "error": str(e)[:200]}
