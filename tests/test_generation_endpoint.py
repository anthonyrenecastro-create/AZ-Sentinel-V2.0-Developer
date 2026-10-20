"""Tests for /v1/generation/stabilize (Phase 8 wiring of the Phase 3
pipeline). The model adapter is faked at the create_adapter seam — the
point is the HTTP wiring, pipeline execution, and action execution, not
any provider. Provider secrets come from server env, never the request.
"""

import pytest

from gateway.adapters.base import AdapterConfig, CompletionResult, ModelAdapter, TelemetryCapture


class FakeGenAdapter(ModelAdapter):
    """Scripted adapter: returns a fixed completion."""

    def __init__(self, config=None):
        super().__init__(config or AdapterConfig(name="fake", provider="fake"))

    def complete(self, prompt, *, system_prompt=None, max_tokens=None, temperature=None, **kw):
        return CompletionResult(
            text="The capital of France is Paris.",
            telemetry=TelemetryCapture(
                latency_ms=12.0, total_tokens=9, prompt_tokens=5, completion_tokens=4,
                model="fake-model",
            ),
        )

    def health_check(self):
        return {"status": "ok"}


@pytest.fixture
def gen_client(app_modules, monkeypatch):
    main, routes, _ = app_modules
    import importlib
    import sys

    for name in ["gateway.api.routes_pipeline", "gateway.main"]:
        if name in sys.modules:
            importlib.reload(sys.modules[name])
    rp = sys.modules["gateway.api.routes_pipeline"]
    monkeypatch.setattr(rp, "create_adapter", lambda config: FakeGenAdapter(config))
    from fastapi.testclient import TestClient

    return TestClient(main.app, raise_server_exceptions=False), rp


def test_generation_stabilize_executes_pipeline(gen_client):
    client, _ = gen_client
    res = client.post(
        "/v1/generation/stabilize",
        json={"tenant_id": "acme", "request_id": "g1", "adapter": "ollama", "prompt": "What is the capital of France?"},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["text"] == "The capital of France is Paris."
    assert 0.0 <= body["drift_score"] <= 1.0
    assert body["risk_level"] in {"green", "yellow", "red"}
    stage_names = [s["stage"] for s in body["stages"]]
    assert "validation" in stage_names
    assert "monitoring" in stage_names
    assert isinstance(body["actions_taken"], list)


def test_generation_rejects_empty_prompt(gen_client):
    client, _ = gen_client
    res = client.post(
        "/v1/generation/stabilize",
        json={"tenant_id": "acme", "request_id": "g2", "adapter": "ollama", "prompt": "  "},
    )
    assert res.status_code == 422


def test_generation_unconfigured_provider_is_honest(gen_client, monkeypatch):
    client, _ = gen_client
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    res = client.post(
        "/v1/generation/stabilize",
        json={"tenant_id": "acme", "request_id": "g3", "adapter": "gemini", "prompt": "hello"},
    )
    assert res.status_code == 503
    assert "not configured" in res.json()["detail"]


def test_adapter_status_never_leaks_secrets(gen_client, monkeypatch):
    client, _ = gen_client
    monkeypatch.setenv("GEMINI_API_KEY", "sk-test-secret-value")
    res = client.get("/v1/generation/adapters")
    assert res.status_code == 200
    assert res.json()["gemini"] is True
    assert "sk-test-secret-value" not in res.text
