"""Multi-tenant auth, RBAC, and isolation for AZ Sentinel.

Replaces the single-API-key model with:
- Per-tenant API keys (scrypt-hashed, never stored in plaintext)
- RBAC: admin > operator > viewer
- Tenant isolation: keys are scoped; a key can only access its own tenant
- Key rotation (grace period) and revocation
- Audit trail for all auth events

Design:
- Keys are stored as scrypt hashes. The plaintext key is shown ONCE at creation.
- Each key has: tenant_id, role, created_at, expires_at, revoked flag.
- Rotation: create a new key, both work during grace period, then revoke old.
- RBAC enforcement: endpoints declare required role; viewer < operator < admin.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any, Optional


class Role(IntEnum):
    """RBAC roles. Higher value = more privilege."""

    VIEWER = 1      # Read telemetry, baselines, calibration reports
    OPERATOR = 2    # + run stabilize, submit feedback, trigger actions
    ADMIN = 3       # + manage keys, adjust thresholds, rollback baselines


ROLE_NAMES = {Role.VIEWER: "viewer", Role.OPERATOR: "operator", Role.ADMIN: "admin"}


@dataclass
class ApiKey:
    """A tenant-scoped API key."""

    key_id: str                    # Public identifier (e.g. "sk_abc123")
    tenant_id: str
    role: Role
    key_hash: bytes                # scrypt hash (never the plaintext)
    salt: bytes
    created_at: float
    expires_at: Optional[float] = None
    revoked: bool = False
    revoked_at: Optional[float] = None
    last_used_at: Optional[float] = None
    # Metadata
    name: str = ""                 # Human-readable label
    created_by: str = ""


@dataclass
class AuthContext:
    """Authenticated request context."""

    tenant_id: str
    role: Role
    key_id: str
    authenticated_at: float = field(default_factory=time.time)


class AuthError(Exception):
    """Base auth exception."""

    def __init__(self, message: str, status_code: int = 401):
        super().__init__(message)
        self.status_code = status_code


class TenantStore:
    """In-memory tenant/key store. Thread-safe.

    For production (Phase 8), back this with PostgreSQL. The interface
    is designed so the swap doesn't change callers.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._keys: dict[str, ApiKey] = {}           # key_id -> ApiKey
        self._hash_index: dict[bytes, str] = {}      # key_hash -> key_id (for lookup)
        self._audit: list[dict] = []                 # Auth audit trail
        self._audit_lock = threading.Lock()

    def _hash_key(self, plaintext: str, salt: bytes) -> bytes:
        return hashlib.scrypt(
            plaintext.encode("utf-8"),
            salt=salt,
            n=16384, r=8, p=1,
            dklen=32,
        )

    def create_key(
        self,
        tenant_id: str,
        role: Role,
        *,
        name: str = "",
        created_by: str = "",
        expires_in_days: Optional[float] = None,
    ) -> tuple[str, ApiKey]:
        """Create a new API key. Returns (plaintext_key, ApiKey).

        The plaintext key is returned ONCE. It is never stored.
        """
        key_id = f"sk_{secrets.token_hex(8)}"
        plaintext = f"azs_{secrets.token_urlsafe(32)}"
        salt = os.urandom(16)
        key_hash = self._hash_key(plaintext, salt)

        now = time.time()
        api_key = ApiKey(
            key_id=key_id,
            tenant_id=tenant_id,
            role=role,
            key_hash=key_hash,
            salt=salt,
            created_at=now,
            expires_at=now + expires_in_days * 86400 if expires_in_days else None,
            name=name,
            created_by=created_by,
        )
        with self._lock:
            self._keys[key_id] = api_key
            # Index by hash for O(1) lookup (we store hash->key_id, not plaintext)
            # Note: we can't index by plaintext since we don't store it.
            # Instead, on authenticate we iterate (acceptable for <10k keys).
        self._audit_event("key_created", tenant_id, key_id, {"role": ROLE_NAMES[role], "by": created_by})
        return plaintext, api_key

    def authenticate(self, plaintext_key: Optional[str]) -> AuthContext:
        """Authenticate a plaintext key. Returns AuthContext or raises AuthError."""
        if not plaintext_key:
            raise AuthError("Missing API key", 401)

        with self._lock:
            # Find matching key by trying each hash (timing-safe compare)
            matched: Optional[ApiKey] = None
            for api_key in self._keys.values():
                if api_key.revoked:
                    continue
                candidate_hash = self._hash_key(plaintext_key, api_key.salt)
                if hmac.compare_digest(candidate_hash, api_key.key_hash):
                    matched = api_key
                    break

            if matched is None:
                self._audit_event("auth_failed", "unknown", "unknown", {"reason": "invalid_key"})
                raise AuthError("Invalid API key", 401)

            # Check expiry
            now = time.time()
            if matched.expires_at and now > matched.expires_at:
                self._audit_event("auth_failed", matched.tenant_id, matched.key_id, {"reason": "expired"})
                raise AuthError("API key expired", 401)

            matched.last_used_at = now

        self._audit_event("auth_success", matched.tenant_id, matched.key_id, {})
        return AuthContext(
            tenant_id=matched.tenant_id,
            role=matched.role,
            key_id=matched.key_id,
        )

    def require_role(self, ctx: AuthContext, minimum: Role) -> None:
        """Enforce RBAC. Raises AuthError (403) if insufficient."""
        if ctx.role < minimum:
            self._audit_event(
                "authz_denied", ctx.tenant_id, ctx.key_id,
                {"required": ROLE_NAMES[minimum], "had": ROLE_NAMES[ctx.role]},
            )
            raise AuthError(
                f"Insufficient privilege: need '{ROLE_NAMES[minimum]}', have '{ROLE_NAMES[ctx.role]}'",
                403,
            )

    def revoke_key(self, key_id: str, revoked_by: str = "") -> bool:
        """Revoke a key immediately. Returns True if found."""
        with self._lock:
            api_key = self._keys.get(key_id)
            if api_key is None:
                return False
            api_key.revoked = True
            api_key.revoked_at = time.time()
        self._audit_event("key_revoked", api_key.tenant_id, key_id, {"by": revoked_by})
        return True

    def rotate_key(
        self,
        old_key_id: str,
        *,
        grace_period_seconds: float = 3600,
        rotated_by: str = "",
    ) -> tuple[str, ApiKey]:
        """Rotate a key: create new, keep old valid for grace period.

        Returns (new_plaintext, new_ApiKey). The old key is NOT auto-revoked;
        the caller should revoke it after the grace period, or use a scheduler.
        """
        with self._lock:
            old = self._keys.get(old_key_id)
            if old is None:
                raise KeyError(f"Key {old_key_id} not found")
            if old.revoked:
                raise ValueError(f"Key {old_key_id} already revoked")

            tenant_id, role, name = old.tenant_id, old.role, old.name

        plaintext, new_key = self.create_key(
            tenant_id, role,
            name=f"{name} (rotated)",
            created_by=rotated_by,
            expires_in_days=None,
        )
        # Set old key to expire after grace period (if not already expiring sooner)
        with self._lock:
            old = self._keys[old_key_id]
            grace_expiry = time.time() + grace_period_seconds
            if old.expires_at is None or old.expires_at > grace_expiry:
                old.expires_at = grace_expiry

        self._audit_event("key_rotated", tenant_id, old_key_id, {
            "new_key_id": new_key.key_id,
            "grace_seconds": grace_period_seconds,
            "by": rotated_by,
        })
        return plaintext, new_key

    def list_keys(self, tenant_id: str) -> list[dict]:
        """List keys for a tenant (metadata only, never hashes)."""
        with self._lock:
            return [
                {
                    "key_id": k.key_id,
                    "role": ROLE_NAMES[k.role],
                    "name": k.name,
                    "created_at": k.created_at,
                    "expires_at": k.expires_at,
                    "revoked": k.revoked,
                    "last_used_at": k.last_used_at,
                }
                for k in self._keys.values()
                if k.tenant_id == tenant_id
            ]

    def _audit_event(self, event: str, tenant_id: str, key_id: str, detail: dict) -> None:
        with self._audit_lock:
            self._audit.append({
                "event": event,
                "tenant_id": tenant_id,
                "key_id": key_id,
                "at": time.time(),
                "detail": detail,
            })
            # Keep last 10k events
            if len(self._audit) > 10_000:
                self._audit = self._audit[-10_000:]

    def get_audit_log(self, tenant_id: Optional[str] = None, limit: int = 100) -> list[dict]:
        """Get auth audit log, optionally filtered by tenant."""
        with self._audit_lock:
            events = self._audit
            if tenant_id:
                events = [e for e in events if e["tenant_id"] == tenant_id]
            # Redact: never include key material (we don't store it, but be explicit)
            return [
                {k: v for k, v in e.items() if k != "plaintext"}
                for e in events[-limit:]
            ]


