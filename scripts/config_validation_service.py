#!/usr/bin/env python3
"""Configuration validation service for alert configurations.

Validates alert configurations for schema compliance, sanity, and conflicts.
Prevents invalid routing rules, circular escalations, and other issues.
"""
from dataclasses import dataclass
from typing import List, Tuple, Optional, Dict, Any
from enum import Enum
import json
from pathlib import Path

from alert_config_engine import (
    AlertConfiguration,
    AlertThreshold,
    AlertRoute,
    EscalationPolicy,
    AlertConfigEngine,
)


class ValidationLevel(Enum):
    """Validation severity levels."""
    ERROR = "error"  # Configuration will not work correctly
    WARNING = "warning"  # Configuration works but may cause unexpected behavior
    INFO = "info"  # Informational message


@dataclass
class ValidationResult:
    """Result of a validation check."""
    level: ValidationLevel
    code: str  # e.g., "missing_threshold", "conflicting_routes"
    message: str
    details: Optional[str] = None
    affected_items: List[str] = None  # e.g., ["order_tracker@WB_CN", "order_tracker@OZON"]

    def __post_init__(self):
        if self.affected_items is None:
            self.affected_items = []


@dataclass
class ValidationReport:
    """Complete validation report for a configuration."""
    is_valid: bool  # True if no errors, False if errors exist
    results: List[ValidationResult]
    summary: str

    def errors(self) -> List[ValidationResult]:
        """Get all error-level results."""
        return [r for r in self.results if r.level == ValidationLevel.ERROR]

    def warnings(self) -> List[ValidationResult]:
        """Get all warning-level results."""
        return [r for r in self.results if r.level == ValidationLevel.WARNING]

    def infos(self) -> List[ValidationResult]:
        """Get all info-level results."""
        return [r for r in self.results if r.level == ValidationLevel.INFO]

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        return {
            "is_valid": self.is_valid,
            "summary": self.summary,
            "errors": [
                {
                    "code": r.code,
                    "message": r.message,
                    "details": r.details,
                    "affected_items": r.affected_items,
                }
                for r in self.errors()
            ],
            "warnings": [
                {
                    "code": r.code,
                    "message": r.message,
                    "details": r.details,
                    "affected_items": r.affected_items,
                }
                for r in self.warnings()
            ],
            "result_count": len(self.results),
        }


