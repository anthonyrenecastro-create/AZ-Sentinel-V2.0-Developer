"""Google Gemini adapter for AZ Sentinel.

Uses the Gemini API (generativelanguage.googleapis.com) via REST.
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


class GeminiAdapter(ModelAdapter):
    """Adapter for Google's Gemini API."""

    def __init__(self, config: AdapterConfig) -> None:
        super().__init__(config)
        if config.provider != "gemini":
            raise ValueError(f"GeminiAdapter requires provider='gemini', got '{config.provider}'")
        self.endpoint = (config.endpoint or "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
        # gemini-2.0-flash was retired 2026-06-01; use a current model
        self.model = config.model or "gemini-2.5-flash"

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

        if not self.config.api_key:
            raise ValueError("Gemini adapter requires an API key")

        full_prompt = prompt
        if context_documents:
            ctx = "\n\n".join(
                f"[Doc {i+1}] {d.get('text', d.get('content', ''))}"
                for i, d in enumerate(context_documents)
            )
            full_prompt = f"Context:\n{ctx}\n\nQuestion: {prompt}"

        parts: list[dict[str, str]] = []
        if system_prompt:
            parts.append({"text": f"System: {system_prompt}\n\n"})
        parts.append({"text": full_prompt})

        payload: dict[str, Any] = {
            "contents": [{"parts": parts}],
            "generationConfig": {},
        }
        if max_tokens is not None:
            payload["generationConfig"]["maxOutputTokens"] = max_tokens
        if temperature is not None:
            payload["generationConfig"]["temperature"] = temperature

        url = f"{self.endpoint}/models/{self.model}:generateContent"

        try:
            with httpx.Client(timeout=self.config.timeout_seconds) as client:
                resp = client.post(
                    url,
                    json=payload,
                    headers={
                        "Content-Type": "application/json",
                        "x-goog-api-key": self.config.api_key,
                    },
                )
                resp.raise_for_status()
                data = resp.json()
        except httpx.TimeoutException as e:
            raise TimeoutError(f"Gemini adapter timeout after {self.config.timeout_seconds}s: {e}")
        except httpx.HTTPStatusError as e:
            raise RuntimeError(f"Gemini API error {e.response.status_code}: {e.response.text[:500]}")

        candidates = data.get("candidates", [])
        if not candidates:
            raise RuntimeError("Gemini returned no candidates")

        candidate = candidates[0]
        content_parts = candidate.get("content", {}).get("parts", [])
        text = "".join(p.get("text", "") for p in content_parts)
        finish_reason = candidate.get("finishReason", "")

        # Token usage
        usage = data.get("usageMetadata", {})
        prompt_tokens = usage.get("promptTokenCount", 0)
        completion_tokens = usage.get("candidatesTokenCount", 0)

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
                resp = client.get(
                    f"{self.endpoint}/models",
                    headers={"x-goog-api-key": self.config.api_key or ""},
                )
                return {
                    "adapter": self.name,
                    "provider": self.provider,
                    "status": "ok" if resp.status_code == 200 else "error",
                    "http_status": resp.status_code,
                }
        except Exception as e:
            return {"adapter": self.name, "provider": self.provider, "status": "error", "error": str(e)[:200]}
