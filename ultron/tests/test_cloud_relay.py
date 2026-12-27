import json
import threading
import time

import httpx
import pytest

from ultron.cloud.relay import RelayState, create_relay_server
from ultron.services.cloud_link import CloudAdapter

ADMIN = "a" * 40


@pytest.fixture
def relay(tmp_path):
    state = RelayState(tmp_path / "relay.json")
    answers = {}
    server = create_relay_server(state, host="127.0.0.1", port=0, admin_token=ADMIN,
                                 answer=lambda text: answers.get("value"))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}"
    yield url, state, answers
    server.shutdown()
    server.server_close()


def call(url, path, token="", body=None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    if body is None:
        return httpx.get(url + path, headers=headers)
    return httpx.post(url + path, headers=headers, json=body)


def pair(url, role, starter=ADMIN):
    code = call(url, "/api/pair/start", starter, {"role": role}).json()["code"]
    return call(url, "/api/pair/claim", "", {"code": code, "name": role}).json()


def test_requires_strong_admin_token(tmp_path):
    with pytest.raises(ValueError):
        create_relay_server(RelayState(tmp_path / "x.json"), port=0, admin_token="short")


def test_pairing_codes_are_single_use_and_lock_after_guesses(relay):
    url, state, _ = relay
    assert call(url, "/api/pair/start", "wrong", {"role": "phone"}).status_code == 401
    code = call(url, "/api/pair/start", ADMIN, {"role": "phone"}).json()["code"]
    assert len(code) == 6
    ok = call(url, "/api/pair/claim", "", {"code": code})
    assert ok.status_code == 200 and ok.json()["role"] == "phone"
    assert call(url, "/api/pair/claim", "", {"code": code}).status_code == 403   # single use
    live = call(url, "/api/pair/start", ADMIN, {"role": "phone"}).json()["code"]
    for guess in range(5):
        call(url, "/api/pair/claim", "", {"code": f"{(int(live) + guess + 1) % 10**6:06d}"})
    assert call(url, "/api/pair/claim", "", {"code": live}).status_code in {403, 429}  # burned
    saved = json.loads(state.path.read_text())
    assert all(ok.json()["token"] not in json.dumps(d) for d in saved["devices"].values())  # hashes only


def test_phone_to_pc_round_trip_and_offline_queue(relay):
    url, state, answers = relay
    pc = pair(url, "pc")
    phone_code = call(url, "/api/pair/start", pc["token"], {"role": "phone"}).json()["code"]  # PC can invite phones
    phone = call(url, "/api/pair/claim", "", {"code": phone_code}).json()
    assert call(url, "/api/pair/start", phone["token"], {"role": "phone"}).status_code == 401  # phones can't
    assert call(url, "/api/pc/next", phone["token"]).status_code == 401
    assert call(url, "/api/messages", "nope", {"text": "hi"}).status_code == 401

    # PC not seen recently: offline, message queued and the phone is told
    state.data["pc_seen"] = 0
    sent = call(url, "/api/messages", phone["token"], {"text": "open notepad"}).json()
    assert sent["pc_online"] is False and not sent["answered_in_cloud"]
    inbox = call(url, f"/api/inbox?since=0", phone["token"]).json()["messages"]
    assert "PC is offline" in inbox[-1]["text"]

    # PC comes online, takes the queued command, replies
    adapter = CloudAdapter(url, pc["token"], min_interval=0)
    msgs = adapter.poll()
    assert [m.text for m in msgs] == ["open notepad"] and msgs[0].channel == "cloud"
    assert adapter.send_message(msgs[0].conversation_id, "Opened Notepad.").ok
    assert call(url, "/api/status", phone["token"]).json()["pc_online"] is True
    inbox = call(url, "/api/inbox?since=0", phone["token"]).json()["messages"]
    assert inbox[-1]["text"] == "Opened Notepad."
    assert adapter.send_message("*", "Heads up: interview at 3").ok  # broadcast alert to phones
    assert call(url, "/api/inbox?since=0", phone["token"]).json()["messages"][-1]["kind"] == "alert"

    # revoke the phone from the PC
    assert call(url, "/api/devices/revoke", pc["token"], {"device_id": phone["device_id"]}).json()["revoked"]
    assert call(url, "/api/inbox", phone["token"]).status_code == 401


def test_cloud_answers_questions_while_pc_offline(relay):
    url, state, answers = relay
    phone = pair(url, "phone")
    answers["value"] = "Paris is the capital of France."
    sent = call(url, "/api/messages", phone["token"], {"text": "what is the capital of France?"}).json()
    assert sent["answered_in_cloud"] and state.data["to_pc"] == []
    assert "Answered in the cloud" in call(url, "/api/inbox", phone["token"]).json()["messages"][-1]["text"]


def test_cloud_answer_never_handles_actions(monkeypatch):
    from ultron.cloud.relay import cloud_answer
    monkeypatch.setenv("RELAY_LLM_BASE_URL", "http://127.0.0.1:9/v1")
    monkeypatch.setenv("RELAY_LLM_MODEL", "m")
    assert cloud_answer("can you send the report to Priya?") is None
    assert cloud_answer("open chrome") is None


def test_pwa_served_with_csp(relay):
    url, _, _ = relay
    page = httpx.get(url + "/")
    assert page.status_code == 200 and "Pair this phone" in page.text
    assert "script-src 'self'" in page.headers["content-security-policy"]
    assert httpx.get(url + "/manifest.webmanifest").json()["display"] == "standalone"
    assert httpx.get(url + "/sw.js").status_code == 200


def test_adapter_registered_only_when_configured(monkeypatch, tmp_path):
    from ultron.services.communication_hub import build_default_hub
    monkeypatch.delenv("RELAY_URL", raising=False)
    assert "cloud" not in build_default_hub().channels()
    monkeypatch.setenv("RELAY_URL", "http://example.com")  # plain http to a remote host is refused
    monkeypatch.setenv("RELAY_DEVICE_TOKEN", "t")
    assert "cloud" not in build_default_hub().channels()
    monkeypatch.setenv("RELAY_URL", "https://relay.example.com")
    assert "cloud" in build_default_hub().channels()
