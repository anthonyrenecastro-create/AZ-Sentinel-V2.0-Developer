"""Adaptive threshold calibration for AZ Sentinel.

Bounded, reversible, explainable tuning of drift thresholds based on
recorded feedback. Design principles (per directive):

- BOUNDED: thresholds move by at most `max_step` per adjustment and stay
  within hard [min, max] bounds. No runaway tuning.
- REVERSIBLE: every change is written to the calibration log before being
  applied; any change can be reverted.
- EXPLAINABLE: every change carries a rationale derived from the feedback
  statistics that triggered it.
- HUMAN-GATED: threshold changes are high-impact and require approval
  unless auto-tuning was explicitly enabled for the tenant.
- HONEST: metrics come from recorded predictions and outcomes only.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

from gateway.core.store import CalibrationEntry, PersistentStore


@dataclass
class Thresholds:
    """Drift risk thresholds."""

    yellow: float = 0.20
    red: float = 0.45

    def to_dict(self) -> dict[str, float]:
        return {"yellow": self.yellow, "red": self.red}


# Hard bounds — thresholds can never leave these ranges
THRESHOLD_BOUNDS = {
    "yellow": (0.05, 0.40),
    "red": (0.25, 0.85),
}
# Maximum change per adjustment
MAX_STEP = 0.05
# Minimum feedback samples before any tuning is considered
MIN_SAMPLES = 20
# Target false-positive rate band
TARGET_FPR_LOW = 0.05
TARGET_FPR_HIGH = 0.15


class ThresholdCalibrator:
    """Proposes and applies bounded threshold adjustments from feedback."""

    def __init__(self, store: PersistentStore) -> None:
        self.store = store
        # In-memory current thresholds per tenant (loaded defaults)
        self._thresholds: dict[str, Thresholds] = {}

    def get_thresholds(self, tenant_id: str) -> Thresholds:
        if tenant_id not in self._thresholds:
            self._thresholds[tenant_id] = Thresholds()
        return self._thresholds[tenant_id]

    def propose_adjustment(
        self,
        tenant_id: str,
    ) -> Optional[dict[str, Any]]:
        """Analyze feedback and propose a threshold adjustment.

        Returns None if no adjustment is warranted (or not enough data).
        The proposal includes the rationale; it is NOT applied until
        apply_adjustment() is called with approval.
        """
        stats = self.store.feedback_stats(tenant_id)
        total = stats.get("total", 0)
        if total < MIN_SAMPLES:
            return {
                "needs_more_data": True,
                "samples": total,
                "min_samples": MIN_SAMPLES,
                "note": f"Only {total} feedback records; need {MIN_SAMPLES} before tuning",
            }

        fpr = stats.get("false_positive_rate", 0.0)
        current = self.get_thresholds(tenant_id)

        # Too many false positives → raise red threshold (less sensitive)
        if fpr > TARGET_FPR_HIGH:
            lo, hi = THRESHOLD_BOUNDS["red"]
            new_red = min(hi, current.red + MAX_STEP)
            if new_red == current.red:
                return None  # Already at bound
            return {
                "parameter": "drift_threshold_red",
                "old_value": current.red,
                "new_value": new_red,
                "current_fpr": fpr,
                "target_fpr_band": [TARGET_FPR_LOW, TARGET_FPR_HIGH],
                "rationale": (
                    f"False-positive rate {fpr:.1%} exceeds target band "
                    f"[{TARGET_FPR_LOW:.0%}, {TARGET_FPR_HIGH:.0%}] over {total} feedback records. "
                    f"Raising red threshold {current.red:.2f} → {new_red:.2f} to reduce false alarms."
                ),
            }

        # Very few false positives and missed drifts reported → lower threshold
        fn_count = stats.get("false_negative", 0)
        fn_rate = fn_count / total if total > 0 else 0.0
        if fpr < TARGET_FPR_LOW and fn_rate > 0.05:
            lo, hi = THRESHOLD_BOUNDS["red"]
            new_red = max(lo, current.red - MAX_STEP)
            if new_red == current.red:
                return None
            return {
                "parameter": "drift_threshold_red",
                "old_value": current.red,
                "new_value": new_red,
                "current_fpr": fpr,
                "false_negative_rate": fn_rate,
                "rationale": (
                    f"False-positive rate {fpr:.1%} is below target band but "
                    f"false-negative rate is {fn_rate:.1%} over {total} records. "
                    f"Lowering red threshold {current.red:.2f} → {new_red:.2f} to catch more drift."
                ),
            }

        return None  # Within target band — no change

    def apply_adjustment(
        self,
        tenant_id: str,
        proposal: dict[str, Any],
        approved_by: str,
        *,
        auto_tuning_enabled: bool = False,
    ) -> dict[str, Any]:
        """Apply a proposed adjustment with audit logging.

        Threshold changes are HIGH-IMPACT: they require human approval
        (approved_by) unless the tenant explicitly enabled auto-tuning.
        """
        if not approved_by and not auto_tuning_enabled:
            raise PermissionError(
                "Threshold adjustment requires human approval "
                "(pass approved_by) or tenant auto-tuning to be enabled"
            )

        param = proposal["parameter"]
        if param != "drift_threshold_red":
            raise ValueError(f"Unsupported parameter for threshold tuning: {param}")

        current = self.get_thresholds(tenant_id)
        old_value = current.red
        new_value = proposal["new_value"]

        # Log BEFORE applying (audit trail must exist even if apply fails)
        entry = CalibrationEntry(
            tenant_id=tenant_id,
            parameter=param,
            old_value=old_value,
            new_value=new_value,
            rationale=proposal["rationale"],
            approved_by=approved_by or "auto-tuning",
            is_high_impact=True,
        )
        entry_id = self.store.log_calibration(entry)

        # Apply (bounded — proposal was already clamped to bounds)
        current.red = new_value

        return {
            "applied": True,
            "calibration_entry_id": entry_id,
            "parameter": param,
            "old_value": old_value,
            "new_value": new_value,
            "approved_by": approved_by or "auto-tuning",
            "reversible_via": f"revert_calibration(entry_id={entry_id})",
        }

    def revert(self, tenant_id: str, entry_id: int) -> dict[str, Any]:
        """Revert a previously applied calibration change."""
        history = self.store.get_calibration_history(tenant_id, limit=1000)
        entry = next((e for e in history if e.id == entry_id), None)
        if entry is None:
            raise KeyError(f"Calibration entry {entry_id} not found for tenant {tenant_id}")
        if entry.reverted:
            raise ValueError(f"Calibration entry {entry_id} already reverted")

        current = self.get_thresholds(tenant_id)
        if entry.parameter == "drift_threshold_red":
            current.red = float(entry.old_value)
        self.store.revert_calibration(entry_id)
        return {
            "reverted": True,
            "entry_id": entry_id,
            "parameter": entry.parameter,
            "restored_value": entry.old_value,
        }

    def calibration_report(self, tenant_id: str) -> dict[str, Any]:
        """Full calibration report for a tenant."""
        metrics = self.store.calibration_metrics(tenant_id)
        stats = self.store.feedback_stats(tenant_id)
        thresholds = self.get_thresholds(tenant_id)
        history = self.store.get_calibration_history(tenant_id, limit=20)
        return {
            "tenant_id": tenant_id,
            "current_thresholds": thresholds.to_dict(),
            "feedback_stats": stats,
            "prediction_metrics": metrics,
            "recent_calibration_changes": [e.to_dict() for e in history],
        }
