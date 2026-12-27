import asyncio
import json

import httpx
import pytest
from PIL import Image

from ultron.services.agent_loop import (
    AutonomousLoop, LoopState, PolicyError, Verifier, normalize_action,
)
from ultron.services.brains import BrainConfig, BrainError, BrainRouter, ModelBrain, extract_object
from ultron.services.perception import Observation, Perceiver, changed


def obs(fg="explorer.exe", elements=(), gray=0, image=True):
    return Observation(at=0, image_url="data:image/jpeg;base64,AAAA" if image else None,
                       image_size=(1280, 720), bounds=(0, 0, 2560, 1440),
                       foreground=fg, elements=list(elements),
                       signature=Image.new("L", (96, 54), gray))


class ScriptedRouter:
    """Stands in for BrainRouter: returns scripted replies, validates like the real one."""
    def __init__(self, replies, judge=None):
        self.replies = list(replies)
        self.judge = list(judge or [])
        self.prompts = []
        self.failures_seen = []
        self.last_tier = "fast"

    async def ask(self, system, text, images=None, *, failures=0, prefer_deep=False, validate=None):
        if system.startswith("You check"):
            if not self.judge:
                raise BrainError("no judge")
            return self.judge.pop(0)
        self.prompts.append(text)
        self.failures_seen.append(failures)
        reply = self.replies.pop(0)
        if validate:
            validate(reply)
        return reply


class FakePerceiver:
    def __init__(self, frames):
        self.frames = list(frames)
        self.last = None

    async def observe(self, with_image=True):
        if self.frames:
            self.last = self.frames.pop(0)
        return self.last


class FakeExecutor:
    def __init__(self, fail=()):
        self.done = []
        self.fail = set(fail)

    def execute(self, action, o):
        if len(self.done) in self.fail:
            self.done.append(action)
            raise RuntimeError("No element named 'x' in the active window.")
        self.done.append(action)
        return "ok"


def step(kind, expect=None, **kw):
    return {"thought": "t", "action": {"kind": kind, **kw}, "expect": expect or {}}


def make(replies, frames, judge=None, executor=None, **kw):
    router = ScriptedRouter(replies, judge)
    loop = AutonomousLoop(router, FakePerceiver(frames), executor or FakeExecutor(),
                          Verifier(router, judge_done=False), settle=0, retries=kw.pop("retries", 2), **kw)
    return loop, router


@pytest.mark.asyncio
async def test_observe_act_verify_done():
    loop, router = make(
        [step("open", {"foreground": "chrome.exe"}, target="chrome"),
         step("done", summary="Chrome is open")],
        [obs(), obs("chrome.exe", gray=200), obs("chrome.exe", gray=200)])
    result = await loop.start("open chrome")
    assert result.status == LoopState.DONE
    assert result.steps[0].verified is True
    assert loop.executor.done == [{"kind": "open", "target": "chrome"}]


@pytest.mark.asyncio
async def test_failed_check_feeds_back_and_retries_differently():
    loop, router = make(
        [step("click_element", {"element": "Inbox"}, target="Mail"),
         step("click_element", {"element": "Inbox"}, target="Outlook"),
         step("done", summary="Inbox open")],
        [obs(), obs(), obs(), obs(elements=["Inbox"], gray=100), obs(elements=["Inbox"])])
    result = await loop.start("open my inbox")
    assert result.status == LoopState.DONE
    assert [s.verified for s in result.steps[:2]] == [False, True]
    assert router.failures_seen[:2] == [0, 1]
    assert "FAILED" in router.prompts[1] and "not found" in router.prompts[1]


@pytest.mark.asyncio
async def test_stops_after_retries_exhausted():
    replies = [step("click_element", {"element": "Go"}, target="Go")] * 3
    loop, _ = make(replies, [obs()] * 10, retries=1)
    result = await loop.start("click go")
    assert result.status == LoopState.FAILED
    assert "stopped" in result.summary
    assert len(loop.executor.done) == 2


