"""PostgreSQL-backed persistent store for AZ Sentinel.

Implements the same public interface as PersistentStore (store.py) so the
gateway can swap backends by configuration. Uses psycopg 3 (pip install
"psycopg[binary]"); the import is lazy so the gateway still runs on SQLite
when PostgreSQL is not configured.

Table layout: migrations/0001_initial.sql.

Honest status: this module is code-complete and its SQL is parse-validated
against the PostgreSQL grammar (see tests/test_store_pg.py), but it has NOT
been exercised against a live PostgreSQL server in this environment — no
Postgres or Docker was available on the build VM. Live integration is a
Phase 9 item to run in CI or on a machine with Postgres.
"""

from __future__ import annotations

import json
import threading
import time
from typing import Any, Callable, Optional

from gateway.core.store import (
    BaselineVersion,
    CalibrationEntry,
    FeedbackRecord,
    PredictionRecord,
)

_MIGRATIONS_DIR = "migrations"


def _require_psycopg():
    try:
        import psycopg  # type: ignore
    except ImportError as exc:
        raise RuntimeError(
            "PostgresStore requires psycopg 3: pip install 'psycopg[binary]'"
        ) from exc
    return psycopg


class PostgresStore:
    """Thread-safe PostgreSQL store mirroring PersistentStore's API."""

    def __init__(
        self,
        dsn: str,
        connection_factory: Optional[Callable[[], Any]] = None,
    ) -> None:
        """dsn: libpq connection string, e.g.
        postgresql://azsentinel:secret@postgres:5432/azsentinel

        connection_factory: optional injector used by tests; must return a
        psycopg-compatible connection object.
        """
        if not dsn:
            raise ValueError("PostgresStore requires a DSN (AZ_SENTINEL_DB_DSN).")
        self.dsn = dsn
        self._lock = threading.Lock()
        psycopg = _require_psycopg()
        self._conn = connection_factory() if connection_factory else psycopg.connect(
            dsn, autocommit=False
        )
        self._migrate()

    # ── Schema ─────────────────────────────────────────────────────────

    def _migrate(self) -> None:
        from gateway.core.migrate import apply_migrations

        with self._lock:
            apply_migrations(self._conn, _MIGRATIONS_DIR)

    def _one(self, sql: str, params: tuple = ()) -> Any:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(sql, params)
            row = cur.fetchone()
            cur.close()
            self._conn.commit()
            return row

    def _all(self, sql: str, params: tuple = ()) -> list[Any]:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(sql, params)
            rows = cur.fetchall()
            cur.close()
            self._conn.commit()
            return rows

    def _insert(self, sql: str, params: tuple) -> int:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(sql + " RETURNING id", params)
            row = cur.fetchone()
            cur.close()
            self._conn.commit()
            return int(row[0]) if row else 0

    # ── Feedback ───────────────────────────────────────────────────────

    def record_feedback(self, rec: FeedbackRecord) -> int:
        return self._insert(
            """INSERT INTO feedback
               (tenant_id, request_id, drift_score, risk_level, actions_taken,
                outcome, reviewer, notes, created_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
            (
                rec.tenant_id, rec.request_id, rec.drift_score, rec.risk_level,
                json.dumps(rec.actions_taken), rec.outcome, rec.reviewer,
                rec.notes, rec.created_at or time.time(),
            ),
        )

    def get_feedback(self, tenant_id: str, limit: int = 100) -> list[FeedbackRecord]:
        rows = self._all(
            "SELECT id, tenant_id, request_id, drift_score, risk_level, "
            "actions_taken, outcome, reviewer, notes, created_at "
            "FROM feedback WHERE tenant_id = %s ORDER BY created_at DESC LIMIT %s",
            (tenant_id, limit),
        )
        return [
            FeedbackRecord(
                id=r[0], tenant_id=r[1], request_id=r[2], drift_score=r[3],
                risk_level=r[4], actions_taken=json.loads(r[5]), outcome=r[6],
                reviewer=r[7], notes=r[8], created_at=r[9],
            )
            for r in rows
        ]

    def feedback_stats(self, tenant_id: str) -> dict[str, Any]:
        rows = self._all(
            "SELECT outcome, COUNT(*) FROM feedback WHERE tenant_id = %s GROUP BY outcome",
            (tenant_id,),
        )
        total_row = self._one(
            "SELECT COUNT(*) FROM feedback WHERE tenant_id = %s", (tenant_id,)
        )
        total = int(total_row[0]) if total_row else 0
        stats = {r[0]: r[1] for r in rows}
        stats["total"] = total
        fp = stats.get("false_positive", 0)
        stats["false_positive_rate"] = fp / total if total > 0 else 0.0
        return stats

    # ── Baseline versions ──────────────────────────────────────────────

    def save_baseline(self, bv: BaselineVersion) -> int:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(
                "SELECT COALESCE(MAX(version), 0) FROM baseline_versions WHERE tenant_id = %s",
                (bv.tenant_id,),
            )
            next_version = int(cur.fetchone()[0]) + 1
            cur.execute(
                "UPDATE baseline_versions SET is_active = 0 WHERE tenant_id = %s",
                (bv.tenant_id,),
            )
            cur.execute(
                """INSERT INTO baseline_versions
                   (tenant_id, version, payload, reason, created_by, created_at, is_active)
                   VALUES (%s, %s, %s, %s, %s, %s, 1) RETURNING id""",
                (
                    bv.tenant_id, next_version, json.dumps(bv.payload),
                    bv.reason, bv.created_by, bv.created_at or time.time(),
                ),
            )
            row = cur.fetchone()
            cur.close()
            self._conn.commit()
            return int(row[0]) if row else 0

    def get_active_baseline(self, tenant_id: str) -> Optional[BaselineVersion]:
        row = self._one(
            "SELECT id, tenant_id, version, payload, reason, created_by, created_at, is_active "
            "FROM baseline_versions WHERE tenant_id = %s AND is_active = 1",
            (tenant_id,),
        )
        if not row:
            return None
        return BaselineVersion(
            id=row[0], tenant_id=row[1], version=row[2], payload=json.loads(row[3]),
            reason=row[4], created_by=row[5], created_at=row[6], is_active=bool(row[7]),
        )

    def list_baseline_versions(self, tenant_id: str) -> list[BaselineVersion]:
        rows = self._all(
            "SELECT id, tenant_id, version, payload, reason, created_by, created_at, is_active "
            "FROM baseline_versions WHERE tenant_id = %s ORDER BY version DESC",
            (tenant_id,),
        )
        return [
            BaselineVersion(
                id=r[0], tenant_id=r[1], version=r[2], payload=json.loads(r[3]),
                reason=r[4], created_by=r[5], created_at=r[6], is_active=bool(r[7]),
            )
            for r in rows
        ]

    def rollback_baseline(self, tenant_id: str, version: int) -> bool:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(
                "SELECT id FROM baseline_versions WHERE tenant_id = %s AND version = %s",
                (tenant_id, version),
            )
            if not cur.fetchone():
                cur.close()
                self._conn.rollback()
                return False
            cur.execute(
                "UPDATE baseline_versions SET is_active = 0 WHERE tenant_id = %s",
                (tenant_id,),
            )
            cur.execute(
                "UPDATE baseline_versions SET is_active = 1 "
                "WHERE tenant_id = %s AND version = %s",
                (tenant_id, version),
            )
            cur.close()
            self._conn.commit()
            return True

    # ── Calibration ────────────────────────────────────────────────────

    def log_calibration(self, entry: CalibrationEntry) -> int:
        """Record a calibration change. High-impact changes REQUIRE approval."""
        if entry.is_high_impact and not entry.approved_by:
            raise ValueError(
                "High-impact calibration changes require human approval (approved_by must be set)"
            )
        if not entry.rationale:
            raise ValueError("Calibration changes require a rationale")
        return self._insert(
            """INSERT INTO calibration_log
               (tenant_id, parameter, old_value, new_value, rationale,
                approved_by, is_high_impact, reverted, created_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s, 0, %s)""",
            (
                entry.tenant_id, entry.parameter,
                json.dumps(entry.old_value), json.dumps(entry.new_value),
                entry.rationale, entry.approved_by,
                1 if entry.is_high_impact else 0,
                entry.created_at or time.time(),
            ),
        )

    def get_calibration_history(
        self, tenant_id: str, limit: int = 100
    ) -> list[CalibrationEntry]:
        rows = self._all(
            "SELECT id, tenant_id, parameter, old_value, new_value, rationale, "
            "approved_by, is_high_impact, reverted, created_at "
            "FROM calibration_log WHERE tenant_id = %s ORDER BY created_at DESC LIMIT %s",
            (tenant_id, limit),
        )
        return [
            CalibrationEntry(
                id=r[0], tenant_id=r[1], parameter=r[2],
                old_value=json.loads(r[3]) if r[3] else None,
                new_value=json.loads(r[4]) if r[4] else None,
                rationale=r[5], approved_by=r[6],
                is_high_impact=bool(r[7]), reverted=bool(r[8]), created_at=r[9],
            )
            for r in rows
        ]

    def revert_calibration(self, entry_id: int) -> bool:
        """Mark a calibration change as reverted."""
        row = self._one(
            "UPDATE calibration_log SET reverted = 1 WHERE id = %s RETURNING id",
            (entry_id,),
        )
        return row is not None

    # ── Predictions / metrics ──────────────────────────────────────────

    def record_prediction(self, rec: PredictionRecord) -> int:
        return self._insert(
            """INSERT INTO predictions
               (tenant_id, predicted_drift, predicted_risk, actual_outcome,
                intervention_applied, intervention_succeeded, created_at, resolved_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
            (
                rec.tenant_id, rec.predicted_drift, rec.predicted_risk,
                rec.actual_outcome, int(rec.intervention_applied),
                None if rec.intervention_succeeded is None else int(rec.intervention_succeeded),
                rec.created_at or time.time(), rec.resolved_at,
            ),
        )

    def calibration_metrics(self, tenant_id: str) -> dict[str, Any]:
        """Confusion-matrix calibration metrics over RESOLVED predictions,
        identical semantics to PersistentStore.calibration_metrics."""
        rows = self._all(
            "SELECT predicted_risk, actual_outcome, intervention_applied, "
            "intervention_succeeded FROM predictions "
            "WHERE tenant_id = %s AND actual_outcome IS NOT NULL",
            (tenant_id,),
        )
        total = len(rows)
        if total == 0:
            return {"total_resolved": 0, "note": "No resolved predictions yet"}

        tp = fp = fn = tn = 0
        interventions = 0
        intervention_successes = 0
        for pred_risk, outcome, intervened, succeeded in rows:
            predicted_positive = pred_risk in ("yellow", "red")
            actual_positive = outcome == "drift_confirmed"
            if predicted_positive and actual_positive:
                tp += 1
            elif predicted_positive and not actual_positive:
                fp += 1
            elif not predicted_positive and actual_positive:
                fn += 1
            else:
                tn += 1
            if intervened:
                interventions += 1
                if succeeded:
                    intervention_successes += 1

        return {
            "total_resolved": total,
            "true_positives": tp,
            "false_positives": fp,
            "false_negatives": fn,
            "true_negatives": tn,
            "precision": tp / (tp + fp) if (tp + fp) > 0 else 0.0,
            "recall": tp / (tp + fn) if (tp + fn) > 0 else 0.0,
            "false_positive_rate": fp / (fp + tn) if (fp + tn) > 0 else 0.0,
            "interventions": interventions,
            "intervention_success_rate": (
                intervention_successes / interventions if interventions > 0 else 0.0
            ),
        }

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ── Tenant keys (P0 #2, 2026-10-21) ─────────────────────────────────
    # DAL for PersistentTenantStore (gateway/core/tenants.py). Shared row
    # layout with PersistentStore (SQLite):
    #   api_keys: (key_id, tenant_id, role, salt, key_hash, created_at,
    #              expires_at, revoked_at, last_used_at, name, label, created_by)
    # salt/key_hash are BYTEA (psycopg returns memoryview); the store layer
    # normalizes to bytes. last_used_at/name/created_by come from migration
    # 0002_tenant_keys.sql (idempotent ADD COLUMN IF NOT EXISTS).

    def save_api_key(self, row: tuple) -> None:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(
                """INSERT INTO api_keys
                   (key_id, tenant_id, role, salt, key_hash, created_at,
                    expires_at, revoked_at, last_used_at, name, label, created_by)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                row,
            )
            cur.close()
            self._conn.commit()

    def fetch_api_key_rows(self) -> list[tuple]:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(
                "SELECT key_id, tenant_id, role, salt, key_hash, created_at, "
                "expires_at, revoked_at, last_used_at, name, label, created_by "
                "FROM api_keys"
            )
            rows = cur.fetchall()
            cur.close()
            self._conn.commit()
            return rows

    def revoke_api_key(self, key_id: str, revoked_at: float) -> bool:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(
                "UPDATE api_keys SET revoked_at = %s "
                "WHERE key_id = %s AND revoked_at IS NULL",
                (revoked_at, key_id),
            )
            changed = cur.rowcount > 0
            cur.close()
            self._conn.commit()
            return changed

    def set_api_key_expiry(self, key_id: str, expires_at: float) -> bool:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(
                "UPDATE api_keys SET expires_at = %s WHERE key_id = %s",
                (expires_at, key_id),
            )
            changed = cur.rowcount > 0
            cur.close()
            self._conn.commit()
            return changed

    def touch_api_key(self, key_id: str, last_used_at: float) -> None:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(
                "UPDATE api_keys SET last_used_at = %s WHERE key_id = %s",
                (last_used_at, key_id),
            )
            cur.close()
            self._conn.commit()

    def list_api_key_rows(self, tenant_id: str) -> list[tuple]:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(
                "SELECT key_id, tenant_id, role, salt, key_hash, created_at, "
                "expires_at, revoked_at, last_used_at, name, label, created_by "
                "FROM api_keys WHERE tenant_id = %s ORDER BY created_at",
                (tenant_id,),
            )
            rows = cur.fetchall()
            cur.close()
            self._conn.commit()
            return rows

    def record_audit_event(
        self, event: str, tenant_id: str, key_id: str, detail_json: str, created_at: float
    ) -> None:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(
                "INSERT INTO audit_log (tenant_id, event, key_id, detail, created_at) "
                "VALUES (%s, %s, %s, %s, %s)",
                (tenant_id, event, key_id, detail_json, created_at),
            )
            cur.close()
            self._conn.commit()

    def get_audit_events(self, tenant_id: Optional[str], limit: int) -> list[tuple]:
        with self._lock:
            cur = self._conn.cursor()
            if tenant_id:
                cur.execute(
                    "SELECT id, tenant_id, event, key_id, detail, created_at "
                    "FROM audit_log WHERE tenant_id = %s "
                    "ORDER BY created_at DESC LIMIT %s",
                    (tenant_id, limit),
                )
            else:
                cur.execute(
                    "SELECT id, tenant_id, event, key_id, detail, created_at "
                    "FROM audit_log ORDER BY created_at DESC LIMIT %s",
                    (limit,),
                )
            rows = cur.fetchall()
            cur.close()
            self._conn.commit()
            return rows


def make_store(dsn: Optional[str] = None, sqlite_path: str = "az_sentinel.db"):
    """Backend selector: PostgreSQL when AZ_SENTINEL_DB_DSN is set, else SQLite."""
    from gateway.core.store import PersistentStore

    if dsn:
        return PostgresStore(dsn)
    return PersistentStore(sqlite_path)
