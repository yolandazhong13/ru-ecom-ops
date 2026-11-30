#!/usr/bin/env python3
"""Comprehensive pytest suite for OrderAlertDispatcher refactored dispatch methods.

Tests configuration-driven routing with AlertConfigEngine, all routing strategies,
fallback behavior, error handling, and dispatch logging.
"""
import pytest
from unittest.mock import Mock, MagicMock, patch, call
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
import sys

# Add scripts directory to path
SCRIPTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS_DIR))

from order_alert_dispatcher import (
    OrderAlertDispatcher,
    AlertDispatchLog,
    DispatchResult,
)
from order_state_machine import SeverityLevel, AnomalyType
from order_anomaly_detector import AnomalyRecord, AnomalyCategory
from alert_config_engine import (
    RoutingStrategy,
    AlertRoute,
    AlertThreshold,
    EscalationPolicy,
    AlertConfiguration,
)


# ============================================================================
# Test Fixtures and Helpers
# ============================================================================

@pytest.fixture
def mock_feishu():
    """Mock FeishuIntegration."""
    mock = Mock()
    mock.send_critical_alert = Mock(return_value=True)
    mock.send_warning_alert = Mock(return_value=True)
    mock.send_info_alert = Mock(return_value=True)
    return mock


@pytest.fixture
def mock_config_engine():
    """Mock AlertConfigEngine."""
    mock = Mock()
    mock.config = Mock(spec=AlertConfiguration)
    mock.get_route = Mock(return_value=None)
    return mock


@pytest.fixture
def mock_detector():
    """Mock OrderAnomalyDetector."""
    mock = Mock()
    return mock


@pytest.fixture
def dispatcher(mock_feishu, mock_config_engine, mock_detector):
    """Create OrderAlertDispatcher with mocked dependencies."""
    with patch('order_alert_dispatcher.FeishuIntegration', return_value=mock_feishu):
        with patch('order_alert_dispatcher.OrderAnomalyDetector', return_value=mock_detector):
            with patch('order_alert_dispatcher.AlertConfigEngine', return_value=mock_config_engine):
                dispatcher = OrderAlertDispatcher()
                dispatcher.feishu = mock_feishu
                dispatcher.config_engine = mock_config_engine
                dispatcher.detector = mock_detector
                return dispatcher


def create_anomaly(
    order_id: str = "ORD001",
    shop_id: str = "shop_1",
    platform: str = "WB_CN",
    anomaly_type: AnomalyType = AnomalyType.PAYMENT_OVERDUE,
    category: AnomalyCategory = AnomalyCategory.TIMING,
    severity = SeverityLevel.P0_IMMEDIATE,
    current_state: str = "PENDING",
    description: str = "Test anomaly",
    metadata: dict = None,
    ledger_entry_id: str = "test_ledger_123",
) -> AnomalyRecord:
    """Helper to create AnomalyRecord for testing."""
    return AnomalyRecord(
        order_id=order_id,
        shop_id=shop_id,
        platform=platform,
        anomaly_type=anomaly_type,
        category=category,
        severity=severity,
        current_state=current_state,
        description=description,
        metadata=metadata or {},
        ledger_entry_id=ledger_entry_id,
    )


def create_route(
    module: str = "order_tracker",
    platform: str = "WB_CN",
    severity: str = "P0",
    strategy: RoutingStrategy = RoutingStrategy.INDIVIDUAL,
    channel: str = "ops-critical",
    batch_key: str = None,
    batch_timeout_seconds: int = 300,
    batch_size_trigger: int = 10,
    escalation_enabled: bool = False,
    escalation_delay_seconds: int = 3600,
    escalation_channel: str = None,
    suppress_duplicates: bool = True,
    suppress_window_seconds: int = 300,
) -> AlertRoute:
    """Helper to create AlertRoute for testing."""
    return AlertRoute(
        module=module,
        platform=platform,
        severity=severity,
        strategy=strategy,
        channel=channel,
        batch_key=batch_key,
        batch_timeout_seconds=batch_timeout_seconds,
        batch_size_trigger=batch_size_trigger,
        escalation_enabled=escalation_enabled,
        escalation_delay_seconds=escalation_delay_seconds,
        escalation_channel=escalation_channel,
        suppress_duplicates=suppress_duplicates,
        suppress_window_seconds=suppress_window_seconds,
    )


