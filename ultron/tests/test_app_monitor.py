import json
from datetime import datetime, timezone
from email.utils import format_datetime
from types import SimpleNamespace

import pytest

from ultron.services.app_monitor import (
    AppMonitor, ComposioSource, IcsSource, ImapSource, Item, Source, Triage,
    in_quiet_hours, monitor_reply, notify_target, parse_ics,
)

NOW = datetime(2026, 12, 28, 10, 0).timestamp()


def raw_mail(mid, sender, subject, body="", when=NOW - 600, reply_to=""):
    headers = (f"From: {sender}\r\nTo: me@x.com\r\nSubject: {subject}\r\n"
               f"Date: {format_datetime(datetime.fromtimestamp(when, timezone.utc))}\r\nMessage-ID: {mid}\r\n")
    if reply_to:
        headers += f"In-Reply-To: {reply_to}\r\n"
    return (headers + "\r\n" + body).encode()


class FakeImap:
    """Records every command; refuses anything that would change mailbox state."""
    def __init__(self, boxes):
        self.boxes = boxes
        self.box = None
        self.commands = []

    def login(self, user, password):
        self.commands.append(("login", user))

    def select(self, box, readonly=False):
        assert readonly, "mailboxes must be opened read-only"
        self.box = box
        return "OK", [b"1"]

    def search(self, charset, criteria):
        self.commands.append(("search", self.box, criteria))
        msgs = self.boxes.get(self.box, [])
        return "OK", [b" ".join(str(i + 1).encode() for i in range(len(msgs)))]

    def fetch(self, num, spec):
        assert "PEEK" in spec, "fetch must not mark mail as read"
        return "OK", [(b"x", self.boxes[self.box][int(num) - 1])]

    def logout(self):
        pass

    def store(self, *a):
        raise AssertionError("monitor must never change flags")


class ListSource(Source):
    def __init__(self, name, batches):
        self.name, self.batches = name, list(batches)

    def poll(self, now):
        return self.batches.pop(0) if self.batches else []


def test_imap_is_read_only_and_finds_follow_ups():
    inbox = [raw_mail("<a@x>", "Priya <priya@acme.com>", "Interview tomorrow at 10"),
             raw_mail("<r@x>", "Sam <sam@x.com>", "Re: lunch", reply_to="<s1@me>")]
    sent = [raw_mail("<s1@me>", "me@x.com", "Lunch on Friday?", when=NOW - 5 * 86400),
            raw_mail("<s2@me>", "me@x.com", "Can you send the invoice?", when=NOW - 4 * 86400),
            raw_mail("<s3@me>", "me@x.com", "FYI notes", when=NOW - 4 * 86400)]
    conn = FakeImap({"INBOX": inbox, "[Gmail]/Sent Mail": sent})
    source = ImapSource("imap.x.com", "me@x.com", "pw", sent_folder="[Gmail]/Sent Mail", factory=lambda h: conn)
    items = source.poll(NOW)
    assert [i.subject for i in items] == ["Interview tomorrow at 10", "Re: lunch"]
    assert any("UNSEEN" in c[2] for c in conn.commands if c[0] == "search")
    follow = source.follow_ups(NOW, 3)
    assert [f.subject for f in follow] == ["Can you send the invoice?"]  # lunch got a reply, FYI asked nothing


