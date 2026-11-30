#!/usr/bin/env python3
"""Order tracking pipeline runner.

Runs every 4 hours via launchd (com.ruop.order.tracker).
Chain: fetch orders → reconcile → detect anomalies → dispatch Feishu alerts.
Writes runtime status to data/ops_control/runtime/order_tracker.json for
the ops console overview KPI.
"""
from __future__ import annotations

import json
import sys
import traceback
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

RUNTIME_FILE = ROOT / "data" / "ops_control" / "runtime" / "order_tracker.json"
DB_PATH = ROOT / "data" / "orders.db"


def _write_status(status: str, detail: dict) -> None:
    RUNTIME_FILE.parent.mkdir(parents=True, exist_ok=True)
    RUNTIME_FILE.write_text(
        json.dumps({
            "status": status,
            "last_run": datetime.now(timezone.utc).isoformat(),
            **detail,
        }, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def run_pipeline() -> dict:
    result = {}

    # ── Step 1: Fetch & sync orders ──────────────────────────────────────────
    # OrderTracker method is sync_orders_from_platform(), not sync_all_orders()
    try:
        from order_tracker import OrderTracker
        tracker = OrderTracker()   # uses default paths; db_path not a valid arg
        sync_report = tracker.sync_orders_from_platform()
        if hasattr(sync_report, "__dict__"):
            sync_dict = vars(sync_report)
        else:
            sync_dict = {}
        result["sync"] = {
            "total_fetched": sync_dict.get("total_fetched", sync_dict.get("total_orders", 0)),
            "total_saved": sync_dict.get("total_saved", 0),
        }
        print(f"[tracker] sync done: {result['sync']}")
    except Exception as exc:
        result["sync"] = {"error": str(exc)}
        print(f"[tracker] sync failed: {exc}", file=sys.stderr)

    # ── Step 2: Reconciliation ────────────────────────────────────────────────
    # ReconciliationEngine takes ledger + gateway, not db_path.
    try:
        from reconciliation_engine import ReconciliationEngine
        from order_ledger import OrderLedger
        ledger = OrderLedger(db_path=DB_PATH)
        engine = ReconciliationEngine(ledger=ledger)
        recon_report = engine.reconcile()
        # ReconciliationReport object
        if hasattr(recon_report, "to_dict"):
            rd = recon_report.to_dict()
        elif hasattr(recon_report, "__dict__"):
            rd = vars(recon_report)
        else:
            rd = {}
        result["reconciliation"] = {
            "discrepancies": rd.get("total_discrepancies", rd.get("discrepancy_count", 0)),
            "missing": rd.get("missing_orders", rd.get("missing_count", 0)),
            "amount_mismatches": rd.get("amount_mismatches", 0),
        }
        print(f"[tracker] reconciliation: {result['reconciliation']}")
    except Exception as exc:
        result["reconciliation"] = {"error": str(exc)}
        print(f"[tracker] reconciliation failed: {exc}", file=sys.stderr)

    # ── Step 3: Anomaly detection ─────────────────────────────────────────────
    # OrderAnomalyDetector.detect_anomalies() returns AnomalyDetectionResult object.
    anomaly_result = None
    try:
        from order_anomaly_detector import OrderAnomalyDetector
        from order_ledger import OrderLedger as _OL
        ledger2 = _OL(db_path=DB_PATH)
        detector = OrderAnomalyDetector(ledger2)
        anomaly_result = detector.detect_anomalies()   # AnomalyDetectionResult
        result["anomalies"] = {
            "p0": anomaly_result.p0_immediate,
            "p1": anomaly_result.p1_hourly,
            "p2": anomaly_result.p2_daily,
            "total": anomaly_result.total_anomalies_detected,
        }
        print(f"[tracker] anomalies: {result['anomalies']}")
    except Exception as exc:
        result["anomalies"] = {"error": str(exc)}
        print(f"[tracker] anomaly detection failed: {exc}", file=sys.stderr)

    # ── Step 4: Dispatch Feishu alerts (P0 + P1 only) ────────────────────────
    try:
        from order_alert_dispatcher import OrderAlertDispatcher
        dispatcher = OrderAlertDispatcher()
        # dispatch_alerts expects the AnomalyDetectionResult object (or empty dict)
        dispatch_input = anomaly_result if anomaly_result is not None else {}
        dispatch_report = dispatcher.dispatch_alerts()  # no args
        # DispatchResult object
        if hasattr(dispatch_report, "alerts_dispatched"):
            sent = dispatch_report.alerts_dispatched
        elif isinstance(dispatch_report, dict):
            sent = dispatch_report.get("sent", dispatch_report.get("alerts_dispatched", 0))
        else:
            sent = 0
        result["alerts_dispatched"] = sent
        print(f"[tracker] alerts dispatched: {sent}")
    except Exception as exc:
        result["alerts_dispatched"] = {"error": str(exc)}
        print(f"[tracker] alert dispatch failed: {exc}", file=sys.stderr)

    return result


def main() -> int:
    print(f"[tracker] starting pipeline at {datetime.now(timezone.utc).isoformat()}")
    _write_status("running", {"started_at": datetime.now(timezone.utc).isoformat()})
    try:
        result = run_pipeline()
        _write_status("ok", result)
        print(f"[tracker] pipeline complete")
        return 0
    except Exception as exc:
        tb = traceback.format_exc()
        print(f"[tracker] fatal: {exc}\n{tb}", file=sys.stderr)
        _write_status("error", {"error": str(exc)})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
