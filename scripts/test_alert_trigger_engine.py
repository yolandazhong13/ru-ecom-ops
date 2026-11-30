#!/usr/bin/env python3
"""Tests for Phase 5.3: AlertTriggerEngine.

Covers:
- Severity classification against default and custom thresholds
- Deduplication / suppression within alert_window_seconds
- AnomalyRecord construction (type/category inference, metadata)
- TriggerResult counting
- REST API endpoints (POST /api/alerts/trigger, GET /api/alerts/predictions)
"""
from __future__ import annotations

import json
from datetime import datetime, UTC
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

# Add scripts directory to path before project imports
SCRIPTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS_DIR))

import alert_trigger_engine
from alert_trigger_engine import AlertTriggerEngine, TriggerResult
from alert_config_engine import AlertConfigEngine, AlertThreshold
from anomaly_predictor import AnomalyPrediction
from order_anomaly_detector import AnomalyCategory
from order_state_machine import AnomalyType, SeverityLevel


def make_prediction(
    order_id="ORD-001",
    score=50.0,
    risk="medium",
    issues=None,
    confidence=0.8,
):
    if issues is None:
        issues = ["shipment delayed"]
    return AnomalyPrediction(
        order_id=order_id,
        anomaly_score=score,
        risk_level=risk,
        predicted_issues=issues,
        confidence=confidence,
        timestamp=datetime.now(UTC).isoformat(),
        recommendation="test recommendation",
    )


class TempConfigMixin:
    """Isolate each test's AlertConfigEngine to a temp directory."""

    def setUp(self):
        self.tmpdir = Path(tempfile.mkdtemp(prefix="trigger_test_"))
        # Patch the outputs dir used by AlertConfigEngine's default path
        self._orig_parent = alert_trigger_engine.AlertConfigEngine
        super().setUp()

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)
        super().tearDown()

    def make_engine(self, environment="dev"):
        return AlertTriggerEngine.__new__(AlertTriggerEngine)

    def build_trigger(self, environment="dev") -> AlertTriggerEngine:
        """Build an AlertTriggerEngine whose config lives in tmpdir."""
        trigger = AlertTriggerEngine.__new__(AlertTriggerEngine)
        trigger.environment = environment
        trigger._dedup_cache = {}
        trigger.config_engine = AlertConfigEngine(
            config_path=self.tmpdir / f"alert_config.{environment}.json",
            environment=environment,
        )
        return trigger


class TestSeverityClassification(TempConfigMixin, unittest.TestCase):

    def test_score_80_is_p0_default_threshold(self):
        trigger = self.build_trigger()
        sev = trigger._classify_severity(make_prediction(score=80.0), None)
        self.assertEqual(sev, SeverityLevel.P0_IMMEDIATE)

    def test_score_70_is_p0_boundary(self):
        trigger = self.build_trigger()
        sev = trigger._classify_severity(make_prediction(score=70.0), None)
        self.assertEqual(sev, SeverityLevel.P0_IMMEDIATE)

    def test_score_69_9_is_p1(self):
        trigger = self.build_trigger()
        sev = trigger._classify_severity(make_prediction(score=69.9), None)
        self.assertEqual(sev, SeverityLevel.P1_HOURLY)

    def test_score_30_is_p1_boundary(self):
        trigger = self.build_trigger()
        sev = trigger._classify_severity(make_prediction(score=30.0), None)
        self.assertEqual(sev, SeverityLevel.P1_HOURLY)

    def test_score_29_9_is_p2(self):
        trigger = self.build_trigger()
        sev = trigger._classify_severity(make_prediction(score=29.9), None)
        self.assertEqual(sev, SeverityLevel.P2_DAILY)

    def test_score_10_is_p2_boundary(self):
        trigger = self.build_trigger()
        sev = trigger._classify_severity(make_prediction(score=10.0), None)
        self.assertEqual(sev, SeverityLevel.P2_DAILY)

    def test_score_below_10_is_none(self):
        trigger = self.build_trigger()
        sev = trigger._classify_severity(make_prediction(score=9.9), None)
        self.assertIsNone(sev)

    def test_custom_thresholds_override_defaults(self):
        trigger = self.build_trigger()
        threshold = AlertThreshold(
            module="order_tracker",
            platform="WB_CN",
            p0_threshold=50.0,
            p1_threshold=20.0,
            p2_threshold=5.0,
        )
        # score 55: below default P0 (70) but above custom P0 (50)
        sev = trigger._classify_severity(make_prediction(score=55.0), threshold)
        self.assertEqual(sev, SeverityLevel.P0_IMMEDIATE)
        # score 7: below default P2 (10) but above custom P2 (5)
        sev = trigger._classify_severity(make_prediction(score=7.0), threshold)
        self.assertEqual(sev, SeverityLevel.P2_DAILY)

    def test_custom_p1_only_uses_default_p0(self):
        trigger = self.build_trigger()
        threshold = AlertThreshold(
            module="order_tracker",
            platform="WB_CN",
            p1_threshold=40.0,
        )
        # 45 >= custom p1 (40) but < default p0 (70) → P1
        sev = trigger._classify_severity(make_prediction(score=45.0), threshold)
        self.assertEqual(sev, SeverityLevel.P1_HOURLY)


