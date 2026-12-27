import base64
import io
import json
import time
from datetime import datetime
from unittest.mock import AsyncMock

import pytest
from PIL import Image
from pipecat.frames.frames import LLMContextFrame, TextFrame, TranscriptionFrame
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from ultron.services.long_memory import PersonalMemory, ScreenMemory, ScreenRecorder, parse_when
from ultron.services.memory_voice import (
    MARKER, MemoryCommandProcessor, MemoryContextInjector, MemoryVoice, parse, your,
)


def jpeg_url(color="white"):
    buf = io.BytesIO()
    Image.new("RGB", (1024, 576), color).save(buf, format="JPEG")
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


def test_personal_memory_ranks_dedupes_forgets_and_refuses_secrets(tmp_path):
    mem = PersonalMemory(tmp_path / "m.db")
    mem.remember("my sister is Aisha")
    mem.remember("I prefer aisle seats on flights")
    mem.remember("My sister is Aisha.")
    assert len(mem.recent()) == 2
    assert mem.search("who is my sister")[0]["text"] == "my sister is Aisha"
    assert mem.search("book a flight")[0]["text"].startswith("I prefer aisle")
    assert "Aisha" in mem.context("call my sister")
    for secret in ["my bank password is hunter2", "card 4111 1111 1111 1111", "the otp is 1234"]:
        with pytest.raises(ValueError):
            mem.remember(secret)
    assert mem.forget("sister") == 1 and mem.search("sister") == []
    reopened = PersonalMemory(tmp_path / "m.db")
    assert [i["text"] for i in reopened.recent()] == ["I prefer aisle seats on flights"]


def test_import_old_jsonl(tmp_path):
    old = tmp_path / "memory.jsonl"
    old.write_text("\n".join(json.dumps(x) for x in [
        {"text": "likes lo-fi", "kind": "fact", "source": "user", "scope": "owner"},
        {"text": "from a web page", "source": "web", "scope": "owner"},
        {"text": "other chat", "source": "user", "scope": "whatsapp:123"}]), encoding="utf-8")
    mem = PersonalMemory(tmp_path / "m.db")
    assert mem.import_jsonl(old) == 1 and mem.recent()[0]["text"] == "likes lo-fi"


def test_screen_memory_records_searches_prunes_and_skips_private(tmp_path):
    store = ScreenMemory(tmp_path / "s", days=7)
    now = time.time()
    a = store.record(now - 600, jpeg_url(), "chrome.exe", "Invoice INV-42 from Acme - Gmail", "Reply, Forward")
    assert a and (tmp_path / "s" / "thumbs").glob("*.jpg")
    assert store.record(now - 590, jpeg_url(), "chrome.exe", "Invoice INV-42 from Acme - Gmail",
                        "Reply, Forward") is None  # unchanged within a minute
    assert store.record(now - 500, jpeg_url(), "1password.exe", "Vault", "") is None
    assert store.record(now - 400, jpeg_url(), "msedge.exe", "New InPrivate tab", "") is None
    store.record(now - 300, jpeg_url("black"), "code.exe", "agent_loop.py - jarvis", "Run, Debug")
    hits = store.search("acme invoice")
    assert hits and hits[0].app == "chrome.exe"
    assert store.image_url(hits[0]).startswith("data:image/jpeg")
    assert store.near(now - 310).app == "code.exe"
    store.record(now - 9 * 86400, None, "old.exe", "old", "")
    assert store.search("old") == []  # pruned on write: older than 7 days
    assert store.forget_since(400) == 1 and store.wipe() == 1
    assert not list((tmp_path / "s" / "thumbs").glob("*.jpg"))


@pytest.mark.asyncio
async def test_recorder_persists_new_frames_only(tmp_path):
    class Frame:
        def __init__(self, at):
            self.at, self.url = at, jpeg_url()

    class History:
        frames = []

    store = ScreenMemory(tmp_path / "s")
    recorder = ScreenRecorder(History, store, interval=1, foreground=lambda: ("excel.exe", "Budget.xlsx"),
                              elements=lambda: ["Sheet1", "Total"])
    assert await recorder.tick() is None
    History.frames.append(Frame(time.time()))
    assert await recorder.tick()
    assert await recorder.tick() is None
    assert store.search("budget total")[0].title == "Budget.xlsx"
    private = ScreenRecorder(History, store, foreground=lambda: ("keepass.exe", "db"), elements=lambda: [])
    History.frames.append(Frame(time.time()))
    assert await private.tick() is None


def test_parse_when():
    now = datetime(2026, 12, 27, 18, 30)
    assert datetime.fromtimestamp(parse_when("20 minutes ago", now)).minute == 10
    assert datetime.fromtimestamp(parse_when("what was on my screen at 3 pm", now)).hour == 15
    assert datetime.fromtimestamp(parse_when("at 3", now)).hour == 15
    y = datetime.fromtimestamp(parse_when("yesterday at 9:15 am", now))
    assert (y.day, y.hour, y.minute) == (26, 9, 15)
    assert datetime.fromtimestamp(parse_when("at 11 pm", now)).day == 26
    assert parse_when("open chrome", now) is None


