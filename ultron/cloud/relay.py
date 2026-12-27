"""Ultron cloud relay: reach your PC agent from your phone, even when the PC is off.

A small standalone HTTPS service (deploy it on Render, Fly.io or any VPS; see
docs/CLOUD.md). It never runs anything on your PC by itself; it only queues
messages between paired devices:

    phone (Android companion page)  <->  relay  <->  PC agent host (cloud_link)

* Pairing: the PC asks for a 6-digit code with the relay's admin token; you
  type that code on your phone within 10 minutes and the phone gets its own
  device token. Codes are single use and lock after 5 wrong tries. Tokens are
  stored only as SHA-256 hashes and can be revoked.
* While the PC is online, phone messages are delivered to the PC agent, which
  handles them like WhatsApp messages (same task planner and approvals).
* While the PC is offline, messages wait in the queue and run when it is back.
  If RELAY_LLM_BASE_URL/RELAY_LLM_MODEL are set, questions (not actions) are
  also answered right away by that model, clearly marked as answered in the
  cloud without your PC.

Run:  python -m ultron.cloud.relay   (PORT, RELAY_ADMIN_TOKEN, RELAY_STATE)
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

STATIC = Path(__file__).with_name("static")
MAX_BODY = 64 * 1024
CODE_TTL = 600
OFFLINE_AFTER = float(os.getenv("RELAY_OFFLINE_AFTER", "90"))
_QUESTION = re.compile(r"^\s*(what|when|where|who|why|how|which|is|are|do|does|can|could|should|tell me|explain)\b|\?\s*$", re.I)
_ACTION = re.compile(r"\b(open|click|type|send|delete|move|install|run|start|close|book|buy|pay|post|call|"
                     r"remind|schedule|cancel|approve|deny|shut ?down|restart|lock)\b", re.I)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class RelayState:
    """Devices, pairing codes and message queues, persisted as one JSON file."""

    def __init__(self, path: str | Path | None = None, clock=time.time):
        self.path = Path(path or os.getenv("RELAY_STATE", "relay-state.json"))
        self.clock = clock
        self.lock = threading.RLock()
        self.cond = threading.Condition(self.lock)
        self.data = {"devices": {}, "codes": {}, "to_pc": [], "to_phone": [], "pc_seen": 0.0}
        if self.path.exists():
            try:
                self.data.update(json.loads(self.path.read_text(encoding="utf-8")))
            except ValueError:
                pass

    def save(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(self.data), encoding="utf-8")
        os.replace(tmp, self.path)

    # ---- pairing ----
    def start_pairing(self, role: str, name: str = "") -> str:
        if role not in {"pc", "phone"}:
            raise ValueError("role must be pc or phone")
        with self.lock:
            now = self.clock()
            self.data["codes"] = {c: v for c, v in self.data["codes"].items() if v["expires"] > now}
            code = f"{secrets.randbelow(10**6):06d}"
            while code in self.data["codes"]:
                code = f"{secrets.randbelow(10**6):06d}"
            self.data["codes"][code] = {"role": role, "name": name[:60], "expires": now + CODE_TTL, "fails": 0}
            self.save()
            return code

    def claim(self, code: str, name: str) -> dict:
        code = re.sub(r"\D", "", code or "")
        with self.lock:
            entry = self.data["codes"].get(code)
            if not entry or entry["expires"] <= self.clock():
                # count a failure against every live code so guessing burns them all
                for other in self.data["codes"].values():
                    other["fails"] += 1
                self.data["codes"] = {c: v for c, v in self.data["codes"].items() if v["fails"] < 5}
                self.save()
                raise PermissionError("That code is wrong or expired")
            del self.data["codes"][code]
            token = secrets.token_urlsafe(32)
            device_id = "dev_" + uuid.uuid4().hex[:10]
            self.data["devices"][device_id] = {"role": entry["role"], "name": (name or entry["name"])[:60],
                                               "hash": _hash(token), "created": self.clock(), "seen": 0.0}
            self.save()
            return {"device_id": device_id, "token": token, "role": entry["role"]}

    def device(self, token: str) -> tuple[str, dict] | None:
        if not token:
            return None
        digest = _hash(token)
        with self.lock:
            for device_id, info in self.data["devices"].items():
                if hmac.compare_digest(info["hash"], digest):
                    info["seen"] = self.clock()
                    if info["role"] == "pc":
                        self.data["pc_seen"] = info["seen"]
                    return device_id, info
        return None

    def revoke(self, device_id: str) -> bool:
        with self.lock:
            removed = self.data["devices"].pop(device_id, None) is not None
            self.save()
            return removed

    def pc_online(self) -> bool:
        return self.clock() - float(self.data.get("pc_seen", 0)) < OFFLINE_AFTER

    # ---- messages ----
    def from_phone(self, device_id: str, text: str) -> dict:
        msg = {"id": "msg_" + uuid.uuid4().hex[:12], "from": device_id, "text": text[:4000], "at": self.clock()}
        with self.cond:
            self.data["to_pc"].append(msg)
            del self.data["to_pc"][:-500]
            self.save()
            self.cond.notify_all()
        return msg

    def drop(self, msg_id: str):
        with self.lock:
            self.data["to_pc"] = [m for m in self.data["to_pc"] if m["id"] != msg_id]
            self.save()

    def to_phone(self, device_id: str, text: str, kind: str = "reply") -> dict:
        msg = {"id": "msg_" + uuid.uuid4().hex[:12], "to": device_id, "text": text[:4000], "kind": kind,
               "at": self.clock()}
        with self.lock:
            self.data["to_phone"].append(msg)
            del self.data["to_phone"][:-1000]
            self.save()
        return msg

    def take_for_pc(self, wait: float = 0.0) -> list[dict]:
        with self.cond:
            if not self.data["to_pc"] and wait > 0:
                self.cond.wait(wait)
            batch, self.data["to_pc"] = self.data["to_pc"][:20], self.data["to_pc"][20:]
            if batch:
                self.save()
            return batch

    def phone_inbox(self, device_id: str, since: float) -> list[dict]:
        with self.lock:
            return [m for m in self.data["to_phone"] if m["to"] in {device_id, "*"} and m["at"] > since]

    def phones(self) -> list[str]:
        with self.lock:
            return [d for d, info in self.data["devices"].items() if info["role"] == "phone"]


def cloud_answer(text: str) -> str | None:
    """Answer a question with RELAY_LLM_* while the PC is offline. Never for actions."""
    base, model = os.getenv("RELAY_LLM_BASE_URL", "").rstrip("/"), os.getenv("RELAY_LLM_MODEL", "")
    if not base or not model or not _QUESTION.search(text) or _ACTION.search(text):
        return None
    import httpx
    resp = httpx.post(f"{base}/chat/completions", timeout=30,
                      headers={"Authorization": f"Bearer {os.getenv('RELAY_LLM_API_KEY', '')}"},
                      json={"model": model, "max_tokens": 500, "temperature": 0.3, "messages": [
                          {"role": "system", "content": "You are Ultron answering from the cloud while the "
                           "user's PC is offline. You have no access to their files, accounts or PC. Be brief."},
                          {"role": "user", "content": text}]})
    resp.raise_for_status()
    return str(resp.json()["choices"][0]["message"]["content"]).strip()[:2000]


def create_relay_server(state: RelayState, *, host="0.0.0.0", port=8080, admin_token: str | None = None,
                        answer=cloud_answer):
    admin_token = admin_token if admin_token is not None else os.getenv("RELAY_ADMIN_TOKEN", "")
    if len(admin_token) < 32:
        raise ValueError("Set RELAY_ADMIN_TOKEN to at least 32 random characters")
    attempts: dict[str, list[float]] = {}

    class Handler(BaseHTTPRequestHandler):
        server_version = "UltronRelay/1"

        def reply(self, status, value, content_type="application/json"):
            body = value if isinstance(value, bytes) else json.dumps(value).encode()
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'")
            self.end_headers()
            self.wfile.write(body)

        def body(self):
            size = int(self.headers.get("Content-Length", "0") or 0)
            if not 0 <= size <= MAX_BODY:
                raise ValueError("Request too large")
            data = json.loads(self.rfile.read(size) or b"{}")
            if not isinstance(data, dict):
                raise ValueError("Expected a JSON object")
            return data

        def bearer(self):
            value = self.headers.get("Authorization", "")
            return value[7:].strip() if value.startswith("Bearer ") else ""

        def who(self, role=None):
            found = state.device(self.bearer())
            if not found or (role and found[1]["role"] != role):
                self.reply(401, {"error": "Not paired"})
                return None
            return found

        def limited(self) -> bool:
            ip = self.headers.get("X-Forwarded-For", self.client_address[0]).split(",")[0].strip()
            now = time.time()
            recent = [t for t in attempts.get(ip, []) if now - t < 600]
            attempts[ip] = recent + [now]
            return len(recent) >= 10

        def do_GET(self):
            path = urlsplit(self.path).path
            assets = {"/": "index.html", "/app.js": "app.js", "/app.css": "app.css",
                      "/manifest.webmanifest": "manifest.webmanifest", "/sw.js": "sw.js", "/icon.svg": "icon.svg"}
            if path in assets:
                types = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                         ".css": "text/css; charset=utf-8", ".webmanifest": "application/manifest+json",
                         ".svg": "image/svg+xml"}
                name = assets[path]
                return self.reply(200, (STATIC / name).read_bytes(), types[Path(name).suffix])
            if path == "/healthz":
                return self.reply(200, {"ok": True})
            if path == "/api/status":
                found = self.who()
                if found:
                    self.reply(200, {"device": found[0], "role": found[1]["role"], "pc_online": state.pc_online(),
                                     "queued": len(state.data["to_pc"])})
                return
            if path == "/api/inbox":
                found = self.who("phone")
                if found:
                    query = dict(p.split("=", 1) for p in urlsplit(self.path).query.split("&") if "=" in p)
                    try:
                        since = float(query.get("since", "0"))
                    except ValueError:
                        since = 0.0
                    self.reply(200, {"messages": state.phone_inbox(found[0], since), "pc_online": state.pc_online()})
                return
            if path == "/api/pc/next":
                if self.who("pc"):
                    self.reply(200, {"messages": state.take_for_pc(wait=0)})
                return
            self.reply(404, {"error": "Unknown endpoint"})

        def do_POST(self):
            path = urlsplit(self.path).path
            try:
                data = self.body()
                if path == "/api/pair/start":
                    if not hmac.compare_digest(self.bearer(), admin_token):
                        found = state.device(self.bearer())
                        if not found or found[1]["role"] != "pc" or data.get("role") != "phone":
                            return self.reply(401, {"error": "Admin token or paired PC required"})
                    code = state.start_pairing(str(data.get("role", "phone")), str(data.get("name", "")))
                    return self.reply(200, {"code": code, "expires_in": CODE_TTL})
                if path == "/api/pair/claim":
                    if self.limited():
                        return self.reply(429, {"error": "Too many attempts; wait 10 minutes"})
                    return self.reply(200, state.claim(str(data.get("code", "")), str(data.get("name", ""))))
                if path == "/api/messages":
                    found = self.who("phone")
                    if not found:
                        return
                    text = str(data.get("text", "")).strip()
                    if not text:
                        raise ValueError("Message text is required")
                    msg = state.from_phone(found[0], text)
                    online = state.pc_online()
                    note = None
                    if not online:
                        try:
                            note = answer(text)
                        except Exception:
                            note = None
                        if note:
                            state.drop(msg["id"])
                            state.to_phone(found[0], note + "\n(Answered in the cloud; your PC is offline.)", "cloud")
                        else:
                            state.to_phone(found[0], "Your PC is offline. I'll run this when it's back.", "queued")
                    return self.reply(200, {"id": msg["id"], "pc_online": online, "answered_in_cloud": bool(note)})
                if path == "/api/pc/reply":
                    found = self.who("pc")
                    if not found:
                        return
                    target = str(data.get("to", ""))
                    targets = state.phones() if target in {"*", ""} else [target]
                    for device_id in targets:
                        if device_id in state.data["devices"]:
                            state.to_phone(device_id, str(data.get("text", ""))[:4000], str(data.get("kind", "reply")))
                    return self.reply(200, {"ok": True, "delivered": len(targets)})
                if path == "/api/devices/revoke":
                    found = state.device(self.bearer())
                    if not (hmac.compare_digest(self.bearer(), admin_token) or (found and found[1]["role"] == "pc")):
                        return self.reply(401, {"error": "Admin token or paired PC required"})
                    return self.reply(200, {"revoked": state.revoke(str(data.get("device_id", "")))})
                return self.reply(404, {"error": "Unknown endpoint"})
            except PermissionError as exc:
                return self.reply(403, {"error": str(exc)})
            except (ValueError, json.JSONDecodeError) as exc:
                return self.reply(400, {"error": str(exc)[:200]})

        def log_message(self, *_args):
            pass

    return ThreadingHTTPServer((host, port), Handler)


if __name__ == "__main__":
    server = create_relay_server(RelayState(), host=os.getenv("HOST", "0.0.0.0"), port=int(os.getenv("PORT", "8080")))
    print(f"Ultron relay on :{server.server_port}")
    server.serve_forever()
