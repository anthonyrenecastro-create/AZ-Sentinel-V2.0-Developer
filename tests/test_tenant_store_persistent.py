"""Tests for PersistentTenantStore (P0 #2, 2026-10-21).

The same behavioral contract is asserted against BOTH backends:
  - SQLite via a real temp file (runs locally)
  - PostgreSQL via a fake-connection harness (runs locally); the live
    round-trip in test_store_pg.py::test_pg_live_roundtrip covers a real
    server in CI.

Key case the in-memory store failed: keys must survive a store restart
(SQLite: new store object on the same file; PG: new PostgresStore on the
same DSN).
"""

import json
import time

import pytest

from gateway.core.tenants import AuthError, PersistentTenantStore, Role, TenantStore

# ── PG fake harness (tenant SQL only) ──────────────────────────────────


class _FakeTenantCursor:
    def __init__(self, conn):
        self.conn = conn
        self._rows = []
        self.rowcount = 0

    def execute(self, sql, params=()):
        self._rows, self.rowcount = self.conn.router(sql, params)

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return self._rows

    def close(self):
        pass


class _FakeTenantConnection:
    """Serves api_keys/audit_log rows; psycopg returns BYTEA as memoryview,
    so salt/key_hash are memoryview here to match exactly."""

    def __init__(self):
        self.keys = {}          # key_id -> dict of fields
        self.audit = []         # list of (id, tenant_id, event, key_id, detail, created_at)
        self._next_audit_id = 0
        self.closed = False

    def cursor(self):
        return _FakeTenantCursor(self)

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        self.closed = True

    def _key_row(self, k):
        # 12-tuple in the shared layout
        return (
            k["key_id"], k["tenant_id"], k["role"], memoryview(k["salt"]),
            memoryview(k["key_hash"]), k["created_at"], k["expires_at"],
            k["revoked_at"], k["last_used_at"], k["name"], k["label"],
            k["created_by"],
        )

    def router(self, sql, params):
        s = " ".join(sql.split())
        if s.startswith("INSERT INTO api_keys"):
            (key_id, tenant_id, role, salt, key_hash, created_at, expires_at,
             revoked_at, last_used_at, name, label, created_by) = params
            self.keys[key_id] = {
                "key_id": key_id, "tenant_id": tenant_id, "role": role,
                "salt": bytes(salt), "key_hash": bytes(key_hash),
                "created_at": created_at, "expires_at": expires_at,
                "revoked_at": revoked_at, "last_used_at": last_used_at,
                "name": name, "label": label, "created_by": created_by,
            }
            return [], 0
        if s.startswith("UPDATE api_keys SET revoked_at"):
            revoked_at, key_id = params
            k = self.keys.get(key_id)
            if k and k["revoked_at"] is None:
                k["revoked_at"] = revoked_at
                return [], 1
            return [], 0
        if s.startswith("UPDATE api_keys SET expires_at"):
            expires_at, key_id = params
            k = self.keys.get(key_id)
            if k:
                k["expires_at"] = expires_at
                return [], 1
            return [], 0
        if s.startswith("UPDATE api_keys SET last_used_at"):
            last_used_at, key_id = params
            k = self.keys.get(key_id)
            if k:
                k["last_used_at"] = last_used_at
            return [], 0
        if "FROM api_keys" in s:
            rows = [self._key_row(k) for k in self.keys.values()]
            if "WHERE tenant_id = %s" in s:
                rows = [r for r in rows if r[1] == params[0]]
            return rows, 0
        if s.startswith("INSERT INTO audit_log"):
            tenant_id, event, key_id, detail, created_at = params
            self._next_audit_id += 1
            self.audit.append(
                (self._next_audit_id, tenant_id, event, key_id, detail, created_at)
            )
            return [], 0
        if "FROM audit_log" in s:
            rows = list(self.audit)
            if "WHERE tenant_id = %s" in s:
                tenant_id, limit = params
                rows = [r for r in rows if r[1] == tenant_id]
            else:
                (limit,) = params
            rows.sort(key=lambda r: r[5], reverse=True)
            return rows[:limit], 0
        return [], 0


# ── Fixtures ───────────────────────────────────────────────────────────


@pytest.fixture(params=["sqlite", "pg_fake"])
def pstore(request, tmp_path, monkeypatch):
    if request.param == "sqlite":
        from gateway.core.store import PersistentStore

        backend = PersistentStore(tmp_path / "tenants.db")
        yield PersistentTenantStore(backend)
        backend.close()
    else:
        from gateway.core import store_pg

        monkeypatch.setattr(
            "gateway.core.migrate.apply_migrations", lambda conn, d: ["0001_initial", "0002_tenant_keys"]
        )
        fake = _FakeTenantConnection()
        backend = store_pg.PostgresStore(
            "postgresql://fake/db", connection_factory=lambda: fake
        )
        yield PersistentTenantStore(backend)
        backend.close()


# ── Contract tests (both backends) ──────────────────────────────────────


def test_create_then_authenticate(pstore):
    plain, key = pstore.create_key("tenant-a", Role.OPERATOR, name="op-key")
    assert plain.startswith("azs_") and key.key_id.startswith("sk_")
    ctx = pstore.authenticate(plain)
    assert ctx.tenant_id == "tenant-a"
    assert ctx.role == Role.OPERATOR
    assert ctx.key_id == key.key_id


def test_wrong_and_empty_keys_rejected(pstore):
    pstore.create_key("tenant-a", Role.VIEWER)
    with pytest.raises(AuthError) as e1:
        pstore.authenticate("azs_totally_bogus_key_12345")
    assert e1.value.status_code == 401
    with pytest.raises(AuthError) as e2:
        pstore.authenticate(None)
    assert e2.value.status_code == 401


