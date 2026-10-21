# Migrations

Plain SQL, applied in filename order, recorded in `schema_migrations`.
PostgreSQL only (SQLite uses its own inline schema in `store.py`).

Run manually:

    python -m gateway.core.migrate postgresql://user:pass@host:5432/db

Or let the gateway apply them lazily when `PostgresStore` is first
constructed (backend is selected by `AZ_SENTINEL_DB_DSN` via
`gateway.core.store_pg.make_store`).

Files:

- `0001_initial.sql` — feedback, baseline_versions, calibration_log,
  predictions (Phase 4), plus `api_keys` and `audit_log` tables
  (Phase 5 schema).
- `0002_tenant_keys.sql` — backfills `last_used_at`, `name`, `created_by`
  on `api_keys` for `PersistentTenantStore` (P0 #2, 2026-10-21);
  idempotent `ADD COLUMN IF NOT EXISTS`, so it applies cleanly on top of
  a database that already ran 0001.