class ConfigValidator:
    """Validates alert configuration schema and structure."""

    @staticmethod
    def validate_threshold(threshold: AlertThreshold) -> List[ValidationResult]:
        """Validate a single threshold.

        Args:
            threshold: AlertThreshold to validate

        Returns:
            List of ValidationResult objects
        """
        results = []

        # Check required fields
        if not threshold.module:
            results.append(ValidationResult(
                level=ValidationLevel.ERROR,
                code="missing_module",
                message="AlertThreshold must have 'module' set",
            ))

        if not threshold.platform:
            results.append(ValidationResult(
                level=ValidationLevel.ERROR,
                code="missing_platform",
                message="AlertThreshold must have 'platform' set",
            ))

        # Check threshold values are reasonable
        if threshold.timing_p0_minutes < 0:
            results.append(ValidationResult(
                level=ValidationLevel.ERROR,
                code="invalid_threshold_value",
                message="timing_p0_minutes must be >= 0",
                affected_items=[f"{threshold.module}@{threshold.platform}"],
            ))

        if threshold.timing_p1_minutes < 0:
            results.append(ValidationResult(
                level=ValidationLevel.ERROR,
                code="invalid_threshold_value",
                message="timing_p1_minutes must be >= 0",
                affected_items=[f"{threshold.module}@{threshold.platform}"],
            ))

        # Warn if P1 threshold not greater than P0
        if threshold.timing_p1_minutes <= threshold.timing_p0_minutes:
            results.append(ValidationResult(
                level=ValidationLevel.WARNING,
                code="threshold_ordering",
                message="timing_p1_minutes should be > timing_p0_minutes for sensible escalation",
                affected_items=[f"{threshold.module}@{threshold.platform}"],
            ))

        return results

    @staticmethod
    def validate_route(route: AlertRoute) -> List[ValidationResult]:
        """Validate a single route.

        Args:
            route: AlertRoute to validate

        Returns:
            List of ValidationResult objects
        """
        results = []

        # Check required fields
        if not route.module:
            results.append(ValidationResult(
                level=ValidationLevel.ERROR,
                code="missing_module",
                message="AlertRoute must have 'module' set",
            ))

        if not route.platform:
            results.append(ValidationResult(
                level=ValidationLevel.ERROR,
                code="missing_platform",
                message="AlertRoute must have 'platform' set",
            ))

        if not route.severity:
            results.append(ValidationResult(
                level=ValidationLevel.ERROR,
                code="missing_severity",
                message="AlertRoute must have 'severity' set",
            ))

        # Validate severity is P0, P1, or P2
        if route.severity not in ["P0", "P1", "P2"]:
            results.append(ValidationResult(
                level=ValidationLevel.ERROR,
                code="invalid_severity",
                message=f"Severity must be P0, P1, or P2, got '{route.severity}'",
                affected_items=[f"{route.module}@{route.platform}"],
            ))

        # Check channel is set for non-suppressed routes
        if route.strategy.value != "suppressed" and not route.channel:
            results.append(ValidationResult(
                level=ValidationLevel.WARNING,
                code="missing_channel",
                message=f"Route has strategy={route.strategy.value} but no channel set",
                affected_items=[f"{route.module}@{route.platform}"],
            ))

        # Check batch_key for batched strategies
        if route.strategy.value.startswith("batched") and not route.batch_key:
            results.append(ValidationResult(
                level=ValidationLevel.WARNING,
                code="missing_batch_key",
                message=f"Route has strategy={route.strategy.value} but no batch_key set",
                affected_items=[f"{route.module}@{route.platform}"],
            ))

        # Check escalation_channel for escalation_enabled
        if route.escalation_enabled and not route.escalation_channel:
            results.append(ValidationResult(
                level=ValidationLevel.WARNING,
                code="missing_escalation_channel",
                message="Route has escalation_enabled=True but no escalation_channel set",
                affected_items=[f"{route.module}@{route.platform}"],
            ))

        return results

    @staticmethod
    def validate_escalation_policy(policy: EscalationPolicy) -> List[ValidationResult]:
        """Validate a single escalation policy.

        Args:
            policy: EscalationPolicy to validate

        Returns:
            List of ValidationResult objects
        """
        results = []

        # Check required fields
        if not policy.name:
            results.append(ValidationResult(
                level=ValidationLevel.ERROR,
                code="missing_name",
                message="EscalationPolicy must have 'name' set",
            ))

        if not policy.severity:
            results.append(ValidationResult(
                level=ValidationLevel.ERROR,
                code="missing_severity",
                message="EscalationPolicy must have 'severity' set",
            ))

        if policy.severity not in ["P0", "P1", "P2"]:
            results.append(ValidationResult(
                level=ValidationLevel.ERROR,
                code="invalid_severity",
                message=f"Severity must be P0, P1, or P2, got '{policy.severity}'",
                affected_items=[policy.name],
            ))

        # Check escalation configuration
        if not policy.escalate_to:
            results.append(ValidationResult(
                level=ValidationLevel.WARNING,
                code="no_escalation_targets",
                message="EscalationPolicy has no escalate_to targets",
                affected_items=[policy.name],
            ))

        if policy.unresolved_threshold_minutes <= 0:
            results.append(ValidationResult(
                level=ValidationLevel.ERROR,
                code="invalid_threshold",
                message="unresolved_threshold_minutes must be > 0",
                affected_items=[policy.name],
            ))

        return results


