#!/usr/bin/env python3
"""Alert threshold trigger engine — Phase 5.3.

Bridges AnomalyPredictor predictions to alert dispatch.

Flow:
  AnomalyPredictor.predict(order_data)
      → AnomalyPrediction (anomaly_score 0-100, risk_level, predicted_issues)
      → AlertTriggerEngine.evaluate(predictions, module, platform, environment)
          • looks up AlertThreshold from AlertConfigEngine
          • classifies to P0/P1/P2 using p0_threshold/p1_threshold/p2_threshold
          • suppresses duplicates within alert_window_seconds
          → List[AnomalyRecord] ready for OrderAlertDispatcher

Non-intrusive Phase 5.3 component: sits atop Phase 5.1/5.2 without modifying core logic.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, UTC
from pathlib import Path
from typing import Dict, List, Optional, Tuple
import json
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from alert_config_engine import AlertConfigEngine, AlertThreshold
from anomaly_predictor import AnomalyPrediction
from order_anomaly_detector import AnomalyRecord, AnomalyCategory
from order_state_machine import AnomalyType, SeverityLevel


@dataclass
class TriggerResult:
    """Summary of one evaluate() run."""

    timestamp: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    module: str = ""
    platform: str = ""
    environment: str = "dev"

    predictions_processed: int = 0
    alerts_triggered: int = 0
    alerts_suppressed: int = 0
    alerts_below_threshold: int = 0

    p0_triggered: int = 0
    p1_triggered: int = 0
    p2_triggered: int = 0

    triggered_records: List[AnomalyRecord] = field(default_factory=list)

    def to_dict(self) -> Dict:
        return {
            "timestamp": self.timestamp,
            "module": self.module,
            "platform": self.platform,
            "environment": self.environment,
            "predictions_processed": self.predictions_processed,
            "alerts_triggered": self.alerts_triggered,
            "alerts_suppressed": self.alerts_suppressed,
            "alerts_below_threshold": self.alerts_below_threshold,
            "severity_breakdown": {
                "p0": self.p0_triggered,
                "p1": self.p1_triggered,
                "p2": self.p2_triggered,
            },
            "triggered_records": [r.to_dict() for r in self.triggered_records],
        }


class AlertTriggerEngine:
    """Converts AnomalyPredictor predictions into dispatchable AnomalyRecords.

    Default severity cutoffs (used when AlertThreshold has no custom values):
        P0_IMMEDIATE: anomaly_score >= 70
        P1_HOURLY:    anomaly_score >= 30
        P2_DAILY:     anomaly_score >= 10

    Custom cutoffs can be set per (module, platform) via AlertConfigEngine:
        engine.set_threshold(AlertThreshold(
            module="order_tracker",
            platform="WB_CN",
            p0_threshold=60.0,
            p1_threshold=25.0,
            p2_threshold=5.0,
        ))

    Deduplication:
        Each (order_id, severity) pair is suppressed for alert_window_seconds
        (default 300 s) after a trigger to prevent alert storms.
        Use clear_dedup_cache() to reset between test runs.
    """

    DEFAULT_P0_SCORE: float = 70.0
    DEFAULT_P1_SCORE: float = 30.0
    DEFAULT_P2_SCORE: float = 10.0
    DEFAULT_WINDOW_SECONDS: int = 300

    def __init__(self, environment: str = "dev"):
        """Initialize trigger engine for the given environment.

        Args:
            environment: One of dev / staging / prod. Determines which
                         AlertConfigEngine file is loaded for thresholds.
        """
        self.environment = environment
        self.config_engine = AlertConfigEngine(environment=environment)
        # dedup cache: (order_id, severity_value) → last trigger datetime
        self._dedup_cache: Dict[Tuple[str, str], datetime] = {}

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def evaluate(
        self,
        predictions: List[AnomalyPrediction],
        module: str = "order_tracker",
        platform: str = "WB_CN",
    ) -> TriggerResult:
        """Evaluate a batch of predictions and return trigger-worthy records.

        Args:
            predictions: Output from AnomalyPredictor.predict() / batch calls.
            module: Module name to look up AlertThreshold (e.g. "order_tracker").
            platform: Platform name to look up AlertThreshold (e.g. "WB_CN").

        Returns:
            TriggerResult with triggered AnomalyRecord list and counts.
        """
        threshold = self.config_engine.get_threshold(module, platform)
        result = TriggerResult(
            module=module,
            platform=platform,
            environment=self.environment,
        )

        for pred in predictions:
            result.predictions_processed += 1
            severity = self._classify_severity(pred, threshold)

            if severity is None:
                result.alerts_below_threshold += 1
                continue

            if self._is_suppressed(pred.order_id, severity, threshold):
                result.alerts_suppressed += 1
                continue

            record = self._make_anomaly_record(pred, module, platform, severity)
            self._update_dedup(pred.order_id, severity)

            result.triggered_records.append(record)
            result.alerts_triggered += 1
            if severity == SeverityLevel.P0_IMMEDIATE:
                result.p0_triggered += 1
            elif severity == SeverityLevel.P1_HOURLY:
                result.p1_triggered += 1
            else:
                result.p2_triggered += 1

        return result

    def clear_dedup_cache(self) -> None:
        """Clear the in-memory suppression cache.

        Call between independent test runs or at the start of a new monitoring
        window to ensure no stale suppression entries remain.
        """
        self._dedup_cache.clear()

    def cache_size(self) -> int:
        """Return the number of active suppression entries."""
        return len(self._dedup_cache)

    # ------------------------------------------------------------------
    # Classification helpers
    # ------------------------------------------------------------------

    def _classify_severity(
        self,
        pred: AnomalyPrediction,
        threshold: Optional[AlertThreshold],
    ) -> Optional[SeverityLevel]:
        """Map anomaly_score to a severity level using threshold cutoffs.

        Returns None if score is below all cutoffs (no alert).
        """
        p0 = (
            threshold.p0_threshold
            if threshold and threshold.p0_threshold is not None
            else self.DEFAULT_P0_SCORE
        )
        p1 = (
            threshold.p1_threshold
            if threshold and threshold.p1_threshold is not None
            else self.DEFAULT_P1_SCORE
        )
        p2 = (
            threshold.p2_threshold
            if threshold and threshold.p2_threshold is not None
            else self.DEFAULT_P2_SCORE
        )

        if pred.anomaly_score >= p0:
            return SeverityLevel.P0_IMMEDIATE
        if pred.anomaly_score >= p1:
            return SeverityLevel.P1_HOURLY
        if pred.anomaly_score >= p2:
            return SeverityLevel.P2_DAILY
        return None

    def _is_suppressed(
        self,
        order_id: str,
        severity: SeverityLevel,
        threshold: Optional[AlertThreshold],
    ) -> bool:
        """Return True if this (order_id, severity) was triggered recently."""
        window = (
            threshold.alert_window_seconds
            if threshold
            else self.DEFAULT_WINDOW_SECONDS
        )
        key = (order_id, severity.value)
        last = self._dedup_cache.get(key)
        if last is None:
            return False
        elapsed = (datetime.now(UTC) - last).total_seconds()
        return elapsed < window

    def _update_dedup(self, order_id: str, severity: SeverityLevel) -> None:
        self._dedup_cache[(order_id, severity.value)] = datetime.now(UTC)

    # ------------------------------------------------------------------
    # AnomalyRecord construction
    # ------------------------------------------------------------------

    def _make_anomaly_record(
        self,
        pred: AnomalyPrediction,
        module: str,
        platform: str,
        severity: SeverityLevel,
    ) -> AnomalyRecord:
        anomaly_type = self._infer_anomaly_type(pred, severity)
        category = self._infer_category(anomaly_type)
        return AnomalyRecord(
            ledger_entry_id=f"trigger_{pred.order_id}_{severity.value}",
            order_id=pred.order_id,
            platform=platform,
            shop_id="unknown",
            anomaly_type=anomaly_type,
            category=category,
            severity=severity,
            description=(
                f"Predicted anomaly (score={pred.anomaly_score:.1f}, "
                f"confidence={pred.confidence:.2f}): {pred.recommendation}"
            ),
            detected_at=pred.timestamp,
            metadata={
                "anomaly_score": pred.anomaly_score,
                "risk_level": pred.risk_level,
                "predicted_issues": pred.predicted_issues,
                "confidence": pred.confidence,
                "source": "anomaly_predictor",
                "module": module,
            },
        )

    def _infer_anomaly_type(
        self,
        pred: AnomalyPrediction,
        severity: SeverityLevel,
    ) -> AnomalyType:
        """Heuristic mapping of predicted_issues text → AnomalyType."""
        text = " ".join(pred.predicted_issues).lower()

        if "payment" in text or "overdue" in text:
            return AnomalyType.PAYMENT_OVERDUE
        if "shipment" in text or "shipping" in text:
            return AnomalyType.SHIPMENT_DELAYED
        if "delivery" in text:
            return AnomalyType.DELIVERY_DELAYED
        if "cancel" in text:
            return AnomalyType.UNEXPECTED_CANCELLATION
        if "refusal" in text or "refused" in text:
            return AnomalyType.UNEXPECTED_REFUSAL
        if "return" in text:
            return AnomalyType.UNEXPECTED_RETURN
        if "amount" in text or "price" in text or "mismatch" in text:
            return AnomalyType.AMOUNT_MISMATCH
        if "sku" in text:
            return AnomalyType.SKU_MISMATCH
        if "duplicate" in text:
            return AnomalyType.DUPLICATE_ORDER

        # Defaults by severity when no keyword matches
        if severity == SeverityLevel.P0_IMMEDIATE:
            return AnomalyType.MISSING_ORDER
        if severity == SeverityLevel.P1_HOURLY:
            return AnomalyType.SHIPMENT_DELAYED
        return AnomalyType.AMOUNT_MISMATCH

    def _infer_category(self, anomaly_type: AnomalyType) -> AnomalyCategory:
        _TIMING = {
            AnomalyType.PAYMENT_OVERDUE,
            AnomalyType.SHIPMENT_DELAYED,
            AnomalyType.DELIVERY_DELAYED,
        }
        _STATE = {
            AnomalyType.UNEXPECTED_CANCELLATION,
            AnomalyType.UNEXPECTED_REFUSAL,
            AnomalyType.UNEXPECTED_RETURN,
        }
        if anomaly_type in _TIMING:
            return AnomalyCategory.TIMING
        if anomaly_type in _STATE:
            return AnomalyCategory.STATE_TRANSITION
        return AnomalyCategory.DATA_QUALITY