@pytest.mark.asyncio
async def test_execution_error_counts_as_failure_then_recovers():
    loop, _ = make(
        [step("click_element", target="Save"), step("hotkey", {"change": True}, combo="ctrl+s"),
         step("done", summary="saved")],
        [obs(), obs(), obs(gray=90), obs(gray=90)], executor=FakeExecutor(fail={0}))
    result = await loop.start("save the file")
    assert result.status == LoopState.DONE
    assert result.steps[0].result == "error" and result.steps[1].verified is True


@pytest.mark.asyncio
async def test_sensitive_action_waits_for_confirmation():
    events = []
    loop, _ = make([step("click_element", {"change": True}, target="Send"), step("done", summary="sent")],
                   [obs("outlook.exe"), obs("outlook.exe"), obs("outlook.exe", gray=80), obs("outlook.exe")],
                   on_event=lambda k, t: events.append((k, t)))
    task = loop.start("reply to the email and send it")
    for _ in range(50):
        await asyncio.sleep(0)
        if loop.state == LoopState.AWAITING_CONFIRMATION:
            break
    assert loop.state == LoopState.AWAITING_CONFIRMATION and not loop.executor.done
    assert any(k == "confirm" and "click Send" in t for k, t in events)
    assert loop.approve()
    result = await task
    assert result.status == LoopState.DONE
    assert loop.executor.done == [{"kind": "click_element", "target": "Send"}]


@pytest.mark.asyncio
async def test_rejected_confirmation_never_acts():
    loop, _ = make([step("hotkey", combo="enter")], [obs()] * 3)
    task = loop.start("post it")
    while loop.state != LoopState.AWAITING_CONFIRMATION:
        await asyncio.sleep(0)
    loop.reject()
    result = await task
    assert result.status == LoopState.CANCELLED and not loop.executor.done


@pytest.mark.asyncio
async def test_hold_blocks_next_action_until_release():
    loop, _ = make([step("open", {"change": True}, target="notepad"), step("done", summary="ok")],
                   [obs(), obs(gray=99), obs(gray=99)])
    loop.hold()
    task = loop.start("open notepad")
    for _ in range(20):
        await asyncio.sleep(0)
    assert not loop.executor.done and loop.state == LoopState.HELD
    loop.steer("use the notepad app")
    result = await task
    assert result.status == LoopState.DONE and loop.executor.done


@pytest.mark.asyncio
async def test_cancel_stops_loop():
    loop, _ = make([step("wait", seconds=5)] * 5, [obs()] * 5)
    task = loop.start("wait around")
    await asyncio.sleep(0.01)
    loop.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert loop.state == LoopState.CANCELLED


@pytest.mark.asyncio
async def test_done_claim_is_checked_against_screen():
    router = ScriptedRouter([step("done", summary="sent"), step("done", summary="sent")],
                            judge=[{"ok": False, "reason": "the draft is still open"},
                                   {"ok": True, "reason": "sent folder shows it"}])
    loop = AutonomousLoop(router, FakePerceiver([obs(), obs()]), FakeExecutor(),
                          Verifier(router, judge_done=True), settle=0)
    result = await loop.start("send it")
    assert result.status == LoopState.DONE
    assert "draft is still open" in router.prompts[1]


@pytest.mark.asyncio
async def test_user_activity_yields():
    class Guard:
        n = 3
        def blocked(self):
            self.n -= 1
            return self.n > 0
    loop, _ = make([step("done", summary="x")], [obs()], activity_guard=Guard())
    assert (await loop.start("do it")).status == LoopState.DONE


@pytest.mark.asyncio
async def test_invalid_replies_stop_safely():
    loop, _ = make([{"action": {"kind": "shell", "cmd": "rm"}}] * 4, [obs()] * 4, retries=1)
    result = await loop.start("do it")
    assert result.status == LoopState.FAILED and not loop.executor.done


@pytest.mark.asyncio
async def test_step_limit():
    loop, _ = make([step("scroll", dy=-3)] * 5, [obs()] * 10, max_steps=3)
    result = await loop.start("scroll forever")
    assert result.status == LoopState.FAILED and len(result.steps) == 3