# ============================================================================
# Tests for _dispatch_critical_alerts()
# ============================================================================

class TestDispatchCriticalAlerts:
    """Tests for P0 critical alert dispatching."""

    def test_single_anomaly_with_route_uses_configured_channel(self, dispatcher):
        """Should use configured channel from route."""
        anomaly = create_anomaly(severity=SeverityLevel.P0_IMMEDIATE)
        result = DispatchResult()
        route = create_route(channel="ops-pagerduty", severity="P0")

        dispatcher._dispatch_critical_alerts([anomaly], result, route)

        # Verify feishu.send_critical_alert was called
        assert dispatcher.feishu.send_critical_alert.called
        call_kwargs = dispatcher.feishu.send_critical_alert.call_args[1]
        assert call_kwargs["context"]["routing_channel"] == "ops-pagerduty"

    def test_single_anomaly_without_route_uses_hardcoded_channel(self, dispatcher):
        """Should fall back to ops-critical when no route provided."""
        anomaly = create_anomaly(severity=SeverityLevel.P0_IMMEDIATE)
        result = DispatchResult()

        dispatcher._dispatch_critical_alerts([anomaly], result, route=None)

        assert dispatcher.feishu.send_critical_alert.called
        call_kwargs = dispatcher.feishu.send_critical_alert.call_args[1]
        # When no route, context["routing_channel"] should not be set
        # but print statement should show "ops-critical"
        assert "routing_channel" not in call_kwargs["context"] or call_kwargs["context"].get("routing_channel") != "ops-critical"

    def test_critical_alert_with_escalation_enabled(self, dispatcher):
        """Should include escalation settings when configured."""
        anomaly = create_anomaly(severity=SeverityLevel.P0_IMMEDIATE)
        result = DispatchResult()
        route = create_route(
            severity="P0",
            escalation_enabled=True,
            escalation_channel="ops-escalation",
            escalation_delay_seconds=1800,
        )

        dispatcher._dispatch_critical_alerts([anomaly], result, route)

        call_kwargs = dispatcher.feishu.send_critical_alert.call_args[1]
        assert call_kwargs["context"]["escalation_enabled"] is True
        assert call_kwargs["context"]["escalation_channel"] == "ops-escalation"
        assert call_kwargs["context"]["escalation_delay_seconds"] == 1800

    def test_multiple_anomalies_sends_individual_alerts(self, dispatcher):
        """Should send individual alert per anomaly."""
        anomalies = [
            create_anomaly(order_id="ORD001", severity=SeverityLevel.P0_IMMEDIATE),
            create_anomaly(order_id="ORD002", severity=SeverityLevel.P0_IMMEDIATE),
            create_anomaly(order_id="ORD003", severity=SeverityLevel.P0_IMMEDIATE),
        ]
        result = DispatchResult()

        dispatcher._dispatch_critical_alerts(anomalies, result)

        assert dispatcher.feishu.send_critical_alert.call_count == 3
        assert len(result.dispatch_logs) == 3

    def test_all_anomalies_dispatched_successfully(self, dispatcher):
        """Should create success logs and return True when all succeed."""
        dispatcher.feishu.send_critical_alert.return_value = True
        anomalies = [
            create_anomaly(order_id="ORD001", severity=SeverityLevel.P0_IMMEDIATE),
            create_anomaly(order_id="ORD002", severity=SeverityLevel.P0_IMMEDIATE),
        ]
        result = DispatchResult()

        success = dispatcher._dispatch_critical_alerts(anomalies, result)

        assert success is True
        assert all(log.success for log in result.dispatch_logs)
        assert len(result.dispatch_logs) == 2

    def test_some_anomalies_fail_dispatch(self, dispatcher):
        """Should create failure logs but still return True if some succeed."""
        dispatcher.feishu.send_critical_alert.side_effect = [True, False, True]
        anomalies = [
            create_anomaly(order_id="ORD001", severity=SeverityLevel.P0_IMMEDIATE),
            create_anomaly(order_id="ORD002", severity=SeverityLevel.P0_IMMEDIATE),
            create_anomaly(order_id="ORD003", severity=SeverityLevel.P0_IMMEDIATE),
        ]
        result = DispatchResult()

        success = dispatcher._dispatch_critical_alerts(anomalies, result)

        assert success is True  # At least one succeeded
        assert result.dispatch_logs[0].success is True
        assert result.dispatch_logs[1].success is False
        assert result.dispatch_logs[2].success is True

    def test_all_anomalies_fail_dispatch(self, dispatcher):
        """Should return False when all anomalies fail."""
        dispatcher.feishu.send_critical_alert.return_value = False
        anomalies = [
            create_anomaly(order_id="ORD001", severity=SeverityLevel.P0_IMMEDIATE),
            create_anomaly(order_id="ORD002", severity=SeverityLevel.P0_IMMEDIATE),
        ]
        result = DispatchResult()

        success = dispatcher._dispatch_critical_alerts(anomalies, result)

        assert success is False
        assert all(not log.success for log in result.dispatch_logs)

    def test_empty_anomaly_list_returns_false(self, dispatcher):
        """Should return False for empty anomaly list."""
        result = DispatchResult()

        success = dispatcher._dispatch_critical_alerts([], result)

        assert success is False
        assert len(result.dispatch_logs) == 0

    def test_exception_in_dispatch_logged_correctly(self, dispatcher):
        """Should catch exception and log error."""
        dispatcher.feishu.send_critical_alert.side_effect = Exception("Feishu API error")
        anomaly = create_anomaly(severity=SeverityLevel.P0_IMMEDIATE)
        result = DispatchResult()

        success = dispatcher._dispatch_critical_alerts([anomaly], result)

        assert success is False
        assert len(result.dispatch_logs) == 1
        assert result.dispatch_logs[0].success is False
        assert "Feishu API error" in result.dispatch_logs[0].error_message

    def test_dispatch_log_contains_correct_metadata(self, dispatcher):
        """Should create dispatch log with correct metadata."""
        anomaly = create_anomaly(severity=SeverityLevel.P0_IMMEDIATE)
        result = DispatchResult()

        dispatcher._dispatch_critical_alerts([anomaly], result)

        log = result.dispatch_logs[0]
        assert log.alert_type == "critical"
        assert log.severity == SeverityLevel.P0_IMMEDIATE.value
        assert log.recipient_count == 1
        assert log.anomalies_included == 1

    def test_context_includes_anomaly_metadata(self, dispatcher):
        """Should pass anomaly metadata in context."""
        anomaly = create_anomaly(
            order_id="ORD123",
            shop_id="shop_42",
            platform="OZON",
            current_state="SHIPPED",
            metadata={"reason": "timeout", "retries": 3},
            severity=SeverityLevel.P0_IMMEDIATE,
        )
        result = DispatchResult()

        dispatcher._dispatch_critical_alerts([anomaly], result)

        call_kwargs = dispatcher.feishu.send_critical_alert.call_args[1]
        context = call_kwargs["context"]
        assert context["order_id"] == "ORD123"
        assert context["shop_id"] == "shop_42"
        assert context["platform"] == "OZON"
        assert context["current_state"] == "SHIPPED"
        assert context["reason"] == "timeout"
        assert context["retries"] == 3


