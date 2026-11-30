#!/usr/bin/env python3
"""Order alert dispatcher for real-time anomaly notifications.

Integrates with Feishu to send alerts based on anomaly severity:
- P0 (Immediate): Critical alerts for payment overdue, missing orders
- P1 (Hourly): Warning alerts for delays, refusals
- P2 (Daily): Info alerts for minor discrepancies

Batches alerts by shop and severity for efficient delivery.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, List
from enum import Enum

# Import project modules
ROOT = Path(__file__).resolve().parents[1]
import sys
sys.path.insert(0, str(ROOT / "scripts"))

from order_anomaly_detector import (
    OrderAnomalyDetector,
    AnomalyRecord,
    AnomalyCategory,
    AnomalyDetectionResult,
)
from order_state_machine import SeverityLevel, AnomalyType
from feishu_integration import FeishuIntegration, FeishuAlertFormatter
from alert_config_engine import AlertConfigEngine


@dataclass
class AlertDispatchLog:
    """Log entry for dispatched alert."""
    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    alert_type: str = ""
    severity: str = ""
    recipient_count: int = 0
    anomalies_included: int = 0
    success: bool = False
    error_message: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        """Convert to dict for JSON serialization."""
        return asdict(self)


@dataclass
class DispatchResult:
    """Result of alert dispatch operation."""
    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    total_anomalies_processed: int = 0
    alerts_dispatched: int = 0
    alerts_failed: int = 0
    alerts_skipped: int = 0
    dispatch_logs: List[AlertDispatchLog] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Convert to dict for JSON serialization."""
        return {
            "timestamp": self.timestamp,
            "total_anomalies_processed": self.total_anomalies_processed,
            "alerts_dispatched": self.alerts_dispatched,
            "alerts_failed": self.alerts_failed,
            "alerts_skipped": self.alerts_skipped,
            "dispatch_logs": [log.to_dict() for log in self.dispatch_logs],
        }


