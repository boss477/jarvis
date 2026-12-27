"""Durable reminders, daily task briefs, and task completion notifications."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
import threading
import uuid

from .jsonl_store import append_jsonl_record, read_jsonl_records


def parse_due(value):
    try:
        due = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("Use an ISO timestamp with timezone, e.g. 2026-10-23T09:00:00+05:30") from exc
    if due.tzinfo is None:
        raise ValueError("Reminder timestamps must include a timezone")
    return due


@dataclass
class Reminder:
    id: str
    text: str
    due_at: str
    channel: str
    sender_id: str
    conversation_id: str
    daily: bool = False
    briefing: bool = False
    status: str = "scheduled"
    error: str = ""
    source_id: str = ""


class AgentSchedule:
    def __init__(self, path, tasks, hub):
        self.path = Path(path)
        self.tasks, self.hub = tasks, hub
        self._lock = threading.RLock()
        self.items = {}
        self.notifications = {}
        self.extra_brief = None  # e.g. AppMonitor.digest: inbox, calendar, follow-ups
        first_start = not self.path.exists()
        for row in read_jsonl_records(self.path):
            if row.get("kind") == "notification":
                self.notifications[row["task_id"]] = row["status"]
            else:
                item = Reminder(**row)
                if item.status == "delivering":
                    item.status = "uncertain"
                    item.error = "Host stopped during delivery; verify before scheduling again"
                self.items[item.id] = item
        if first_start:
            for task in self.tasks.list():
                if task.status.value in {"completed", "failed", "cancelled"}:
                    self.notifications[task.id] = "historical"
                    append_jsonl_record(self.path, {"kind": "notification", "task_id": task.id,
                                                   "status": "historical"})

    def _save(self, item):
        append_jsonl_record(self.path, asdict(item))

    def create(self, text, due_at, channel, sender_id, conversation_id, *, daily=False,
               briefing=False, now=None, source_id=""):
        with self._lock:
            if source_id:
                existing = next((item for item in self.items.values() if item.source_id == source_id
                                 and (item.channel, item.sender_id, item.conversation_id) ==
                                 (channel, sender_id, conversation_id)), None)
                if existing:
                    return asdict(existing)
        due = parse_due(due_at)
        if due <= (now or datetime.now(timezone.utc)):
            raise ValueError("Reminder must be scheduled in the future")
        if not str(text).strip() or not all((channel, sender_id, conversation_id)):
            raise ValueError("Reminder text and delivery destination are required")
        item = Reminder(uuid.uuid4().hex[:12], str(text).strip()[:2000], due.isoformat(),
                        channel, sender_id, conversation_id, bool(daily), bool(briefing),
                        source_id=source_id)
        with self._lock:
            if source_id:
                existing = next((old for old in self.items.values() if old.source_id == source_id
                                 and (old.channel, old.sender_id, old.conversation_id) ==
                                 (channel, sender_id, conversation_id)), None)
                if existing:
                    return asdict(existing)
            self.items[item.id] = item
            self._save(item)
        return asdict(item)

    def list(self, owner=None):
        with self._lock:
            return [asdict(item) for item in self.items.values() if owner is None or
                    (item.channel, item.sender_id, item.conversation_id) == owner]

    def cancel(self, reminder_id, owner=None):
        with self._lock:
            item = self.items[reminder_id]
            if owner and (item.channel, item.sender_id, item.conversation_id) != owner:
                raise PermissionError("Reminder belongs to another conversation")
            item.status = "cancelled"
            self._save(item)
            return asdict(item)

    def brief(self, owner=None):
        tasks = [task for task in self.tasks.list() if owner is None or
                 (task.origin_channel, task.origin_sender_id, task.origin_conversation_id) == owner]
        active = [task for task in tasks if task.status.value in
                  {"queued", "running", "paused", "waiting_approval"}]
        lines = [f"Ultron task briefing: {len(active)} active task(s)."]
        for task in sorted(active, key=lambda task: task.updated_at, reverse=True)[:10]:
            lines.append(f"{task.id}: {task.status.value} — {task.prompt[:160]}")
        recent = sorted((task for task in tasks if task.status.value in {"completed", "failed"}),
                        key=lambda task: task.updated_at, reverse=True)[:5]
        for task in recent:
            lines.append(f"Recent {task.status.value}: {task.prompt[:160]} ({task.id})")
        if self.extra_brief:
            try:
                lines.append(self.extra_brief())
            except Exception:
                lines.append("Inbox and calendar summary unavailable.")
        return "\n".join(lines)[:3500]

    def tick(self, now=None):
        now = now or datetime.now(timezone.utc)
        # Claim each delivery immediately before sending it. A crash must not
        # quarantine other due reminders that were never attempted.
        with self._lock:
            due = [item for item in self.items.values() if item.status == "scheduled"
                   and parse_due(item.due_at) <= now]
        for item in due:
            with self._lock:
                if item.status != "scheduled" or parse_due(item.due_at) > now:
                    continue
                item.status = "delivering"
                self._save(item)
            owner = (item.channel, item.sender_id, item.conversation_id)
            text = self.brief(owner) if item.briefing else "Reminder: " + item.text
            try:
                result = self.hub.send(item.channel, item.conversation_id, text)
                ok = result.ok
                error = "" if ok else result.detail
            except Exception:
                ok, error = False, "Delivery failed; inspect provider before scheduling again"
            with self._lock:
                # Cancellation during an in-flight send must not re-enable a daily reminder.
                if item.status != "cancelled":
                    item.status, item.error = ("delivered" if ok else "failed"), error
                    if ok and item.daily:
                        next_due = parse_due(item.due_at)
                        days = max(1, (now - next_due).days + 1)
                        item.due_at = (next_due + timedelta(days=days)).isoformat()
                        item.status = "scheduled"
                self._save(item)
        self._notify_tasks()

    def _notify_tasks(self):
        for task in self.tasks.list():
            if task.status.value not in {"completed", "failed"} or not all((
                    task.origin_channel, task.origin_sender_id, task.origin_conversation_id)):
                continue
            if task.origin_channel not in self.hub.channels():
                continue
            # Ordinary chat replies are already delivered by the message gateway.
            if not any(step.tool != "respond" for step in task.steps):
                continue
            with self._lock:
                if task.id in self.notifications:
                    continue
                self.notifications[task.id] = "claimed"
                append_jsonl_record(self.path, {"kind": "notification", "task_id": task.id,
                                               "status": "claimed"})
            summary = self.tasks.summary(task.id)
            text = f"Task {task.id} {task.status.value}: {task.prompt[:240]}"
            if summary["error"]:
                text += "\nLast error: " + summary["error"][:500]
            try:
                result = self.hub.send(task.origin_channel, task.origin_conversation_id, text)
                status = "sent" if result.ok else "failed"
            except Exception:
                status = "uncertain"
            with self._lock:
                self.notifications[task.id] = status
                append_jsonl_record(self.path, {"kind": "notification", "task_id": task.id,
                                               "status": status})

    def command(self, message):
        parts = message.text.strip().split(maxsplit=1)
        command = parts[0].lower() if parts else ""
        rest = parts[1] if len(parts) > 1 else ""
        owner = (message.channel, message.sender_id, message.conversation_id or message.sender_id)
        if command not in {"/tasks", "/history", "/brief", "/remind", "/dailybrief",
                           "/reminders", "/unremind"}:
            return None
        try:
            if command in {"/tasks", "/history"}:
                items = [task for task in self.tasks.list() if
                         (task.origin_channel, task.origin_sender_id, task.origin_conversation_id) == owner]
                if command == "/tasks":
                    items = [task for task in items if task.status.value not in
                             {"completed", "failed", "cancelled"}]
                items.sort(key=lambda task: task.updated_at, reverse=True)
                reply = "\n".join(f"{task.id}: {task.status.value} — {task.prompt[:120]}"
                                  for task in items[:20]) or "No matching tasks."
            elif command == "/brief":
                reply = self.brief(owner)
            elif command == "/reminders":
                reply = "\n".join(f"{item['id']}: {item['status']} at {item['due_at']} — {item['text']}"
                                  for item in self.list(owner)[-20:]) or "No reminders."
            elif command == "/unremind":
                self.cancel(rest.strip(), owner)
                reply = "Reminder cancelled."
            else:
                if command == "/dailybrief":
                    due_at, text = rest.strip(), "Daily task briefing"
                else:
                    due_at, text = rest.split(maxsplit=1)
                item = self.create(text, due_at, *owner, daily=command == "/dailybrief",
                                   briefing=command == "/dailybrief", source_id=message.message_id)
                reply = f"Reminder {item['id']} scheduled for {item['due_at']}."
            return {"ok": True, "reply": reply}
        except (ValueError, KeyError, PermissionError) as exc:
            return {"ok": False, "reply": str(exc) or "Invalid reminder command"}
