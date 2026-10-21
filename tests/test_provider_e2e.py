"""Provider-conformant e2e test (P0 #1, 2026-10-21).

No Ollama binary and no provider keys exist on this VM, so a REAL provider
call is impossible here. What this test DOES prove: a local stub server
implementing the exact OpenAI chat-completions response shape, exercised
through the REAL OpenAIAdapter (no fake at the create_adapter seam) and
the REAL /v1/generation/stabilize route + pipeline + compiled Rust engine.

Runs in a subprocess so conftest's fake az_sentinel_core can't leak in;
skipped if the extension isn't built. The recorded live-provider call
(Ollama or a provider key) remains an explicit open step in
docs/REMAINING_ISSUES.md — this test does not claim to be it.
"""

import json
import os
import subprocess
import sys
import textwrap

import pytest

SCRIPT = textwrap.dedent(
    """
    import json, os, threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    # The sandbox sets egress-proxy env vars whose values this httpx
    # version cannot parse (InvalidURL at Client construction, before any
    # request). The stub is loopback; strip proxy config for the test.
    for _v in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy",
               "ALL_PROXY", "all_proxy", "NO_PROXY", "no_proxy"):
        os.environ.pop(_v, None)

    received = {}

    class Stub(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            n = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(n) or b"{}")
            received.setdefault("requests", []).append({
                "auth": self.headers.get("Authorization"),
                "path": self.path,
                "payload": body,
            })
            if self.path != "/chat/completions":
                self.send_response(404)
                self.end_headers()
                return
            resp = {
                "id": "chatcmpl-stub",
                "object": "chat.completion",
                "model": body.get("model", ""),
                "choices": [{
                    "index": 0,
                    "message": {"role": "assistant",
                                "content": "The capital of France is Paris."},
                    "finish_reason": "stop",
                    "logprobs": {"content": [
                        {"token": "The", "logprob": -0.1},
                        {"token": " capital", "logprob": -0.3},
                        {"token": " Paris", "logprob": -0.2},
                    ]},
                }],
                "usage": {"prompt_tokens": 12, "completion_tokens": 8,
                          "total_tokens": 20},
            }
            data = json.dumps(resp).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = HTTPServer(("127.0.0.1", 0), Stub)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"

    os.environ["OPENAI_API_KEY"] = "sk-test-stub"
    os.environ["OPENAI_BASE_URL"] = base
    os.environ["ALLOW_INSECURE_NO_AUTH"] = "true"

    # Level A: REAL adapter, direct call against the stub.
    from gateway.adapters.openai import OpenAIAdapter
    from gateway.adapters.base import AdapterConfig

    adapter = OpenAIAdapter(AdapterConfig(
        name="stub", provider="openai", endpoint=base,
        api_key="sk-test-stub", model="gpt-4o-mini"))
    res = adapter.complete("What is the capital of France?")
    first = received["requests"][0]
    adapter_ok = {
        "text": res.text,
        "completion_tokens": res.telemetry.completion_tokens,
        "logprob_mean": round(res.telemetry.logprob_mean, 4),
        "auth_seen": first["auth"],
        "path_seen": first["path"],
        "logprobs_requested": first["payload"].get("logprobs") is True,
        "model_sent": first["payload"].get("model"),
    }

    # Level B: REAL route + pipeline + compiled engine, no fake seam.
    # create_adapter is NOT patched: the route builds the real adapter
    # from server env and hits the stub itself.
    from fastapi.testclient import TestClient
    import gateway.main

    client = TestClient(gateway.main.app, raise_server_exceptions=False)
    r = client.post("/v1/generation/stabilize", json={
        "tenant_id": "stub-e2e", "request_id": "p1",
        "adapter": "openai", "prompt": "What is the capital of France?",
    })
    n_requests = len(received["requests"])
    body = r.json() if r.status_code == 200 else {"_error": r.text[:500]}

    print(json.dumps({
        "status": r.status_code,
        "adapter": adapter_ok,
        "stub_requests_total": n_requests,
        "pipeline_hit_stub": n_requests > 1,
        "body": body,
    }))
    server.shutdown()
    """
)


def _run():
    import pathlib

    root = pathlib.Path(__file__).resolve().parents[1]
    return subprocess.run(
        [sys.executable, "-c", SCRIPT],
        capture_output=True,
        text=True,
        timeout=300,
        cwd=str(root),
    )


def _result():
    proc = _run()
    if proc.returncode != 0:
        if "No module named 'az_sentinel_core'" in proc.stderr:
            pytest.skip("Rust extension not built (cd rust && maturin build --release)")
        pytest.fail(proc.stderr[-4000:])
    try:
        return json.loads(proc.stdout.strip().splitlines()[-1])
    except Exception:
        pytest.fail(f"unparseable subprocess output:\n{proc.stdout[-2000:]}\n{proc.stderr[-2000:]}")


def test_real_adapter_against_openai_shaped_stub():
    """The real OpenAIAdapter speaks the provider wire protocol: correct
    endpoint path, Bearer auth, logprobs request, and parses the response
    (text, token usage, confidence proxy) into CompletionResult."""
    r = _result()
    a = r["adapter"]
    assert a["text"] == "The capital of France is Paris."
    assert a["path_seen"] == "/chat/completions"
    assert a["auth_seen"] == "Bearer sk-test-stub"
    assert a["logprobs_requested"] is True
    assert a["model_sent"] == "gpt-4o-mini"
    assert a["completion_tokens"] == 8
    assert a["logprob_mean"] == pytest.approx(-0.2, abs=1e-6)


def test_generation_endpoint_end_to_end_through_real_adapter():
    """POST /v1/generation/stabilize with adapter=openai drives the REAL
    adapter (proves the pipeline hit the stub itself), the REAL pipeline,
    and the compiled Rust engine — no fake at the create_adapter seam."""
    r = _result()
    assert r["status"] == 200, r["body"]
    assert r["pipeline_hit_stub"] is True, (
        "the pipeline must have called the stub through the real adapter"
    )
    body = r["body"]
    assert body["text"] == "The capital of France is Paris."
    assert 0.0 <= body["drift_score"] <= 1.0
    assert body["risk_level"] in {"green", "yellow", "red"}
    stage_names = [s["stage"] for s in body["stages"]]
    assert "validation" in stage_names and "monitoring" in stage_names
    assert isinstance(body["actions_taken"], list)
    assert body["total_latency_ms"] >= 0
