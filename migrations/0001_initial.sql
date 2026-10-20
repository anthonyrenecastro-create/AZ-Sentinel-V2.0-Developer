-- AZ Sentinel V2.0 Developer — initial schema (PostgreSQL)
-- Mirrors the SQLite schema in gateway/core/store.py (Phase 4) and adds the
-- Phase 5 tenant tables. Apply with gateway/core/migrate.py or psql.
-- Timestamps are epoch REALs to preserve the Python record semantics exactly.

CREATE TABLE IF NOT EXISTS schema_migrations (
    version     TEXT PRIMARY KEY,
    applied_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS feedback (
    id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant_id     TEXT NOT NULL,
    request_id    TEXT NOT NULL,
    drift_score   DOUBLE PRECISION NOT NULL,
    risk_level    TEXT NOT NULL,
    actions_taken TEXT NOT NULL DEFAULT '[]',
    outcome       TEXT NOT NULL,
    reviewer      TEXT NOT NULL DEFAULT '',
    notes         TEXT NOT NULL DEFAULT '',
    created_at    DOUBLE PRECISION NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_feedback_tenant ON feedback(tenant_id);
CREATE INDEX IF NOT EXISTS idx_feedback_request ON feedback(request_id);

CREATE TABLE IF NOT EXISTS baseline_versions (
    id         BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant_id  TEXT NOT NULL,
    version    INTEGER NOT NULL,
    payload    TEXT NOT NULL,
    reason     TEXT NOT NULL DEFAULT '',
    created_by TEXT NOT NULL DEFAULT '',
    created_at DOUBLE PRECISION NOT NULL,
    is_active  INTEGER NOT NULL DEFAULT 0,
    UNIQUE(tenant_id, version)
);
CREATE INDEX IF NOT EXISTS idx_baseline_tenant ON baseline_versions(tenant_id);

CREATE TABLE IF NOT EXISTS calibration_log (
    id             BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant_id      TEXT NOT NULL,
    parameter      TEXT NOT NULL,
    old_value      TEXT,
    new_value      TEXT,
    rationale      TEXT NOT NULL,
    approved_by    TEXT NOT NULL DEFAULT '',
    is_high_impact INTEGER NOT NULL DEFAULT 0,
    reverted       INTEGER NOT NULL DEFAULT 0,
    created_at     DOUBLE PRECISION NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_calibration_tenant ON calibration_log(tenant_id);

CREATE TABLE IF NOT EXISTS predictions (
    id                     BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant_id              TEXT NOT NULL,
    predicted_drift        DOUBLE PRECISION NOT NULL,
    predicted_risk         TEXT NOT NULL,
    actual_outcome         TEXT,
    intervention_applied   INTEGER NOT NULL DEFAULT 0,
    intervention_succeeded INTEGER,
    created_at             DOUBLE PRECISION NOT NULL,
    resolved_at            DOUBLE PRECISION
);
CREATE INDEX IF NOT EXISTS idx_predictions_tenant ON predictions(tenant_id);

-- Phase 5 tenant credential + audit tables. TenantStore (gateway/core/
-- tenants.py) currently keeps this state in memory; these tables are the
-- persistence target and are migrated now so deployments can adopt the
-- PostgreSQL tenant store without a second migration round.
CREATE TABLE IF NOT EXISTS api_keys (
    key_id      TEXT PRIMARY KEY,
    tenant_id   TEXT NOT NULL,
    role        INTEGER NOT NULL,
    salt        BYTEA NOT NULL,
    key_hash    BYTEA NOT NULL,
    created_at  DOUBLE PRECISION NOT NULL,
    expires_at  DOUBLE PRECISION,
    revoked_at  DOUBLE PRECISION,
    label       TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_api_keys_tenant ON api_keys(tenant_id);

CREATE TABLE IF NOT EXISTS audit_log (
    id         BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant_id  TEXT NOT NULL DEFAULT '',
    event      TEXT NOT NULL,
    key_id     TEXT NOT NULL DEFAULT '',
    detail     TEXT NOT NULL DEFAULT '{}',
    created_at DOUBLE PRECISION NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_tenant ON audit_log(tenant_id);