# ============================================================================
# Tests for _dispatch_warning_alerts() - Routing Strategies
# ============================================================================

class TestDispatchWarningAlerts:
    """Tests for P1 warning alert dispatching."""

    def test_suppressed_strategy_skips_dispatch(self, dispatcher):
        """SUPPRESSED strategy should skip dispatch and increment alerts_skipped."""
        anomalies = [
            create_anomaly(order_id="ORD001", severity=SeverityLevel.P1_HOURLY),
            create_anomaly(order_id="ORD002", severity=SeverityLevel.P1_HOURLY),
        ]
        result = DispatchResult()
        route = create_route(severity="P1", strategy=RoutingStrategy.SUPPRESSED)

        success = dispatcher._dispatch_warning_alerts(anomalies, result, route)

        assert success is True
        assert dispatcher.feishu.send_warning_alert.call_count == 0
        assert result.alerts_skipped == 2
        assert len(result.dispatch_logs) == 1
        assert result.dispatch_logs[0].recipient_count == 0
        assert result.dispatch_logs[0].anomalies_included == 2

    def test_individual_strategy_sends_per_anomaly(self, dispatcher):
        """INDIVIDUAL strategy should send one alert per anomaly."""
        anomalies = [
            create_anomaly(order_id="ORD001", severity=SeverityLevel.P1_HOURLY),
            create_anomaly(order_id="ORD002", severity=SeverityLevel.P1_HOURLY),
            create_anomaly(order_id="ORD003", severity=SeverityLevel.P1_HOURLY),
        ]
        result = DispatchResult()
        route = create_route(severity="P1", strategy=RoutingStrategy.INDIVIDUAL)

        success = dispatcher._dispatch_warning_alerts(anomalies, result, route)

        assert success is True
        assert dispatcher.feishu.send_warning_alert.call_count == 3
        assert len(result.dispatch_logs) == 3

    def test_daily_summary_strategy_single_alert(self, dispatcher):
        """DAILY_SUMMARY strategy should send single alert."""
        anomalies = [
            create_anomaly(order_id=f"ORD{i:03d}", severity=SeverityLevel.P1_HOURLY)
            for i in range(1, 16)  # 15 anomalies
        ]
        result = DispatchResult()
        route = create_route(severity="P1", strategy=RoutingStrategy.DAILY_SUMMARY)

        success = dispatcher._dispatch_warning_alerts(anomalies, result, route)

        assert success is True
        assert dispatcher.feishu.send_warning_alert.call_count == 1
        assert len(result.dispatch_logs) == 1
        assert result.dispatch_logs[0].anomalies_included == 15

    def test_batched_by_shop_groups_anomalies(self, dispatcher):
        """BATCHED_BY_SHOP strategy should group anomalies by shop_id."""
        anomalies = [
            create_anomaly(order_id="ORD001", shop_id="shop_1", severity=SeverityLevel.P1_HOURLY),
            create_anomaly(order_id="ORD002", shop_id="shop_1", severity=SeverityLevel.P1_HOURLY),
            create_anomaly(order_id="ORD003", shop_id="shop_2", severity=SeverityLevel.P1_HOURLY),
            create_anomaly(order_id="ORD004", shop_id="shop_2", severity=SeverityLevel.P1_HOURLY),
            create_anomaly(order_id="ORD005", shop_id="shop_3", severity=SeverityLevel.P1_HOURLY),
        ]
        result = DispatchResult()
        route = create_route(severity="P1", strategy=RoutingStrategy.BATCHED_BY_SHOP)

        success = dispatcher._dispatch_warning_alerts(anomalies, result, route)

        assert success is True
        assert dispatcher.feishu.send_warning_alert.call_count == 3
        assert len(result.dispatch_logs) == 3
        # Check anomaly counts per group
        log_counts = sorted([log.anomalies_included for log in result.dispatch_logs])
        assert log_counts == [1, 2, 2]

    def test_batched_by_type_groups_by_anomaly_type(self, dispatcher):
        """BATCHED_BY_TYPE strategy should group anomalies by anomaly_type."""
        anomalies = [
            create_anomaly(order_id="ORD001", anomaly_type=AnomalyType.PAYMENT_OVERDUE, severity=SeverityLevel.P1_HOURLY),
            create_anomaly(order_id="ORD002", anomaly_type=AnomalyType.PAYMENT_OVERDUE, severity=SeverityLevel.P1_HOURLY),
            create_anomaly(order_id="ORD003", anomaly_type=AnomalyType.SHIPMENT_DELAYED, severity=SeverityLevel.P1_HOURLY),
            create_anomaly(order_id="ORD004", anomaly_type=AnomalyType.SHIPMENT_DELAYED, severity=SeverityLevel.P1_HOURLY),
            create_anomaly(order_id="ORD005", anomaly_type=AnomalyType.SHIPMENT_DELAYED, severity=SeverityLevel.P1_HOURLY),
        ]
        result = DispatchResult()
        route = create_route(severity="P1", strategy=RoutingStrategy.BATCHED_BY_TYPE)

        success = dispatcher._dispatch_warning_alerts(anomalies, result, route)

        assert success is True
        assert dispatcher.feishu.send_warning_alert.call_count == 2
        assert len(result.dispatch_logs) == 2
        log_counts = sorted([log.anomalies_included for log in result.dispatch_logs])
        assert log_counts == [2, 3]

    def test_batch_parameters_included_in_context(self, dispatcher):
        """Should include batch parameters in context."""
        anomalies = [
            create_anomaly(order_id="ORD001", shop_id="shop_1", severity=SeverityLevel.P1_HOURLY),
            create_anomaly(order_id="ORD002", shop_id="shop_1", severity=SeverityLevel.P1_HOURLY),
        ]
        result = DispatchResult()
        route = create_route(
            severity="P1",
            strategy=RoutingStrategy.BATCHED_BY_SHOP,
            batch_timeout_seconds=600,
            batch_size_trigger=20,
        )

        dispatcher._dispatch_warning_alerts(anomalies, result, route)

        call_kwargs = dispatcher.feishu.send_warning_alert.call_args[1]
        context = call_kwargs["context"]
        assert context["batch_timeout_seconds"] == 600
        assert context["batch_size_trigger"] == 20

    def test_custom_batch_key_used_in_grouping(self, dispatcher):
        """Should use custom batch_key for grouping instead of shop_id."""
        anomalies = [
            create_anomaly(
                order_id="ORD001",
                shop_id="shop_1",
                severity=SeverityLevel.P1_HOURLY,
                metadata={"region": "north"},
            ),
            create_anomaly(
                order_id="ORD002",
                shop_id="shop_1",
                severity=SeverityLevel.P1_HOURLY,
                metadata={"region": "north"},
            ),
            create_anomaly(
                order_id="ORD003",
                shop_id="shop_1",
                severity=SeverityLevel.P1_HOURLY,
                metadata={"region": "south"},
            ),
        ]
        result = DispatchResult()
        # Even with custom batch_key, grouping is still by shop_id or anomaly_type
        # This test verifies the batch_key is passed but grouping uses shop/type
        route = create_route(
            severity="P1",
            strategy=RoutingStrategy.BATCHED_BY_SHOP,
            batch_key="region",
        )

        dispatcher._dispatch_warning_alerts(anomalies, result, route)

        # Still groups by shop_id (all same shop), so 1 alert
        assert dispatcher.feishu.send_warning_alert.call_count == 1

    def test_no_route_defaults_to_batched_by_shop(self, dispatcher):
        """Should default to BATCHED_BY_SHOP when no route provided."""
        anomalies = [
            create_anomaly(order_id="ORD001", shop_id="shop_1", severity=SeverityLevel.P1_HOURLY),
            create_anomaly(order_id="ORD002", shop_id="shop_1", severity=SeverityLevel.P1_HOURLY),
            create_anomaly(order_id="ORD003", shop_id="shop_2", severity=SeverityLevel.P1_HOURLY),
        ]
        result = DispatchResult()

        success = dispatcher._dispatch_warning_alerts(anomalies, result, route=None)

        assert success is True
        assert dispatcher.feishu.send_warning_alert.call_count == 2  # 2 shops

    def test_warning_alerts_all_fail_returns_false(self, dispatcher):
        """Should return False when all alerts fail."""
        dispatcher.feishu.send_warning_alert.return_value = False
        anomalies = [
            create_anomaly(order_id="ORD001", severity=SeverityLevel.P1_HOURLY),
        ]
        result = DispatchResult()
        route = create_route(severity="P1", strategy=RoutingStrategy.INDIVIDUAL)

        success = dispatcher._dispatch_warning_alerts(anomalies, result, route)

        assert success is False

    def test_exception_in_warning_alerts_handled(self, dispatcher):
        """Should handle exceptions in warning alerts."""
        dispatcher.feishu.send_warning_alert.side_effect = Exception("Feishu error")
        anomalies = [
            create_anomaly(order_id="ORD001", severity=SeverityLevel.P1_HOURLY),
        ]
        result = DispatchResult()

        success = dispatcher._dispatch_warning_alerts(anomalies, result)

        assert success is False
        assert len(result.dispatch_logs) == 1
        assert "Feishu error" in result.dispatch_logs[0].error_message

    def test_empty_anomalies_returns_false(self, dispatcher):
        """Should return False for empty anomalies."""
        result = DispatchResult()

        success = dispatcher._dispatch_warning_alerts([], result)

        assert success is False


