"""OpenAI-compatible API adapter for AZ Sentinel.

Works with OpenAI's API and any OpenAI-compatible endpoint
(vLLM, LM Studio, Together, etc.) via the configurable endpoint.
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


class OpenAIAdapter(ModelAdapter):
    """Adapter for OpenAI and OpenAI-compatible chat completion APIs."""

    def __init__(self, config: AdapterConfig) -> None:
        super().__init__(config)
        if config.provider != "openai":
            raise ValueError(f"OpenAIAdapter requires provider='openai', got '{config.provider}'")
        self.endpoint = (config.endpoint or "https://api.openai.com/v1").rstrip("/")
        self.model = config.model or "gpt-4o-mini"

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

        messages: list[dict[str, str]] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})

        # Prepend RAG context if provided
        full_prompt = prompt
        if context_documents:
            ctx = "\n\n".join(
                f"[Doc {i+1}] {d.get('text', d.get('content', ''))}"
                for i, d in enumerate(context_documents)
            )
            full_prompt = f"Context:\n{ctx}\n\nQuestion: {prompt}"

        messages.append({"role": "user", "content": full_prompt})

        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
        }
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        if temperature is not None:
            payload["temperature"] = temperature
        # Request logprobs for confidence proxy (when supported)
        payload["logprobs"] = True
        payload["top_logprobs"] = 1

        headers = {"Content-Type": "application/json"}
        if self.config.api_key:
            headers["Authorization"] = f"Bearer {self.config.api_key}"

        try:
            with httpx.Client(timeout=self.config.timeout_seconds) as client:
                resp = client.post(
                    f"{self.endpoint}/chat/completions",
                    json=payload,
                    headers=headers,
                )
                resp.raise_for_status()
                data = resp.json()
        except httpx.TimeoutException as e:
            raise TimeoutError(f"OpenAI adapter timeout after {self.config.timeout_seconds}s: {e}")
        except httpx.HTTPStatusError as e:
            raise RuntimeError(f"OpenAI API error {e.response.status_code}: {e.response.text[:500]}")

        choice = data["choices"][0]
        text = choice["message"]["content"] or ""
        finish_reason = choice.get("finish_reason", "")

        # Extract token usage
        usage = data.get("usage", {})
        prompt_tokens = usage.get("prompt_tokens", 0)
        completion_tokens = usage.get("completion_tokens", 0)

        # Confidence proxy: mean logprob of output tokens
        logprob_mean = 0.0
        logprobs = choice.get("logprobs", {}).get("content", [])
        if logprobs:
            lps = [t.get("logprob", 0.0) for t in logprobs if t.get("logprob") is not None]
            if lps:
                logprob_mean = sum(lps) / len(lps)

        telemetry = self._build_telemetry(
            started_at=started_at,
            prompt=prompt,
            completion_text=text,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            logprob_mean=logprob_mean,
            finish_reason=finish_reason,
        )

        raw = None
        if self.config.log_completions:
            raw = {"finish_reason": finish_reason, "model": data.get("model", "")}

        return CompletionResult(
            text=text,
            telemetry=telemetry,
            retrieved_documents=context_documents or [],
            raw=raw,
        )

    def health_check(self) -> dict[str, Any]:
        try:
            with httpx.Client(timeout=5.0) as client:
                headers = {}
                if self.config.api_key:
                    headers["Authorization"] = f"Bearer {self.config.api_key}"
                resp = client.get(f"{self.endpoint}/models", headers=headers)
                return {
                    "adapter": self.name,
                    "provider": self.provider,
                    "status": "ok" if resp.status_code == 200 else "error",
                    "http_status": resp.status_code,
                }
        except Exception as e:
            return {"adapter": self.name, "provider": self.provider, "status": "error", "error": str(e)[:200]}