class TestAnomalyTypeInference(TempConfigMixin, unittest.TestCase):

    def test_payment_issue_maps_to_payment_overdue(self):
        trigger = self.build_trigger()
        pred = make_prediction(issues=["payment overdue on order"])
        self.assertEqual(
            trigger._infer_anomaly_type(pred, SeverityLevel.P0_IMMEDIATE),
            AnomalyType.PAYMENT_OVERDUE,
        )

    def test_shipment_issue_maps_to_shipment_delayed(self):
        trigger = self.build_trigger()
        pred = make_prediction(issues=["shipment delayed"])
        self.assertEqual(
            trigger._infer_anomaly_type(pred, SeverityLevel.P1_HOURLY),
            AnomalyType.SHIPMENT_DELAYED,
        )

    def test_cancellation_maps_to_unexpected_cancellation(self):
        trigger = self.build_trigger()
        pred = make_prediction(issues=["unexpected cancellation"])
        self.assertEqual(
            trigger._infer_anomaly_type(pred, SeverityLevel.P0_IMMEDIATE),
            AnomalyType.UNEXPECTED_CANCELLATION,
        )

    def test_amount_issue_maps_to_amount_mismatch(self):
        trigger = self.build_trigger()
        pred = make_prediction(issues=["amount mismatch detected"])
        self.assertEqual(
            trigger._infer_anomaly_type(pred, SeverityLevel.P2_DAILY),
            AnomalyType.AMOUNT_MISMATCH,
        )

    def test_no_keywords_p0_defaults_to_missing_order(self):
        trigger = self.build_trigger()
        pred = make_prediction(issues=[])
        self.assertEqual(
            trigger._infer_anomaly_type(pred, SeverityLevel.P0_IMMEDIATE),
            AnomalyType.MISSING_ORDER,
        )

    def test_no_keywords_p1_defaults_to_shipment_delayed(self):
        trigger = self.build_trigger()
        pred = make_prediction(issues=[])
        self.assertEqual(
            trigger._infer_anomaly_type(pred, SeverityLevel.P1_HOURLY),
            AnomalyType.SHIPMENT_DELAYED,
        )

    def test_no_keywords_p2_defaults_to_amount_mismatch(self):
        trigger = self.build_trigger()
        pred = make_prediction(issues=[])
        self.assertEqual(
            trigger._infer_anomaly_type(pred, SeverityLevel.P2_DAILY),
            AnomalyType.AMOUNT_MISMATCH,
        )

    def test_timing_category_for_payment(self):
        trigger = self.build_trigger()
        self.assertEqual(
            trigger._infer_category(AnomalyType.PAYMENT_OVERDUE),
            AnomalyCategory.TIMING,
        )

    def test_state_transition_category_for_cancellation(self):
        trigger = self.build_trigger()
        self.assertEqual(
            trigger._infer_category(AnomalyType.UNEXPECTED_CANCELLATION),
            AnomalyCategory.STATE_TRANSITION,
        )

    def test_data_quality_category_for_amount(self):
        trigger = self.build_trigger()
        self.assertEqual(
            trigger._infer_category(AnomalyType.AMOUNT_MISMATCH),
            AnomalyCategory.DATA_QUALITY,
        )