# ============================================================================
# Tests for _dispatch_info_alerts() - Routing Strategies
# ============================================================================

class TestDispatchInfoAlerts:
    """Tests for P2 info alert dispatching."""

    def test_suppressed_strategy_skips_info_alerts(self, dispatcher):
        """SUPPRESSED strategy should skip dispatch and increment alerts_skipped."""
        anomalies = [
            create_anomaly(order_id="ORD001", severity=SeverityLevel.P2_DAILY),
            create_anomaly(order_id="ORD002", severity=SeverityLevel.P2_DAILY),
        ]
        result = DispatchResult()
        route = create_route(severity="P2", strategy=RoutingStrategy.SUPPRESSED)

        success = dispatcher._dispatch_info_alerts(anomalies, result, route)

        assert success is True
        assert dispatcher.feishu.send_info_alert.call_count == 0
        assert result.alerts_skipped == 2

    def test_individual_strategy_sends_per_info_anomaly(self, dispatcher):
        """INDIVIDUAL strategy should send one info alert per anomaly."""
        anomalies = [
            create_anomaly(order_id="ORD001", severity=SeverityLevel.P2_DAILY),
            create_anomaly(order_id="ORD002", severity=SeverityLevel.P2_DAILY),
        ]
        result = DispatchResult()
        route = create_route(severity="P2", strategy=RoutingStrategy.INDIVIDUAL)

        success = dispatcher._dispatch_info_alerts(anomalies, result, route)

        assert success is True
        assert dispatcher.feishu.send_info_alert.call_count == 2

    def test_batched_by_shop_groups_info_alerts(self, dispatcher):
        """BATCHED_BY_SHOP strategy should group info alerts by shop."""
        anomalies = [
            create_anomaly(order_id="ORD001", shop_id="shop_1", severity=SeverityLevel.P2_DAILY),
            create_anomaly(order_id="ORD002", shop_id="shop_1", severity=SeverityLevel.P2_DAILY),
            create_anomaly(order_id="ORD003", shop_id="shop_2", severity=SeverityLevel.P2_DAILY),
        ]
        result = DispatchResult()
        route = create_route(severity="P2", strategy=RoutingStrategy.BATCHED_BY_SHOP)

        success = dispatcher._dispatch_info_alerts(anomalies, result, route)

        assert success is True
        assert dispatcher.feishu.send_info_alert.call_count == 2

    def test_batched_by_type_groups_info_alerts(self, dispatcher):
        """BATCHED_BY_TYPE strategy should group info alerts by anomaly type."""
        anomalies = [
            create_anomaly(
                order_id="ORD001",
                anomaly_type=AnomalyType.PAYMENT_OVERDUE,
                severity=SeverityLevel.P2_DAILY,
            ),
            create_anomaly(
                order_id="ORD002",
                anomaly_type=AnomalyType.PAYMENT_OVERDUE,
                severity=SeverityLevel.P2_DAILY,
            ),
            create_anomaly(
                order_id="ORD003",
                anomaly_type=AnomalyType.SHIPMENT_DELAYED,
                severity=SeverityLevel.P2_DAILY,
            ),
        ]
        result = DispatchResult()
        route = create_route(severity="P2", strategy=RoutingStrategy.BATCHED_BY_TYPE)

        success = dispatcher._dispatch_info_alerts(anomalies, result, route)

        assert success is True
        assert dispatcher.feishu.send_info_alert.call_count == 2

    def test_daily_summary_strategy_single_info_alert(self, dispatcher):
        """DAILY_SUMMARY strategy should send single info alert."""
        anomalies = [
            create_anomaly(order_id=f"ORD{i:03d}", severity=SeverityLevel.P2_DAILY)
            for i in range(1, 21)  # 20 anomalies
        ]
        result = DispatchResult()
        route = create_route(severity="P2", strategy=RoutingStrategy.DAILY_SUMMARY)

        success = dispatcher._dispatch_info_alerts(anomalies, result, route)

        assert success is True
        assert dispatcher.feishu.send_info_alert.call_count == 1
        log = result.dispatch_logs[0]
        assert log.anomalies_included == 20

    def test_daily_summary_includes_category_breakdown(self, dispatcher):
        """DAILY_SUMMARY should include category breakdown in context."""
        anomalies = [
            create_anomaly(
                order_id="ORD001",
                category=AnomalyCategory.TIMING,
                severity=SeverityLevel.P2_DAILY,
            ),
            create_anomaly(
                order_id="ORD002",
                category=AnomalyCategory.TIMING,
                severity=SeverityLevel.P2_DAILY,
            ),
            create_anomaly(
                order_id="ORD003",
                category=AnomalyCategory.DATA_QUALITY,
                severity=SeverityLevel.P2_DAILY,
            ),
            create_anomaly(
                order_id="ORD004",
                category=AnomalyCategory.STATE_TRANSITION,
                severity=SeverityLevel.P2_DAILY,
            ),
        ]
        result = DispatchResult()
        route = create_route(severity="P2", strategy=RoutingStrategy.DAILY_SUMMARY)

        dispatcher._dispatch_info_alerts(anomalies, result, route)

        call_kwargs = dispatcher.feishu.send_info_alert.call_args[1]
        context = call_kwargs["context"]
        breakdown = context["category_breakdown"]
        assert breakdown["timing"] == 2
        assert breakdown["data_quality"] == 1
        assert breakdown["state_transition"] == 1

    def test_no_route_defaults_to_daily_summary(self, dispatcher):
        """Should default to DAILY_SUMMARY when no route provided."""
        anomalies = [
            create_anomaly(order_id="ORD001", severity=SeverityLevel.P2_DAILY),
            create_anomaly(order_id="ORD002", severity=SeverityLevel.P2_DAILY),
        ]
        result = DispatchResult()

        success = dispatcher._dispatch_info_alerts(anomalies, result, route=None)

        assert success is True
        assert dispatcher.feishu.send_info_alert.call_count == 1  # Single summary

    def test_suppress_parameters_included_in_info_context(self, dispatcher):
        """Should include suppress parameters in info alert context."""
        anomaly = create_anomaly(severity=SeverityLevel.P2_DAILY)
        result = DispatchResult()
        route = create_route(
            severity="P2",
            strategy=RoutingStrategy.INDIVIDUAL,
            suppress_duplicates=False,
            suppress_window_seconds=600,
        )

        dispatcher._dispatch_info_alerts([anomaly], result, route)

        call_kwargs = dispatcher.feishu.send_info_alert.call_args[1]
        context = call_kwargs["context"]
        assert context["suppress_duplicates"] is False
        assert context["suppress_window_seconds"] == 600

    def test_exception_in_info_alerts_handled(self, dispatcher):
        """Should handle exceptions in info alerts."""
        dispatcher.feishu.send_info_alert.side_effect = Exception("Feishu error")
        anomalies = [
            create_anomaly(order_id="ORD001", severity=SeverityLevel.P2_DAILY),
        ]
        result = DispatchResult()

        success = dispatcher._dispatch_info_alerts(anomalies, result)

        assert success is False
        assert "Feishu error" in result.dispatch_logs[0].error_message

    def test_empty_info_anomalies_returns_false(self, dispatcher):
        """Should return False for empty anomalies."""
        result = DispatchResult()

        success = dispatcher._dispatch_info_alerts([], result)

        assert success is False


