"""Persistent store for AZ Sentinel Phase 4: feedback, baselines, calibration.

Uses SQLite locally (zero external deps, works offline). The interface is
designed so Phase 8 can swap in PostgreSQL without changing callers.

Stores:
- Feedback records: per-request human/auto feedback with outcomes
- Baseline versions: versioned snapshots of the Rust engine's learned baseline
- Calibration entries: every threshold/tuning change with rationale and audit
- Prediction records: drift predictions vs actual outcomes (for calibration metrics)

All writes are append-only where it matters (feedback, calibration, predictions)
so the audit trail is complete and reversible decisions can be reconstructed.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional


@dataclass
class FeedbackRecord:
    """A single feedback record."""

    id: Optional[int] = None
    tenant_id: str = ""
    request_id: str = ""               # Pipeline request correlation ID
    # What was predicted
    drift_score: float = 0.0
    risk_level: str = ""
    actions_taken: list[str] = field(default_factory=list)
    # What the feedback says
    outcome: str = ""                  # correct, false_positive, false_negative, partial
    reviewer: str = ""                 # user ID or "auto"
    notes: str = ""
    created_at: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "tenant_id": self.tenant_id,
            "request_id": self.request_id,
            "drift_score": self.drift_score,
            "risk_level": self.risk_level,
            "actions_taken": self.actions_taken,
            "outcome": self.outcome,
            "reviewer": self.reviewer,
            "notes": self.notes,
            "created_at": self.created_at,
        }


@dataclass
class BaselineVersion:
    """A versioned baseline snapshot."""

    id: Optional[int] = None
    tenant_id: str = ""
    version: int = 0
    # The baseline payload (from engine export_baseline)
    payload: dict[str, Any] = field(default_factory=dict)
    # Metadata
    reason: str = ""                   # Why this version was created
    created_by: str = ""               # user or "system"
    created_at: float = 0.0
    is_active: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "tenant_id": self.tenant_id,
            "version": self.version,
            "reason": self.reason,
            "created_by": self.created_by,
            "created_at": self.created_at,
            "is_active": self.is_active,
            "payload_keys": list(self.payload.keys()),
        }


@dataclass
class CalibrationEntry:
    """An audit record of a calibration change."""

    id: Optional[int] = None
    tenant_id: str = ""
    parameter: str = ""                # e.g. "drift_threshold_red"
    old_value: Any = None
    new_value: Any = None
    rationale: str = ""                # Why the change was made (REQUIRED)
    approved_by: str = ""              # Human approver (REQUIRED for high-impact)
    is_high_impact: bool = False       # Threshold/policy changes are high-impact
    reverted: bool = False             # Whether this change was later reverted
    created_at: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "tenant_id": self.tenant_id,
            "parameter": self.parameter,
            "old_value": self.old_value,
            "new_value": self.new_value,
            "rationale": self.rationale,
            "approved_by": self.approved_by,
            "is_high_impact": self.is_high_impact,
            "reverted": self.reverted,
            "created_at": self.created_at,
        }


@dataclass
class PredictionRecord:
    """A drift prediction compared against its outcome (for calibration metrics)."""

    id: Optional[int] = None
    tenant_id: str = ""
    predicted_drift: float = 0.0
    predicted_risk: str = ""
    # Outcome (filled in later when feedback arrives)
    actual_outcome: Optional[str] = None   # drift_confirmed, no_drift, unknown
    intervention_applied: bool = False
    intervention_succeeded: Optional[bool] = None
    created_at: float = 0.0
    resolved_at: Optional[float] = None


class PersistentStore:
    """SQLite-backed persistent store. Thread-safe."""

    def __init__(self, db_path: str | Path = "az_sentinel.db") -> None:
        self.db_path = str(db_path)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript("""
                CREATE TABLE IF NOT EXISTS feedback (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tenant_id TEXT NOT NULL,
                    request_id TEXT NOT NULL,
                    drift_score REAL NOT NULL,
                    risk_level TEXT NOT NULL,
                    actions_taken TEXT NOT NULL DEFAULT '[]',
                    outcome TEXT NOT NULL,
                    reviewer TEXT NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_feedback_tenant ON feedback(tenant_id);
                CREATE INDEX IF NOT EXISTS idx_feedback_request ON feedback(request_id);

                CREATE TABLE IF NOT EXISTS baseline_versions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tenant_id TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    payload TEXT NOT NULL,
                    reason TEXT NOT NULL DEFAULT '',
                    created_by TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    is_active INTEGER NOT NULL DEFAULT 0,
                    UNIQUE(tenant_id, version)
                );
                CREATE INDEX IF NOT EXISTS idx_baseline_tenant ON baseline_versions(tenant_id);

                CREATE TABLE IF NOT EXISTS calibration_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tenant_id TEXT NOT NULL,
                    parameter TEXT NOT NULL,
                    old_value TEXT,
                    new_value TEXT,
                    rationale TEXT NOT NULL,
                    approved_by TEXT NOT NULL DEFAULT '',
                    is_high_impact INTEGER NOT NULL DEFAULT 0,
                    reverted INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_calibration_tenant ON calibration_log(tenant_id);

                CREATE TABLE IF NOT EXISTS predictions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tenant_id TEXT NOT NULL,
                    predicted_drift REAL NOT NULL,
                    predicted_risk TEXT NOT NULL,
                    actual_outcome TEXT,
                    intervention_applied INTEGER NOT NULL DEFAULT 0,
                    intervention_succeeded INTEGER,
                    created_at REAL NOT NULL,
                    resolved_at REAL
                );
                CREATE INDEX IF NOT EXISTS idx_predictions_tenant ON predictions(tenant_id);

                -- Phase 5 tenant credential + audit tables (P0 #2, 2026-10-21).
                -- Mirrors migrations/0001_initial.sql + 0002_tenant_keys.sql
                -- (PostgreSQL). Keys are scrypt hashes; plaintext never stored.
                CREATE TABLE IF NOT EXISTS api_keys (
                    key_id      TEXT PRIMARY KEY,
                    tenant_id   TEXT NOT NULL,
                    role        INTEGER NOT NULL,
                    salt        BLOB NOT NULL,
                    key_hash    BLOB NOT NULL,
                    created_at  REAL NOT NULL,
                    expires_at  REAL,
                    revoked_at  REAL,
                    last_used_at REAL,
                    name        TEXT NOT NULL DEFAULT '',
                    label       TEXT NOT NULL DEFAULT '',
                    created_by  TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS idx_api_keys_tenant ON api_keys(tenant_id);

                CREATE TABLE IF NOT EXISTS audit_log (
                    id         INTEGER PRIMARY KEY AUTOINCREMENT,
                    tenant_id  TEXT NOT NULL DEFAULT '',
                    event      TEXT NOT NULL,
                    key_id     TEXT NOT NULL DEFAULT '',
                    detail     TEXT NOT NULL DEFAULT '{}',
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_audit_tenant ON audit_log(tenant_id);
            """)
            self._conn.commit()

    # ── Feedback ──

    def record_feedback(self, rec: FeedbackRecord) -> int:
        """Persist a feedback record. Returns the new row ID."""
        with self._lock:
            cur = self._conn.execute(
                """INSERT INTO feedback
                   (tenant_id, request_id, drift_score, risk_level, actions_taken,
                    outcome, reviewer, notes, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    rec.tenant_id, rec.request_id, rec.drift_score, rec.risk_level,
                    json.dumps(rec.actions_taken), rec.outcome, rec.reviewer,
                    rec.notes, rec.created_at or time.time(),
                ),
            )
            self._conn.commit()
            return cur.lastrowid or 0

    def get_feedback(self, tenant_id: str, limit: int = 100) -> list[FeedbackRecord]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM feedback WHERE tenant_id = ? ORDER BY created_at DESC LIMIT ?",
                (tenant_id, limit),
            ).fetchall()
        return [
            FeedbackRecord(
                id=r[0], tenant_id=r[1], request_id=r[2], drift_score=r[3],
                risk_level=r[4], actions_taken=json.loads(r[5]), outcome=r[6],
                reviewer=r[7], notes=r[8], created_at=r[9],
            )
            for r in rows
        ]

    def feedback_stats(self, tenant_id: str) -> dict[str, Any]:
        """Aggregate feedback stats for calibration."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT outcome, COUNT(*) FROM feedback WHERE tenant_id = ? GROUP BY outcome",
                (tenant_id,),
            ).fetchall()
            total = self._conn.execute(
                "SELECT COUNT(*) FROM feedback WHERE tenant_id = ?", (tenant_id,)
            ).fetchone()[0]
        stats = {r[0]: r[1] for r in rows}
        stats["total"] = total
        # False positive rate
        fp = stats.get("false_positive", 0)
        stats["false_positive_rate"] = fp / total if total > 0 else 0.0
        return stats

    # ── Baseline versions ──

    def save_baseline(self, bv: BaselineVersion) -> int:
        """Save a new baseline version. Deactivates previous active version."""
        with self._lock:
            # Next version number
            row = self._conn.execute(
                "SELECT COALESCE(MAX(version), 0) FROM baseline_versions WHERE tenant_id = ?",
                (bv.tenant_id,),
            ).fetchone()
            next_version = row[0] + 1
            # Deactivate current active
            self._conn.execute(
                "UPDATE baseline_versions SET is_active = 0 WHERE tenant_id = ? AND is_active = 1",
                (bv.tenant_id,),
            )
            cur = self._conn.execute(
                """INSERT INTO baseline_versions
                   (tenant_id, version, payload, reason, created_by, created_at, is_active)
                   VALUES (?, ?, ?, ?, ?, ?, 1)""",
                (
                    bv.tenant_id, next_version, json.dumps(bv.payload),
                    bv.reason, bv.created_by, bv.created_at or time.time(),
                ),
            )
            self._conn.commit()
            return cur.lastrowid or 0

    def get_active_baseline(self, tenant_id: str) -> Optional[BaselineVersion]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM baseline_versions WHERE tenant_id = ? AND is_active = 1",
                (tenant_id,),
            ).fetchone()
        if row is None:
            return None
        return BaselineVersion(
            id=row[0], tenant_id=row[1], version=row[2], payload=json.loads(row[3]),
            reason=row[4], created_by=row[5], created_at=row[6], is_active=bool(row[7]),
        )

    def list_baseline_versions(self, tenant_id: str) -> list[BaselineVersion]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM baseline_versions WHERE tenant_id = ? ORDER BY version DESC",
                (tenant_id,),
            ).fetchall()
        return [
            BaselineVersion(
                id=r[0], tenant_id=r[1], version=r[2], payload=json.loads(r[3]),
                reason=r[4], created_by=r[5], created_at=r[6], is_active=bool(r[7]),
            )
            for r in rows
        ]

    def rollback_baseline(self, tenant_id: str, version: int) -> bool:
        """Roll back to a previous baseline version. Returns True on success."""
        with self._lock:
            row = self._conn.execute(
                "SELECT id FROM baseline_versions WHERE tenant_id = ? AND version = ?",
                (tenant_id, version),
            ).fetchone()
            if row is None:
                return False
            self._conn.execute(
                "UPDATE baseline_versions SET is_active = 0 WHERE tenant_id = ?",
                (tenant_id,),
            )
            self._conn.execute(
                "UPDATE baseline_versions SET is_active = 1 WHERE id = ?",
                (row[0],),
            )
            self._conn.commit()
            return True

    # ── Calibration log ──

    def log_calibration(self, entry: CalibrationEntry) -> int:
        """Record a calibration change. High-impact changes REQUIRE approval."""
        if entry.is_high_impact and not entry.approved_by:
            raise ValueError(
                "High-impact calibration changes require human approval (approved_by must be set)"
            )
        if not entry.rationale:
            raise ValueError("Calibration changes require a rationale")
        with self._lock:
            cur = self._conn.execute(
                """INSERT INTO calibration_log
                   (tenant_id, parameter, old_value, new_value, rationale,
                    approved_by, is_high_impact, reverted, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?)""",
                (
                    entry.tenant_id, entry.parameter,
                    json.dumps(entry.old_value), json.dumps(entry.new_value),
                    entry.rationale, entry.approved_by,
                    1 if entry.is_high_impact else 0,
                    entry.created_at or time.time(),
                ),
            )
            self._conn.commit()
            return cur.lastrowid or 0

    def get_calibration_history(self, tenant_id: str, limit: int = 100) -> list[CalibrationEntry]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM calibration_log WHERE tenant_id = ? ORDER BY created_at DESC LIMIT ?",
                (tenant_id, limit),
            ).fetchall()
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
        with self._lock:
            cur = self._conn.execute(
                "UPDATE calibration_log SET reverted = 1 WHERE id = ?",
                (entry_id,),
            )
            self._conn.commit()
            return cur.rowcount > 0

    # ── Predictions (for calibration metrics) ──

    def record_prediction(self, rec: PredictionRecord) -> int:
        with self._lock:
            cur = self._conn.execute(
                """INSERT INTO predictions
                   (tenant_id, predicted_drift, predicted_risk, actual_outcome,
                    intervention_applied, intervention_succeeded, created_at, resolved_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    rec.tenant_id, rec.predicted_drift, rec.predicted_risk,
                    rec.actual_outcome, 1 if rec.intervention_applied else 0,
                    None if rec.intervention_succeeded is None else (1 if rec.intervention_succeeded else 0),
                    rec.created_at or time.time(), rec.resolved_at,
                ),
            )
            self._conn.commit()
            return cur.lastrowid or 0

    def calibration_metrics(self, tenant_id: str) -> dict[str, Any]:
        """Compute calibration metrics: how well predictions match outcomes.

        Returns precision, recall, false-positive rate, intervention success rate.
        These are HONEST metrics — computed from recorded predictions and outcomes.
        """
        with self._lock:
            rows = self._conn.execute(
                """SELECT predicted_risk, actual_outcome, intervention_applied, intervention_succeeded
                   FROM predictions WHERE tenant_id = ? AND actual_outcome IS NOT NULL""",
                (tenant_id,),
            ).fetchall()
        total = len(rows)
        if total == 0:
            return {"total_resolved": 0, "note": "No resolved predictions yet"}

        # Predicted drift = risk yellow or red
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

        precision = tp / (tp + fp) if (tp + fp) > 0 else 0.0
        recall = tp / (tp + fn) if (tp + fn) > 0 else 0.0
        fpr = fp / (fp + tn) if (fp + tn) > 0 else 0.0
        return {
            "total_resolved": total,
            "true_positives": tp,
            "false_positives": fp,
            "false_negatives": fn,
            "true_negatives": tn,
            "precision": precision,
            "recall": recall,
            "false_positive_rate": fpr,
            "interventions": interventions,
            "intervention_success_rate": (
                intervention_successes / interventions if interventions > 0 else 0.0
            ),
        }

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ── Tenant keys (P0 #2, 2026-10-21) ─────────────────────────────────
    # DAL for PersistentTenantStore (gateway/core/tenants.py). Row layout is
    # shared with PostgresStore and documented there:
    #   api_keys: (key_id, tenant_id, role, salt, key_hash, created_at,
    #              expires_at, revoked_at, last_used_at, name, label, created_by)

    def save_api_key(self, row: tuple) -> None:
        """Insert a new API key row. `row` is the 12-tuple documented above."""
        with self._lock:
            self._conn.execute(
                """INSERT INTO api_keys
                   (key_id, tenant_id, role, salt, key_hash, created_at,
                    expires_at, revoked_at, last_used_at, name, label, created_by)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                row,
            )
            self._conn.commit()

    def fetch_api_key_rows(self) -> list[tuple]:
        """All key rows (for authenticate's hash scan). Never includes plaintext."""
        with self._lock:
            return self._conn.execute(
                "SELECT key_id, tenant_id, role, salt, key_hash, created_at, "
                "expires_at, revoked_at, last_used_at, name, label, created_by "
                "FROM api_keys"
            ).fetchall()

    def revoke_api_key(self, key_id: str, revoked_at: float) -> bool:
        with self._lock:
            cur = self._conn.execute(
                "UPDATE api_keys SET revoked_at = ? WHERE key_id = ? AND revoked_at IS NULL",
                (revoked_at, key_id),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def set_api_key_expiry(self, key_id: str, expires_at: float) -> bool:
        with self._lock:
            cur = self._conn.execute(
                "UPDATE api_keys SET expires_at = ? WHERE key_id = ?",
                (expires_at, key_id),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def touch_api_key(self, key_id: str, last_used_at: float) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE api_keys SET last_used_at = ? WHERE key_id = ?",
                (last_used_at, key_id),
            )
            self._conn.commit()

    def list_api_key_rows(self, tenant_id: str) -> list[tuple]:
        """Metadata rows for a tenant (never hashes in the returned dicts;
        the DAL returns full rows, redaction happens in the store layer)."""
        with self._lock:
            return self._conn.execute(
                "SELECT key_id, tenant_id, role, salt, key_hash, created_at, "
                "expires_at, revoked_at, last_used_at, name, label, created_by "
                "FROM api_keys WHERE tenant_id = ? ORDER BY created_at",
                (tenant_id,),
            ).fetchall()

    def record_audit_event(
        self, event: str, tenant_id: str, key_id: str, detail_json: str, created_at: float
    ) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO audit_log (tenant_id, event, key_id, detail, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (tenant_id, event, key_id, detail_json, created_at),
            )
            self._conn.commit()

    def get_audit_events(self, tenant_id: Optional[str], limit: int) -> list[tuple]:
        with self._lock:
            if tenant_id:
                return self._conn.execute(
                    "SELECT id, tenant_id, event, key_id, detail, created_at "
                    "FROM audit_log WHERE tenant_id = ? "
                    "ORDER BY created_at DESC LIMIT ?",
                    (tenant_id, limit),
                ).fetchall()
            return self._conn.execute(
                "SELECT id, tenant_id, event, key_id, detail, created_at "
                "FROM audit_log ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