def test_policy_blocks_dangerous_actions():
    for bad in [step("hotkey", combo="win+r"), step("hotkey", combo="Alt+F4"),
                step("type", text="a\nb"), step("type", text="x" * 501),
                step("open", target="calc & del"), step("open", target="file:///c:/x"),
                step("click", x="a", y=1), step("scroll", dy=50), {"action": "nope"}]:
        with pytest.raises(PolicyError):
            normalize_action(bad)
    assert normalize_action(step("click_element", target="Delete draft"))[2] is True
    assert normalize_action(step("click", x=1, y=2, label="Buy now"))[2] is True
    assert normalize_action(step("hotkey", combo="enter"))[2] is True
    assert normalize_action(step("hotkey", combo="ctrl+l"))[2] is False
    assert normalize_action(step("wait", seconds=99))[0]["seconds"] == 5.0


def test_observation_maps_screenshot_to_screen():
    o = obs()
    assert o.to_screen(640, 360) == (1280, 720)
    with pytest.raises(ValueError):
        o.to_screen(2000, 10)


def test_perceiver_fails_soft():
    def boom():
        raise OSError("no display")
    p = Perceiver(grab=boom, foreground=boom, elements=boom)
    o = p.observe_sync()
    assert o.image_url is None and o.foreground == "" and o.elements == []
    p = Perceiver(grab=lambda: (Image.new("RGB", (2560, 1440), "white"), (0, 0, 2560, 1440)),
                  foreground=lambda: ("chrome.exe", "Inbox"), elements=lambda: ["Send"])
    o = p.observe_sync()
    assert o.image_size == (1280, 720) and o.foreground == "chrome.exe"
    assert changed(o, o) is False and changed(o, Observation(at=0)) is None


def test_extract_object():
    assert extract_object('```json\n{"a": 1}\n```') == {"a": 1}
    assert extract_object('Sure: {"a": {"b": 2}} ok') == {"a": {"b": 2}}
    with pytest.raises(BrainError):
        extract_object("no json")


@pytest.mark.asyncio
async def test_router_escalates_to_deep_after_failure_and_low_confidence():
    calls = []

    def handler(name, content):
        def respond(request):
            calls.append(name)
            return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})
        return httpx.MockTransport(respond)

    fast = ModelBrain(BrainConfig("http://fast/v1", "f", name="fast"),
                      handler("fast", json.dumps({"confidence": "low", "x": 1})))
    deep = ModelBrain(BrainConfig("http://deep/v1", "d", name="deep"),
                      handler("deep", json.dumps({"x": 2})))
    router = BrainRouter(fast, deep)
    assert (await router.ask("s", "t"))["x"] == 2 and calls == ["fast", "deep"]
    calls.clear()
    assert (await router.ask("s", "t", failures=1))["x"] == 2 and calls == ["deep"]
    broken = ModelBrain(BrainConfig("http://fast/v1", "f"), handler("fast", "garbage"))
    router = BrainRouter(broken, deep)
    assert (await router.ask("s", "t"))["x"] == 2 and router.last_tier == "deep"
    solo = BrainRouter(ModelBrain(BrainConfig("http://fast/v1", "f"), handler("fast", "garbage")))
    with pytest.raises(BrainError):
        await solo.ask("s", "t")


def test_brain_config_from_env(monkeypatch):
    monkeypatch.setenv("LLM_BASE_URL", "http://127.0.0.1:1234/v1/")
    monkeypatch.setenv("LLM_MODEL", "gemma")
    monkeypatch.delenv("AGENT_DEEP_MODEL", raising=False)
    monkeypatch.delenv("AGENT_FAST_MODEL", raising=False)
    assert BrainConfig.from_env("fast").base_url == "http://127.0.0.1:1234/v1"
    assert BrainConfig.from_env("deep") is None
    monkeypatch.setenv("AGENT_DEEP_BASE_URL", "https://openrouter.ai/api/v1")
    monkeypatch.setenv("AGENT_DEEP_MODEL", "big")
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    assert BrainConfig.from_env("deep").api_key == "k"