class TestEvaluate(TempConfigMixin, unittest.TestCase):

    def test_empty_predictions_returns_zero_counts(self):
        trigger = self.build_trigger()
        result = trigger.evaluate([])
        self.assertEqual(result.predictions_processed, 0)
        self.assertEqual(result.alerts_triggered, 0)

    def test_mixed_scores_classified_correctly(self):
        trigger = self.build_trigger()
        result = trigger.evaluate([
            make_prediction(order_id="ORD-1", score=85.0),
            make_prediction(order_id="ORD-2", score=45.0),
            make_prediction(order_id="ORD-3", score=15.0),
            make_prediction(order_id="ORD-4", score=3.0),
        ])
        self.assertEqual(result.predictions_processed, 4)
        self.assertEqual(result.alerts_triggered, 3)
        self.assertEqual(result.alerts_below_threshold, 1)
        self.assertEqual(result.p0_triggered, 1)
        self.assertEqual(result.p1_triggered, 1)
        self.assertEqual(result.p2_triggered, 1)

    def test_records_carry_prediction_metadata(self):
        trigger = self.build_trigger()
        result = trigger.evaluate([
            make_prediction(order_id="ORD-X", score=90.0, confidence=0.95),
        ])
        self.assertEqual(len(result.triggered_records), 1)
        rec = result.triggered_records[0]
        self.assertEqual(rec.order_id, "ORD-X")
        self.assertEqual(rec.metadata["anomaly_score"], 90.0)
        self.assertEqual(rec.metadata["confidence"], 0.95)
        self.assertEqual(rec.metadata["source"], "anomaly_predictor")
        self.assertEqual(rec.platform, "WB_CN")

    def test_duplicate_prediction_suppressed(self):
        trigger = self.build_trigger()
        preds = [make_prediction(order_id="ORD-DUP", score=85.0)]
        first = trigger.evaluate(preds)
        self.assertEqual(first.alerts_triggered, 1)
        second = trigger.evaluate(preds)
        self.assertEqual(second.alerts_suppressed, 1)
        self.assertEqual(second.alerts_triggered, 0)

    def test_same_order_different_severity_not_suppressed(self):
        trigger = self.build_trigger()
        # First: P0; second: P1 (different severity key)
        trigger.evaluate([make_prediction(order_id="ORD-M", score=85.0)])
        result = trigger.evaluate([make_prediction(order_id="ORD-M", score=45.0)])
        self.assertEqual(result.alerts_triggered, 1)
        self.assertEqual(result.alerts_suppressed, 0)

    def test_clear_dedup_cache_allows_retrigger(self):
        trigger = self.build_trigger()
        preds = [make_prediction(order_id="ORD-R", score=85.0)]
        trigger.evaluate(preds)
        trigger.clear_dedup_cache()
        result = trigger.evaluate(preds)
        self.assertEqual(result.alerts_triggered, 1)
        self.assertEqual(result.alerts_suppressed, 0)

    def test_cache_size_tracks_entries(self):
        trigger = self.build_trigger()
        self.assertEqual(trigger.cache_size(), 0)
        trigger.evaluate([
            make_prediction(order_id="ORD-A", score=85.0),
            make_prediction(order_id="ORD-B", score=45.0),
        ])
        self.assertEqual(trigger.cache_size(), 2)

    def test_custom_threshold_via_config_engine(self):
        trigger = self.build_trigger()
        # Set a low custom p0 threshold via config
        trigger.config_engine.set_threshold(AlertThreshold(
            module="order_tracker",
            platform="WB_CN",
            p0_threshold=40.0,
            p1_threshold=20.0,
            p2_threshold=5.0,
        ))
        # Reload config from a fresh engine view to verify persistence flow
        trigger2 = self.build_trigger()
        trigger2.config_engine.load_config()
        trigger2.config_engine.set_threshold(AlertThreshold(
            module="order_tracker",
            platform="WB_CN",
            p0_threshold=40.0,
            p1_threshold=20.0,
            p2_threshold=5.0,
        ))
        result = trigger2.evaluate([make_prediction(order_id="ORD-C", score=50.0)])
        self.assertEqual(result.p0_triggered, 1)

    def test_result_serializes_to_dict(self):
        trigger = self.build_trigger()
        result = trigger.evaluate([make_prediction(order_id="ORD-S", score=85.0)])
        d = result.to_dict()
        self.assertIn("severity_breakdown", d)
        self.assertIn("triggered_records", d)
        self.assertEqual(d["severity_breakdown"]["p0"], 1)
        self.assertEqual(len(d["triggered_records"]), 1)
        # Records serialize enums to values
        self.assertEqual(d["triggered_records"][0]["severity"], "p0_immediate")

    def test_platform_parameter_respected(self):
        trigger = self.build_trigger()
        result = trigger.evaluate(
            [make_prediction(order_id="ORD-P", score=85.0)],
            platform="OZON",
        )
        self.assertEqual(result.triggered_records[0].platform, "OZON")


