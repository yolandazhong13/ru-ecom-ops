#!/usr/bin/env python3
"""Custom alert configuration engine for operator-driven alert routing.

Allows operators to define custom severity thresholds and routing rules
without code changes. Configurations persist to alert_config.json.

Maintains non-intrusive layering: Phase 5 adds capabilities to Phase 2-4
without modifying core logic. Rollback-safe via JSON persistence.
"""
from dataclasses import dataclass, field, asdict
from enum import Enum
from pathlib import Path
from typing import Dict, List, Optional, Any
import json
from datetime import datetime, UTC


class RoutingStrategy(Enum):
    """Alert routing strategy."""
    INDIVIDUAL = "individual"  # Send per-anomaly alert
    BATCHED_BY_SHOP = "batched_by_shop"  # Batch anomalies by shop
    BATCHED_BY_TYPE = "batched_by_type"  # Batch anomalies by type
    DAILY_SUMMARY = "daily_summary"  # Single daily summary
    SUPPRESSED = "suppressed"  # Suppress alerts


class AnomalyCategory(Enum):
    """Anomaly categories for classification."""
    TIMING = "timing"  # payment_overdue, shipment_delayed, delivery_delayed
    STATE_TRANSITION = "state_transition"  # Unexpected state changes
    DATA_QUALITY = "data_quality"  # Missing fields, invalid data


@dataclass
class AlertThreshold:
    """Defines when an anomaly becomes an alert.

    Thresholds are module-specific and can be overridden per platform.
    Default thresholds map to P0/P1/P2 classification.
    """
    module: str  # e.g., "inventory_update", "order_tracker"
    platform: str  # e.g., "WB_CN", "OZON"

    # Severity thresholds (custom values override defaults)
    p0_threshold: Optional[float] = None  # Custom P0 threshold (% error rate, latency ms, etc.)
    p1_threshold: Optional[float] = None  # Custom P1 threshold
    p2_threshold: Optional[float] = None  # Custom P2 threshold

    # Category-specific thresholds
    timing_p0_minutes: int = 60  # payment_overdue > 60 min → P0
    timing_p1_minutes: int = 24 * 60  # payment_overdue > 24hr → P1

    state_transition_p0: bool = True  # Unexpected cancellation → P0
    data_quality_p1: bool = True  # Missing order ID → P1

    # Alerting window (suppress duplicate alerts within window)
    alert_window_seconds: int = 300  # 5 min default

    # Custom fields for future extensibility
    custom_params: Dict[str, Any] = field(default_factory=dict)

    created_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    updated_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        return asdict(self)


@dataclass
class AlertRoute:
    """Defines routing rule for alerts.

    Operators can customize how alerts are grouped, batched, and sent.
    Example: "Send all order_tracker@OZON P0 alerts individually to ops-critical channel"
    """
    module: str  # e.g., "order_tracker"
    platform: str  # e.g., "OZON"
    severity: str  # "P0", "P1", "P2"

    # Routing strategy for this severity
    strategy: RoutingStrategy = RoutingStrategy.INDIVIDUAL

    # Channel/recipient for this route
    channel: str = "default"  # "ops-critical", "ops-warnings", "analytics", etc.

    # Grouping parameters when using BATCHED_* strategies
    batch_key: Optional[str] = None  # "shop_id", "anomaly_type", etc.
    batch_timeout_seconds: int = 300  # Flush batch after 5 min
    batch_size_trigger: int = 10  # Flush batch after 10 anomalies

    # Escalation configuration
    escalation_enabled: bool = False
    escalation_delay_seconds: int = 3600  # Escalate after 1 hour if unresolved
    escalation_channel: Optional[str] = None  # e.g., "ops-escalation"

    # Suppression/grouping
    suppress_duplicates: bool = True
    suppress_window_seconds: int = 300  # 5 min window for deduplication

    created_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    updated_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        d = asdict(self)
        d['strategy'] = self.strategy.value
        return d


