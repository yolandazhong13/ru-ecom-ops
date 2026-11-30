#!/usr/bin/env python3
"""Tests for Phase 5.4: AlertPipeline and POST /api/alerts/run-pipeline.

Covers:
- Full pipeline flow: predict → trigger → dispatch
- Empty orders list
- Pipeline status values (ok, no_alerts, error)
- TriggerResult and DispatchResult fields in PipelineResult
- REST API: status codes, payload validation, error paths
- Existing endpoints unaffected
"""
from __future__ import annotations

import json
from pathlib import Path
import sys
import unittest

SCRIPTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS_DIR))

from alert_pipeline import AlertPipeline, PipelineResult


def order(order_id: str, amount: float = 1500.0, state: str = "confirmed") -> dict:
    return {"order_id": order_id, "total_amount": amount, "state": state}


class TestAlertPipelineUnit(unittest.TestCase):

    def _make_pipeline(self) -> AlertPipeline:
        return AlertPipeline(environment="dev")

    def test_empty_orders_returns_no_alerts_status(self):
        p = self._make_pipeline()
        result = p.run([])
        self.assertEqual(result.orders_processed, 0)
        self.assertEqual(result.predictions_made, 0)
        self.assertEqual(result.status, "no_alerts")
        self.assertIsNone(result.dispatch_result)

    def test_all_low_score_orders_returns_no_alerts_status(self):
        # Orders with no anomaly indicators → predictor scores low
        p = self._make_pipeline()
        orders = [order(f"ORD-{i}", amount=1500, state="confirmed") for i in range(5)]
        result = p.run(orders)
        # May be no_alerts or ok depending on predictor scores; at minimum no error
        self.assertIn(result.status, ("ok", "no_alerts"))
        self.assertIsNone(result.error)

    def test_high_risk_orders_trigger_alerts(self):
        # Zero amount + cancelled → high anomaly score
        p = self._make_pipeline()
        orders = [
            order("ORD-H1", amount=0, state="cancelled"),
            order("ORD-H2", amount=0, state="cancelled"),
        ]
        result = p.run(orders)
        self.assertEqual(result.orders_processed, 2)
        self.assertIsNotNone(result.trigger_result)
        self.assertGreater(result.trigger_result.predictions_processed, 0)

    def test_pipeline_result_serialises(self):
        p = self._make_pipeline()
        result = p.run([order("ORD-S", amount=0, state="cancelled")])
        d = result.to_dict()
        self.assertIn("trigger_summary", d)
        self.assertIn("status", d)
        self.assertIn("orders_processed", d)
        self.assertEqual(d["orders_processed"], 1)

    def test_trigger_result_captured(self):
        p = self._make_pipeline()
        result = p.run([order("ORD-T", amount=0, state="cancelled")])
        self.assertIsNotNone(result.trigger_result)
        tr = result.trigger_result
        self.assertGreaterEqual(tr.predictions_processed, 1)

    def test_duplicate_orders_suppressed_on_second_run(self):
        p = self._make_pipeline()
        orders = [order("ORD-DUP2", amount=0, state="cancelled")]
        first = p.run(orders)
        second = p.run(orders)
        # Second run: same (order_id, severity) pair → suppressed
        if first.trigger_result and first.trigger_result.alerts_triggered > 0:
            self.assertEqual(second.trigger_result.alerts_suppressed,
                             first.trigger_result.alerts_triggered)

    def test_platform_propagated_to_trigger(self):
        p = self._make_pipeline()
        result = p.run([order("ORD-PL", amount=0, state="cancelled")], platform="OZON")
        self.assertEqual(result.platform, "OZON")
        if result.trigger_result and result.trigger_result.triggered_records:
            self.assertEqual(result.trigger_result.triggered_records[0].platform, "OZON")

    def test_environment_propagated(self):
        p = AlertPipeline(environment="staging")
        result = p.run([order("ORD-ENV", amount=0, state="cancelled")])
        self.assertEqual(result.environment, "staging")
        self.assertEqual(result.trigger_result.environment, "staging")

    def test_error_path_surfaces_in_status(self):
        p = self._make_pipeline()
        # Pass a non-dict as order to provoke an internal error
        result = p.run(["not-a-dict"])  # type: ignore
        self.assertEqual(result.status, "error")
        self.assertIsNotNone(result.error)

    def test_no_feishu_does_not_raise(self):
        # Without a webhook Feishu logs but doesn't raise
        p = AlertPipeline(environment="dev", feishu_webhook_url=None)
        result = p.run([order("ORD-NF", amount=0, state="cancelled")])
        self.assertIn(result.status, ("ok", "no_alerts"))

    def test_result_has_all_dict_keys(self):
        p = self._make_pipeline()
        result = p.run([order("ORD-K")])
        d = result.to_dict()
        for key in ("timestamp", "environment", "module", "platform",
                    "orders_processed", "predictions_made",
                    "trigger_summary", "dispatch_summary", "status", "error"):
            self.assertIn(key, d, f"Missing key: {key}")


