-- AZ Sentinel V2.0 Developer — migration 0002: tenant key metadata columns.
--
-- 0001 created api_keys with (key_id, tenant_id, role, salt, key_hash,
-- created_at, expires_at, revoked_at, label). PersistentTenantStore
-- (gateway/core/tenants.py) needs three more fields to reach semantic
-- parity with the in-memory TenantStore it replaces:
--   last_used_at : epoch REAL, touched on each successful authentication
--   name         : human-readable label (0001's `label` is kept for compat)
--   created_by   : who provisioned the key (audit context)
-- Revocation does NOT need a new column: revoked <=> revoked_at IS NOT NULL.
-- All statements are idempotent (ADD COLUMN IF NOT EXISTS).

ALTER TABLE api_keys ADD COLUMN IF NOT EXISTS last_used_at DOUBLE PRECISION;
ALTER TABLE api_keys ADD COLUMN IF NOT EXISTS name TEXT NOT NULL DEFAULT '';
ALTER TABLE api_keys ADD COLUMN IF NOT EXISTS created_by TEXT NOT NULL DEFAULT '';
