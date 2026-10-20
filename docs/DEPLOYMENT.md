# Deployment

Everything runs locally without paid cloud. Three levels, easiest first.

## 1. Local Python (dev / benchmarks)

```bash
# Rust toolchain + venv
source test-venv/bin/activate            # or create: python3 -m venv test-venv
cd rust && maturin develop --release     # --release is REQUIRED (debug is ~14x slower)
cd .. && ALLOW_INSECURE_NO_AUTH=true uvicorn gateway.main:app --port 8000
```

Env: copy `.env.example` → `.env` and set real values. Set `GATEWAY_API_KEY`
for real auth; `AZ_SENTINEL_DB_DSN` to use PostgreSQL instead of SQLite.

## 2. Docker Compose (gateway + Postgres + frontend)

```bash
cp .env.example .env    # set GATEWAY_API_KEY and POSTGRES_PASSWORD
docker compose up --build
```

- Gateway: `http://localhost:8000` (health: `/v1/health`)
- Frontend: `http://localhost:8080` (nginx serves the app, proxies `/v1` to the gateway)
- Postgres 16 with a persistent volume; migrations are applied when the
  store is first constructed (lazy on first feedback write) or manually
  via `python -m gateway.core.migrate <DSN>`. The gateway persists
  feedback, baselines, calibration, predictions, and audit rows there.

## 3. Kubernetes (Helm)

`helm/az-sentinel-gateway/` — update `values.yaml` with your registry,
image tag, and a real `GATEWAY_API_KEY`; deploy a managed Postgres and set
`AZ_SENTINEL_DB_DSN` via a secret. Health probes use `/v1/health`.

## CI

`.github/workflows/ci.yml` runs on push/PR:
- Rust: `cargo build --release` + `cargo test --release` (release-only by policy)
- Python: `maturin develop --release` + full pytest **including a live
  PostgreSQL round-trip** (`test_pg_live_roundtrip`) against a PG 16 service
- Frontend: `npm ci` + production build
- Docker: gateway + frontend images build; `docker compose config` sanity
- Security: pip-audit + npm audit (informational, non-blocking)

## Backup & restore

- SQLite: copy `az_sentinel.db` (or `AZ_SENTINEL_DB_PATH`) — WAL mode.
- Postgres: `pg_dump azsentinel | gzip > backup.sql.gz`; restore with
  `psql azsentinel < backup.sql` — migrations are idempotent and re-runnable.
- Engine baseline snapshots: `engine.baseline_snapshot()` /
  `restore_baseline()` are the portable reference-baseline export/import
  (also used by the Redis persistence path in `replay.py`).

## Migrations

Plain SQL in `migrations/`, applied in filename order, recorded in
`schema_migrations`. Run `python -m gateway.core.migrate <DSN>` manually or
let the gateway apply them on startup.