@dataclass
class EscalationPolicy:
    """Defines escalation rules when alerts remain unresolved.

    Example: If P0 alert not resolved in 1 hour, page on-call engineer.
    """
    name: str  # "critical_alert_escalation", "daily_summary_review", etc.

    # Trigger conditions
    severity: str  # "P0", "P1", "P2"
    unresolved_threshold_minutes: int  # Minutes before escalation

    # Escalation actions
    escalate_to: List[str] = field(default_factory=list)  # ["pagerduty", "slack_cto"]
    escalation_message: str = ""  # Custom escalation message template

    # Escalation frequency (prevent spam)
    max_escalations_per_incident: int = 3  # Escalate max 3 times
    escalation_interval_minutes: int = 30  # Escalate every 30 min

    # Conditions to disable escalation
    business_hours_only: bool = False  # Only escalate during business hours
    weekend_disable: bool = False  # Don't escalate on weekends

    created_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    updated_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        return asdict(self)


@dataclass
class AlertConfiguration:
    """Complete alert configuration for a deployment.

    Contains thresholds, routes, and escalation policies.
    Persisted to alert_config.json.
    """
    environment: str  # "dev", "staging", "prod"
    version: str = "1.0.0"

    # Configuration components
    thresholds: List[AlertThreshold] = field(default_factory=list)
    routes: List[AlertRoute] = field(default_factory=list)
    escalation_policies: List[EscalationPolicy] = field(default_factory=list)

    # Metadata
    created_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    updated_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    updated_by: str = "system"

    # Version history for audit trail
    version_history: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        return {
            "environment": self.environment,
            "version": self.version,
            "thresholds": [t.to_dict() for t in self.thresholds],
            "routes": [r.to_dict() for r in self.routes],
            "escalation_policies": [e.to_dict() for e in self.escalation_policies],
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "updated_by": self.updated_by,
            "version_history": self.version_history,
        }


