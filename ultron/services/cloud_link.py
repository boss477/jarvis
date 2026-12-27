"""Connect the PC agent host to the Ultron cloud relay (phase 8).

The relay (ultron/cloud/relay.py) queues messages from your paired phone. This
adapter lets the persistent agent poll them like WhatsApp messages and send
replies and alerts back. Use `cloud:*` as MONITOR_NOTIFY / OWNER_NOTIFY to send
alerts to every paired phone.

    uv run python -m ultron.services.cloud_link pair-pc      # once, needs RELAY_ADMIN_TOKEN
    uv run python -m ultron.services.cloud_link pair-phone   # prints a 6-digit code for the phone
    uv run python -m ultron.services.cloud_link status
    uv run python -m ultron.services.cloud_link revoke dev_123abc

Settings: RELAY_URL (https://...), RELAY_DEVICE_TOKEN or the token file
agent-state/relay-token written by pair-pc.
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import httpx
from loguru import logger

from .communication_hub import CommunicationMessage, DeliveryResult

STATE = Path(__file__).resolve().parents[2] / "agent-state"


def relay_url() -> str:
    url = os.getenv("RELAY_URL", "").strip().rstrip("/")
    local = url.startswith(("http://127.0.0.1", "http://localhost"))
    if url and not (url.startswith("https://") or local):
        raise ValueError("RELAY_URL must be https:// (or http://127.0.0.1 for testing)")
    return url


def token_path() -> Path:
    return Path(os.getenv("RELAY_TOKEN_PATH") or STATE / "relay-token")


def device_token() -> str:
    token = os.getenv("RELAY_DEVICE_TOKEN", "").strip()
    if token:
        return token
    try:
        return token_path().read_text(encoding="utf-8").strip()
    except OSError:
        return ""


class CloudAdapter:
    """CommunicationHub adapter for the relay: poll() phone messages, send_message() replies."""

    name = "cloud"

    def __init__(self, url: str, token: str, *, client: httpx.Client | None = None, min_interval: float = 3.0):
        self.url = url
        self.token = token
        self.client = client or httpx.Client(timeout=10, follow_redirects=False)
        self.min_interval = min_interval
        self._last = 0.0
        self.online = False

    def _headers(self):
        return {"Authorization": f"Bearer {self.token}"}

    def poll(self) -> list[CommunicationMessage]:
        now = time.monotonic()
        if now - self._last < self.min_interval:
            return []
        self._last = now
        try:
            resp = self.client.get(f"{self.url}/api/pc/next", headers=self._headers())
            resp.raise_for_status()
            rows = resp.json().get("messages", [])
            self.online = True
        except Exception as exc:
            if self.online:
                logger.warning(f"[cloud] relay unreachable ({type(exc).__name__})")
            self.online = False
            return []
        return [CommunicationMessage(channel="cloud", conversation_id=str(r["from"]), sender_id=str(r["from"]),
                                     text=str(r.get("text", "")), message_id=str(r["id"]),
                                     metadata={"source": "cloud relay"})
                for r in rows if r.get("from") and r.get("id")]

    def send_message(self, conversation_id: str, text: str) -> DeliveryResult:
        try:
            resp = self.client.post(f"{self.url}/api/pc/reply", headers=self._headers(),
                                    json={"to": conversation_id, "text": text,
                                          "kind": "alert" if conversation_id == "*" else "reply"})
            resp.raise_for_status()
            return DeliveryResult("cloud", conversation_id, True, detail="delivered to relay")
        except Exception as exc:
            return DeliveryResult("cloud", conversation_id, False, detail=f"relay error ({type(exc).__name__})")


def build_cloud_adapter() -> CloudAdapter | None:
    try:
        url = relay_url()
    except ValueError as exc:
        logger.warning(str(exc))
        return None
    token = device_token()
    if not url or not token:
        return None
    return CloudAdapter(url, token)


def _post(path: str, token: str, body: dict) -> dict:
    resp = httpx.post(relay_url() + path, json=body, timeout=20,
                      headers={"Authorization": f"Bearer {token}"} if token else {})
    if resp.status_code >= 400:
        raise SystemExit(f"Relay refused: {resp.json().get('error', resp.status_code)}")
    return resp.json()


def main(argv: list[str]) -> int:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parents[1] / ".env")
    if not relay_url():
        print("Set RELAY_URL in ultron/.env to your relay's https address first.")
        return 2
    command = argv[0] if argv else "status"
    if command == "pair-pc":
        admin = os.getenv("RELAY_ADMIN_TOKEN", "")
        if not admin:
            print("Set RELAY_ADMIN_TOKEN (the value you gave the relay) to pair this PC.")
            return 2
        code = _post("/api/pair/start", admin, {"role": "pc", "name": os.getenv("COMPUTERNAME", "PC")})["code"]
        result = _post("/api/pair/claim", "", {"code": code, "name": os.getenv("COMPUTERNAME", "PC")})
        path = token_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(result["token"], encoding="utf-8")
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        print(f"PC paired as {result['device_id']}. Token saved to {path}. Restart the agent host.")
        print("You can now remove RELAY_ADMIN_TOKEN from this PC's .env.")
        return 0
    token = device_token()
    if not token:
        print("This PC isn't paired yet. Run: uv run python -m ultron.services.cloud_link pair-pc")
        return 2
    if command == "pair-phone":
        code = _post("/api/pair/start", token, {"role": "phone", "name": "phone"})["code"]
        print(f"Open {relay_url()}/ on your phone and enter {code} within 10 minutes.")
        return 0
    if command == "revoke" and len(argv) > 1:
        print("Revoked." if _post("/api/devices/revoke", token, {"device_id": argv[1]})["revoked"] else "No such device.")
        return 0
    resp = httpx.get(relay_url() + "/api/status", timeout=20, headers={"Authorization": f"Bearer {token}"})
    print(resp.json())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
