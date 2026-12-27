from datetime import datetime, timedelta, timezone
import threading

import pytest

from ultron.services.agent_schedule import AgentSchedule
from ultron.services.communication_hub import CommunicationHub, DeliveryResult
from ultron.services.remote_gateway import IncomingMessage
from ultron.services.task_manager import TaskManager

NOW = datetime(2030, 1, 1, 9, tzinfo=timezone.utc)


def setup_schedule(tmp_path):
    class Adapter:
        name = "whatsapp"
        def __init__(self): self.sent = []
        def poll(self): return []
        def send_message(self, recipient, text):
            self.sent.append((recipient, text))
            return DeliveryResult(self.name, recipient, True)
    hub = CommunicationHub()
    adapter = Adapter()
    hub.register(adapter)
    tasks = TaskManager(tmp_path / "tasks.jsonl")
    return AgentSchedule(tmp_path / "schedule.jsonl", tasks, hub), adapter


def test_reminder_survives_restart_and_is_delivered_once(tmp_path):
    schedule, adapter = setup_schedule(tmp_path)
    schedule.create("review report", (NOW + timedelta(minutes=1)).isoformat(),
                    "whatsapp", "u", "u", now=NOW)
    reloaded = AgentSchedule(schedule.path, schedule.tasks, schedule.hub)
    reloaded.tick(NOW)
    assert adapter.sent == []
    reloaded.tick(NOW + timedelta(minutes=2))
    reloaded.tick(NOW + timedelta(minutes=3))
    assert adapter.sent == [("u", "Reminder: review report")]
    assert reloaded.list()[0]["status"] == "delivered"


def test_daily_brief_is_scoped_and_skips_missed_days(tmp_path):
    schedule, adapter = setup_schedule(tmp_path)
    schedule.tasks.create("my report", [{"tool": "send"}], origin_channel="whatsapp",
                          origin_sender_id="u", origin_conversation_id="u")
    schedule.tasks.create("private other report", [{"tool": "send"}], origin_channel="whatsapp",
                          origin_sender_id="other", origin_conversation_id="other")
    schedule.create("brief", (NOW + timedelta(minutes=1)).isoformat(), "whatsapp", "u", "u",
                    daily=True, briefing=True, now=NOW)
    schedule.tick(NOW + timedelta(days=3))
    assert len(adapter.sent) == 1
    assert "my report" in adapter.sent[0][1]
    assert "private other" not in adapter.sent[0][1]
    assert schedule.list()[0]["status"] == "scheduled"
    assert datetime.fromisoformat(schedule.list()[0]["due_at"]) > NOW + timedelta(days=3)


def test_cancel_and_reminder_command_ownership(tmp_path):
    schedule, adapter = setup_schedule(tmp_path)
    item = schedule.create("hello", (NOW + timedelta(minutes=1)).isoformat(), "whatsapp", "u", "u", now=NOW)
    denied = schedule.command(IncomingMessage("whatsapp", "other", f"/unremind {item['id']}"))
    assert not denied["ok"]
    assert "hello" not in schedule.command(IncomingMessage("whatsapp", "other", "/reminders"))["reply"]
    assert schedule.command(IncomingMessage("whatsapp", "u", f"/unremind {item['id']}"))["ok"]
    schedule.tick(NOW + timedelta(minutes=2))
    assert adapter.sent == []


def test_timezone_and_future_timestamp_required(tmp_path):
    schedule, _ = setup_schedule(tmp_path)
    for value in ("2030-01-01T10:00:00", "nonsense", NOW.isoformat()):
        with pytest.raises(ValueError):
            schedule.create("x", value, "whatsapp", "u", "u", now=NOW)


def test_completion_notifications_not_repeated_after_restart(tmp_path):
    schedule, adapter = setup_schedule(tmp_path)
    task = schedule.tasks.create("real task", [{"tool": "desktop_open"}], origin_channel="whatsapp",
                                  origin_sender_id="u", origin_conversation_id="u")
    schedule.tasks.start(task.id)
    schedule.tasks.checkpoint(task.id, success=True, result="opened")
    schedule.tick(NOW)
    schedule.tick(NOW)
    assert len(adapter.sent) == 1
    assert "completed" in adapter.sent[0][1]
    reloaded = AgentSchedule(schedule.path, schedule.tasks, schedule.hub)
    reloaded.tick(NOW)
    assert len(adapter.sent) == 1


def test_inflight_reminder_is_not_replayed_after_crash(tmp_path):
    schedule, adapter = setup_schedule(tmp_path)
    item = schedule.create("hello", (NOW + timedelta(minutes=1)).isoformat(), "whatsapp", "u", "u", now=NOW)
    schedule.items[item["id"]].status = "delivering"
    schedule._save(schedule.items[item["id"]])
    reloaded = AgentSchedule(schedule.path, schedule.tasks, schedule.hub)
    reloaded.tick(NOW + timedelta(minutes=2))
    assert reloaded.list()[0]["status"] == "uncertain"
    assert adapter.sent == []


def test_concurrent_ticks_do_not_send_reminder_twice(tmp_path):
    schedule, adapter = setup_schedule(tmp_path)
    schedule.create("hello", (NOW + timedelta(minutes=1)).isoformat(), "whatsapp", "u", "u", now=NOW)
    threads = [threading.Thread(target=schedule.tick, args=(NOW + timedelta(minutes=2),)) for _ in range(4)]
    for thread in threads: thread.start()
    for thread in threads: thread.join(5)
    assert len(adapter.sent) == 1


def test_webhook_redelivery_does_not_create_duplicate_reminder(tmp_path):
    schedule, _ = setup_schedule(tmp_path)
    text = "/remind 2030-01-02T09:00:00+05:30 review report"
    message = IncomingMessage("whatsapp", "u", text, message_id="provider-message-1")
    first = schedule.command(message)
    second = schedule.command(message)
    assert first == second
    assert len(schedule.list()) == 1


def test_crash_quarantines_only_attempted_delivery(tmp_path, monkeypatch):
    schedule, adapter = setup_schedule(tmp_path)
    for text in ("first", "second"):
        schedule.create(text, (NOW + timedelta(minutes=1)).isoformat(),
                        "whatsapp", "u", "u", now=NOW)
    class SimulatedCrash(BaseException): pass
    original_send = schedule.hub.send
    def crash(*_args): raise SimulatedCrash()
    monkeypatch.setattr(schedule.hub, "send", crash)
    with pytest.raises(SimulatedCrash): schedule.tick(NOW + timedelta(minutes=2))
    monkeypatch.setattr(schedule.hub, "send", original_send)
    recovered = AgentSchedule(schedule.path, schedule.tasks, schedule.hub)
    assert [item["status"] for item in recovered.list()] == ["uncertain", "scheduled"]
    recovered.tick(NOW + timedelta(minutes=2))
    assert adapter.sent == [("u", "Reminder: second")]