class AlertConfigEngine:
    """Engine for loading, validating, and querying alert configurations.

    Provides operator-friendly methods for managing alert routing without code changes.
    Non-intrusive: Phase 5 component that sits atop Phase 2-4 without modifications.

    Phase 5.2: Supports environment-scoped configurations (dev, staging, prod).
    Each environment has its own alert_config.{environment}.json file.
    """

    VALID_ENVIRONMENTS = {"dev", "staging", "prod"}
    DEFAULT_ENVIRONMENT = "dev"

    def __init__(self, config_path: Optional[Path] = None, environment: Optional[str] = None):
        """Initialize alert config engine.

        Args:
            config_path: Path to alert_config.json. Defaults to outputs/alert_config.{environment}.json
            environment: Environment name (dev, staging, prod). Defaults to 'dev'.
                       If not specified and config_path is None, uses DEFAULT_ENVIRONMENT.
        """
        self.environment = environment or self.DEFAULT_ENVIRONMENT

        # Validate environment
        if self.environment not in self.VALID_ENVIRONMENTS:
            raise ValueError(f"Invalid environment: {self.environment}. "
                           f"Must be one of: {', '.join(sorted(self.VALID_ENVIRONMENTS))}")

        # Set config path: either explicitly provided or environment-scoped default
        if config_path:
            self.config_path = config_path
        else:
            outputs_dir = Path(__file__).parent.parent / "outputs"
            self.config_path = outputs_dir / f"alert_config.{self.environment}.json"

        self.config: Optional[AlertConfiguration] = None
        self._load_or_create()

    def _load_or_create(self) -> None:
        """Load config from file or create default."""
        if self.config_path.exists():
            self.load_config()
        else:
            self._create_default_config()

    def _create_default_config(self) -> None:
        """Create default alert configuration matching Phase 2-4 behavior.

        Default routes:
        - P0 (Critical): Individual alerts sent immediately
        - P1 (Warning): Batched by shop, hourly
        - P2 (Info): Daily summary

        Environment-specific: Configuration created for the initialized environment.
        """
        self.config = AlertConfiguration(environment=self.environment)

        # Default thresholds for order_tracker
        self.config.thresholds.append(AlertThreshold(
            module="order_tracker",
            platform="WB_CN",
            timing_p0_minutes=60,
            timing_p1_minutes=24*60,
        ))
        self.config.thresholds.append(AlertThreshold(
            module="order_tracker",
            platform="OZON",
            timing_p0_minutes=60,
            timing_p1_minutes=24*60,
        ))

        # Default routes matching current behavior
        self.config.routes.append(AlertRoute(
            module="order_tracker",
            platform="WB_CN",
            severity="P0",
            strategy=RoutingStrategy.INDIVIDUAL,
            channel="ops-critical",
        ))
        self.config.routes.append(AlertRoute(
            module="order_tracker",
            platform="WB_CN",
            severity="P1",
            strategy=RoutingStrategy.BATCHED_BY_SHOP,
            channel="ops-warnings",
            batch_key="shop_id",
        ))
        self.config.routes.append(AlertRoute(
            module="order_tracker",
            platform="WB_CN",
            severity="P2",
            strategy=RoutingStrategy.DAILY_SUMMARY,
            channel="analytics",
        ))

        # Repeat for OZON
        self.config.routes.append(AlertRoute(
            module="order_tracker",
            platform="OZON",
            severity="P0",
            strategy=RoutingStrategy.INDIVIDUAL,
            channel="ops-critical",
        ))
        self.config.routes.append(AlertRoute(
            module="order_tracker",
            platform="OZON",
            severity="P1",
            strategy=RoutingStrategy.BATCHED_BY_SHOP,
            channel="ops-warnings",
            batch_key="shop_id",
        ))
        self.config.routes.append(AlertRoute(
            module="order_tracker",
            platform="OZON",
            severity="P2",
            strategy=RoutingStrategy.DAILY_SUMMARY,
            channel="analytics",
        ))

        self.save_config()

    def load_config(self) -> AlertConfiguration:
        """Load alert configuration from file.

        Returns:
            Loaded AlertConfiguration
        """
        with open(self.config_path, 'r') as f:
            data = json.load(f)

        # Reconstruct from dict
        config = AlertConfiguration(
            environment=data.get("environment", "dev"),
            version=data.get("version", "1.0.0"),
            created_at=data.get("created_at"),
            updated_at=data.get("updated_at"),
            updated_by=data.get("updated_by", "system"),
        )

        # Load thresholds
        for t in data.get("thresholds", []):
            config.thresholds.append(AlertThreshold(**t))

        # Load routes
        for r in data.get("routes", []):
            r_copy = r.copy()
            r_copy['strategy'] = RoutingStrategy(r['strategy'])
            config.routes.append(AlertRoute(**r_copy))

        # Load escalation policies
        for e in data.get("escalation_policies", []):
            config.escalation_policies.append(EscalationPolicy(**e))

        config.version_history = data.get("version_history", [])

        self.config = config
        return config

    def save_config(self) -> Path:
        """Save alert configuration to file.

        Returns:
            Path to saved config file
        """
        if not self.config:
            raise ValueError("No configuration to save")

        self.config_path.parent.mkdir(parents=True, exist_ok=True)

        with open(self.config_path, 'w') as f:
            json.dump(self.config.to_dict(), f, indent=2, ensure_ascii=False)

        return self.config_path

    def get_route(self, module: str, platform: str, severity: str) -> Optional[AlertRoute]:
        """Get routing rule for a module/platform/severity combination.

        Args:
            module: Module name (e.g., "order_tracker")
            platform: Platform name (e.g., "WB_CN")
            severity: Severity level ("P0", "P1", "P2")

        Returns:
            AlertRoute or None if not found
        """
        if not self.config:
            raise ValueError("No configuration loaded")

        for route in self.config.routes:
            if route.module == module and route.platform == platform and route.severity == severity:
                return route

        return None

    def get_threshold(self, module: str, platform: str) -> Optional[AlertThreshold]:
        """Get alert threshold for a module/platform combination.

        Args:
            module: Module name
            platform: Platform name

        Returns:
            AlertThreshold or None if not found
        """
        if not self.config:
            raise ValueError("No configuration loaded")

        for threshold in self.config.thresholds:
            if threshold.module == module and threshold.platform == platform:
                return threshold

        return None

    def get_routes_by_severity(self, severity: str) -> List[AlertRoute]:
        """Get all routes for a specific severity level.

        Args:
            severity: Severity level ("P0", "P1", "P2")

        Returns:
            List of AlertRoute objects
        """
        if not self.config:
            raise ValueError("No configuration loaded")

        return [r for r in self.config.routes if r.severity == severity]

    def set_route(self, route: AlertRoute) -> None:
        """Set or update a routing rule.

        Operators use this to customize alert routing without code changes.

        Args:
            route: AlertRoute to set
        """
        if not self.config:
            raise ValueError("No configuration loaded")

        # Find and replace existing route with same (module, platform, severity)
        for i, existing in enumerate(self.config.routes):
            if (existing.module == route.module and
                existing.platform == route.platform and
                existing.severity == route.severity):
                self.config.routes[i] = route
                self.config.updated_at = datetime.now(UTC).isoformat()
                return

        # Add new route if not found
        self.config.routes.append(route)
        self.config.updated_at = datetime.now(UTC).isoformat()

    def set_threshold(self, threshold: AlertThreshold) -> None:
        """Set or update a threshold.

        Args:
            threshold: AlertThreshold to set
        """
        if not self.config:
            raise ValueError("No configuration loaded")

        # Find and replace existing threshold
        for i, existing in enumerate(self.config.thresholds):
            if existing.module == threshold.module and existing.platform == threshold.platform:
                self.config.thresholds[i] = threshold
                self.config.updated_at = datetime.now(UTC).isoformat()
                return

        # Add new threshold if not found
        self.config.thresholds.append(threshold)
        self.config.updated_at = datetime.now(UTC).isoformat()

    def add_escalation_policy(self, policy: EscalationPolicy) -> None:
        """Add escalation policy.

        Args:
            policy: EscalationPolicy to add
        """
        if not self.config:
            raise ValueError("No configuration loaded")

        # Check for existing policy with same name
        for i, existing in enumerate(self.config.escalation_policies):
            if existing.name == policy.name:
                self.config.escalation_policies[i] = policy
                self.config.updated_at = datetime.now(UTC).isoformat()
                return

        self.config.escalation_policies.append(policy)
        self.config.updated_at = datetime.now(UTC).isoformat()

    def get_escalation_policy(self, name: str) -> Optional[EscalationPolicy]:
        """Get escalation policy by name.

        Args:
            name: Policy name

        Returns:
            EscalationPolicy or None if not found
        """
        if not self.config:
            raise ValueError("No configuration loaded")

        for policy in self.config.escalation_policies:
            if policy.name == name:
                return policy

        return None


if __name__ == "__main__":
    # Demo: Create and inspect alert configuration
    print("[AlertConfigEngine] Testing Alert Configuration Engine\n")

    engine = AlertConfigEngine()

    print(f"Configuration loaded: {engine.config_path}")
    print(f"Environment: {engine.config.environment}")
    print(f"Routes configured: {len(engine.config.routes)}")
    print(f"Thresholds configured: {len(engine.config.thresholds)}")

    print("\n[AlertConfigEngine] Sample Routes:")
    for route in engine.config.routes[:3]:
        print(f"  {route.module}@{route.platform} {route.severity}: "
              f"{route.strategy.value} → {route.channel}")

    # Query specific route
    print("\n[AlertConfigEngine] Query Example:")
    route = engine.get_route("order_tracker", "WB_CN", "P0")
    if route:
        print(f"  order_tracker@WB_CN P0: {route.strategy.value} → {route.channel}")

    print(f"\n[AlertConfigEngine] ✓ Configuration engine ready")