def test_ics_parsing_and_meeting_alerts():
    start = datetime.fromtimestamp(NOW + 10 * 60, timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    later = datetime.fromtimestamp(NOW + 5 * 3600, timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    ics = ("BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:1\r\nSUMMARY:Standup with\r\n  the team\r\n"
           f"DTSTART:{start}\r\nEND:VEVENT\r\nBEGIN:VEVENT\r\nUID:2\r\nSUMMARY:Review\r\nDTSTART:{later}\r\n"
           "END:VEVENT\r\nBEGIN:VEVENT\r\nUID:3\r\nSUMMARY:Holiday\r\nDTSTART;VALUE=DATE:20261228\r\nEND:VEVENT\r\n"
           f"BEGIN:VEVENT\r\nUID:4\r\nSUMMARY:Dropped\r\nSTATUS:CANCELLED\r\nDTSTART:{start}\r\nEND:VEVENT\r\n"
           "END:VCALENDAR")
    events = parse_ics(ics)
    assert [e["summary"] for e in events] == ["Standup with the team", "Review"]
    source = IcsSource("https://cal/x.ics", lead_minutes=15, fetch=lambda url: ics)
    items = source.poll(NOW)
    assert [i.subject for i in items] == ["Standup with the team"] and items[0].importance == "important"
    assert len(source.today(NOW)) == 2


def test_composio_source_is_read_only_and_parses_nested_results():
    with pytest.raises(ValueError):
        ComposioSource("gmail", "GMAIL_SEND_EMAIL", call=lambda *a: "[]")
    with pytest.raises(ValueError):
        ComposioSource("gmail", "GMAIL_FETCH_AND_DELETE", call=lambda *a: "[]")
    payload = [{"type": "text", "text": json.dumps({"data": {"messages": [
        {"messageId": "m1", "sender": "Boss <b@co>", "subject": "Need the deck today", "preview": "pls"},
        {"messageId": "m2", "sender": "news@shop.com", "subject": "50% off sale ends", "preview": ""}]}})}]
    calls = []
    source = ComposioSource("gmail", "GMAIL_FETCH_EMAILS", {"max_results": 5},
                            call=lambda tool, args: (calls.append((tool, args)), json.dumps(payload))[1])
    items = source.poll(NOW)
    assert calls == [("GMAIL_FETCH_EMAILS", {"max_results": 5})]
    assert [i.id for i in items] == ["m1", "m2"] and items[0].sender == "Boss <b@co>"


def test_triage_rules_and_model():
    triage = Triage(["priya@acme.com"], classify=lambda item: {"important": "rent" in item.subject, "why": "bill"})
    assert triage.rate(Item("m", "1", "mail", "Priya <priya@acme.com>", "hi")).importance == "important"
    assert triage.rate(Item("m", "2", "mail", "x@y", "Action required: verify")).why == "looks time-sensitive"
    assert triage.rate(Item("m", "3", "mail", "news@shop", "Weekly newsletter")).importance == "low"
    assert triage.rate(Item("m", "4", "mail", "landlord@x", "rent for January")).importance == "important"
    assert triage.rate(Item("m", "5", "mail", "a@b", "photos from the trip")).importance == "low"
    broken = Triage(classify=lambda item: 1 / 0)
    assert broken.rate(Item("m", "6", "mail", "a@b", "hello")).importance == "normal"


def test_quiet_hours():
    late = datetime(2026, 12, 28, 23, 30).timestamp()
    morning = datetime(2026, 12, 28, 8, 0).timestamp()
    assert in_quiet_hours(late, "23-7") and not in_quiet_hours(morning, "23-7")
    assert in_quiet_hours(datetime(2026, 12, 28, 13).timestamp(), "12-14")
    assert not in_quiet_hours(late, "bad")


def test_monitor_baseline_dedupe_alerts_quiet_and_digest(tmp_path):
    said = []
    clock = {"t": datetime(2026, 12, 28, 9).timestamp()}
    old = Item("mail", "old", "mail", "Boss <b@co>", "Urgent: old thread")
    new = Item("mail", "n1", "mail", "Boss <b@co>", "Interview moved to today")
    meh = Item("mail", "n2", "mail", "friend@x", "photos")
    night = Item("mail", "n3", "mail", "hr@co", "Offer letter attached")
    source = ListSource("mail", [[old], [old, new, meh], [night], []])
    monitor = AppMonitor([source], notify=said.append, state=tmp_path, interval=0, quiet="23-7",
                         clock=lambda: clock["t"])
    assert monitor.poll_once() == [] and said == []          # first run: learn existing mail, no alert
    monitor.poll_once()
    assert len(said) == 1 and "Interview moved to today" in said[0] and "photos" not in said[0]
    clock["t"] = datetime(2026, 12, 28, 23, 45).timestamp()
    monitor.poll_once()
    assert len(said) == 1 and monitor.held                     # held during quiet hours
    clock["t"] = datetime(2026, 12, 29, 7, 30).timestamp()
    monitor.poll_once()
    assert "Offer letter attached" in said[-1] and not monitor.held
    restarted = AppMonitor([ListSource("mail", [[new, night]])], notify=said.append, state=tmp_path,
                           interval=0, clock=lambda: clock["t"])
    assert restarted.poll_once() == []                         # seen ids survive a restart
    digest = monitor.digest(48)
    assert "2 need you" in digest and "Offer letter" in digest


def test_source_errors_are_reported_without_details(tmp_path):
    class Broken(Source):
        name = "mail:me@x.com"

        def poll(self, now):
            raise ConnectionError("imaps://me:secret@host failed")

    monitor = AppMonitor([Broken()], state=tmp_path, interval=0)
    monitor.poll_once()
    assert monitor.errors == {"mail:me@x.com": "ConnectionError"}
    assert "Couldn't check: mail:me@x.com" in monitor.digest()


def test_voice_reply_and_notify_target(tmp_path, monkeypatch):
    path = tmp_path / "monitor-alerts.jsonl"
    assert "isn't set up" in monitor_reply("what's new", path)
    monitor = AppMonitor([ListSource("m", [[], [Item("m", "1", "mail", "Boss", "Deadline today for the report")]])],
                         state=tmp_path, interval=0)
    monitor.poll_once()
    monitor.poll_once()
    assert monitor_reply("anything important?", path).startswith("1 thing may need you. Boss: Deadline")
    assert monitor_reply("open chrome", path) is None
    monkeypatch.setenv("MONITOR_NOTIFY", "whatsapp:+919876543210")
    assert notify_target() == ("whatsapp", "+919876543210")
    monkeypatch.setenv("MONITOR_NOTIFY", "")
    assert notify_target() is None


def test_build_monitor_and_briefing(tmp_path, monkeypatch):
    from ultron.services.agent_schedule import AgentSchedule
    from ultron.services.app_monitor import build_monitor
    from ultron.services.task_manager import TaskManager
    monkeypatch.delenv("MONITOR_ENABLED", raising=False)
    assert build_monitor(print, tmp_path) is None
    monkeypatch.setenv("MONITOR_ENABLED", "1")
    for key in ("MONITOR_IMAP_HOST", "MONITOR_ICS_URL", "MONITOR_COMPOSIO"):
        monkeypatch.delenv(key, raising=False)
    assert build_monitor(print, tmp_path) is None
    monkeypatch.setenv("MONITOR_ICS_URL", "https://calendar.example/private.ics")
    monitor = build_monitor(print, tmp_path)
    assert [s.name for s in monitor.sources] == ["calendar"]
    schedule = AgentSchedule(tmp_path / "schedule.jsonl", TaskManager(tmp_path / "tasks.jsonl"),
                             SimpleNamespace(send=lambda *a: None))
    schedule.extra_brief = lambda: "Inbox, last 24h: 1 need you, 0 other new."
    assert "1 need you" in schedule.brief()


def test_dashboard_snapshot_shows_monitor(tmp_path):
    from ultron.services.control_server import ControlService
    monitor = AppMonitor([ListSource("calendar", [])], state=tmp_path, interval=0)
    service = ControlService.__new__(ControlService)
    service.runtime = SimpleNamespace(monitor=monitor)
    assert service.monitor()["sources"] == ["calendar"]
    service.runtime = SimpleNamespace()
    assert service.monitor() == {"enabled": False}
