"""Authenticated local dashboard and Windows remote-control API."""
from __future__ import annotations

from dataclasses import asdict
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import os
from pathlib import Path
import secrets
from urllib.parse import urlsplit

from .communication_hub import CommunicationMessage, _safe_delivery_detail
from .task_commands import TaskCommandService

STATIC = Path(__file__).with_name("dashboard")
MAX_BODY = 65536


def load_control_token(state_path):
    configured = os.getenv("AGENT_CONTROL_TOKEN", "").strip()
    if configured:
        if len(configured) < 32 or not configured.isascii():
            raise ValueError("AGENT_CONTROL_TOKEN must be at least 32 ASCII characters")
        return configured
    path = Path(state_path).with_name("control-token")
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        with path.open("x", encoding="utf-8") as output:
            output.write(secrets.token_urlsafe(32))
        path.chmod(0o600)
    token = path.read_text(encoding="utf-8").strip()
    if len(token) < 32 or not token.isascii():
        raise ValueError("Saved control token is invalid; configure AGENT_CONTROL_TOKEN")
    return token


class ControlService:
    def __init__(self, runtime):
        self.runtime = runtime
        self.commands = TaskCommandService(runtime.tasks)

    def snapshot(self):
        tasks = sorted(self.runtime.tasks.list(), key=lambda task: task.updated_at, reverse=True)
        return {"running": self.runtime.running, "desktop_enabled": self.runtime.desktop.enabled,
                "composio": self.runtime.composio.status(), "channels": self.runtime.agent.hub.channels(),
                "tasks": [self.task(task.id) for task in tasks[:100]],
                "reminders": self.runtime.schedule.list(),
                "notifications": dict(self.runtime.schedule.notifications),
                "background_jobs": self.background_jobs(),
                "monitor": self.monitor()}

    def monitor(self):
        monitor = getattr(self.runtime, "monitor", None)
        if monitor is None:
            return {"enabled": False}
        from dataclasses import asdict as _asdict
        return {"enabled": True, "sources": [s.name for s in monitor.sources],
                "errors": dict(monitor.errors), "last_poll": monitor.last_poll,
                "recent": [_asdict(i) for i in monitor.recent(24)[-20:]]}

    def background_jobs(self):
        """Read-only view of the voice app's background agents (shared journal)."""
        from pathlib import Path
        from .background_agents import read_jobs
        path = getattr(self.runtime.tasks, "path", None)
        return read_jobs(Path(path).with_name("background-jobs.jsonl")) if path else []

    def task(self, task_id):
        task = self.runtime.tasks.get(task_id)
        if task is None:
            raise KeyError("Unknown task")
        result = self.runtime.tasks.summary(task_id)
        result["steps"] = [asdict(step) for step in task.steps]
        result["updated_at"] = task.updated_at
        result["approval_prompt"] = ""
        if task.status.value == "waiting_approval" and task.current_step < len(task.steps):
            result["approval_prompt"] = self.runtime.controller._approval_prompt(
                task_id, task, task.steps[task.current_step])
        return result

    def submit(self, data):
        prompt = str(data.get("prompt", "")).strip()
        tool = data.get("tool")
        if tool:
            if tool not in self.runtime.orchestrator.policies or tool in {"reminder_add"}:
                raise ValueError("Unknown tool; use the reminder form for scheduling")
            args = data.get("args", {})
            if not isinstance(args, dict):
                raise ValueError("Tool arguments must be a JSON object")
            task = self.runtime.tasks.create(prompt or str(tool), [{"tool": tool, "args": args}],
                origin_channel="dashboard", origin_sender_id="owner", origin_conversation_id="owner")
            self.runtime.tasks.start(task.id)
            reply = self.runtime.controller.advance(task.id)
            return {"reply": reply, "task": self.task(task.id)}
        if not prompt:
            raise ValueError("A task prompt is required")
        reply = self.runtime.controller.handle(CommunicationMessage("dashboard", "owner", "owner", prompt))
        return {"reply": reply}

    def action(self, task_id, action):
        if action not in {"pause", "resume", "cancel", "approve", "deny"}:
            raise ValueError("Unknown task action")
        getattr(self.commands, action)(task_id)
        reply = self.runtime.controller.advance(task_id) if action in {"resume", "approve"} else action
        return {"reply": reply, "task": self.task(task_id)}


