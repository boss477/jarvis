from contextlib import contextmanager
import threading

import httpx
import pytest

from ultron.services.agent_factory import build_persistent_agent
from ultron.services.communication_hub import CommunicationHub
from ultron.services.control_server import create_control_server, load_control_token

TOKEN = "test-control-key-" + "a" * 32


@contextmanager
def control(tmp_path):
    runtime = build_persistent_agent(lambda _: [{"tool": "respond", "args": {"text": "Hello"}}],
                                     state_path=tmp_path / "tasks.jsonl", hub=CommunicationHub())
    server = create_control_server(runtime, port=0, token=TOKEN)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{server.server_port}", timeout=5) as client:
            yield runtime, client
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


def test_control_endpoints_require_token_and_reject_cross_origin(tmp_path):
    with control(tmp_path) as (_, client):
        assert client.get("/").status_code == 200
        assert client.get("/dashboard.js").status_code == 200
        assert client.get("/dashboard.css").status_code == 200
        for path in ("/api/status", "/api/screen", "/api/windows", "/api/composio/tools"):
            assert client.get(path).status_code == 401
        assert client.post("/api/tasks", json={"prompt": "hello"}).status_code == 401
        assert client.get("/api/status", headers={"Authorization": f"Bearer {TOKEN}",
                                                 "Origin": "https://other.example"}).status_code == 403


def test_desktop_action_cannot_run_before_approval_and_disabled_blocks_it(tmp_path, monkeypatch):
    with control(tmp_path) as (runtime, client):
        client.headers["Authorization"] = f"Bearer {TOKEN}"
        calls = []
        monkeypatch.setattr(runtime.desktop, "perform", lambda action, args: calls.append((action, args)) or "opened")
        result = client.post("/api/tasks", json={"tool": "desktop_open", "args": {"target": "notepad"}}).json()
        task_id = result["task"]["id"]
        assert result["task"]["status"] == "waiting_approval"
        assert "notepad" in result["task"]["approval_prompt"]
        assert calls == []
        approved = client.post("/api/task-action", json={"id": task_id, "action": "approve"}).json()
        assert approved["task"]["status"] == "completed"
        assert calls == [("open", {"target": "notepad"})]
        assert client.post("/api/task-action", json={"id": task_id, "action": "approve"}).status_code == 400
        assert len(calls) == 1
        client.post("/api/desktop/enabled", json={"enabled": False})
        assert not client.get("/api/status").json()["desktop_enabled"]
        assert client.get("/api/screen").status_code == 400


def test_control_task_history_and_input_validation(tmp_path, monkeypatch):
    with control(tmp_path) as (_, client):
        client.headers["Authorization"] = f"Bearer {TOKEN}"
        monkeypatch.setenv("EXAMPLE_API_KEY", "private-test-credential")
        assert client.post("/api/tasks", json={"prompt": "hello"}).json()["reply"] == "Hello"
        state = client.get("/api/status").json()
        assert state["tasks"][0]["status"] == "completed"
        task_id = state["tasks"][0]["id"]
        assert client.post("/api/task-action", json={"id": task_id, "action": "pause"}).status_code == 400
        assert client.post("/api/tasks", json={"tool": "not_registered"}).status_code == 400
        assert client.post("/api/tasks", content="[]", headers={"Content-Type": "application/json"}).status_code == 400
        assert client.post("/api/tasks", content="x" * 65537, headers={"Content-Type": "application/json"}).status_code == 413
        assert client.post("/api/tasks", content="{}", headers={"Content-Type": "text/plain"}).status_code == 415


def test_control_server_refuses_public_bind_and_weak_token(tmp_path):
    with pytest.raises(ValueError, match="loopback"):
        create_control_server(None, host="0.0.0.0", token=TOKEN)
    with pytest.raises(ValueError, match="strong"):
        create_control_server(None, token="weak")


def test_generated_control_token_survives_restart(tmp_path, monkeypatch):
    monkeypatch.delenv("AGENT_CONTROL_TOKEN", raising=False)
    first = load_control_token(tmp_path / "tasks.jsonl")
    assert len(first) >= 32
    assert load_control_token(tmp_path / "tasks.jsonl") == first
    monkeypatch.setenv("AGENT_CONTROL_TOKEN", "weak")
    with pytest.raises(ValueError):
        load_control_token(tmp_path / "tasks.jsonl")
