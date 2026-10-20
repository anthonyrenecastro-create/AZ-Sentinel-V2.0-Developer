"""Generation-stabilization endpoint: runs the full stabilization pipeline
against a server-configured model adapter.

Secrets stay server-side: the request names a provider ("openai", "gemini",
"ollama", "http") and a model, but API keys and endpoint URLs come from
server environment variables only. A provider whose credentials are not
configured returns HTTP 503 with a "not configured" detail instead of
pretending to work.
"""

import os
import time
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException

from gateway.adapters.base import AdapterConfig
from gateway.adapters.registry import AdapterRegistry, create_adapter
from gateway.core.auth import require_api_key
from gateway.core.pipeline import StabilizationPipeline
from gateway.core.service import StabilizationService

router = APIRouter(prefix="/v1/generation", tags=["generation-stabilization"])

service = StabilizationService()


def _adapter_secrets(provider: str) -> dict[str, Any]:
    """Server-side credentials per provider. Raises HTTPException(503) when
    the provider is not configured."""
    if provider == "openai":
        api_key = os.getenv("OPENAI_API_KEY")
        if not api_key:
            raise HTTPException(
                status_code=503,
                detail="openai adapter not configured: set OPENAI_API_KEY on the server",
            )
        return {"api_key": api_key, "endpoint": os.getenv("OPENAI_BASE_URL")}
    if provider == "gemini":
        api_key = os.getenv("GEMINI_API_KEY")
        if not api_key:
            raise HTTPException(
                status_code=503,
                detail="gemini adapter not configured: set GEMINI_API_KEY on the server",
            )
        return {"api_key": api_key}
    if provider == "ollama":
        return {"endpoint": os.getenv("OLLAMA_BASE_URL")}
    if provider == "http":
        url = os.getenv("AZ_SENTINEL_HTTP_ADAPTER_URL")
        if not url:
            raise HTTPException(
                status_code=503,
                detail="http adapter not configured: set AZ_SENTINEL_HTTP_ADAPTER_URL on the server",
            )
        return {"endpoint": url, "api_key": os.getenv("AZ_SENTINEL_HTTP_API_KEY")}
    raise HTTPException(
        status_code=400,
        detail=f"Unknown provider '{provider}'. Available: openai, gemini, ollama, http",
    )


@router.post("/stabilize")
def stabilize_generation(
    req: dict[str, Any], _: None = Depends(require_api_key)
) -> dict[str, Any]:
    """Stabilize one model generation: complete the prompt, measure drift on
    the completion, EXECUTE bounded corrective actions, re-evaluate, and
    return the final text with a full audit trail."""
    provider = str(req.get("adapter", "ollama"))
    prompt = req.get("prompt", "")
    if not prompt or not str(prompt).strip():
        raise HTTPException(status_code=422, detail="prompt must not be empty")
    if len(prompt) > 100_000:
        raise HTTPException(status_code=422, detail="prompt exceeds 100,000 chars")

    secrets = _adapter_secrets(provider)
    config = AdapterConfig(
        name=f"http-{provider}",
        provider=provider,
        endpoint=secrets.get("endpoint"),
        api_key=secrets.get("api_key"),
        model=req.get("model"),
        max_retries=2,
    )
    adapter = create_adapter(config)
    registry = AdapterRegistry()
    registry.register(adapter)

    tenant_id = str(req.get("tenant_id", "default"))

    def drift_fn(metric_window: list[float], embedding: Any = None) -> dict[str, Any]:
        runtime = service._tenant_runtime(tenant_id)
        with runtime.lock:
            out = runtime.engine.stabilize(
                metric_window=metric_window, embedding=embedding
            )
        return {
            "drift_score": float(out["drift_score"]),
            "risk_level": out.get("risk_level", ""),
            "baseline_ready": float(out.get("baseline_ready", 0.0)),
        }

    pipeline = StabilizationPipeline(
        adapter=adapter,
        registry=registry,
        drift_fn=drift_fn,
        enable_corrective_actions=bool(req.get("enable_corrective_actions", True)),
    )
    result = pipeline.run(
        str(prompt),
        system_prompt=req.get("system_prompt"),
        max_tokens=req.get("max_tokens"),
        temperature=req.get("temperature"),
        tenant_id=tenant_id,
    )

    return {
        "request_id": req.get("request_id", ""),
        "text": result.text,
        "drift_score": result.drift_score,
        "risk_level": result.risk_level,
        "abstained": result.abstained,
        "total_latency_ms": round(result.total_latency_ms, 1),
        "actions_taken": [
            {
                "name": a.action,
                "success": a.success,
                "latency_ms": round(a.latency_ms, 1),
                "cost_usd": a.cost_usd,
                "detail": a.detail,
            }
            for a in result.actions_taken
        ],
        "stages": [
            {
                "stage": s.stage,
                "success": s.success,
                "latency_ms": round(s.latency_ms, 1),
                "detail": s.detail,
            }
            for s in result.stages
        ],
        "audit": result.audit,
    }


@router.get("/adapters")
def adapter_status(_: None = Depends(require_api_key)) -> dict[str, Any]:
    """Which generation adapters are configured server-side. Secrets are
    never included — only configured/not-configured status."""
    return {
        "openai": bool(os.getenv("OPENAI_API_KEY")),
        "gemini": bool(os.getenv("GEMINI_API_KEY")),
        "ollama": True,  # local; health checked live
        "http": bool(os.getenv("AZ_SENTINEL_HTTP_ADAPTER_URL")),
    }


Provider = Literal["openai", "gemini", "ollama", "http"]