def create_control_server(runtime, *, host="127.0.0.1", port=8770, token):
    if host != "localhost":
        try:
            if not ipaddress.ip_address(host).is_loopback:
                raise ValueError("Control server must bind to loopback")
        except ValueError:
            raise ValueError("Control server must bind to loopback") from None
    if len(token) < 32 or not token.isascii():
        raise ValueError("Control server requires a strong ASCII token")
    service = ControlService(runtime)

    class Handler(BaseHTTPRequestHandler):
        def reply(self, status, value, content_type="application/json"):
            if isinstance(value, bytes):
                body = value
            else:
                body_text = json.dumps(value, ensure_ascii=False, default=str)
                # Do not echo configured credentials through tool results or errors.
                for name, secret in os.environ.items():
                    if len(secret) >= 8 and any(part in name.upper() for part in
                                              ("TOKEN", "SECRET", "PASSWORD", "API_KEY")):
                        body_text = body_text.replace(secret, "[redacted]")
                body = body_text.encode()
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; "
                             "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
            self.end_headers()
            self.wfile.write(body)

        def authorized(self):
            supplied = self.headers.get("Authorization", "").encode()
            if not hmac.compare_digest(supplied, f"Bearer {token}".encode()):
                self.reply(401, {"error": "Authentication required"})
                return False
            origin = self.headers.get("Origin")
            if origin and urlsplit(origin).netloc != self.headers.get("Host"):
                self.reply(403, {"error": "Cross-origin requests are refused"})
                return False
            return True

        def do_GET(self):
            path = urlsplit(self.path).path
            assets = {"/": ("index.html", "text/html; charset=utf-8"),
                      "/dashboard.js": ("dashboard.js", "text/javascript; charset=utf-8"),
                      "/dashboard.css": ("dashboard.css", "text/css; charset=utf-8")}
            if path in assets:
                filename, mime = assets[path]
                return self.reply(200, (STATIC / filename).read_bytes(), mime)
            if not self.authorized():
                return
            try:
                if path == "/api/status":
                    return self.reply(200, service.snapshot())
                if path == "/api/screen":
                    return self.reply(200, runtime.desktop.capture())
                if path == "/api/windows":
                    return self.reply(200, runtime.desktop.windows())
                if path == "/api/composio/tools":
                    return self.reply(200, {"tools": runtime.composio.list_tools()})
                if path.startswith("/api/tasks/"):
                    return self.reply(200, service.task(path.rsplit("/", 1)[-1]))
                return self.reply(404, {"error": "Unknown endpoint"})
            except (KeyError, ValueError, PermissionError) as exc:
                self.reply(400, {"error": _safe_delivery_detail(str(exc))})
            except Exception as exc:
                self.reply(503, {"error": f"Operation unavailable ({type(exc).__name__})"})

        def do_POST(self):
            if not self.authorized():
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if size <= 0 or size > MAX_BODY:
                    return self.reply(413, {"error": "Request must be between 1 and 65536 bytes"})
                if self.headers.get_content_type() != "application/json":
                    return self.reply(415, {"error": "Use application/json"})
                body = self.rfile.read(size)
                if len(body) != size:
                    raise ValueError("Incomplete request body")
                data = json.loads(body)
                if not isinstance(data, dict):
                    raise ValueError("Request must be a JSON object")
                path = urlsplit(self.path).path
                if path == "/api/tasks":
                    return self.reply(200, service.submit(data))
                if path == "/api/task-action":
                    return self.reply(200, service.action(str(data["id"]), str(data["action"])))
                if path == "/api/desktop/enabled":
                    if not isinstance(data.get("enabled"), bool):
                        raise ValueError("enabled must be true or false")
                    return self.reply(200, {"enabled": runtime.desktop.set_enabled(data["enabled"])})
                if path == "/api/reminders":
                    if data.get("channel") not in runtime.agent.hub.channels():
                        raise ValueError("Select a configured delivery channel")
                    recipient = str(data.get("recipient", "")).strip()
                    item = runtime.schedule.create(str(data.get("text", "")), data.get("due_at", ""),
                        data["channel"], recipient, recipient,
                        daily=bool(data.get("daily", False)), briefing=bool(data.get("briefing", False)))
                    return self.reply(200, item)
                if path == "/api/reminders/cancel":
                    return self.reply(200, runtime.schedule.cancel(str(data["id"])))
                return self.reply(404, {"error": "Unknown endpoint"})
            except (KeyError, ValueError, PermissionError) as exc:
                self.reply(400, {"error": _safe_delivery_detail(str(exc))})
            except Exception as exc:
                self.reply(503, {"error": f"Operation failed ({type(exc).__name__}); inspect task status"})

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    return server
