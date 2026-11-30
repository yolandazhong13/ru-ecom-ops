#!/usr/bin/env python3
"""Local evidence-driven operations console for ru-ecom-ops."""

from __future__ import annotations

import argparse
import json
import mimetypes
import re
import secrets
import sqlite3
import sys
from collections import Counter
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse, parse_qs
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ops_task_store as task_store
from approval_ledger import ApprovalLedger
from wb_buyer_communication_publish import publish as publish_buyer_reply

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "ops_console"
REGISTRY = ROOT / "data" / "ru_ecom_automation_registry_20261017.json"
REVIEW_ROOT = ROOT.parent / "待审核"
ARCHIVE_ROOT = ROOT.parent / "归档"
SHANGHAI = ZoneInfo("Asia/Shanghai")
SESSION_TOKEN = secrets.token_urlsafe(24)

# Path to the order-tracking SQLite database (may live in sibling repo)
_ORDER_DB_CANDIDATES = [
    ROOT / "data" / "orders.db",
    Path.home() / "AI任務" / "ru-ecom-ops" / "data" / "orders.db",
    Path.home() / "AI任务" / "ru-ecom-ops" / "data" / "orders.db",
    Path(__file__).resolve().parents[3] / "AI任務" / "ru-ecom-ops" / "data" / "orders.db",
]
ORDER_DB: Path | None = next((p for p in _ORDER_DB_CANDIDATES if p.exists()), None)

# Runtime status files — runner may live in the sibling simplified-Chinese repo
_RUNTIME_ROOTS = [
    ROOT / "data" / "ops_control" / "runtime",
    Path.home() / "AI任务" / "ru-ecom-ops" / "data" / "ops_control" / "runtime",
    Path.home() / "AI任務" / "ru-ecom-ops" / "data" / "ops_control" / "runtime",
]

def _runtime(name: str) -> Path:
    """Return the most-recently-modified runtime JSON across candidate roots."""
    candidates = [(r / name) for r in _RUNTIME_ROOTS if (r / name).exists()]
    if not candidates:
        return ROOT / "data" / "ops_control" / "runtime" / name  # non-existent fallback
    return max(candidates, key=lambda p: p.stat().st_mtime)

# In-memory state for module and schedule management
module_state = {}  # {module_id: {"enabled": bool, "config": dict}}
schedule_state = {}  # {schedule_id: {"name": str, "cadence": str, "mode": str, "guard": str, "active": bool}}


def now_iso() -> str:
    return datetime.now(SHANGHAI).isoformat(timespec="seconds")


