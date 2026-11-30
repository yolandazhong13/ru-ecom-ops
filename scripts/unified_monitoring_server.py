#!/usr/bin/env python3
"""Flask server exposing unified monitoring dashboard endpoints.

Wraps UnifiedMonitoringDashboard methods as REST API endpoints.
Runs on http://127.0.0.1:8766 to serve real-time monitoring data to dashboard.html.
"""
from flask import Flask, jsonify, request
from pathlib import Path
import sys

# Add scripts directory to path for imports
SCRIPTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS_DIR))

from unified_monitoring_dashboard import UnifiedMonitoringDashboard
from alert_config_api import register_alert_config_routes

app = Flask(__name__)

# Initialize unified monitoring dashboard
dashboard = UnifiedMonitoringDashboard()

# Register alert configuration API routes (Phase 5.1)
register_alert_config_routes(app)


@app.route('/health', methods=['GET'])
def health():
    """Get composite health data for dashboard.

    Returns:
        JSON with composite_score, dimensional scores, module/platform breakdown, SLA compliance
    """
    try:
        data = dashboard.get_health_endpoint()
        return jsonify(data)
    except Exception as e:
        return jsonify({"error": str(e), "status": "error"}), 500


@app.route('/trends', methods=['GET'])
def trends():
    """Get trend data and predictions for dashboard.

    Query params:
        hours (int): Historical window in hours (default 24)

    Returns:
        JSON with trends array and trajectory predictions
    """
    try:
        hours = request.args.get('hours', 24, type=int)
        data = dashboard.get_trends_endpoint(hours=hours)
        return jsonify(data)
    except Exception as e:
        return jsonify({"error": str(e), "status": "error"}), 500


@app.route('/alerts', methods=['GET'])
def alerts():
    """Get active alerts and cascading failures for dashboard.

    Returns:
        JSON with cascading_failures array, alerts array, and alerts_count
    """
    try:
        data = dashboard.get_alerts_endpoint()
        return jsonify(data)
    except Exception as e:
        return jsonify({"error": str(e), "status": "error"}), 500


if __name__ == '__main__':
    # Run on port 8767 to match dashboard.html expectations
    print("Starting Unified Monitoring Dashboard Server")
    print("Listening on http://127.0.0.1:8767")
    print("Endpoints:")
    print("  GET /health  - Composite health metrics")
    print("  GET /trends  - Trend data and predictions")
    print("  GET /alerts  - Active alerts and cascading failures")
    app.run(host='127.0.0.1', port=8767, debug=True)
