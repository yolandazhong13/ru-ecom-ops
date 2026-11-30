#!/usr/bin/env python3
"""REST API endpoints for alert configuration management.

Provides operators with HTTP endpoints to manage alert routing, thresholds,
and escalation policies without code changes. Integrates with unified_monitoring_server.py.

Non-intrusive Phase 5 component that layers on top of Phase 2-4 without modifications.
"""
from flask import request, jsonify
from typing import Dict, Any, Optional
from pathlib import Path
import json
from datetime import datetime, UTC
from werkzeug.exceptions import BadRequest

from alert_config_engine import (
    AlertConfigEngine,
    AlertThreshold,
    AlertRoute,
    EscalationPolicy,
    RoutingStrategy,
)
from alert_trigger_engine import AlertTriggerEngine
from alert_pipeline import AlertPipeline
from anomaly_predictor import AnomalyPredictor, AnomalyPrediction
from config_validation_service import ConfigValidationService, ValidationLevel


class AlertConfigAPI:
    """REST API handler for alert configuration management.

    Supports Phase 5.2 multi-environment configurations.
    Integrates with Flask app. Register routes with:
        api = AlertConfigAPI()
        app.add_url_rule('/api/alerts/config', 'get_config', api.get_config, methods=['GET'])
        app.add_url_rule('/api/alerts/config', 'set_config', api.set_config, methods=['POST'])
        ... etc

    Endpoints accept optional 'environment' query parameter (dev/staging/prod).
    Defaults to 'dev' if not specified.
    """

    def __init__(self, environment: Optional[str] = None):
        """Initialize API handler.

        Args:
            environment: Default environment (dev/staging/prod). Defaults to 'dev'.
                       Can be overridden per-request via query parameter.
        """
        self.default_environment = environment or "dev"
        self.engines: Dict[str, AlertConfigEngine] = {}
        self.validator = ConfigValidationService()

    def _get_engine(self, environment: Optional[str] = None) -> AlertConfigEngine:
        """Get or create AlertConfigEngine for specified environment.

        Args:
            environment: Environment name. Uses default if not specified.

        Returns:
            AlertConfigEngine for the environment
        """
        env = environment or self.default_environment

        if env not in self.engines:
            self.engines[env] = AlertConfigEngine(environment=env)

        return self.engines[env]

    def _get_environment_from_request(self) -> str:
        """Extract environment from request query parameters.

        Returns:
            Environment name (dev/staging/prod), defaults to self.default_environment
        """
        env = request.args.get('environment', self.default_environment)

        # Validate environment
        if env not in AlertConfigEngine.VALID_ENVIRONMENTS:
            raise ValueError(f"Invalid environment: {env}. "
                           f"Must be one of: {', '.join(sorted(AlertConfigEngine.VALID_ENVIRONMENTS))}")

        return env

    # ========== Configuration Endpoints ==========

    def get_config(self) -> Dict[str, Any]:
        """Get current alert configuration.

        GET /api/alerts/config?environment=prod

        Query params:
            environment (optional): Environment name (dev/staging/prod). Defaults to 'dev'.

        Returns:
            JSON response with complete configuration
        """
        try:
            environment = self._get_environment_from_request()
            engine = self._get_engine(environment)

            if not engine.config:
                return jsonify({
                    "error": "No configuration loaded",
                    "status": "error"
                }), 500

            return jsonify({
                "status": "success",
                "environment": environment,
                "configuration": engine.config.to_dict(),
            })

        except ValueError as e:
            return jsonify({
                "error": str(e),
                "status": "error"
            }), 400
        except Exception as e:
            return jsonify({
                "error": str(e),
                "status": "error"
            }), 500

    def set_config(self) -> Dict[str, Any]:
        """Update alert configuration.

        POST /api/alerts/config?environment=prod
        Request body: JSON config object (thresholds, routes, escalation_policies)

        Query params:
            environment (optional): Environment name (dev/staging/prod). Defaults to 'dev'.

        Returns:
            JSON response with validation results and new config
        """
        try:
            environment = self._get_environment_from_request()
            engine = self._get_engine(environment)

            try:
                data = request.get_json()
            except BadRequest:
                return jsonify({
                    "error": "Invalid JSON in request body",
                    "status": "error"
                }), 400

            if not data:
                return jsonify({
                    "error": "Request body must be JSON",
                    "status": "error"
                }), 400

            # Validate before saving
            report = self.validator.validate_config(engine.config)

            if not report.is_valid:
                return jsonify({
                    "status": "validation_failed",
                    "environment": environment,
                    "errors": [
                        {
                            "code": e.code,
                            "message": e.message,
                            "affected_items": e.affected_items,
                        }
                        for e in report.errors()
                    ],
                })

            # Save configuration
            engine.save_config()

            # Record in version history
            if engine.config.version_history is None:
                engine.config.version_history = []

            engine.config.version_history.append({
                "timestamp": datetime.now(UTC).isoformat(),
                "version": engine.config.version,
                "environment": environment,
                "changed_by": data.get("changed_by", "api"),
                "change_description": data.get("description", "Configuration update"),
            })

            engine.save_config()

            return jsonify({
                "status": "success",
                "message": "Configuration saved successfully",
                "environment": environment,
                "configuration": engine.config.to_dict(),
            })

        except ValueError as e:
            return jsonify({
                "error": str(e),
                "status": "error"
            }), 400
        except Exception as e:
            return jsonify({
                "error": str(e),
                "status": "error"
            }), 500

    # ========== Threshold Endpoints ==========

    def get_thresholds(self) -> Dict[str, Any]:
        """Get all alert thresholds.

        GET /api/alerts/thresholds?environment=prod&module=order_tracker

        Query params:
            environment (optional): Environment name (dev/staging/prod). Defaults to 'dev'.
            module (optional): Filter by module name
            platform (optional): Filter by platform name

        Returns:
            JSON response with thresholds array
        """
        try:
            environment = self._get_environment_from_request()
            engine = self._get_engine(environment)

            module = request.args.get('module')
            platform = request.args.get('platform')

            thresholds = engine.config.thresholds if engine.config else []

            # Filter if requested
            if module:
                thresholds = [t for t in thresholds if t.module == module]
            if platform:
                thresholds = [t for t in thresholds if t.platform == platform]

            return jsonify({
                "status": "success",
                "environment": environment,
                "thresholds": [t.to_dict() for t in thresholds],
                "count": len(thresholds),
            })

        except ValueError as e:
            return jsonify({
                "error": str(e),
                "status": "error"
            }), 400
        except Exception as e:
            return jsonify({
                "error": str(e),
                "status": "error"
            }), 500

    def set_threshold(self) -> Dict[str, Any]:
        """Set or update an alert threshold.

        POST /api/alerts/thresholds
        Query params:
            environment (optional): Environment (dev/staging/prod). Defaults to 'dev'.

        Request body: {
            "module": "order_tracker",
            "platform": "WB_CN",
            "timing_p0_minutes": 60,
            "timing_p1_minutes": 1440,
            ... other optional fields
        }

        Returns:
            JSON response with validation results and updated threshold
        """
        try:
            environment = self._get_environment_from_request()
            engine = self._get_engine(environment)

            try:
                data = request.get_json()
            except BadRequest:
                return jsonify({
                    "error": "Invalid JSON in request body",
                    "status": "error"
                }), 400

            if not data:
                return jsonify({
                    "error": "Request body must be JSON",
                    "status": "error"
                }), 400

            # Validate required fields
            if 'module' not in data or 'platform' not in data:
                return jsonify({
                    "error": "Required fields: module, platform",
                    "status": "error"
                }), 400

            # Create threshold object
            threshold = AlertThreshold(
                module=data['module'],
                platform=data['platform'],
                p0_threshold=data.get('p0_threshold'),
                p1_threshold=data.get('p1_threshold'),
                p2_threshold=data.get('p2_threshold'),
                timing_p0_minutes=data.get('timing_p0_minutes', 60),
                timing_p1_minutes=data.get('timing_p1_minutes', 24*60),
                state_transition_p0=data.get('state_transition_p0', True),
                data_quality_p1=data.get('data_quality_p1', True),
                alert_window_seconds=data.get('alert_window_seconds', 300),
                custom_params=data.get('custom_params', {}),
            )

            # Validate threshold
            report = self.validator.validate_config(engine.config)

            if not report.is_valid:
                return jsonify({
                    "status": "validation_failed",
                    "environment": environment,
                    "errors": [
                        {
                            "code": e.code,
                            "message": e.message,
                        }
                        for e in report.errors()
                    ],
                })

            # Set threshold
            engine.set_threshold(threshold)
            engine.save_config()

            return jsonify({
                "status": "success",
                "environment": environment,
                "message": f"Threshold set for {threshold.module}@{threshold.platform}",
                "threshold": threshold.to_dict(),
            })

        except ValueError as e:
            return jsonify({
                "error": str(e),
                "status": "error"
            }), 400
        except Exception as e:
            return jsonify({
                "error": str(e),
                "status": "error"
            }), 500

    # ========== Route Endpoints ==========

    def get_routes(self) -> Dict[str, Any]:
        """Get all alert routes.

        GET /api/alerts/routes

        Query params:
            environment (optional): Environment (dev/staging/prod). Defaults to 'dev'.
            module (optional): Filter by module
            platform (optional): Filter by platform
            severity (optional): Filter by severity (P0, P1, P2)

        Returns:
            JSON response with routes array
        """
        try:
            environment = self._get_environment_from_request()
            engine = self._get_engine(environment)

            module = request.args.get('module')
            platform = request.args.get('platform')
            severity = request.args.get('severity')

            routes = engine.config.routes if engine.config else []

            if module:
                routes = [r for r in routes if r.module == module]
            if platform:
                routes = [r for r in routes if r.platform == platform]
            if severity:
                routes = [r for r in routes if r.severity == severity]

            return jsonify({
                "status": "success",
                "environment": environment,
                "routes": [r.to_dict() for r in routes],
                "count": len(routes),
            })

        except ValueError as e:
            return jsonify({
                "error": str(e),
                "status": "error"
            }), 400
        except Exception as e:
            return jsonify({
                "error": str(e),
                "status": "error"
            }), 500

    def set_route(self) -> Dict[str, Any]:
        """Set or update an alert route.

        POST /api/alerts/routes
        Query params:
            environment (optional): Environment (dev/staging/prod). Defaults to 'dev'.

        Request body: {
            "module": "order_tracker",
            "platform": "WB_CN",
            "severity": "P0",
            "strategy": "individual",
            "channel": "ops-critical",
            ... other optional fields
        }

        Returns:
            JSON response with validation results and updated route
        """
        try:
            environment = self._get_environment_from_request()
            engine = self._get_engine(environment)

            try:
                data = request.get_json()
            except BadRequest:
                return jsonify({
                    "error": "Invalid JSON in request body",
                    "status": "error"
                }), 400

            if not data:
                return jsonify({
                    "error": "Request body must be JSON",
                    "status": "error"
                }), 400

            # Validate required fields
            required = ['module', 'platform', 'severity', 'strategy']
            missing = [f for f in required if f not in data]
            if missing:
                return jsonify({
                    "error": f"Required fields: {', '.join(missing)}",
                    "status": "error"
                }), 400

            # Create route object
            route = AlertRoute(
                module=data['module'],
                platform=data['platform'],
                severity=data['severity'],
                strategy=RoutingStrategy(data['strategy']),
                channel=data.get('channel', 'default'),
                batch_key=data.get('batch_key'),
                batch_timeout_seconds=data.get('batch_timeout_seconds', 300),
                batch_size_trigger=data.get('batch_size_trigger', 10),
                escalation_enabled=data.get('escalation_enabled', False),
                escalation_delay_seconds=data.get('escalation_delay_seconds', 3600),
                escalation_channel=data.get('escalation_channel'),
                suppress_duplicates=data.get('suppress_duplicates', True),
                suppress_window_seconds=data.get('suppress_window_seconds', 300),
            )

            # Validate route
            report = self.validator.validate_route(engine.config, route)

            if not report.is_valid:
                return jsonify({
                    "status": "validation_failed",
                    "environment": environment,
                    "errors": [
                        {
                            "code": e.code,
                            "message": e.message,
                        }
                        for e in report.errors()
                    ],
                })

            # Set route
            engine.set_route(route)
            engine.save_config()

            return jsonify({
                "status": "success",
                "environment": environment,
                "message": f"Route set for {route.module}@{route.platform} {route.severity}",
                "route": route.to_dict(),
            })

        except ValueError as e:
            return jsonify({
                "error": str(e),
                "status": "error"
            }), 400
        except Exception as e:
            return jsonify({
                "error": str(e),
                "status": "error"
            }), 500

    # ========== Validation Endpoints ==========

    def validate(self) -> Dict[str, Any]:
        """Validate current alert configuration.

        GET /api/alerts/validate

        Query params:
            environment (optional): Environment (dev/staging/prod). Defaults to 'dev'.

        Returns:
            JSON response with validation report
        """
        try:
            environment = self._get_environment_from_request()
            engine = self._get_engine(environment)

            report = self.validator.validate_config(engine.config)

            return jsonify({
                "status": "success",
                "environment": environment,
                "is_valid": report.is_valid,
                "summary": report.summary,
                "validation": report.to_dict(),
            })

        except ValueError as e:
            return jsonify({
                "error": str(e),
                "status": "error"
            }), 400
        except Exception as e:
            return jsonify({
                "error": str(e),
                "status": "error"
            }), 500

    # ========== History Endpoints ==========

    def get_history(self) -> Dict[str, Any]:
        """Get configuration version history.

        GET /api/alerts/history

        Query params:
            environment (optional): Environment name (dev, staging, prod). Defaults to dev.
            limit (optional): Max number of versions to return (default 10)

        Returns:
            JSON response with version history for specified environment
        """
        try:
            environment = self._get_environment_from_request()
            engine = self._get_engine(environment)
            limit = request.args.get('limit', 10, type=int)

            if not engine.config or not engine.config.version_history:
                history = []
            else:
                history = engine.config.version_history[-limit:]

            return jsonify({
                "status": "success",
                "environment": environment,
                "history": history,
                "count": len(history),
            })

        except ValueError as e:
            return jsonify({
                "error": str(e),
                "status": "error"
            }), 400
        except Exception as e:
            return jsonify({
                "error": str(e),
                "status": "error"
            }), 500

    # ========== Status Endpoints ==========

    def get_status(self) -> Dict[str, Any]:
        """Get alert configuration status and stats.

        GET /api/alerts/status

        Query params:
            environment (optional): Environment name (dev, staging, prod). Defaults to dev.

        Returns:
            JSON response with configuration statistics for specified environment
        """
        try:
            environment = self._get_environment_from_request()
            engine = self._get_engine(environment)

            if not engine.config:
                return jsonify({
                    "error": "No configuration loaded",
                    "status": "error",
                    "environment": environment
                }), 500

            config = engine.config

            return jsonify({
                "status": "success",
                "environment": environment,
                "version": config.version,
                "created_at": config.created_at,
                "updated_at": config.updated_at,
                "stats": {
                    "total_thresholds": len(config.thresholds),
                    "total_routes": len(config.routes),
                    "total_escalation_policies": len(config.escalation_policies),
                    "version_history_count": len(config.version_history or []),
                },
                "routes_by_severity": {
                    "P0": len([r for r in config.routes if r.severity == "P0"]),
                    "P1": len([r for r in config.routes if r.severity == "P1"]),
                    "P2": len([r for r in config.routes if r.severity == "P2"]),
                },
            })

        except ValueError as e:
            return jsonify({
                "error": str(e),
                "status": "error"
            }), 400
        except Exception as e:
            return jsonify({
                "error": str(e),
                "status": "error"
            }), 500

    # ========== Trigger Endpoints (Phase 5.3) ==========

    def trigger_alerts(self) -> Dict[str, Any]:
        """Run the alert trigger engine on a batch of anomaly predictions.

        POST /api/alerts/trigger

        Request body (JSON):
            environment (optional): dev / staging / prod. Defaults to dev.
            module (optional): Module name. Defaults to "order_tracker".
            platform (optional): Platform name. Defaults to "WB_CN".
            predictions (required): List of prediction dicts with fields:
                order_id, anomaly_score (0-100), risk_level, predicted_issues,
                confidence, timestamp, recommendation.

        Returns:
            JSON response with TriggerResult — counts and triggered AnomalyRecords.
        """
        try:
            data = request.get_json()
        except BadRequest:
            return jsonify({"error": "Invalid JSON in request body", "status": "error"}), 400

        if not data:
            return jsonify({"error": "Request body required", "status": "error"}), 400

        try:
            environment = data.get("environment", self.default_environment)
            module = data.get("module", "order_tracker")
            platform = data.get("platform", "WB_CN")
            raw_preds = data.get("predictions")

            if raw_preds is None:
                return jsonify({"error": "predictions field required", "status": "error"}), 400
            if not isinstance(raw_preds, list):
                return jsonify({"error": "predictions must be a list", "status": "error"}), 400

            # Reconstruct AnomalyPrediction objects
            predictions = []
            for i, p in enumerate(raw_preds):
                try:
                    predictions.append(AnomalyPrediction(
                        order_id=p["order_id"],
                        anomaly_score=float(p["anomaly_score"]),
                        risk_level=p.get("risk_level", "low"),
                        predicted_issues=p.get("predicted_issues", []),
                        confidence=float(p.get("confidence", 0.5)),
                        timestamp=p.get("timestamp", datetime.now(UTC).isoformat()),
                        recommendation=p.get("recommendation", ""),
                    ))
                except (KeyError, TypeError, ValueError) as exc:
                    return jsonify({
                        "error": f"Invalid prediction at index {i}: {exc}",
                        "status": "error",
                    }), 400

            trigger = AlertTriggerEngine(environment=environment)
            result = trigger.evaluate(predictions, module=module, platform=platform)

            return jsonify({
                "status": "success",
                "result": result.to_dict(),
            })

        except ValueError as e:
            return jsonify({"error": str(e), "status": "error"}), 400
        except Exception as e:
            return jsonify({"error": str(e), "status": "error"}), 500

    def get_predictions(self) -> Dict[str, Any]:
        """Return current anomaly predictor summary stats.

        GET /api/alerts/predictions

        This endpoint exposes the AnomalyPredictor's in-memory prediction
        accumulator. In a production deployment the predictor would be shared
        across requests; here a fresh instance returns an empty summary to
        document the schema. Pass order data via POST /api/alerts/trigger
        for actual prediction-to-dispatch evaluation.

        Returns:
            JSON response with predictor summary fields.
        """
        try:
            predictor = AnomalyPredictor()
            summary = predictor.get_summary()
            return jsonify({
                "status": "success",
                "predictions": summary,
            })
        except Exception as e:
            return jsonify({"error": str(e), "status": "error"}), 500

    def run_pipeline(self) -> Dict[str, Any]:
        """Run the full end-to-end alert pipeline on a batch of orders.

        POST /api/alerts/run-pipeline

        Executes all three stages in sequence:
          1. AnomalyPredictor → scores each order 0-100
          2. AlertTriggerEngine → maps scores to P0/P1/P2 via AlertThreshold rules
          3. OrderAlertDispatcher → sends triggered records via Feishu (or logs)

        Request body (JSON):
            environment (optional): dev / staging / prod. Defaults to dev.
            module (optional): Module name. Defaults to "order_tracker".
            platform (optional): Platform name. Defaults to "WB_CN".
            feishu_webhook_url (optional): Feishu webhook URL for live dispatch.
            orders (required): List of order dicts. Each must have "order_id";
                               other fields (total_amount, state, etc.) feed
                               the anomaly predictor's feature extraction.

        Returns:
            JSON response with PipelineResult — stage counts and status.
        """
        try:
            data = request.get_json()
        except BadRequest:
            return jsonify({"error": "Invalid JSON in request body", "status": "error"}), 400

        if not data:
            return jsonify({"error": "Request body required", "status": "error"}), 400

        try:
            environment = data.get("environment", self.default_environment)
            module = data.get("module", "order_tracker")
            platform = data.get("platform", "WB_CN")
            webhook = data.get("feishu_webhook_url")
            orders = data.get("orders")

            if orders is None:
                return jsonify({"error": "orders field required", "status": "error"}), 400
            if not isinstance(orders, list):
                return jsonify({"error": "orders must be a list", "status": "error"}), 400

            # Validate each order has an order_id
            for i, o in enumerate(orders):
                if not isinstance(o, dict) or "order_id" not in o:
                    return jsonify({
                        "error": f"Order at index {i} missing required 'order_id' field",
                        "status": "error",
                    }), 400

            pipeline = AlertPipeline(environment=environment, feishu_webhook_url=webhook)
            result = pipeline.run(orders, module=module, platform=platform)

            return jsonify({
                "status": "success",
                "result": result.to_dict(),
            })

        except ValueError as e:
            return jsonify({"error": str(e), "status": "error"}), 400
        except Exception as e:
            return jsonify({"error": str(e), "status": "error"}), 500


