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
  (Phase 5 schema, tenant-store persistence is a P0 follow-up).