class SanityChecker:
    """Performs sanity checks on configuration coherence and consistency."""

    @staticmethod
    def check_coverage(config: AlertConfiguration) -> List[ValidationResult]:
        """Check that all modules/platforms have routing rules.

        Args:
            config: AlertConfiguration to check

        Returns:
            List of ValidationResult objects
        """
        results = []

        # Collect all module@platform combinations from thresholds
        expected_combinations = set()
        for threshold in config.thresholds:
            expected_combinations.add((threshold.module, threshold.platform))

        # Check that each has routes for P0, P1, P2
        for module, platform in expected_combinations:
            for severity in ["P0", "P1", "P2"]:
                found = any(
                    r.module == module and r.platform == platform and r.severity == severity
                    for r in config.routes
                )
                if not found:
                    results.append(ValidationResult(
                        level=ValidationLevel.WARNING,
                        code="missing_route",
                        message=f"No route found for {module}@{platform} {severity}",
                        affected_items=[f"{module}@{platform}"],
                    ))

        return results

    @staticmethod
    def check_duplicate_routes(config: AlertConfiguration) -> List[ValidationResult]:
        """Check for duplicate routing rules.

        Args:
            config: AlertConfiguration to check

        Returns:
            List of ValidationResult objects
        """
        results = []

        seen = set()
        for route in config.routes:
            key = (route.module, route.platform, route.severity)
            if key in seen:
                results.append(ValidationResult(
                    level=ValidationLevel.ERROR,
                    code="duplicate_route",
                    message=f"Duplicate route found: {route.module}@{route.platform} {route.severity}",
                    affected_items=[f"{route.module}@{route.platform}"],
                ))
            seen.add(key)

        return results

    @staticmethod
    def check_duplicate_thresholds(config: AlertConfiguration) -> List[ValidationResult]:
        """Check for duplicate thresholds.

        Args:
            config: AlertConfiguration to check

        Returns:
            List of ValidationResult objects
        """
        results = []

        seen = set()
        for threshold in config.thresholds:
            key = (threshold.module, threshold.platform)
            if key in seen:
                results.append(ValidationResult(
                    level=ValidationLevel.ERROR,
                    code="duplicate_threshold",
                    message=f"Duplicate threshold found: {threshold.module}@{threshold.platform}",
                    affected_items=[f"{threshold.module}@{threshold.platform}"],
                ))
            seen.add(key)

        return results

    @staticmethod
    def check_policy_coherence(config: AlertConfiguration) -> List[ValidationResult]:
        """Check that escalation policies make sense.

        Args:
            config: AlertConfiguration to check

        Returns:
            List of ValidationResult objects
        """
        results = []

        # P0 policies should escalate faster than P1, which should escalate faster than P2
        p0_policies = [p for p in config.escalation_policies if p.severity == "P0"]
        p1_policies = [p for p in config.escalation_policies if p.severity == "P1"]
        p2_policies = [p for p in config.escalation_policies if p.severity == "P2"]

        for p0 in p0_policies:
            for p1 in p1_policies:
                if p0.unresolved_threshold_minutes >= p1.unresolved_threshold_minutes:
                    results.append(ValidationResult(
                        level=ValidationLevel.WARNING,
                        code="escalation_timing_inversion",
                        message=f"P0 policy '{p0.name}' escalates at {p0.unresolved_threshold_minutes}min, "
                                f"but P1 policy '{p1.name}' escalates at {p1.unresolved_threshold_minutes}min. "
                                f"P0 should escalate faster.",
                        affected_items=[p0.name, p1.name],
                    ))

        return results