class OrderAlertDispatcher:
    """Dispatches alerts based on detected anomalies."""

    def __init__(self, feishu_webhook_url: Optional[str] = None):
        """Initialize alert dispatcher.

        Args:
            feishu_webhook_url: Feishu webhook URL (optional)
        """
        self.feishu = FeishuIntegration(feishu_webhook_url)
        self.detector = OrderAnomalyDetector()
        self.config_engine = AlertConfigEngine()
        self.dispatch_result = None

    def dispatch_alerts(self) -> DispatchResult:
        """Detect anomalies and dispatch alerts.

        Integrates with AlertConfigEngine to load routing configuration.
        Falls back to hardcoded behavior if configuration unavailable.

        Returns:
            DispatchResult with dispatch logs
        """
        result = DispatchResult()

        # Detect anomalies
        print("[AlertDispatcher] Detecting anomalies...")
        detection_result = self.detector.detect_anomalies()
        result.total_anomalies_processed = detection_result.total_anomalies_detected

        if not detection_result.anomalies:
            print("[AlertDispatcher] No anomalies detected")
            self.dispatch_result = result
            return result

        # Group anomalies by severity and shop
        p0_anomalies = [
            a for a in detection_result.anomalies
            if a.severity == SeverityLevel.P0_IMMEDIATE
        ]
        p1_anomalies = [
            a for a in detection_result.anomalies
            if a.severity == SeverityLevel.P1_HOURLY
        ]
        p2_anomalies = [
            a for a in detection_result.anomalies
            if a.severity == SeverityLevel.P2_DAILY
        ]

        # Load routing configuration for each severity (with fallback)
        p0_route = None
        p1_route = None
        p2_route = None

        try:
            # Get platform from first anomaly of each severity for routing lookup
            if p0_anomalies:
                platform = p0_anomalies[0].platform
                p0_route = self.config_engine.get_route("order_tracker", platform, "P0")
                if p0_route:
                    print(f"[AlertDispatcher] Loaded P0 route for {platform}: {p0_route.channel}")

            if p1_anomalies:
                platform = p1_anomalies[0].platform
                p1_route = self.config_engine.get_route("order_tracker", platform, "P1")
                if p1_route:
                    print(f"[AlertDispatcher] Loaded P1 route for {platform}: {p1_route.channel}")

            if p2_anomalies:
                platform = p2_anomalies[0].platform
                p2_route = self.config_engine.get_route("order_tracker", platform, "P2")
                if p2_route:
                    print(f"[AlertDispatcher] Loaded P2 route for {platform}: {p2_route.channel}")

        except Exception as e:
            print(f"[AlertDispatcher] ⚠ Error loading routes from config engine: {e}")
            print(f"[AlertDispatcher] Falling back to hardcoded routing behavior")

        # Dispatch P0 alerts (immediate)
        if p0_anomalies:
            success = self._dispatch_critical_alerts(p0_anomalies, result, p0_route)
            if success:
                result.alerts_dispatched += 1
            else:
                result.alerts_failed += 1

        # Dispatch P1 alerts (hourly batch)
        if p1_anomalies:
            success = self._dispatch_warning_alerts(p1_anomalies, result, p1_route)
            if success:
                result.alerts_dispatched += 1
            else:
                result.alerts_failed += 1

        # Dispatch P2 alerts (daily batch)
        if p2_anomalies:
            success = self._dispatch_info_alerts(p2_anomalies, result, p2_route)
            if success:
                result.alerts_dispatched += 1
            else:
                result.alerts_failed += 1

        self.dispatch_result = result
        return result

    def _dispatch_critical_alerts(
        self,
        anomalies: List[AnomalyRecord],
        result: DispatchResult,
        route: Optional[Any] = None,
    ) -> bool:
        """Dispatch P0 (critical) alerts for each anomaly.

        Uses AlertRoute configuration when provided. Falls back to hardcoded
        behavior (send to 'ops-critical' channel) if no route configured.

        Args:
            anomalies: List of P0 anomalies
            result: DispatchResult to update
            route: Optional AlertRoute configuration from config engine

        Returns:
            True if dispatched successfully
        """
        for anomaly in anomalies:
            try:
                title = f"{anomaly.anomaly_type.value.upper()}: {anomaly.order_id}"
                description = anomaly.description
                component = f"order_tracker@{anomaly.platform}"
                context = {
                    "order_id": anomaly.order_id,
                    "shop_id": anomaly.shop_id,
                    "platform": anomaly.platform,
                    "current_state": anomaly.current_state,
                    "anomaly_type": anomaly.anomaly_type.value,
                    "category": anomaly.category.value,
                    **anomaly.metadata,
                }

                # Use route configuration if available, otherwise fall back to hardcoded
                if route:
                    # Use configured channel
                    context["routing_channel"] = route.channel
                    context["routing_strategy"] = route.strategy.value

                    # Apply escalation settings if configured
                    if route.escalation_enabled:
                        context["escalation_enabled"] = True
                        context["escalation_channel"] = route.escalation_channel
                        context["escalation_delay_seconds"] = route.escalation_delay_seconds

                success = self.feishu.send_critical_alert(
                    title=title,
                    description=description,
                    component=component,
                    context=context,
                )

                log = AlertDispatchLog(
                    alert_type="critical",
                    severity=SeverityLevel.P0_IMMEDIATE.value,
                    recipient_count=1,
                    anomalies_included=1,
                    success=success,
                )
                result.dispatch_logs.append(log)

                if success:
                    channel = route.channel if route else "ops-critical"
                    print(f"[AlertDispatcher] ✓ Critical alert sent for {anomaly.order_id} → {channel}")
                else:
                    print(f"[AlertDispatcher] ✗ Failed to send critical alert for {anomaly.order_id}")

            except Exception as e:
                log = AlertDispatchLog(
                    alert_type="critical",
                    severity=SeverityLevel.P0_IMMEDIATE.value,
                    recipient_count=0,
                    anomalies_included=1,
                    success=False,
                    error_message=str(e),
                )
                result.dispatch_logs.append(log)
                print(f"[AlertDispatcher] ✗ Error dispatching critical alert: {e}")

        return len([l for l in result.dispatch_logs if l.success and l.severity == SeverityLevel.P0_IMMEDIATE.value]) > 0

    def _dispatch_warning_alerts(
        self,
        anomalies: List[AnomalyRecord],
        result: DispatchResult,
        route: Optional[Any] = None,
    ) -> bool:
        """Dispatch P1 (warning) alerts in batch.

        Uses AlertRoute configuration to determine batching strategy:
        - BATCHED_BY_SHOP: Group by shop_id (or custom batch_key)
        - BATCHED_BY_TYPE: Group by anomaly_type
        - INDIVIDUAL: Send per-anomaly alert
        - DAILY_SUMMARY: Send single summary
        - SUPPRESSED: Skip dispatch

        Falls back to BATCHED_BY_SHOP if no route configured.

        Args:
            anomalies: List of P1 anomalies
            result: DispatchResult to update
            route: Optional AlertRoute configuration from config engine

        Returns:
            True if dispatched successfully
        """
        try:
            # Determine routing strategy
            strategy = None
            channel = "ops-warnings"
            batch_key = "shop_id"
            batch_timeout_seconds = 300
            batch_size_trigger = 10

            if route:
                from alert_config_engine import RoutingStrategy
                strategy = route.strategy
                channel = route.channel
                batch_key = route.batch_key or "shop_id"
                batch_timeout_seconds = route.batch_timeout_seconds
                batch_size_trigger = route.batch_size_trigger
            else:
                from alert_config_engine import RoutingStrategy
                strategy = RoutingStrategy.BATCHED_BY_SHOP

            # Handle SUPPRESSED strategy
            if strategy.value == "suppressed":
                print(f"[AlertDispatcher] ⊘ P1 alerts suppressed by configuration")
                log = AlertDispatchLog(
                    alert_type="warning",
                    severity=SeverityLevel.P1_HOURLY.value,
                    recipient_count=0,
                    anomalies_included=len(anomalies),
                    success=True,
                )
                result.dispatch_logs.append(log)
                result.alerts_skipped += len(anomalies)
                return True

            # Handle INDIVIDUAL strategy
            if strategy.value == "individual":
                for anomaly in anomalies:
                    title = f"Order Anomaly: {anomaly.order_id}"
                    description = anomaly.description
                    context = {
                        "shop_id": anomaly.shop_id,
                        "order_id": anomaly.order_id,
                        "anomaly_type": anomaly.anomaly_type.value,
                        "platform": anomaly.platform,
                    }

                    success = self.feishu.send_warning_alert(
                        title=title,
                        description=description,
                        component="order_tracker",
                        context=context,
                    )

                    log = AlertDispatchLog(
                        alert_type="warning",
                        severity=SeverityLevel.P1_HOURLY.value,
                        recipient_count=1,
                        anomalies_included=1,
                        success=success,
                    )
                    result.dispatch_logs.append(log)

                    if success:
                        print(f"[AlertDispatcher] ✓ Warning alert sent for {anomaly.order_id} → {channel}")
                    else:
                        print(f"[AlertDispatcher] ✗ Failed to send warning alert for {anomaly.order_id}")

                return len([l for l in result.dispatch_logs if l.success and l.severity == SeverityLevel.P1_HOURLY.value]) > 0

            # Handle DAILY_SUMMARY strategy
            if strategy.value == "daily_summary":
                title = "Daily Warning Summary"
                description = f"{len(anomalies)} warning-level anomalies detected\n"
                description += "\n".join([
                    f"  • {a.order_id}: {a.anomaly_type.value}"
                    for a in anomalies[:10]
                ])
                if len(anomalies) > 10:
                    description += f"\n  ... and {len(anomalies) - 10} more"

                context = {
                    "anomaly_count": len(anomalies),
                    "anomaly_types": list(set(a.anomaly_type.value for a in anomalies)),
                    "affected_shops": len(set(a.shop_id for a in anomalies)),
                    "affected_platforms": list(set(a.platform for a in anomalies)),
                }

                success = self.feishu.send_warning_alert(
                    title=title,
                    description=description,
                    component="order_tracker",
                    context=context,
                )

                log = AlertDispatchLog(
                    alert_type="warning",
                    severity=SeverityLevel.P1_HOURLY.value,
                    recipient_count=1,
                    anomalies_included=len(anomalies),
                    success=success,
                )
                result.dispatch_logs.append(log)

                if success:
                    print(f"[AlertDispatcher] ✓ Warning summary sent ({len(anomalies)} anomalies) → {channel}")
                else:
                    print(f"[AlertDispatcher] ✗ Failed to send warning summary")

                return success

            # Handle BATCHED_BY_SHOP (default) or BATCHED_BY_TYPE
            if strategy.value in ["batched_by_shop", "batched_by_type"]:
                # Determine grouping key
                if strategy.value == "batched_by_shop":
                    grouping_key = lambda a: a.shop_id
                    group_label = "shop"
                elif strategy.value == "batched_by_type":
                    grouping_key = lambda a: a.anomaly_type.value
                    group_label = "type"
                else:
                    grouping_key = lambda a: a.shop_id
                    group_label = "shop"

                # Group anomalies
                by_group = {}
                for anomaly in anomalies:
                    key = grouping_key(anomaly)
                    if key not in by_group:
                        by_group[key] = []
                    by_group[key].append(anomaly)

                # Send batch alerts
                for group_key, group_anomalies in by_group.items():
                    title = f"Order Anomalies Detected: {group_label}={group_key}"
                    description = f"{len(group_anomalies)} warning-level anomalies detected\n"
                    description += "\n".join([
                        f"  • {a.order_id}: {a.anomaly_type.value}"
                        for a in group_anomalies[:5]
                    ])
                    if len(group_anomalies) > 5:
                        description += f"\n  ... and {len(group_anomalies) - 5} more"

                    context = {
                        group_label: group_key,
                        "anomaly_count": len(group_anomalies),
                        "anomaly_types": list(set(a.anomaly_type.value for a in group_anomalies)),
                        "batch_timeout_seconds": batch_timeout_seconds,
                        "batch_size_trigger": batch_size_trigger,
                    }

                    success = self.feishu.send_warning_alert(
                        title=title,
                        description=description,
                        component="order_tracker",
                        context=context,
                    )

                    log = AlertDispatchLog(
                        alert_type="warning",
                        severity=SeverityLevel.P1_HOURLY.value,
                        recipient_count=1,
                        anomalies_included=len(group_anomalies),
                        success=success,
                    )
                    result.dispatch_logs.append(log)

                    if success:
                        print(f"[AlertDispatcher] ✓ Warning alert sent for {group_label}={group_key} ({len(group_anomalies)} anomalies) → {channel}")
                    else:
                        print(f"[AlertDispatcher] ✗ Failed to send warning alert for {group_label}={group_key}")

                return len([l for l in result.dispatch_logs if l.success and l.severity == SeverityLevel.P1_HOURLY.value]) > 0

            # Fallback if unknown strategy
            print(f"[AlertDispatcher] ⚠ Unknown routing strategy: {strategy}, falling back to BATCHED_BY_SHOP")
            by_shop = {}
            for anomaly in anomalies:
                if anomaly.shop_id not in by_shop:
                    by_shop[anomaly.shop_id] = []
                by_shop[anomaly.shop_id].append(anomaly)

            for shop_id, shop_anomalies in by_shop.items():
                title = f"Order Anomalies Detected: {shop_id}"
                description = f"{len(shop_anomalies)} warning-level anomalies detected\n"
                description += "\n".join([
                    f"  • {a.order_id}: {a.anomaly_type.value}"
                    for a in shop_anomalies[:5]
                ])
                if len(shop_anomalies) > 5:
                    description += f"\n  ... and {len(shop_anomalies) - 5} more"

                context = {
                    "shop_id": shop_id,
                    "anomaly_count": len(shop_anomalies),
                    "anomaly_types": list(set(a.anomaly_type.value for a in shop_anomalies)),
                    "platforms": list(set(a.platform for a in shop_anomalies)),
                }

                success = self.feishu.send_warning_alert(
                    title=title,
                    description=description,
                    component="order_tracker",
                    context=context,
                )

                log = AlertDispatchLog(
                    alert_type="warning",
                    severity=SeverityLevel.P1_HOURLY.value,
                    recipient_count=1,
                    anomalies_included=len(shop_anomalies),
                    success=success,
                )
                result.dispatch_logs.append(log)

                if success:
                    print(f"[AlertDispatcher] ✓ Warning alert sent for {shop_id} ({len(shop_anomalies)} anomalies)")
                else:
                    print(f"[AlertDispatcher] ✗ Failed to send warning alert for {shop_id}")

            return len([l for l in result.dispatch_logs if l.success and l.severity == SeverityLevel.P1_HOURLY.value]) > 0

        except Exception as e:
            log = AlertDispatchLog(
                alert_type="warning",
                severity=SeverityLevel.P1_HOURLY.value,
                recipient_count=0,
                anomalies_included=len(anomalies),
                success=False,
                error_message=str(e),
            )
            result.dispatch_logs.append(log)
            print(f"[AlertDispatcher] ✗ Error dispatching warning alerts: {e}")
            return False

    def _dispatch_info_alerts(
        self,
        anomalies: List[AnomalyRecord],
        result: DispatchResult,
        route: Optional[Any] = None,
    ) -> bool:
        """Dispatch P2 (info) alerts in daily summary or per-anomaly.

        Uses AlertRoute configuration to determine dispatch strategy:
        - DAILY_SUMMARY: Single daily summary (default for P2)
        - BATCHED_BY_SHOP: Group by shop
        - BATCHED_BY_TYPE: Group by anomaly category
        - INDIVIDUAL: Send per-anomaly alert
        - SUPPRESSED: Skip dispatch

        Falls back to DAILY_SUMMARY if no route configured.

        Args:
            anomalies: List of P2 anomalies
            result: DispatchResult to update
            route: Optional AlertRoute configuration from config engine

        Returns:
            True if dispatched successfully
        """
        try:
            # Handle empty anomalies list
            if not anomalies:
                return False

            # Determine routing strategy
            strategy = None
            channel = "analytics"
            suppress_duplicates = True
            suppress_window_seconds = 300

            if route:
                from alert_config_engine import RoutingStrategy
                strategy = route.strategy
                channel = route.channel
                suppress_duplicates = route.suppress_duplicates
                suppress_window_seconds = route.suppress_window_seconds
            else:
                from alert_config_engine import RoutingStrategy
                strategy = RoutingStrategy.DAILY_SUMMARY

            # Handle SUPPRESSED strategy
            if strategy.value == "suppressed":
                print(f"[AlertDispatcher] ⊘ P2 alerts suppressed by configuration")
                log = AlertDispatchLog(
                    alert_type="info",
                    severity=SeverityLevel.P2_DAILY.value,
                    recipient_count=0,
                    anomalies_included=len(anomalies),
                    success=True,
                )
                result.dispatch_logs.append(log)
                result.alerts_skipped += len(anomalies)
                return True

            # Handle INDIVIDUAL strategy
            if strategy.value == "individual":
                for anomaly in anomalies:
                    title = f"Info Alert: {anomaly.order_id}"
                    description = anomaly.description
                    context = {
                        "shop_id": anomaly.shop_id,
                        "order_id": anomaly.order_id,
                        "category": anomaly.category.value,
                        "platform": anomaly.platform,
                        "suppress_duplicates": suppress_duplicates,
                        "suppress_window_seconds": suppress_window_seconds,
                    }

                    success = self.feishu.send_info_alert(
                        title=title,
                        description=description,
                        component="order_tracker",
                        context=context,
                    )

                    log = AlertDispatchLog(
                        alert_type="info",
                        severity=SeverityLevel.P2_DAILY.value,
                        recipient_count=1,
                        anomalies_included=1,
                        success=success,
                    )
                    result.dispatch_logs.append(log)

                    if success:
                        print(f"[AlertDispatcher] ✓ Info alert sent for {anomaly.order_id} → {channel}")
                    else:
                        print(f"[AlertDispatcher] ✗ Failed to send info alert for {anomaly.order_id}")

                return len([l for l in result.dispatch_logs if l.success and l.severity == SeverityLevel.P2_DAILY.value]) > 0

            # Handle BATCHED_BY_SHOP strategy
            if strategy.value == "batched_by_shop":
                by_shop = {}
                for anomaly in anomalies:
                    if anomaly.shop_id not in by_shop:
                        by_shop[anomaly.shop_id] = []
                    by_shop[anomaly.shop_id].append(anomaly)

                for shop_id, shop_anomalies in by_shop.items():
                    title = f"Daily Info Summary: {shop_id}"
                    description = f"{len(shop_anomalies)} info-level anomalies detected\n"
                    description += "\n".join([
                        f"  • {a.order_id}: {a.category.value}"
                        for a in shop_anomalies[:5]
                    ])
                    if len(shop_anomalies) > 5:
                        description += f"\n  ... and {len(shop_anomalies) - 5} more"

                    context = {
                        "shop_id": shop_id,
                        "anomaly_count": len(shop_anomalies),
                        "affected_platforms": list(set(a.platform for a in shop_anomalies)),
                        "suppress_duplicates": suppress_duplicates,
                    }

                    success = self.feishu.send_info_alert(
                        title=title,
                        description=description,
                        component="order_tracker",
                        context=context,
                    )

                    log = AlertDispatchLog(
                        alert_type="info",
                        severity=SeverityLevel.P2_DAILY.value,
                        recipient_count=1,
                        anomalies_included=len(shop_anomalies),
                        success=success,
                    )
                    result.dispatch_logs.append(log)

                    if success:
                        print(f"[AlertDispatcher] ✓ Info summary sent for shop={shop_id} ({len(shop_anomalies)} anomalies) → {channel}")
                    else:
                        print(f"[AlertDispatcher] ✗ Failed to send info summary for shop={shop_id}")

                return len([l for l in result.dispatch_logs if l.success and l.severity == SeverityLevel.P2_DAILY.value]) > 0

            # Handle BATCHED_BY_TYPE strategy
            if strategy.value == "batched_by_type":
                by_type = {}
                for anomaly in anomalies:
                    key = anomaly.anomaly_type.value
                    if key not in by_type:
                        by_type[key] = []
                    by_type[key].append(anomaly)

                for anom_type, type_anomalies in by_type.items():
                    title = f"Daily Info Summary: {anom_type}"
                    description = f"{len(type_anomalies)} {anom_type} anomalies detected\n"
                    description += "\n".join([
                        f"  • {a.order_id}: {a.category.value}"
                        for a in type_anomalies[:5]
                    ])
                    if len(type_anomalies) > 5:
                        description += f"\n  ... and {len(type_anomalies) - 5} more"

                    context = {
                        "anomaly_type": anom_type,
                        "anomaly_count": len(type_anomalies),
                        "affected_shops": len(set(a.shop_id for a in type_anomalies)),
                        "affected_platforms": list(set(a.platform for a in type_anomalies)),
                        "suppress_duplicates": suppress_duplicates,
                    }

                    success = self.feishu.send_info_alert(
                        title=title,
                        description=description,
                        component="order_tracker",
                        context=context,
                    )

                    log = AlertDispatchLog(
                        alert_type="info",
                        severity=SeverityLevel.P2_DAILY.value,
                        recipient_count=1,
                        anomalies_included=len(type_anomalies),
                        success=success,
                    )
                    result.dispatch_logs.append(log)

                    if success:
                        print(f"[AlertDispatcher] ✓ Info summary sent for type={anom_type} ({len(type_anomalies)} anomalies) → {channel}")
                    else:
                        print(f"[AlertDispatcher] ✗ Failed to send info summary for type={anom_type}")

                return len([l for l in result.dispatch_logs if l.success and l.severity == SeverityLevel.P2_DAILY.value]) > 0

            # Handle DAILY_SUMMARY (default) or unknown strategy
            title = "Daily Anomaly Summary"
            description = f"Daily anomaly report: {len(anomalies)} minor anomalies detected\n"

            # Group by category
            by_category = {}
            for anomaly in anomalies:
                cat = anomaly.category.value
                if cat not in by_category:
                    by_category[cat] = 0
                by_category[cat] += 1

            description += "\n".join([
                f"  • {cat}: {count}"
                for cat, count in by_category.items()
            ])

            context = {
                "anomaly_count": len(anomalies),
                "category_breakdown": by_category,
                "affected_shops": len(set(a.shop_id for a in anomalies)),
                "affected_platforms": list(set(a.platform for a in anomalies)),
                "suppress_duplicates": suppress_duplicates,
                "suppress_window_seconds": suppress_window_seconds,
            }

            success = self.feishu.send_info_alert(
                title=title,
                description=description,
                component="order_tracker",
                context=context,
            )

            log = AlertDispatchLog(
                alert_type="info",
                severity=SeverityLevel.P2_DAILY.value,
                recipient_count=1,
                anomalies_included=len(anomalies),
                success=success,
            )
            result.dispatch_logs.append(log)

            if success:
                print(f"[AlertDispatcher] ✓ Info alert sent ({len(anomalies)} anomalies) → {channel}")
            else:
                print(f"[AlertDispatcher] ✗ Failed to send info alert")

            return success

        except Exception as e:
            log = AlertDispatchLog(
                alert_type="info",
                severity=SeverityLevel.P2_DAILY.value,
                recipient_count=0,
                anomalies_included=len(anomalies),
                success=False,
                error_message=str(e),
            )
            result.dispatch_logs.append(log)
            print(f"[AlertDispatcher] ✗ Error dispatching info alerts: {e}")
            return False

    def get_result(self) -> Optional[DispatchResult]:
        """Get dispatch result.

        Returns:
            DispatchResult or None
        """
        return self.dispatch_result

    def save_result(self, output_path: Optional[Path] = None) -> Path:
        """Save dispatch result to JSON.

        Args:
            output_path: Output file path

        Returns:
            Path to saved file
        """
        if not self.dispatch_result:
            raise ValueError("No result to save - dispatch_alerts() not called")

        if not output_path:
            output_path = ROOT / "outputs" / "alert_dispatch_report.json"

        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            json.dumps(self.dispatch_result.to_dict(), indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

        return output_path


def main() -> None:
    """Demo alert dispatcher."""
    print("[AlertDispatcher] Testing Order Alert Dispatcher\n")

    dispatcher = OrderAlertDispatcher()

    # Dispatch alerts
    print("[AlertDispatcher] Starting alert dispatch...\n")
    result = dispatcher.dispatch_alerts()

    # Display result
    print(f"\n[AlertDispatcher] Dispatch Summary:")
    print(f"  Total anomalies processed: {result.total_anomalies_processed}")
    print(f"  Alerts dispatched: {result.alerts_dispatched}")
    print(f"  Alerts failed: {result.alerts_failed}")

    # Display dispatch logs
    if result.dispatch_logs:
        print(f"\n[AlertDispatcher] Dispatch Logs:")
        for log in result.dispatch_logs:
            status = "✓" if log.success else "✗"
            print(f"  {status} {log.alert_type} ({log.severity}): {log.anomalies_included} anomalies")
            if log.error_message:
                print(f"      Error: {log.error_message}")

    # Save result
    result_path = dispatcher.save_result()
    print(f"\n[AlertDispatcher] Result saved to: {result_path}")

    print(f"\n[AlertDispatcher] ✓ Alert dispatch completed successfully")


if __name__ == "__main__":
    main()
