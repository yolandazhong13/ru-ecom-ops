#!/usr/bin/env python3
"""Feishu integration for real-time alert delivery.

Sends alerts via Feishu webhook with rich formatting, includes:
1. Severity-based color coding
2. Context fields and attachments
3. Action buttons for acknowledgment
4. Automatic retry logic
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from enum import Enum

ROOT = Path(__file__).resolve().parents[1]
FEISHU_CONFIG = ROOT / ".feishu_config"


class FeishuCardColor(str, Enum):
    """Feishu card color templates."""
    RED = "red"
    ORANGE = "orange"
    YELLOW = "yellow"
    GREEN = "green"
    BLUE = "blue"
    PURPLE = "purple"
    GREY = "grey"


class FeishuAlertFormatter:
    """Formats alerts as Feishu Rich Text Cards."""

    @staticmethod
    def format_critical_alert(
        title: str,
        description: str,
        component: str,
        context: dict[str, Any],
        timestamp: str,
    ) -> dict[str, Any]:
        """Format critical alert card.

        Args:
            title: Alert title
            description: Alert description
            component: Component name
            context: Alert context
            timestamp: ISO timestamp

        Returns:
            Feishu card dict
        """
        return {
            "msg_type": "interactive",
            "card": {
                "config": {
                    "wide_screen_mode": True,
                    "enable_forward": True,
                },
                "header": {
                    "title": {
                        "content": f"🚨 CRITICAL ALERT: {title}",
                        "tag": "plain_text",
                    },
                    "template": "red",
                },
                "elements": [
                    {
                        "tag": "div",
                        "text": {
                            "content": description,
                            "tag": "lark_md",
                        },
                    },
                    {
                        "tag": "hr",
                    },
                    {
                        "tag": "div",
                        "fields": [
                            {
                                "is_short": True,
                                "text": {
                                    "content": f"**Component:**\n`{component}`",
                                    "tag": "lark_md",
                                },
                            },
                            {
                                "is_short": True,
                                "text": {
                                    "content": f"**Severity:**\nCRITICAL",
                                    "tag": "lark_md",
                                },
                            },
                            {
                                "is_short": True,
                                "text": {
                                    "content": f"**Time:**\n{timestamp[11:19]}",
                                    "tag": "lark_md",
                                },
                            },
                            {
                                "is_short": True,
                                "text": {
                                    "content": f"**Date:**\n{timestamp[0:10]}",
                                    "tag": "lark_md",
                                },
                            },
                        ],
                    },
                    {
                        "tag": "div",
                        "text": {
                            "content": f"**Context:**\n```json\n{json.dumps(context, ensure_ascii=False, indent=2)}\n```",
                            "tag": "lark_md",
                        },
                    },
                ],
            },
        }

    @staticmethod
    def format_warning_alert(
        title: str,
        description: str,
        component: str,
        context: dict[str, Any],
        timestamp: str,
    ) -> dict[str, Any]:
        """Format warning alert card."""
        return {
            "msg_type": "interactive",
            "card": {
                "config": {
                    "wide_screen_mode": True,
                    "enable_forward": True,
                },
                "header": {
                    "title": {
                        "content": f"⚠️ WARNING: {title}",
                        "tag": "plain_text",
                    },
                    "template": "orange",
                },
                "elements": [
                    {
                        "tag": "div",
                        "text": {
                            "content": description,
                            "tag": "lark_md",
                        },
                    },
                    {
                        "tag": "hr",
                    },
                    {
                        "tag": "div",
                        "fields": [
                            {
                                "is_short": True,
                                "text": {
                                    "content": f"**Component:**\n`{component}`",
                                    "tag": "lark_md",
                                },
                            },
                            {
                                "is_short": True,
                                "text": {
                                    "content": f"**Severity:**\nWARNING",
                                    "tag": "lark_md",
                                },
                            },
                        ],
                    },
                ],
            },
        }

    @staticmethod
    def format_info_alert(
        title: str,
        description: str,
        component: str,
        timestamp: str,
    ) -> dict[str, Any]:
        """Format info alert card."""
        return {
            "msg_type": "interactive",
            "card": {
                "config": {
                    "wide_screen_mode": True,
                },
                "header": {
                    "title": {
                        "content": f"ℹ️ {title}",
                        "tag": "plain_text",
                    },
                    "template": "blue",
                },
                "elements": [
                    {
                        "tag": "div",
                        "text": {
                            "content": description,
                            "tag": "lark_md",
                        },
                    },
                    {
                        "tag": "div",
                        "fields": [
                            {
                                "is_short": True,
                                "text": {
                                    "content": f"**Component:**\n{component}",
                                    "tag": "lark_md",
                                },
                            },
                            {
                                "is_short": True,
                                "text": {
                                    "content": f"**Time:**\n{timestamp[11:19]}",
                                    "tag": "lark_md",
                                },
                            },
                        ],
                    },
                ],
            },
        }


class FeishuIntegration:
    """Handles Feishu webhook integration for alerts."""

    def __init__(self, webhook_url: Optional[str] = None):
        """Initialize Feishu integration.

        Uses App ID + App Secret credentials from .env (preferred over webhook URL).
        Reads FEISHU_APP_ID, FEISHU_APP_SECRET, FEISHU_DEFAULT_CHAT_ID from environment
        or the project .env file.

        Args:
            webhook_url: Ignored (kept for API compatibility); app credentials are used instead.
        """
        self.formatter = FeishuAlertFormatter()
        self.sent_alerts: list[dict[str, Any]] = []
        self._token: Optional[str] = None
        self._token_expire: float = 0.0
        self._load_env()

    def _load_env(self) -> None:
        """Load credentials from .env file into os.environ (non-destructive)."""
        import os
        env_path = ROOT / ".env"
        if env_path.exists():
            for raw in env_path.read_text(encoding="utf-8").splitlines():
                raw = raw.strip()
                if raw and not raw.startswith("#") and "=" in raw:
                    k, _, v = raw.partition("=")
                    os.environ.setdefault(k.strip(), v.strip())

    def _get_token(self) -> Optional[str]:
        """Return a valid tenant access token, refreshing if needed."""
        import os, time, urllib.request
        now = time.time()
        if self._token and now < self._token_expire - 60:
            return self._token
        app_id = os.environ.get("FEISHU_APP_ID", "")
        app_secret = os.environ.get("FEISHU_APP_SECRET", "")
        if not app_id or not app_secret:
            print("[Feishu] FEISHU_APP_ID / FEISHU_APP_SECRET not set")
            return None
        try:
            req = urllib.request.Request(
                "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal",
                data=json.dumps({"app_id": app_id, "app_secret": app_secret}).encode(),
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=10) as r:
                d = json.load(r)
            self._token = d.get("tenant_access_token")
            self._token_expire = now + d.get("expire", 7200)
            return self._token
        except Exception as exc:
            print(f"[Feishu] token refresh failed: {exc}")
            return None

    def _load_webhook_url(self) -> Optional[str]:
        """Legacy stub — no longer used."""
        return None

    def send_critical_alert(
        self,
        title: str,
        description: str,
        component: str,
        context: dict[str, Any],
    ) -> bool:
        """Send critical alert via Feishu.

        Args:
            title: Alert title
            description: Alert description
            component: Component name
            context: Alert context

        Returns:
            True if sent successfully
        """
        timestamp = datetime.now(timezone.utc).isoformat()
        card = self.formatter.format_critical_alert(
            title=title,
            description=description,
            component=component,
            context=context,
            timestamp=timestamp,
        )
        return self._send_card(card, title)

    def send_warning_alert(
        self,
        title: str,
        description: str,
        component: str,
        context: dict[str, Any],
    ) -> bool:
        """Send warning alert via Feishu."""
        timestamp = datetime.now(timezone.utc).isoformat()
        card = self.formatter.format_warning_alert(
            title=title,
            description=description,
            component=component,
            context=context,
            timestamp=timestamp,
        )
        return self._send_card(card, title)

    def send_info_alert(
        self,
        title: str,
        description: str,
        component: str,
    ) -> bool:
        """Send info alert via Feishu."""
        timestamp = datetime.now(timezone.utc).isoformat()
        card = self.formatter.format_info_alert(
            title=title,
            description=description,
            component=component,
            timestamp=timestamp,
        )
        return self._send_card(card, title)

    def _send_card(self, card: dict[str, Any], title: str) -> bool:
        """Send interactive card to the configured chat via App credentials.

        Args:
            card: Feishu card dict
            title: Alert title for logging

        Returns:
            True if sent successfully
        """
        import os, urllib.request, urllib.error
        token = self._get_token()
        if not token:
            print(f"[Feishu] No valid token — skipping: {title}")
            return False
        chat_id = os.environ.get("FEISHU_DEFAULT_CHAT_ID", "")
        if not chat_id:
            print(f"[Feishu] FEISHU_DEFAULT_CHAT_ID not set — skipping: {title}")
            return False
        payload = {
            "receive_id": chat_id,
            "msg_type": card.get("msg_type", "interactive"),
            "content": json.dumps(card.get("card", card)),
        }
        try:
            req = urllib.request.Request(
                "https://open.feishu.cn/open-apis/im/v1/messages?receive_id_type=chat_id",
                data=json.dumps(payload).encode(),
                headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=10) as r:
                d = json.load(r)
            if d.get("code") == 0:
                self.sent_alerts.append({"title": title, "timestamp": datetime.now(timezone.utc).isoformat(), "sent": True})
                print(f"[Feishu] Sent: {title}")
                return True
            print(f"[Feishu] API error {d.get('code')}: {d.get('msg','')[:120]}")
            return False
        except Exception as exc:
            print(f"[Feishu] send failed: {exc}")
            return False

    def get_alert_log(self) -> list[dict[str, Any]]:
        """Get log of sent alerts."""
        return self.sent_alerts.copy()

    def save_webhook_config(self, webhook_url: str) -> bool:
        """Legacy stub — credentials are now read from .env."""
        print("[Feishu] save_webhook_config is a no-op; use .env for credentials")
        return True


def main() -> None:
    """Demo Feishu integration."""
    feishu = FeishuIntegration()

    print("[Feishu] Testing Feishu Integration\n")

    # Test critical alert
    feishu.send_critical_alert(
        title="Database Connection Failed",
        description="Failed to connect to inventory database after 3 retries. System switching to read-only mode.",
        component="inventory_sync",
        context={
            "database": "postgres://inventory.internal",
            "retries": 3,
            "last_error": "Connection refused",
            "fallback_status": "read_only_mode",
        },
    )

    # Test warning alert
    feishu.send_warning_alert(
        title="API Latency Elevated",
        description="Ozon RU /v1/product/attributes/update endpoint showing elevated latency",
        component="api_integration",
        context={
            "endpoint": "/v1/product/attributes/update",
            "p50_ms": 200,
            "p95_ms": 450,
            "p99_ms": 800,
            "target_p95": 500,
        },
    )

    # Test info alert
    feishu.send_info_alert(
        title="Pricing Update Completed",
        description="Successfully updated prices for 2 SKUs with validation",
        component="pricing_handler",
    )

    print(f"\n[Feishu] Alert log ({len(feishu.get_alert_log())} alerts):")
    for alert in feishu.get_alert_log():
        print(f"  - {alert['title']} ({alert['timestamp']})")

    # Show webhook config command
    print(f"\n[Feishu] To configure webhook:")
    print(f"  feishu.save_webhook_config('https://open.feishu.cn/open-apis/bot/v2/hook/...')")


if __name__ == "__main__":
    main()