def test_commands():
    assert parse("remember that my sister is Aisha").text == "my sister is Aisha"
    assert parse("remember when we went to Goa").kind == "pass"
    assert parse("do you remember my birthday").kind == "pass"
    assert parse("remember me to call mom").kind == "pass"
    assert parse("forget my sister").kind == "forget"
    assert parse("forget it").kind == "pass"
    assert parse("forget everything about me").kind == "forget_all"
    assert parse("delete my screen history").kind == "forget_screen"
    assert parse("forget the last 10 minutes of screen").seconds == 600
    assert parse("what do you remember about me").kind == "list"
    assert your("I prefer my coffee black") == "you prefer your coffee black"


def test_memory_voice_flow(tmp_path):
    voice = MemoryVoice(PersonalMemory(tmp_path / "m.db"), ScreenMemory(tmp_path / "s"))
    assert voice.handle("remember that my sister is Aisha") == "Got it, your sister is Aisha."
    assert "your sister is Aisha" in voice.handle("what do you remember about me")
    assert "password" in voice.handle("remember my password is abc123").lower()
    assert "Say yes" in voice.handle("forget everything about me")
    assert voice.handle("open chrome") is None   # anything else cancels the pending confirmation
    assert voice.handle("yes") is None
    assert voice.personal.recent()
    voice.handle("forget everything about me")
    assert voice.handle("yes").startswith("Done.") and voice.personal.recent() == []
    assert voice.handle("what's the weather") is None


@pytest.mark.asyncio
async def test_pipeline_processors(tmp_path, monkeypatch):
    monkeypatch.setattr(FrameProcessor, "process_frame", AsyncMock())
    personal = PersonalMemory(tmp_path / "m.db")
    personal.remember("my manager is Priya")
    screen = ScreenMemory(tmp_path / "s")
    screen.record(time.time() - 60, jpeg_url(), "outlook.exe", "Quarterly report - Outlook", "Reply")
    voice = MemoryVoice(personal, screen)

    commands = MemoryCommandProcessor(voice)
    pushed = []
    commands.push_frame = AsyncMock(side_effect=lambda f, d=FrameDirection.DOWNSTREAM: pushed.append(f))
    await commands.process_frame(TranscriptionFrame("remember that I live in Chennai", "u", "t"),
                                 FrameDirection.DOWNSTREAM)
    assert not any(isinstance(f, TranscriptionFrame) for f in pushed)
    assert any(isinstance(f, TextFrame) and "you live in Chennai" in f.text for f in pushed)

    injector = MemoryContextInjector(voice)
    injector.push_frame = AsyncMock()
    context = LLMContext(messages=[{"role": "system", "content": "You are Ultron"},
                                   {"role": "user", "content": "email my manager"}])
    await injector.process_frame(LLMContextFrame(context), FrameDirection.DOWNSTREAM)
    mem = [m for m in context.messages if str(m.get("content", "")).startswith(MARKER)]
    assert len(mem) == 1 and "Priya" in mem[0]["content"] and context.messages[1] is not None
    context.add_message({"role": "assistant", "content": "ok"})
    context.add_message({"role": "user", "content": "when did I see the quarterly report"})
    await injector.process_frame(LLMContextFrame(context), FrameDirection.DOWNSTREAM)
    mem = [m for m in context.messages if str(m.get("content", "")).startswith(MARKER)]
    assert len(mem) == 1 and "outlook.exe" in mem[0]["content"]
    assert isinstance(context.messages[-1]["content"], list)  # remembered screenshot attached


def test_without_fts5(tmp_path, monkeypatch):
    from ultron.services import long_memory
    monkeypatch.setattr(long_memory, "_fts_available", lambda conn: False)
    mem = PersonalMemory(tmp_path / "m.db")
    mem.remember("my sister is Aisha")
    assert mem.search("sister")[0]["text"] == "my sister is Aisha"
    store = ScreenMemory(tmp_path / "s")
    store.record(time.time(), None, "chrome.exe", "Acme invoice", "")
    assert store.search("acme")[0].title == "Acme invoice"


def test_mcp_memory_tools(tmp_path, monkeypatch):
    from ultron.mcp_server import memory_tools
    monkeypatch.setenv("MEMORY_DB", str(tmp_path / "m.db"))
    monkeypatch.setenv("SCREEN_MEMORY_DIR", str(tmp_path / "none"))
    memory_tools._personal.cache_clear()
    memory_tools._screen.cache_clear()
    assert memory_tools.memory_remember("my gym is on 5th street").startswith("Remembered")
    assert "Not saved" in memory_tools.memory_remember("my pin code is 1234")
    assert "5th street" in memory_tools.memory_search("gym")
    assert memory_tools.memory_forget("gym") == "Forgot 1 item(s)."
    assert "off" in memory_tools.screen_memory_search("anything")
    memory_tools._personal.cache_clear()