# Global tenant store (persistent since P0 #2, 2026-10-21)
_tenant_store: Optional[TenantStore] = None
_store_lock = threading.Lock()


class PersistentTenantStore(TenantStore):
    """TenantStore backed by a persistent store (SQLite or PostgreSQL).

    Implements the EXACT public API of TenantStore (create_key,
    authenticate, require_role, revoke_key, rotate_key, list_keys,
    get_audit_log) so callers don't change. The DAL contract it relies on
    is implemented by both PersistentStore (SQLite) and PostgresStore:
      save_api_key(row), fetch_api_key_rows(), revoke_api_key(key_id,
      revoked_at), set_api_key_expiry(key_id, expires_at),
      touch_api_key(key_id, last_used_at), list_api_key_rows(tenant_id),
      record_audit_event(event, tenant_id, key_id, detail_json, created_at),
      get_audit_events(tenant_id, limit)

    Shared row layout:
      api_keys: (key_id, tenant_id, role, salt, key_hash, created_at,
                 expires_at, revoked_at, last_used_at, name, label, created_by)
    revoked <=> revoked_at IS NOT NULL. salt/key_hash come back from PG as
    memoryview and are normalized to bytes.

    Differences vs the in-memory store (documented, intentional):
    - The audit log is unbounded in the DB (the in-memory store caps at
      10k events to bound RAM).
    - authenticate() scans all key rows and scrypt-hashes each candidate,
      same O(n) algorithm as in-memory (documented for <10k keys).
    """

    def __init__(self, backend: Any) -> None:
        # Do NOT call super().__init__(): no in-memory dicts are used.
        self._backend = backend

    @staticmethod
    def _row_to_key(row: tuple) -> ApiKey:
        (key_id, tenant_id, role, salt, key_hash, created_at, expires_at,
         revoked_at, last_used_at, name, label, created_by) = row
        return ApiKey(
            key_id=key_id,
            tenant_id=tenant_id,
            role=Role(int(role)),
            key_hash=bytes(key_hash),
            salt=bytes(salt),
            created_at=created_at,
            expires_at=expires_at,
            revoked=revoked_at is not None,
            revoked_at=revoked_at,
            last_used_at=last_used_at,
            name=name or label or "",
            created_by=created_by or "",
        )

    def _audit_event(self, event: str, tenant_id: str, key_id: str, detail: dict) -> None:
        self._backend.record_audit_event(
            event, tenant_id, key_id, json.dumps(detail), time.time()
        )

    def create_key(
        self,
        tenant_id: str,
        role: Role,
        *,
        name: str = "",
        created_by: str = "",
        expires_in_days: Optional[float] = None,
    ) -> tuple[str, ApiKey]:
        key_id = f"sk_{secrets.token_hex(8)}"
        plaintext = f"azs_{secrets.token_urlsafe(32)}"
        salt = os.urandom(16)
        key_hash = self._hash_key(plaintext, salt)

        now = time.time()
        api_key = ApiKey(
            key_id=key_id,
            tenant_id=tenant_id,
            role=role,
            key_hash=key_hash,
            salt=salt,
            created_at=now,
            expires_at=now + expires_in_days * 86400 if expires_in_days else None,
            name=name,
            created_by=created_by,
        )
        self._backend.save_api_key((
            key_id, tenant_id, int(role), salt, key_hash, now,
            api_key.expires_at, None, None, name, name, created_by,
        ))
        self._audit_event("key_created", tenant_id, key_id,
                          {"role": ROLE_NAMES[role], "by": created_by})
        return plaintext, api_key

    def authenticate(self, plaintext_key: Optional[str]) -> AuthContext:
        if not plaintext_key:
            raise AuthError("Missing API key", 401)

        matched: Optional[ApiKey] = None
        for row in self._backend.fetch_api_key_rows():
            api_key = self._row_to_key(row)
            if api_key.revoked:
                continue
            candidate_hash = self._hash_key(plaintext_key, api_key.salt)
            if hmac.compare_digest(candidate_hash, api_key.key_hash):
                matched = api_key
                break

        if matched is None:
            self._audit_event("auth_failed", "unknown", "unknown", {"reason": "invalid_key"})
            raise AuthError("Invalid API key", 401)

        now = time.time()
        if matched.expires_at and now > matched.expires_at:
            self._audit_event("auth_failed", matched.tenant_id, matched.key_id,
                              {"reason": "expired"})
            raise AuthError("API key expired", 401)

        self._backend.touch_api_key(matched.key_id, now)
        self._audit_event("auth_success", matched.tenant_id, matched.key_id, {})
        return AuthContext(
            tenant_id=matched.tenant_id,
            role=matched.role,
            key_id=matched.key_id,
        )

    def revoke_key(self, key_id: str, revoked_by: str = "") -> bool:
        ok = self._backend.revoke_api_key(key_id, time.time())
        if ok:
            row = next((r for r in self._backend.fetch_api_key_rows() if r[0] == key_id), None)
            tenant_id = row[1] if row else "unknown"
            self._audit_event("key_revoked", tenant_id, key_id, {"by": revoked_by})
        return ok

    def rotate_key(
        self,
        old_key_id: str,
        *,
        grace_period_seconds: float = 3600,
        rotated_by: str = "",
    ) -> tuple[str, ApiKey]:
        rows = {r[0]: r for r in self._backend.fetch_api_key_rows()}
        if old_key_id not in rows:
            raise KeyError(f"Key {old_key_id} not found")
        old = self._row_to_key(rows[old_key_id])
        if old.revoked:
            raise ValueError(f"Key {old_key_id} already revoked")

        plaintext, new_key = self.create_key(
            old.tenant_id, old.role,
            name=f"{old.name} (rotated)" if old.name else "(rotated)",
            created_by=rotated_by,
        )
        grace_expiry = time.time() + grace_period_seconds
        if old.expires_at is None or old.expires_at > grace_expiry:
            self._backend.set_api_key_expiry(old_key_id, grace_expiry)

        self._audit_event("key_rotated", old.tenant_id, old_key_id, {
            "new_key_id": new_key.key_id,
            "grace_seconds": grace_period_seconds,
            "by": rotated_by,
        })
        return plaintext, new_key

    def list_keys(self, tenant_id: str) -> list[dict]:
        out = []
        for row in self._backend.list_api_key_rows(tenant_id):
            api_key = self._row_to_key(row)
            out.append({
                "key_id": api_key.key_id,
                "role": ROLE_NAMES[api_key.role],
                "name": api_key.name,
                "created_at": api_key.created_at,
                "expires_at": api_key.expires_at,
                "revoked": api_key.revoked,
                "last_used_at": api_key.last_used_at,
            })
        return out

    def get_audit_log(self, tenant_id: Optional[str] = None, limit: int = 100) -> list[dict]:
        return [
            {
                "event": r[2],
                "tenant_id": r[1],
                "key_id": r[3],
                "at": r[5],
                "detail": json.loads(r[4]) if r[4] else {},
            }
            for r in self._backend.get_audit_events(tenant_id, limit)
        ]


def get_tenant_store() -> TenantStore:
    global _tenant_store
    with _store_lock:
        if _tenant_store is None:
            # Persistent since P0 #2 (2026-10-21): keys survive restarts.
            # Backend selection mirrors make_store: PostgreSQL when
            # AZ_SENTINEL_DB_DSN is set, otherwise the local SQLite file.
            from gateway.core.config import load_settings
            from gateway.core.store_pg import make_store

            settings = load_settings()
            backend = make_store(settings.db_dsn or None, settings.sqlite_path)
            _tenant_store = PersistentTenantStore(backend)
        return _tenant_store
