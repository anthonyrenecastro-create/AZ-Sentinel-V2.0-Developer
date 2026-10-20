"""HTTP feedback persistence wiring (Phase 8).

Verifies /v1/stabilize registers the prediction and /v1/feedback persists a
FeedbackRecord joined against it, retrievable from the store. Uses the
suite's fake engine (conftest), so drift values are the fake's avg-abs —
the point is the wiring, not engine behavior (covered by real-engine tests).
"""

import importlib
import sys

import pytest


@pytest.fixture
def wired(app_modules, monkeypatch, tmp_path):
    monkeypatch.setenv("AZ_SENTINEL_DB_PATH", str(tmp_path / "feedback.db"))
    for name in ["gateway.core.service", "gateway.api.routes_stabilize", "gateway.main"]:
        if name in sys.modules:
            importlib.reload(sys.modules[name])
    main = sys.modules["gateway.main"]
    routes = sys.modules["gateway.api.routes_stabilize"]
    from fastapi.testclient import TestClient

    return TestClient(main.app, raise_server_exceptions=False), routes


def _stabilize(client, request_id, value):
    res = client.post(
        "/v1/stabilize",
        json={
            "tenant_id": "acme",
            "request_id": request_id,
            "text": "x",
            "metric_window": [value] * 24,
            "metadata": {},
        },
    )
    assert res.status_code == 200, res.text
    return res.json()


def test_feedback_persists_joined_record(wired):
    client, routes = wired
    out = _stabilize(client, "req-join-1", 0.5)  # fake drift = 0.5 -> red
    assert out["risk_level"] == "red"

    res = client.post(
        "/v1/feedback",
        json={
            "tenant_id": "acme",
            "request_id": "req-join-1",
            "corrected": True,
            "correction_score": 0.9,
            "observed_risk_level": "red",
        },
    )
    assert res.status_code == 200, res.text
    assert res.json()["status"] == "accepted"
    assert "feedback_id" in res.json()

    recs = routes.service.store.get_feedback("acme")
    assert len(recs) >= 1
    rec = recs[0]
    assert rec.request_id == "req-join-1"
    assert rec.drift_score == pytest.approx(0.5)
    assert rec.risk_level == "red"
    assert rec.outcome == "correct"  # corrected + flagged red


def test_feedback_false_negative_mapping(wired):
    client, routes = wired
    out = _stabilize(client, "req-fn-1", 0.0)  # fake drift = 0.0 -> green
    assert out["risk_level"] == "green"

    res = client.post(
        "/v1/feedback",
        json={
            "tenant_id": "acme",
            "request_id": "req-fn-1",
            "corrected": True,
            "correction_score": 0.8,
        },
    )
    assert res.status_code == 200, res.text
    recs = routes.service.store.get_feedback("acme")
    rec = [r for r in recs if r.request_id == "req-fn-1"]
    assert rec and rec[0].outcome == "false_negative"


def test_feedback_unknown_request_still_persists_flagged(wired):
    client, routes = wired
    res = client.post(
        "/v1/feedback",
        json={
            "tenant_id": "acme",
            "request_id": "req-ghost",
            "corrected": True,
            "correction_score": 0.5,
        },
    )
    assert res.status_code == 200, res.text
    recs = routes.service.store.get_feedback("acme")
    rec = [r for r in recs if r.request_id == "req-ghost"]
    assert rec and "prediction_not_registered" in rec[0].notes