def load_json(path: Path, fallback: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return fallback


def file_info(relative: str) -> dict[str, Any]:
    path = Path(relative)
    if not path.is_absolute():
        path = ROOT / relative
    exists = path.exists()
    stat = path.stat() if exists else None
    return {
        "path": str(path),
        "exists": exists,
        "modified_at": datetime.fromtimestamp(stat.st_mtime, SHANGHAI).isoformat(timespec="seconds") if stat else None,
        "size": stat.st_size if stat and path.is_file() else None,
    }


def module_rows() -> list[dict[str, Any]]:
    registry = load_json(REGISTRY, {})
    rows = []
    for module in registry.get("modules", []):
        evidence = [file_info(item) for item in module.get("evidence", [])]
        present = sum(item["exists"] for item in evidence)
        row = dict(module)
        row["evidence_detail"] = evidence
        row["evidence_present"] = present
        row["evidence_total"] = len(evidence)
        rows.append(row)
    return rows


def task_rows() -> list[dict[str, Any]]:
    rows = []
    for task in task_store.list_tasks():
        item = dict(task)
        item["can_approve"] = task.get("state") == "pending_review"
        item["can_confirm"] = task.get("state") == "approved"
        item["can_reject"] = task.get("state") in {"pending_review", "approved", "pending_execution", "failed"}
        rows.append(item)
    return rows


def latest_review() -> dict[str, Any]:
    candidates = sorted(REVIEW_ROOT.glob("**/latest.json"), key=lambda path: path.stat().st_mtime, reverse=True)
    if not candidates:
        candidate = REVIEW_ROOT / "买家沟通" / "latest.json"
        candidates = [candidate] if candidate.exists() else []
    result = load_json(candidates[0], {}) if candidates else {}
    if result.get("run_dir"):
        result["review_markdown"] = str(Path(result["run_dir"]) / "买家沟通待审核.md")
        result["review_excel"] = str(Path(result["run_dir"]) / "买家沟通待审核.xlsx")
    return result


def overview() -> dict[str, Any]:
    tasks = task_rows()
    modules = module_rows()
    states = Counter(item.get("state", "unknown") for item in tasks)
    overdue = sum(item.get("sla_state") == "overdue" and item.get("state") not in {"verified", "rejected"} for item in tasks)
    evidence_total = sum(item["evidence_total"] for item in modules)
    evidence_present = sum(item["evidence_present"] for item in modules)
    return {
        "generated_at": now_iso(),
        "timezone": "Asia/Shanghai",
        "tasks": {
            "total": len(tasks),
            "pending_review": states["pending_review"],
            "approved": states["approved"],
            "pending_execution": states["pending_execution"],
            "verified": states["verified"],
            "failed": states["failed"],
            "overdue": overdue,
        },
        "modules": {
            "total": len(modules),
            "working": sum(item.get("status") == "working" for item in modules),
            "partial": sum(item.get("status") == "partial" for item in modules),
            "planned": sum(item.get("status") == "planned" for item in modules),
        },
        "evidence": {"present": evidence_present, "total": evidence_total},
        "latest_review": latest_review(),
        "runtime": {
            "buyer_watch": load_json(_runtime("buyer_watch.json"), {"status": "unknown"}),
            "order_tracker": load_json(_runtime("order_tracker.json"), {"status": "unknown"}),
        },
        "write_controls": load_json(REGISTRY, {}).get("write_controls", []),
        "orders": order_summary(),
    }


def schedule_rows() -> list[dict[str, str]]:
    base = [
        {"id": "buyer_watch", "name": "买家沟通扫描", "cadence": "每4小时", "mode": "只读+生成审核包", "guard": "人工审核、二次确认", "active": True},
        {"id": "order_tracker", "name": "订单追踪与对账", "cadence": "每4小时", "mode": "拉取订单→对账→异常检测→飞书告警", "guard": "只读+飞书P0/P1告警", "active": True},
        {"id": "daily_pipeline", "name": "每日经营流水线", "cadence": "01:00 / 09:00补跑", "mode": "情报、店铺、诊断、采购预警、竞品、索引", "guard": "默认只读", "active": True},
        {"id": "weekly_pipeline", "name": "每周经营复盘", "cadence": "周一04:00", "mode": "选品、供应商、评论、合规、Listing、利润", "guard": "平台写入需审核", "active": True},
        {"id": "social_watch", "name": "社交媒体采集", "cadence": "每3日03:00", "mode": "UGC趋势与痛点", "guard": "不得作为销量或合规事实", "active": True},
    ]
    for item in base:
        schedule_id = item["id"]
        if schedule_id in schedule_state:
            state = schedule_state[schedule_id]
            item["name"] = state.get("name", item["name"])
            item["cadence"] = state.get("cadence", item["cadence"])
            item["mode"] = state.get("mode", item["mode"])
            item["guard"] = state.get("guard", item["guard"])
            item["active"] = state.get("active", True)
    return base


def order_rows(limit: int = 200, platform: str | None = None,
               reconciliation_status: str | None = None) -> list[dict[str, Any]]:
    """Return orders from the SQLite order-tracking DB."""
    if not ORDER_DB:
        return []
    try:
        conn = sqlite3.connect(ORDER_DB)
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        clauses, params = [], []
        if platform:
            clauses.append("platform = ?"); params.append(platform)
        if reconciliation_status:
            clauses.append("reconciliation_status = ?"); params.append(reconciliation_status)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        cur.execute(f"SELECT * FROM orders {where} ORDER BY updated_at DESC LIMIT ?", (*params, limit))
        rows = [dict(r) for r in cur.fetchall()]
        conn.close()
        # Parse JSON data field for richer info; fall back to raw row
        for row in rows:
            try:
                extra = json.loads(row.pop("data", "{}") or "{}")
                row.setdefault("order_date", extra.get("order_date"))
                row.setdefault("sku", extra.get("sku"))
                row.setdefault("missing_flag", extra.get("missing_flag", False))
                row.setdefault("tracking_number", extra.get("tracking_number"))
            except Exception:
                pass
        return rows
    except Exception as exc:
        print(f"[orders] DB read error: {exc}")
        return []


def order_summary() -> dict[str, Any]:
    """Return aggregate counts for the overview KPI."""
    if not ORDER_DB:
        return {"available": False}
    try:
        conn = sqlite3.connect(ORDER_DB)
        cur = conn.cursor()
        total = cur.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
        matched = cur.execute("SELECT COUNT(*) FROM orders WHERE matched_on_platform=1").fetchone()[0]
        missing = cur.execute("SELECT COUNT(*) FROM orders WHERE reconciliation_status='flagged'").fetchone()[0]
        unmatched = total - matched
        audit_events = cur.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0]
        conn.close()
        return {
            "available": True,
            "total": total,
            "matched": matched,
            "unmatched": unmatched,
            "missing": missing,
            "audit_events": audit_events,
            "db_path": str(ORDER_DB),
        }
    except Exception as exc:
        return {"available": False, "error": str(exc)}


