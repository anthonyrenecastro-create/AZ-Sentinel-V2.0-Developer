"""Negative authorization tests for AZ Sentinel Phase 5.

These tests verify that the auth system CORRECTLY DENIES access.
Per the directive: "Automated negative authorization tests required."

Each test asserts a specific denial. If any of these tests fail (i.e. access
is GRANTED when it should be denied), that is a security bug.
"""

import time

import pytest

from gateway.core.tenants import AuthError, Role, TenantStore


@pytest.fixture
def store():
    return TenantStore()


@pytest.fixture
def tenant_a_keys(store):
    """Tenant A with viewer, operator, and admin keys."""
    viewer_plain, viewer = store.create_key("tenant-a", Role.VIEWER, name="a-viewer")
    op_plain, op = store.create_key("tenant-a", Role.OPERATOR, name="a-operator")
    admin_plain, admin = store.create_key("tenant-a", Role.ADMIN, name="a-admin")
    return {
        "viewer": (viewer_plain, viewer),
        "operator": (op_plain, op),
        "admin": (admin_plain, admin),
    }


@pytest.fixture
def tenant_b_keys(store):
    """Tenant B with an admin key."""
    admin_plain, admin = store.create_key("tenant-b", Role.ADMIN, name="b-admin")
    return {"admin": (admin_plain, admin)}


# ── Authentication negatives ──

def test_no_key_rejected(store):
    """Missing API key → 401."""
    with pytest.raises(AuthError) as exc:
        store.authenticate(None)
    assert exc.value.status_code == 401


def test_empty_key_rejected(store):
    """Empty string key → 401."""
    with pytest.raises(AuthError) as exc:
        store.authenticate("")
    assert exc.value.status_code == 401


def test_wrong_key_rejected(store, tenant_a_keys):
    """Random string → 401 (not 500, not 403)."""
    with pytest.raises(AuthError) as exc:
        store.authenticate("azs_totally_bogus_key_12345")
    assert exc.value.status_code == 401


def test_tampered_key_rejected(store, tenant_a_keys):
    """Valid key with one char changed → 401."""
    plain, _ = tenant_a_keys["viewer"]
    tampered = plain[:-1] + ("X" if plain[-1] != "X" else "Y")
    with pytest.raises(AuthError) as exc:
        store.authenticate(tampered)
    assert exc.value.status_code == 401


def test_revoked_key_rejected(store, tenant_a_keys):
    """Revoked key → 401 even though the hash matches."""
    plain, key = tenant_a_keys["operator"]
    # Sanity: works before revocation
    ctx = store.authenticate(plain)
    assert ctx.tenant_id == "tenant-a"
    # Revoke
    assert store.revoke_key(key.key_id, revoked_by="test")
    # Now rejected
    with pytest.raises(AuthError) as exc:
        store.authenticate(plain)
    assert exc.value.status_code == 401


def test_expired_key_rejected(store):
    """Expired key → 401."""
    plain, key = store.create_key("tenant-a", Role.VIEWER, expires_in_days=0.000001)  # ~86ms
    time.sleep(0.15)
    with pytest.raises(AuthError) as exc:
        store.authenticate(plain)
    assert exc.value.status_code == 401
    assert "expired" in str(exc.value).lower()


# ── Authorization (RBAC) negatives ──

def test_viewer_cannot_do_operator(store, tenant_a_keys):
    """Viewer key → 403 on operator-required action."""
    plain, _ = tenant_a_keys["viewer"]
    ctx = store.authenticate(plain)
    with pytest.raises(AuthError) as exc:
        store.require_role(ctx, Role.OPERATOR)
    assert exc.value.status_code == 403


def test_viewer_cannot_do_admin(store, tenant_a_keys):
    """Viewer key → 403 on admin-required action."""
    plain, _ = tenant_a_keys["viewer"]
    ctx = store.authenticate(plain)
    with pytest.raises(AuthError) as exc:
        store.require_role(ctx, Role.ADMIN)
    assert exc.value.status_code == 403


def test_operator_cannot_do_admin(store, tenant_a_keys):
    """Operator key → 403 on admin-required action."""
    plain, _ = tenant_a_keys["operator"]
    ctx = store.authenticate(plain)
    with pytest.raises(AuthError) as exc:
        store.require_role(ctx, Role.ADMIN)
    assert exc.value.status_code == 403


def test_operator_can_do_viewer(store, tenant_a_keys):
    """Operator CAN do viewer actions (positive control)."""
    plain, _ = tenant_a_keys["operator"]
    ctx = store.authenticate(plain)
    store.require_role(ctx, Role.VIEWER)  # Should not raise


def test_admin_can_do_all(store, tenant_a_keys):
    """Admin CAN do everything (positive control)."""
    plain, _ = tenant_a_keys["admin"]
    ctx = store.authenticate(plain)
    store.require_role(ctx, Role.VIEWER)
    store.require_role(ctx, Role.OPERATOR)
    store.require_role(ctx, Role.ADMIN)


# ── Tenant isolation negatives ──

def test_tenant_a_key_has_tenant_a_context(store, tenant_a_keys):
    """Auth context is bound to the key's tenant — no confusion."""
    plain, _ = tenant_a_keys["viewer"]
    ctx = store.authenticate(plain)
    assert ctx.tenant_id == "tenant-a"
    assert ctx.tenant_id != "tenant-b"


def test_keys_are_tenant_scoped_in_listing(store, tenant_a_keys, tenant_b_keys):
    """list_keys(tenant-a) must NOT include tenant-b keys."""
    a_keys = store.list_keys("tenant-a")
    b_keys = store.list_keys("tenant-b")
    a_ids = {k["key_id"] for k in a_keys}
    b_ids = {k["key_id"] for k in b_keys}
    assert len(a_ids & b_ids) == 0, "Cross-tenant key leak in listing!"
    assert len(a_keys) == 3
    assert len(b_keys) == 1


def test_key_plaintext_never_stored(store, tenant_a_keys):
    """The plaintext key must not appear in stored data or listings."""
    plain, key = tenant_a_keys["admin"]
    # Not in the ApiKey object
    assert plain not in str(key.key_hash)
    assert plain not in str(key.salt)
    # Not in listings
    for k in store.list_keys("tenant-a"):
        assert plain not in str(k)
    # Not in audit log
    for event in store.get_audit_log(limit=100):
        assert plain not in str(event)


def test_audit_log_has_no_secrets(store, tenant_a_keys):
    """Audit events must never contain key material."""
    plain, _ = tenant_a_keys["viewer"]
    store.authenticate(plain)  # Generate audit events
    for event in store.get_audit_log(limit=50):
        event_str = str(event)
        assert plain not in event_str
        assert "plaintext" not in event_str.lower()


# ── Rotation negatives ──

def test_rotate_nonexistent_key_fails(store):
    """Rotating a key that doesn't exist → KeyError."""
    with pytest.raises(KeyError):
        store.rotate_key("sk_nonexistent", rotated_by="test")


def test_rotate_revoked_key_fails(store, tenant_a_keys):
    """Rotating an already-revoked key → ValueError."""
    _, key = tenant_a_keys["viewer"]
    store.revoke_key(key.key_id)
    with pytest.raises(ValueError):
        store.rotate_key(key.key_id, rotated_by="test")