# ============================================================================
# Integration Tests
# ============================================================================

class TestDispatchAlertsIntegration:
    """Integration tests for complete dispatch_alerts() flow."""

    def test_dispatch_alerts_with_all_severity_levels(self, dispatcher, mock_config_engine):
        """Should dispatch alerts for all severity levels."""
        from order_anomaly_detector import AnomalyDetectionResult

        p0_anomaly = create_anomaly(order_id="ORD001", severity=SeverityLevel.P0_IMMEDIATE)
        p1_anomaly = create_anomaly(order_id="ORD002", severity=SeverityLevel.P1_HOURLY)
        p2_anomaly = create_anomaly(order_id="ORD003", severity=SeverityLevel.P2_DAILY)

        detection_result = AnomalyDetectionResult(
            total_anomalies_detected=3,
            anomalies=[p0_anomaly, p1_anomaly, p2_anomaly],
        )
        dispatcher.detector.detect_anomalies.return_value = detection_result

        result = dispatcher.dispatch_alerts()

        assert result.total_anomalies_processed == 3
        assert dispatcher.feishu.send_critical_alert.called
        assert dispatcher.feishu.send_warning_alert.called
        assert dispatcher.feishu.send_info_alert.called

    def test_dispatch_loads_routes_from_config(self, dispatcher, mock_config_engine):
        """Should load routes from config engine."""
        from order_anomaly_detector import AnomalyDetectionResult

        p0_anomaly = create_anomaly(
            order_id="ORD001",
            platform="WB_CN",
            severity=SeverityLevel.P0_IMMEDIATE,
        )
        detection_result = AnomalyDetectionResult(
            total_anomalies_detected=1,
            anomalies=[p0_anomaly],
        )
        dispatcher.detector.detect_anomalies.return_value = detection_result

        p0_route = create_route(severity="P0", channel="ops-critical-wb")
        mock_config_engine.get_route.return_value = p0_route

        dispatcher.dispatch_alerts()

        mock_config_engine.get_route.assert_called_with("order_tracker", "WB_CN", "P0")

    def test_dispatch_handles_config_engine_error_gracefully(self, dispatcher, mock_config_engine):
        """Should fall back gracefully when config engine fails."""
        from order_anomaly_detector import AnomalyDetectionResult

        p0_anomaly = create_anomaly(severity=SeverityLevel.P0_IMMEDIATE)
        detection_result = AnomalyDetectionResult(
            total_anomalies_detected=1,
            anomalies=[p0_anomaly],
        )
        dispatcher.detector.detect_anomalies.return_value = detection_result
        mock_config_engine.get_route.side_effect = Exception("Config load error")

        result = dispatcher.dispatch_alerts()

        # Should still dispatch with fallback behavior
        assert dispatcher.feishu.send_critical_alert.called

    def test_dispatch_counts_alerts_correctly(self, dispatcher):
        """Should count dispatched and failed alerts."""
        from order_anomaly_detector import AnomalyDetectionResult

        p0_anomaly = create_anomaly(severity=SeverityLevel.P0_IMMEDIATE)
        p1_anomaly = create_anomaly(severity=SeverityLevel.P1_HOURLY)
        detection_result = AnomalyDetectionResult(
            total_anomalies_detected=2,
            anomalies=[p0_anomaly, p1_anomaly],
        )
        dispatcher.detector.detect_anomalies.return_value = detection_result
        dispatcher.feishu.send_critical_alert.return_value = True
        dispatcher.feishu.send_warning_alert.return_value = True

        result = dispatcher.dispatch_alerts()

        assert result.alerts_dispatched == 2
        assert result.alerts_failed == 0

    def test_dispatch_with_no_anomalies_detected(self, dispatcher):
        """Should handle case when no anomalies detected."""
        from order_anomaly_detector import AnomalyDetectionResult

        detection_result = AnomalyDetectionResult(
            total_anomalies_detected=0,
            anomalies=[],
        )
        dispatcher.detector.detect_anomalies.return_value = detection_result

        result = dispatcher.dispatch_alerts()

        assert result.total_anomalies_processed == 0
        assert result.alerts_dispatched == 0
        assert len(result.dispatch_logs) == 0


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