class ConsoleHandler(BaseHTTPRequestHandler):
    server_version = "RuOpsConsole/1.0"

    def log_message(self, fmt: str, *args: Any) -> None:
        sys.stdout.write(f"[{now_iso()}] {self.address_string()} {fmt % args}\n")
        sys.stdout.flush()

    def _json(self, payload: Any, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length > 65536:
            raise ValueError("request too large")
        raw = self.rfile.read(length) if length else b"{}"
        return json.loads(raw.decode("utf-8"))

    def _same_origin(self) -> bool:
        host = self.headers.get("Host", "")
        origin = self.headers.get("Origin", "")
        token = self.headers.get("X-Ops-Token", "")
        return host.startswith(("127.0.0.1:", "localhost:")) and origin in {f"http://{host}", ""} and secrets.compare_digest(token, SESSION_TOKEN)

    def _serve_static(self, path: str) -> None:
        name = "index.html" if path in {"/", ""} else path.lstrip("/")
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", name):
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        target = STATIC / name
        if not target.exists() or not target.is_file():
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        body = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(target.name)[0] or "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path == "/api/bootstrap":
            self._json({"token": SESSION_TOKEN, "overview": overview()})
        elif path == "/api/overview":
            self._json(overview())
        elif path == "/api/tasks":
            self._json({"tasks": task_rows()})
        elif path == "/api/modules":
            self._json({"modules": module_rows()})
        elif path == "/api/schedules":
            self._json({"schedules": schedule_rows()})
        elif path == "/api/orders/summary":
            self._json(order_summary())
        elif path == "/api/orders":
            qs = parse_qs(urlparse(self.path).query)
            platform = qs.get("platform", [None])[0]
            status = qs.get("reconciliation_status", [None])[0]
            try:
                limit = int(qs.get("limit", [200])[0])
            except (ValueError, TypeError):
                limit = 200
            self._json({"orders": order_rows(limit=limit, platform=platform, reconciliation_status=status),
                        "summary": order_summary()})
        else:
            self._serve_static(path)

    def do_HEAD(self) -> None:
        path = urlparse(self.path).path
        name = "index.html" if path in {"/", ""} else path.lstrip("/")
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", name):
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        target = STATIC / name
        if not target.exists() or not target.is_file():
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(target.name)[0] or "application/octet-stream")
        self.send_header("Content-Length", str(target.stat().st_size))
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()

    def do_POST(self) -> None:
        if not self._same_origin():
            self._json({"error": "local session validation failed"}, 403)
            return
        path = urlparse(self.path).path
        # Try task endpoints first
        match = re.fullmatch(r"/api/tasks/([A-Za-z0-9_.-]+)/(approve|confirm|reject)", path)
        if match:
            task_id, action = match.groups()
            try:
                body = self._read_json()
                task = task_store.load_task(task_id)
                actor = str(body.get("actor") or "local-console")[:80]
                expected_hash = str(body.get("expected_hash") or "")
                if action == "approve":
                    result = task_store.transition(task_id, "approved", actor, expected_hash=expected_hash, detail={"source": "ops_console"})
                elif action == "reject":
                    result = task_store.transition(task_id, "rejected", actor, expected_hash=expected_hash, detail={"source": "ops_console"})
                else:
                    if body.get("confirmation") != "确认推送":
                        raise ValueError("exact confirmation phrase required")
                    result = task_store.transition(task_id, "pending_execution", actor, expected_hash=expected_hash, detail={"source": "ops_console", "confirmation": "确认推送"})
                    if result.get("kind") in {"buyer_feedback", "buyer_question"}:
                        # P0-1 Gate: Verify approval before API execution
                        try:
                            ledger_path = ROOT / "data" / "ops_control" / "approval_ledger.json"
                            ledger = ApprovalLedger(str(ledger_path))
                            approval = ledger.verify_and_get_approval(task_id, task.get("content", {}))
                            if not approval:
                                raise ValueError("Approval verification failed: tampered content, not confirmed, or expired")
                        except Exception as e:
                            raise ValueError(f"Execution gate error: {e}")
                        result = publish_buyer_reply(task_id, actor)
                self._json({"task": result})
            except (FileNotFoundError, ValueError) as exc:
                self._json({"error": str(exc)}, 409)
            except Exception as exc:
                self._json({"error": f"{type(exc).__name__}: {exc}"}, 500)
            return

        # Try module endpoints
        match = re.fullmatch(r"/api/modules/([A-Za-z0-9_.-]+)/(toggle|configure)", path)
        if match:
            module_id, action = match.groups()
            try:
                body = self._read_json()
                actor = str(body.get("actor") or "local-console")[:80]
                if module_id not in module_state:
                    module_state[module_id] = {"enabled": True, "config": {}}
                if action == "toggle":
                    enabled = body.get("enabled")
                    if not isinstance(enabled, bool):
                        raise ValueError("enabled must be boolean")
                    module_state[module_id]["enabled"] = enabled
                    self._json({"status": "ok", "module_id": module_id, "enabled": enabled})
                elif action == "configure":
                    params = body.get("params", {})
                    if not isinstance(params, dict):
                        raise ValueError("params must be dict")
                    module_state[module_id]["config"] = params
                    self._json({"status": "ok", "module_id": module_id, "config": params})
            except (ValueError, TypeError) as exc:
                self._json({"error": str(exc)}, 409)
            except Exception as exc:
                self._json({"error": f"{type(exc).__name__}: {exc}"}, 500)
            return

        # Try schedule endpoints
        match = re.fullmatch(r"/api/schedules/([A-Za-z0-9_.-]+)/(run|update)", path)
        if match:
            schedule_id, action = match.groups()
            try:
                body = self._read_json()
                actor = str(body.get("actor") or "local-console")[:80]
                if schedule_id not in schedule_state:
                    schedule_state[schedule_id] = {}
                if action == "run":
                    schedule_state[schedule_id]["last_run_at"] = now_iso()
                    schedule_state[schedule_id]["triggered_by"] = actor
                    self._json({"status": "triggered", "schedule_id": schedule_id, "triggered_at": schedule_state[schedule_id]["last_run_at"]})
                elif action == "update":
                    name = body.get("name")
                    cadence = body.get("cadence")
                    mode = body.get("mode")
                    guard = body.get("guard")
                    if not all(isinstance(v, str) for v in [name, cadence, mode, guard]):
                        raise ValueError("name, cadence, mode, guard must all be strings")
                    schedule_state[schedule_id].update({"name": name, "cadence": cadence, "mode": mode, "guard": guard})
                    self._json({"status": "ok", "schedule_id": schedule_id, "updated": schedule_state[schedule_id]})
            except (ValueError, TypeError) as exc:
                self._json({"error": str(exc)}, 409)
            except Exception as exc:
                self._json({"error": f"{type(exc).__name__}: {exc}"}, 500)
            return

        # No matching endpoint
        self._json({"error": "not found"}, 404)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the local ru-ecom operations console")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    import os
    # 0.0.0.0 is permitted when the container runtime opts in via env var
    # (Docker/K8s provide the network boundary; localhost-only is kept for
    # direct dev use to prevent accidental LAN exposure).
    if args.host not in {"127.0.0.1", "localhost"} and os.environ.get("OPS_CONSOLE_ALLOW_REMOTE") != "1":
        raise SystemExit("console must bind to localhost (set OPS_CONSOLE_ALLOW_REMOTE=1 for containers)")
    server = ThreadingHTTPServer((args.host, args.port), ConsoleHandler)
    print(f"ops console: http://{args.host}:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
