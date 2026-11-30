#!/usr/bin/env python3
"""End-to-end alert pipeline — Phase 5.4.

Wires AnomalyPredictor → AlertTriggerEngine → OrderAlertDispatcher
into a single callable unit:

    pipeline = AlertPipeline(environment="dev")
    result = pipeline.run(orders)   # List[dict] order data
    # result.trigger_result  — which predictions crossed thresholds
    # result.dispatch_result — what was sent / suppressed / failed

The pipeline is non-intrusive: it reuses all Phase 5.1–5.3 components
without modifying them, and falls back gracefully when Feishu is not
configured (alerts log to stdout but are counted as dispatched).

REST integration: POST /api/alerts/run-pipeline
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, UTC
from pathlib import Path
from typing import Dict, List, Optional, Any
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from anomaly_predictor import AnomalyPredictor, AnomalyPrediction
from alert_trigger_engine import AlertTriggerEngine, TriggerResult
from order_alert_dispatcher import OrderAlertDispatcher, DispatchResult
from order_state_machine import SeverityLevel


@dataclass
class PipelineResult:
    """Combined result of one pipeline.run() call."""

    timestamp: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    environment: str = "dev"
    module: str = "order_tracker"
    platform: str = "WB_CN"

    orders_processed: int = 0
    predictions_made: int = 0

    # Phase 5.3 trigger result
    trigger_result: Optional[TriggerResult] = None

    # Phase 5.1 dispatch result
    dispatch_result: Optional[DispatchResult] = None

    # Pipeline-level status
    status: str = "ok"           # "ok" | "no_alerts" | "error"
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "timestamp": self.timestamp,
            "environment": self.environment,
            "module": self.module,
            "platform": self.platform,
            "orders_processed": self.orders_processed,
            "predictions_made": self.predictions_made,
            "trigger_summary": self.trigger_result.to_dict() if self.trigger_result else None,
            "dispatch_summary": self.dispatch_result.to_dict() if self.dispatch_result else None,
            "status": self.status,
            "error": self.error,
        }


class AlertPipeline:
    """Full alert pipeline: predict → trigger → dispatch.

    Usage::

        pipeline = AlertPipeline(environment="prod")
        result = pipeline.run(
            orders=[
                {"order_id": "ORD-001", "total_amount": 1200, "platform": "WB_CN"},
                ...
            ],
            module="order_tracker",
            platform="WB_CN",
        )

    The pipeline runs three stages in sequence:

    1. **Predict** — Each order dict is passed to AnomalyPredictor.predict().
       The predictor extracts features (amount, state, timing) and returns
       an anomaly_score (0–100) with risk classification.

    2. **Trigger** — AlertTriggerEngine.evaluate() maps scores to P0/P1/P2
       using thresholds from AlertConfigEngine (environment-scoped).
       Duplicate (order_id, severity) pairs within alert_window_seconds
       are suppressed.

    3. **Dispatch** — Triggered AnomalyRecords are grouped by severity and
       passed to OrderAlertDispatcher's internal dispatch methods.
       Feishu delivery is attempted; failures are logged but do not raise.

    Args:
        environment: Config environment (dev / staging / prod).
        feishu_webhook_url: Optional Feishu webhook. When omitted, alerts log
            to stdout (Feishu integration is a no-op in mock mode).
    """

    def __init__(
        self,
        environment: str = "dev",
        feishu_webhook_url: Optional[str] = None,
    ) -> None:
        self.environment = environment
        self.feishu_webhook_url = feishu_webhook_url

        self.predictor = AnomalyPredictor()
        self.trigger_engine = AlertTriggerEngine(environment=environment)
        self.dispatcher = OrderAlertDispatcher(feishu_webhook_url=feishu_webhook_url)

    def run(
        self,
        orders: List[Dict[str, Any]],
        module: str = "order_tracker",
        platform: str = "WB_CN",
    ) -> PipelineResult:
        """Run the full predict → trigger → dispatch pipeline.

        Args:
            orders: List of order dicts. Each must have an ``order_id`` key;
                    all other fields are optional feature inputs to the predictor.
            module: Module name used to look up AlertThreshold routing rules.
            platform: Platform name used to look up AlertThreshold routing rules.

        Returns:
            PipelineResult with trigger and dispatch summaries.
        """
        result = PipelineResult(
            environment=self.environment,
            module=module,
            platform=platform,
        )

        try:
            # ── Stage 1: Predict ──────────────────────────────────────────
            predictions: List[AnomalyPrediction] = []
            for order in orders:
                pred = self.predictor.predict(order)
                predictions.append(pred)
            result.orders_processed = len(orders)
            result.predictions_made = len(predictions)

            # ── Stage 2: Trigger ──────────────────────────────────────────
            trigger_result = self.trigger_engine.evaluate(
                predictions,
                module=module,
                platform=platform,
            )
            result.trigger_result = trigger_result

            if not trigger_result.triggered_records:
                result.status = "no_alerts"
                return result

            # ── Stage 3: Dispatch ─────────────────────────────────────────
            dispatch_result = DispatchResult()
            dispatch_result.total_anomalies_processed = trigger_result.alerts_triggered

            p0 = [r for r in trigger_result.triggered_records
                  if r.severity == SeverityLevel.P0_IMMEDIATE]
            p1 = [r for r in trigger_result.triggered_records
                  if r.severity == SeverityLevel.P1_HOURLY]
            p2 = [r for r in trigger_result.triggered_records
                  if r.severity == SeverityLevel.P2_DAILY]

            # Load routing config for the platform (best-effort)
            p0_route = p1_route = p2_route = None
            try:
                cfg = self.trigger_engine.config_engine
                if p0:
                    p0_route = cfg.get_route(module, platform, "P0")
                if p1:
                    p1_route = cfg.get_route(module, platform, "P1")
                if p2:
                    p2_route = cfg.get_route(module, platform, "P2")
            except Exception:
                pass  # Routes are optional — dispatcher has hardcoded fallbacks

            if p0:
                ok = self.dispatcher._dispatch_critical_alerts(p0, dispatch_result, p0_route)
                dispatch_result.alerts_dispatched += (1 if ok else 0)
                dispatch_result.alerts_failed += (0 if ok else 1)
            if p1:
                ok = self.dispatcher._dispatch_warning_alerts(p1, dispatch_result, p1_route)
                dispatch_result.alerts_dispatched += (1 if ok else 0)
                dispatch_result.alerts_failed += (0 if ok else 1)
            if p2:
                ok = self.dispatcher._dispatch_info_alerts(p2, dispatch_result, p2_route)
                dispatch_result.alerts_dispatched += (1 if ok else 0)
                dispatch_result.alerts_failed += (0 if ok else 1)

            result.dispatch_result = dispatch_result
            result.status = "ok"

        except Exception as exc:
            result.status = "error"
            result.error = str(exc)

        return result