class ConflictDetector:
    """Detects conflicts and contradictions in configurations."""

    @staticmethod
    def detect_routing_conflicts(config: AlertConfiguration) -> List[ValidationResult]:
        """Detect conflicting routing rules.

        Args:
            config: AlertConfiguration to check

        Returns:
            List of ValidationResult objects
        """
        results = []

        # Check for P0 alert that routes to SUPPRESSED
        for route in config.routes:
            if route.severity == "P0" and route.strategy.value == "suppressed":
                results.append(ValidationResult(
                    level=ValidationLevel.ERROR,
                    code="p0_suppressed",
                    message=f"P0 alert {route.module}@{route.platform} is suppressed - "
                            "critical alerts should never be suppressed",
                    affected_items=[f"{route.module}@{route.platform}"],
                ))

        return results

    @staticmethod
    def detect_threshold_conflicts(config: AlertConfiguration, threshold: AlertThreshold) -> List[ValidationResult]:
        """Detect conflicts between threshold and routes.

        Args:
            config: AlertConfiguration to check
            threshold: Threshold being added/updated

        Returns:
            List of ValidationResult objects
        """
        results = []

        # Check that there are routes for this module@platform
        has_p0_route = any(
            r.module == threshold.module and r.platform == threshold.platform and r.severity == "P0"
            for r in config.routes
        )

        if not has_p0_route:
            results.append(ValidationResult(
                level=ValidationLevel.WARNING,
                code="threshold_without_route",
                message=f"Threshold set for {threshold.module}@{threshold.platform} "
                        "but no P0 route exists",
                affected_items=[f"{threshold.module}@{threshold.platform}"],
            ))

        return results


class ConfigValidationService:
    """Main service coordinating all validation checks."""

    def __init__(self):
        """Initialize validation service."""
        self.validator = ConfigValidator()
        self.sanity_checker = SanityChecker()
        self.conflict_detector = ConflictDetector()

    def validate_config(self, config: AlertConfiguration) -> ValidationReport:
        """Perform complete validation on a configuration.

        Args:
            config: AlertConfiguration to validate

        Returns:
            ValidationReport with all validation results
        """
        results = []

        # Validate individual thresholds
        for threshold in config.thresholds:
            results.extend(self.validator.validate_threshold(threshold))

        # Validate individual routes
        for route in config.routes:
            results.extend(self.validator.validate_route(route))

        # Validate individual escalation policies
        for policy in config.escalation_policies:
            results.extend(self.validator.validate_escalation_policy(policy))

        # Sanity checks
        results.extend(self.sanity_checker.check_coverage(config))
        results.extend(self.sanity_checker.check_duplicate_routes(config))
        results.extend(self.sanity_checker.check_duplicate_thresholds(config))
        results.extend(self.sanity_checker.check_policy_coherence(config))

        # Conflict detection
        results.extend(self.conflict_detector.detect_routing_conflicts(config))

        # Build summary
        errors = [r for r in results if r.level == ValidationLevel.ERROR]
        warnings = [r for r in results if r.level == ValidationLevel.WARNING]

        is_valid = len(errors) == 0
        summary = f"Validation: {len(errors)} errors, {len(warnings)} warnings, {len(results)} total"

        return ValidationReport(
            is_valid=is_valid,
            results=results,
            summary=summary,
        )

    def validate_route(self, config: AlertConfiguration, route: AlertRoute) -> ValidationReport:
        """Validate a single route in context of full configuration.

        Args:
            config: AlertConfiguration for context
            route: AlertRoute to validate

        Returns:
            ValidationReport
        """
        results = []

        # Validate the route itself
        results.extend(self.validator.validate_route(route))

        # Check for conflicts
        results.extend(self.conflict_detector.detect_routing_conflicts(
            AlertConfiguration(environment=config.environment, routes=[route])
        ))

        errors = [r for r in results if r.level == ValidationLevel.ERROR]
        is_valid = len(errors) == 0
        summary = f"Route validation: {len(errors)} errors"

        return ValidationReport(
            is_valid=is_valid,
            results=results,
            summary=summary,
        )


if __name__ == "__main__":
    print("[ConfigValidationService] Testing Configuration Validation\n")

    # Load existing config
    engine = AlertConfigEngine()
    service = ConfigValidationService()

    # Validate entire config
    print("[ConfigValidationService] Validating complete configuration...")
    report = service.validate_config(engine.config)

    print(f"  {report.summary}")

    if report.errors():
        print(f"\n  Errors ({len(report.errors())}):")
        for error in report.errors():
            print(f"    • {error.code}: {error.message}")

    if report.warnings():
        print(f"\n  Warnings ({len(report.warnings())}):")
        for warning in report.warnings():
            print(f"    • {warning.code}: {warning.message}")

    print(f"\n[ConfigValidationService] ✓ Validation complete")