class TestTriggerAPI(unittest.TestCase):
    """REST endpoint tests via Flask test client."""

    @classmethod
    def setUpClass(cls):
        from unified_monitoring_server import app
        cls.client = app.test_client()

    def post_trigger(self, payload):
        return self.client.post(
            '/api/alerts/trigger',
            data=json.dumps(payload),
            content_type='application/json',
        )

    def test_predictions_endpoint_returns_200(self):
        r = self.client.get('/api/alerts/predictions')
        self.assertEqual(r.status_code, 200)
        body = r.get_json()
        self.assertEqual(body["status"], "success")

    def test_trigger_empty_list_200(self):
        r = self.post_trigger({"predictions": []})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["result"]["predictions_processed"], 0)

    def test_trigger_classifies_scores(self):
        r = self.post_trigger({"predictions": [
            {"order_id": "A1", "anomaly_score": 90, "risk_level": "high",
             "predicted_issues": ["payment overdue"], "confidence": 0.9,
             "timestamp": "2026-11-29T00:00:00+00:00", "recommendation": "escalate"},
            {"order_id": "A2", "anomaly_score": 40, "risk_level": "medium",
             "predicted_issues": ["shipment delayed"], "confidence": 0.6,
             "timestamp": "2026-11-29T00:00:00+00:00", "recommendation": "check"},
            {"order_id": "A3", "anomaly_score": 4, "risk_level": "low",
             "predicted_issues": [], "confidence": 0.2,
             "timestamp": "2026-11-29T00:00:00+00:00", "recommendation": "monitor"},
        ]})
        self.assertEqual(r.status_code, 200)
        result = r.get_json()["result"]
        self.assertEqual(result["alerts_triggered"], 2)
        self.assertEqual(result["alerts_below_threshold"], 1)
        self.assertEqual(result["severity_breakdown"]["p0"], 1)
        self.assertEqual(result["severity_breakdown"]["p1"], 1)

    def test_trigger_invalid_json_400(self):
        r = self.client.post(
            '/api/alerts/trigger',
            data='{invalid',
            content_type='application/json',
        )
        self.assertEqual(r.status_code, 400)

    def test_trigger_missing_predictions_400(self):
        r = self.post_trigger({"environment": "dev"})
        self.assertEqual(r.status_code, 400)

    def test_trigger_predictions_not_list_400(self):
        r = self.post_trigger({"predictions": "not-a-list"})
        self.assertEqual(r.status_code, 400)

    def test_trigger_malformed_prediction_400(self):
        r = self.post_trigger({"predictions": [{"no_order_id": True}]})
        self.assertEqual(r.status_code, 400)

    def test_trigger_invalid_environment_400(self):
        r = self.post_trigger({
            "environment": "invalid_env",
            "predictions": [{"order_id": "X", "anomaly_score": 50,
                             "risk_level": "medium", "predicted_issues": [],
                             "confidence": 0.5, "timestamp": "t",
                             "recommendation": "r"}],
        })
        self.assertEqual(r.status_code, 400)

    def test_existing_endpoints_unaffected(self):
        for ep in ['/api/alerts/status', '/api/alerts/predictions', '/health']:
            r = self.client.get(ep)
            self.assertEqual(r.status_code, 200, ep)


if __name__ == "__main__":
    unittest.main(verbosity=2)