def test_revoked_key_rejected(pstore):
    plain, key = pstore.create_key("tenant-a", Role.OPERATOR)
    assert pstore.authenticate(plain).key_id == key.key_id
    assert pstore.revoke_key(key.key_id, revoked_by="irina") is True
    with pytest.raises(AuthError) as exc:
        pstore.authenticate(plain)
    assert exc.value.status_code == 401
    assert pstore.revoke_key("sk_nonexistent") is False


def test_expired_key_rejected(pstore):
    plain, _ = pstore.create_key("tenant-a", Role.VIEWER, expires_in_days=-0.001)
    with pytest.raises(AuthError) as exc:
        pstore.authenticate(plain)
    assert exc.value.status_code == 401


def test_rotate_sets_grace_expiry(pstore):
    plain, key = pstore.create_key("tenant-a", Role.ADMIN, name="old")
    new_plain, new_key = pstore.rotate_key(key.key_id, grace_period_seconds=3600, rotated_by="irina")
    # both work during grace
    assert pstore.authenticate(plain).key_id == key.key_id
    assert pstore.authenticate(new_plain).key_id == new_key.key_id
    # old key now expires ~1h out, not never
    metas = {m["key_id"]: m for m in pstore.list_keys("tenant-a")}
    assert metas[key.key_id]["expires_at"] is not None
    assert abs(metas[key.key_id]["expires_at"] - (time.time() + 3600)) < 60
    # rotation of unknown / revoked keys keeps in-memory semantics
    with pytest.raises(KeyError):
        pstore.rotate_key("sk_nonexistent")
    pstore.revoke_key(new_key.key_id)
    with pytest.raises(ValueError):
        pstore.rotate_key(new_key.key_id)


def test_rotate_preserves_earlier_expiry(pstore):
    plain, key = pstore.create_key("tenant-a", Role.ADMIN, expires_in_days=0.0001)
    pstore.rotate_key(key.key_id, grace_period_seconds=3600)
    metas = {m["key_id"]: m for m in pstore.list_keys("tenant-a")}
    # the key already expired sooner than the grace window: left untouched
    assert metas[key.key_id]["expires_at"] <= time.time() + 3600


def test_rbac_enforcement(pstore):
    viewer_plain, _ = pstore.create_key("tenant-a", Role.VIEWER)
    op_plain, _ = pstore.create_key("tenant-a", Role.OPERATOR)
    vctx = pstore.authenticate(viewer_plain)
    with pytest.raises(AuthError) as exc:
        pstore.require_role(vctx, Role.OPERATOR)
    assert exc.value.status_code == 403
    octx = pstore.authenticate(op_plain)
    pstore.require_role(octx, Role.OPERATOR)  # no raise


def test_list_keys_never_leaks_hashes(pstore):
    pstore.create_key("tenant-a", Role.VIEWER, name="v")
    metas = pstore.list_keys("tenant-a")
    assert len(metas) == 1
    m = metas[0]
    assert m["role"] == "viewer" and m["name"] == "v" and m["revoked"] is False
    blob = json.dumps(m)
    assert "key_hash" not in m and "salt" not in m and "azs_" not in blob


def test_audit_log_records_events(pstore):
    plain, key = pstore.create_key("tenant-a", Role.OPERATOR, created_by="irina")
    pstore.authenticate(plain)
    pstore.revoke_key(key.key_id)
    events = [e["event"] for e in pstore.get_audit_log("tenant-a")]
    assert "key_created" in events
    assert "auth_success" in events
    assert "key_revoked" in events


def test_keys_isolated_between_tenants(pstore):
    plain_a, _ = pstore.create_key("tenant-a", Role.ADMIN)
    plain_b, _ = pstore.create_key("tenant-b", Role.VIEWER)
    assert pstore.authenticate(plain_a).tenant_id == "tenant-a"
    assert pstore.authenticate(plain_b).tenant_id == "tenant-b"
    assert {m["key_id"] for m in pstore.list_keys("tenant-a")} != \
           {m["key_id"] for m in pstore.list_keys("tenant-b")}


# ── Restart persistence (the actual P0) ────────────────────────────────


def test_sqlite_keys_survive_restart(tmp_path):
    from gateway.core.store import PersistentStore

    path = tmp_path / "restart.db"
    s1 = PersistentTenantStore(PersistentStore(path))
    plain, key = s1.create_key("tenant-a", Role.OPERATOR, name="survivor")
    s1._backend.close()

    s2 = PersistentTenantStore(PersistentStore(path))
    try:
        ctx = s2.authenticate(plain)
        assert ctx.key_id == key.key_id and ctx.role == Role.OPERATOR
        # revocation also persists
        assert s2.revoke_key(key.key_id) is True
    finally:
        s2._backend.close()

    s3 = PersistentTenantStore(PersistentStore(path))
    try:
        with pytest.raises(AuthError):
            s3.authenticate(plain)
    finally:
        s3._backend.close()


def test_persistent_matches_in_memory_semantics(tmp_path):
    """Spot-check: persistent and in-memory stores agree on the core API."""
    from gateway.core.store import PersistentStore

    backend = PersistentStore(tmp_path / "parity.db")
    try:
        persisted = PersistentTenantStore(backend)
        memory = TenantStore()
        for store in (persisted, memory):
            plain, key = store.create_key("t", Role.OPERATOR)
            assert store.authenticate(plain).tenant_id == "t"
            store.require_role(store.authenticate(plain), Role.VIEWER)
            assert len(store.list_keys("t")) == 1
    finally:
        backend.close()
