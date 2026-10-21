"""Tests for the PostgreSQL store (gateway/core/store_pg.py).

Honest scope: no live PostgreSQL server is available in this environment,
so these tests verify (a) the migration SQL parses against the real
PostgreSQL grammar (pglast), and (b) PostgresStore's Python-side wiring —
statement flow, RETURNING-id handling, JSON round-trips, row mapping, and
the calibration approval guards — against a fake psycopg connection.
They do NOT verify live server behavior; that requires a PG instance.
"""

import json
import re
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, ".")

MIGRATION = Path("migrations/0001_initial.sql")
MIGRATION_0002 = Path("migrations/0002_tenant_keys.sql")


def test_migration_sql_parses_as_postgres():
    pglast = pytest.importorskip("pglast")
    sql = MIGRATION.read_text()
    pglast.parse_sql(sql)  # raises on any grammar error


def test_migration_0002_parses_as_postgres():
    pglast = pytest.importorskip("pglast")
    sql = MIGRATION_0002.read_text()
    pglast.parse_sql(sql)  # raises on any grammar error


class FakeCursor:
    def __init__(self, conn):
        self.conn = conn
        self._rows = []
        self._one = None

    def execute(self, sql, params=()):
        self.conn.statements.append((sql, params))
        self._rows, self._one = self.conn.router(sql, params)

    def fetchone(self):
        return self._one

    def fetchall(self):
        return self._rows

    def close(self):
        pass


class FakeConnection:
    """Records statements; serves canned rows via a tiny router."""

    def __init__(self):
        self.statements = []
        self.feedback_rows = []
        self._next_id = 100
        self.closed = False

    def cursor(self):
        return FakeCursor(self)

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        self.closed = True

    def router(self, sql, params):
        s = " ".join(sql.split())
        if "schema_migrations" in s and s.startswith("CREATE"):
            return [], None
        if "SELECT version FROM schema_migrations" in s:
            return [("0001_initial",)], None
        if s.startswith("INSERT INTO feedback"):
            self._next_id += 1
            return [], (self._next_id,)
        if "SELECT COUNT(*) FROM feedback" in s:
            return [], (2,)
        if "GROUP BY outcome" in s:
            return [("confirmed", 2)], None
        if "FROM feedback WHERE tenant_id" in s:
            return list(self.feedback_rows), None
        if "COALESCE(MAX(version), 0)" in s:
            return [], (1,)
        if s.startswith("INSERT INTO baseline_versions"):
            self._next_id += 1
            return [], (self._next_id,)
        if "FROM baseline_versions" in s and "is_active = 1" in s:
            return [], (5, "t1", 2, json.dumps({"mean": 0.0}), "seed", "irina", time.time(), 1)
        if "FROM baseline_versions" in s:
            return [], None
        if s.startswith("INSERT INTO calibration_log"):
            self._next_id += 1
            return [], (self._next_id,)
        if "FROM calibration_log" in s:
            return [], None
        if s.startswith("INSERT INTO predictions"):
            self._next_id += 1
            return [], (self._next_id,)
        return [], None


def _store(monkeypatch):
    # Bypass migration DDL (the fake can't create tables) but keep the flow.
    from gateway.core import store_pg

    monkeypatch.setattr(
        "gateway.core.migrate.apply_migrations", lambda conn, d: ["0001_initial"]
    )
    fake = FakeConnection()
    store = store_pg.PostgresStore(
        "postgresql://fake/db", connection_factory=lambda: fake
    )
    return store, fake


def test_pg_store_feedback_roundtrip(monkeypatch):
    from gateway.core.store import FeedbackRecord

    store, fake = _store(monkeypatch)
    rid = store.record_feedback(
        FeedbackRecord(
            tenant_id="t1", request_id="r1", drift_score=0.7,
            risk_level="red", actions_taken=["retry"], outcome="confirmed",
        )
    )
    assert rid > 100
    fake.feedback_rows = [
        (rid, "t1", "r1", 0.7, "red", json.dumps(["retry"]), "confirmed", "", "", time.time())
    ]
    recs = store.get_feedback("t1")
    assert recs[0].actions_taken == ["retry"]
    assert recs[0].drift_score == 0.7
    stats = store.feedback_stats("t1")
    assert stats["total"] == 2 and stats["false_positive_rate"] == 0.0