class TestRunPipelineAPI(unittest.TestCase):
    """REST endpoint tests for POST /api/alerts/run-pipeline."""

    @classmethod
    def setUpClass(cls):
        from unified_monitoring_server import app
        cls.client = app.test_client()

    def post(self, payload):
        return self.client.post(
            '/api/alerts/run-pipeline',
            data=json.dumps(payload),
            content_type='application/json',
        )

    def test_empty_orders_200(self):
        r = self.post({"orders": []})
        self.assertEqual(r.status_code, 200)
        body = r.get_json()
        self.assertEqual(body["result"]["status"], "no_alerts")

    def test_valid_orders_200(self):
        r = self.post({"orders": [
            {"order_id": "ORD-API-1", "total_amount": 0, "state": "cancelled"},
            {"order_id": "ORD-API-2", "total_amount": 1500, "state": "confirmed"},
        ]})
        self.assertEqual(r.status_code, 200)
        body = r.get_json()
        self.assertIn(body["result"]["status"], ("ok", "no_alerts"))
        self.assertEqual(body["result"]["orders_processed"], 2)

    def test_missing_orders_field_400(self):
        r = self.post({"environment": "dev"})
        self.assertEqual(r.status_code, 400)

    def test_orders_not_list_400(self):
        r = self.post({"orders": "not-a-list"})
        self.assertEqual(r.status_code, 400)

    def test_order_missing_order_id_400(self):
        r = self.post({"orders": [{"amount": 100}]})
        self.assertEqual(r.status_code, 400)

    def test_invalid_json_400(self):
        r = self.client.post(
            '/api/alerts/run-pipeline',
            data='{bad',
            content_type='application/json',
        )
        self.assertEqual(r.status_code, 400)

    def test_invalid_environment_400(self):
        r = self.post({
            "environment": "badenv",
            "orders": [{"order_id": "ORD-X"}],
        })
        self.assertEqual(r.status_code, 400)

    def test_result_has_trigger_summary(self):
        r = self.post({"orders": [{"order_id": "ORD-TS", "total_amount": 0}]})
        self.assertEqual(r.status_code, 200)
        result = r.get_json()["result"]
        self.assertIn("trigger_summary", result)

    def test_platform_parameter_respected(self):
        r = self.post({
            "orders": [{"order_id": "ORD-PF", "total_amount": 0}],
            "platform": "OZON",
        })
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["result"]["platform"], "OZON")

    def test_existing_endpoints_unaffected(self):
        for ep in ['/api/alerts/status', '/api/alerts/predictions',
                   '/api/alerts/config', '/health']:
            r = self.client.get(ep)
            self.assertEqual(r.status_code, 200, ep)


if __name__ == "__main__":
    unittest.main(verbosity=2)
