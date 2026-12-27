import json

from ultron.services.agent_factory import build_persistent_agent
from ultron.services.communication_hub import CommunicationHub, CommunicationMessage
from ultron.services.remote_access import is_remote_owner


def test_owner_grants_are_bound_to_channel_sender_and_conversation(monkeypatch):
    monkeypatch.setenv("WHATSAPP_ALLOWED_SENDERS", "+1 (555) 123-4567")
    monkeypatch.setenv("AGENT_REMOTE_OWNERS", json.dumps([
        {"channel": "telegram", "sender_id": "123", "conversation_id": "123"}]))
    assert is_remote_owner("dashboard", "owner", "owner")
    assert is_remote_owner("whatsapp", "15551234567", "15551234567")
    assert not is_remote_owner("whatsapp", "15551234567", "other-chat")
    assert is_remote_owner("telegram", "123", "123")
    assert not is_remote_owner("telegram", "123", "group-chat")
    assert not is_remote_owner("slack", "123", "123")
    assert not is_remote_owner("telegram", "stranger", "stranger")


def test_untrusted_sender_cannot_stage_or_approve_desktop_action(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_REMOTE_OWNERS", "[]")
    runtime = build_persistent_agent(lambda _: [{"tool": "desktop_open", "args": {
        "target": "notepad"}}], state_path=tmp_path / "tasks.jsonl", hub=CommunicationHub())
    calls = []
    monkeypatch.setattr(runtime.desktop, "perform", lambda *_args: calls.append(True))
    reply = runtime.controller.handle(CommunicationMessage("telegram", "stranger", "stranger", "open notepad"))
    assert "failed" in reply and "owner" in reply
    assert calls == []
    assert runtime.tasks.list()[0].status.value == "failed"