def test_pg_store_calibration_guards(monkeypatch):
    from gateway.core.store import CalibrationEntry

    store, _ = _store(monkeypatch)
    with pytest.raises(ValueError):
        store.log_calibration(
            CalibrationEntry(
                tenant_id="t1", parameter="drift_threshold_red",
                old_value=0.45, new_value=0.5, rationale="fp rate high",
                is_high_impact=True, approved_by="",
            )
        )
    with pytest.raises(ValueError):
        store.log_calibration(
            CalibrationEntry(
                tenant_id="t1", parameter="x", rationale="",
            )
        )
    ok = store.log_calibration(
        CalibrationEntry(
            tenant_id="t1", parameter="drift_threshold_red",
            old_value=0.45, new_value=0.5, rationale="fp rate high",
            is_high_impact=True, approved_by="anthony",
        )
    )
    assert ok > 100


def test_pg_store_baseline_versioning(monkeypatch):
    from gateway.core.store import BaselineVersion

    store, _ = _store(monkeypatch)
    store.save_baseline(BaselineVersion(tenant_id="t1", payload={"mean": 0.0}))
    active = store.get_active_baseline("t1")
    assert active is not None and active.version == 2


# ── Live integration (CI provides a real server) ────────────────────────

import os


@pytest.mark.skipif(
    not os.getenv("AZ_SENTINEL_TEST_PG_DSN"),
    reason="AZ_SENTINEL_TEST_PG_DSN not set — live PostgreSQL test runs in CI",
)
def test_pg_live_roundtrip():
    """Full round-trip against a real PostgreSQL server: migrations apply,
    feedback/baseline/calibration/predictions persist and read back."""
    from gateway.core.store import (
        BaselineVersion,
        CalibrationEntry,
        FeedbackRecord,
        PredictionRecord,
    )
    from gateway.core.store_pg import PostgresStore

    store = PostgresStore(os.environ["AZ_SENTINEL_TEST_PG_DSN"])
    tenant = f"live-{time.time():.0f}"
    try:
        fid = store.record_feedback(
            FeedbackRecord(
                tenant_id=tenant, request_id="r1", drift_score=0.7,
                risk_level="red", actions_taken=["retry"], outcome="correct",
                reviewer="ci",
            )
        )
        assert fid > 0
        recs = store.get_feedback(tenant)
        assert recs and recs[0].actions_taken == ["retry"]

        store.save_baseline(
            BaselineVersion(tenant_id=tenant, payload={"mean": 1.0}, created_by="ci")
        )
        active = store.get_active_baseline(tenant)
        assert active is not None and active.payload == {"mean": 1.0}

        cid = store.log_calibration(
            CalibrationEntry(
                tenant_id=tenant, parameter="drift_threshold_red",
                old_value=0.45, new_value=0.5, rationale="ci check",
                is_high_impact=True, approved_by="ci",
            )
        )
        hist = store.get_calibration_history(tenant)
        assert hist and hist[0].id == cid and hist[0].new_value == 0.5
        assert store.revert_calibration(cid) is True

        store.record_prediction(
            PredictionRecord(
                tenant_id=tenant, predicted_drift=0.7, predicted_risk="red",
                actual_outcome="drift_confirmed", intervention_applied=True,
                intervention_succeeded=True,
            )
        )
        metrics = store.calibration_metrics(tenant)
        assert metrics["total_resolved"] == 1 and metrics["precision"] == 1.0

        # P0 #2: tenant keys persist in PG and authenticate across store
        # objects (restart-equivalent), then revoke cleanly.
        from gateway.core.tenants import AuthError, PersistentTenantStore, Role

        ts = PersistentTenantStore(store)
        plain, key = ts.create_key(tenant, Role.OPERATOR, name="ci-key")
        ctx = ts.authenticate(plain)
        assert ctx.tenant_id == tenant and ctx.role == Role.OPERATOR

        ts2 = PersistentTenantStore(PostgresStore(os.environ["AZ_SENTINEL_TEST_PG_DSN"]))
        try:
            ctx2 = ts2.authenticate(plain)
            assert ctx2.key_id == key.key_id
            assert ts2.revoke_key(key.key_id) is True
            with pytest.raises(AuthError):
                ts2.authenticate(plain)
        finally:
            ts2._backend.close()
    finally:
        store.close()