def register_alert_config_routes(app) -> None:
    """Register all alert configuration API routes with Flask app.

    Args:
        app: Flask application instance
    """
    api = AlertConfigAPI()

    # Configuration endpoints
    app.add_url_rule(
        '/api/alerts/config',
        'get_config',
        api.get_config,
        methods=['GET']
    )
    app.add_url_rule(
        '/api/alerts/config',
        'set_config',
        api.set_config,
        methods=['POST']
    )

    # Threshold endpoints
    app.add_url_rule(
        '/api/alerts/thresholds',
        'get_thresholds',
        api.get_thresholds,
        methods=['GET']
    )
    app.add_url_rule(
        '/api/alerts/thresholds',
        'set_threshold',
        api.set_threshold,
        methods=['POST']
    )

    # Route endpoints
    app.add_url_rule(
        '/api/alerts/routes',
        'get_routes',
        api.get_routes,
        methods=['GET']
    )
    app.add_url_rule(
        '/api/alerts/routes',
        'set_route',
        api.set_route,
        methods=['POST']
    )

    # Validation endpoint
    app.add_url_rule(
        '/api/alerts/validate',
        'validate_config',
        api.validate,
        methods=['GET']
    )

    # History endpoint
    app.add_url_rule(
        '/api/alerts/history',
        'get_history',
        api.get_history,
        methods=['GET']
    )

    # Status endpoint
    app.add_url_rule(
        '/api/alerts/status',
        'get_status',
        api.get_status,
        methods=['GET']
    )

    # Trigger endpoint (Phase 5.3)
    app.add_url_rule(
        '/api/alerts/trigger',
        'trigger_alerts',
        api.trigger_alerts,
        methods=['POST']
    )

    # Predictions summary endpoint (Phase 5.3)
    app.add_url_rule(
        '/api/alerts/predictions',
        'get_predictions',
        api.get_predictions,
        methods=['GET']
    )

    # End-to-end pipeline endpoint (Phase 5.4)
    app.add_url_rule(
        '/api/alerts/run-pipeline',
        'run_pipeline',
        api.run_pipeline,
        methods=['POST']
    )


if __name__ == "__main__":
    # Demo: Show available endpoints
    print("[AlertConfigAPI] Alert Configuration REST API\n")
    print("Available endpoints (register with register_alert_config_routes(app)):\n")
    print("  GET  /api/alerts/config             - Get current configuration")
    print("  POST /api/alerts/config             - Update configuration")
    print("  GET  /api/alerts/thresholds         - Get all thresholds")
    print("  POST /api/alerts/thresholds         - Set threshold")
    print("  GET  /api/alerts/routes             - Get all routes")
    print("  POST /api/alerts/routes             - Set route")
    print("  GET  /api/alerts/validate           - Validate configuration")
    print("  GET  /api/alerts/history            - Get version history")
    print("  GET  /api/alerts/status             - Get configuration status\n")
    print("[AlertConfigAPI] ✓ Ready for integration with unified_monitoring_server.py")
