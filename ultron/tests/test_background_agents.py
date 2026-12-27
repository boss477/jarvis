import asyncio
import json
from unittest.mock import AsyncMock

import httpx
import pytest
from pipecat.frames.frames import TextFrame, TranscriptionFrame
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from ultron.services.agent_loop import LoopResult, LoopState
from ultron.services.background_agents import (
    AgentPool, BackgroundVoice, BackgroundVoiceProcessor, JobStatus, Resources, ToolCaller,
    infer_profile, parse_background,
)
from ultron.services.brains import BrainConfig
from ultron.services.duplex import TaskVoiceControl


class FakeTools(ToolCaller):
    def __init__(self, delay=0.0, stage=False):
        self.calls = []
        self.delay = delay
        self.stage = stage
        self.inflight = 0
        self.peak = 0
        self.browser_inflight = 0
        self.browser_peak = 0

    async def list_tools(self):
        names = ["research_topic", "search_files", "codex_run", "whatsapp_send", "run_powershell",
                 "browser_read"]
        return [{"name": n, "description": n, "inputSchema": {"type": "object", "properties": {}}}
                for n in names]

    async def call(self, name, args):
        self.calls.append((name, args))
        browser = name.startswith("browser") or name == "research_topic"
        self.inflight += 1
        self.browser_inflight += browser
        self.peak = max(self.peak, self.inflight)
        self.browser_peak = max(self.browser_peak, self.browser_inflight)
        try:
            await asyncio.sleep(self.delay)
        finally:
            self.inflight -= 1
            self.browser_inflight -= browser
        if name == "codex_run":
            return f"CONFIRM_REQUIRED [id=ab{len(self.calls):04x}]: run Codex in '.' with prompt: fix it"
        if name == "confirm_action":
            return "Codex finished: 1 file changed"
        return f"{name} result for {json.dumps(args)}"


def scripted_llm(script):
    """Each request gets the next reply: a tool call list or final text."""
    replies = list(script)
    requests = []

    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        reply = replies.pop(0) if replies else "Done.\nNothing more."
        if isinstance(reply, list):
            message = {"content": "", "tool_calls": [
                {"id": f"c{i}", "type": "function",
                 "function": {"name": name, "arguments": json.dumps(args)}} for i, (name, args) in enumerate(reply)]}
        else:
            message = {"content": reply}
        return httpx.Response(200, json={"choices": [{"message": message}]})

    return httpx.MockTransport(respond), requests


def make_pool(tmp_path, script, tools=None, **kw):
    transport, requests = scripted_llm(script)
    said = []
    pool = AgentPool(caller=tools or FakeTools(), config=BrainConfig("http://llm/v1", "m"),
                     notify=said.append, state=tmp_path, transport=transport, **kw)
    return pool, said, requests


async def finish(pool, job):
    await asyncio.wait_for(asyncio.gather(pool._tasks[job.id], return_exceptions=True), 5)


def test_parse_and_profiles():
    c = parse_background("in the background, research the best budget 4K monitors")
    assert (c.kind, c.profile) == ("start", "research")
    assert parse_background("start a background agent to fix the failing test in jarvis").profile == "code"
    assert parse_background("find my resume files in the background").profile == "files"
    assert parse_background("in the background go ahead and tidy my desktop").profile == "desktop"
    assert parse_background("what's running in the background").kind == "list"
    assert (parse_background("cancel job 2").kind, parse_background("cancel job two").number) == ("cancel", 2)
    assert parse_background("approve job 3").kind == "approve"
    assert parse_background("deny job 3").kind == "deny"
    assert parse_background("what did job 1 find").kind == "result"
    assert parse_background("how is job 4 going").kind == "status"
    assert parse_background("cancel all background jobs").kind == "cancel_all"
    assert parse_background("stop").kind == "pass" and parse_background("research monitors").kind == "pass"
    assert infer_profile("compare Groq and Cerebras pricing") == "research"


@pytest.mark.asyncio
async def test_research_job_uses_only_allowed_tools_and_reports(tmp_path):
    tools = FakeTools()
    pool, said, requests = make_pool(tmp_path, [
        [("research_topic", {"query": "4K monitors"}), ("whatsapp_send", {"contact": "x", "message": "y"})],
        "The Dell S2722QC is the best value.\nDetails: sources A and B."], tools=tools)
    job = pool.start("research budget 4K monitors", "research")
    await finish(pool, job)
    assert job.status == JobStatus.DONE and job.summary == "The Dell S2722QC is the best value."
    assert [c[0] for c in tools.calls] == ["research_topic"]
    offered = {t["function"]["name"] for t in requests[0]["tools"]}
    assert offered == {"research_topic", "search_files", "browser_read"}  # no send, no shell, no codex
    tool_msgs = [m for m in requests[1]["messages"] if m["role"] == "tool"]
    assert "not available" in tool_msgs[1]["content"] and "Untrusted" in tool_msgs[0]["content"]
    assert said[-1].startswith("Job 1 is done")
    assert (tmp_path / "jobs" / f"{job.id}.md").read_text(encoding="utf-8").count("sources A and B") == 1


@pytest.mark.asyncio
async def test_jobs_run_in_parallel_but_browser_is_serialized(tmp_path):
    tools = FakeTools(delay=0.05)
    pool, said, _ = make_pool(tmp_path, [], tools=tools)

    # Each job: one browser call then one file search, then an answer.
    def per_job():
        return [[("browser_read", {})], [("search_files", {"query": "x"})], "ok\nok"]

    transport_replies = {}

    def respond(request):
        body = json.loads(request.content)
        key = body["messages"][1]["content"]
        seq = transport_replies.setdefault(key, per_job())
        reply = seq.pop(0)
        if isinstance(reply, list):
            message = {"content": "", "tool_calls": [{"id": "c", "type": "function",
                       "function": {"name": n, "arguments": json.dumps(a)}} for n, a in reply]}
        else:
            message = {"content": reply}
        return httpx.Response(200, json={"choices": [{"message": message}]})

    pool.transport = httpx.MockTransport(respond)
    jobs = [pool.start(f"look up topic {i}", "research") for i in range(3)]
    await asyncio.gather(*(finish(pool, j) for j in jobs))
    assert all(j.status == JobStatus.DONE for j in jobs)
    assert tools.browser_peak == 1   # one agent in the automation browser at a time
    assert tools.peak >= 2           # while other agents keep working in parallel
    assert pool.resources.browser.locked() is False


@pytest.mark.asyncio
async def test_agent_slots_limit_concurrency(tmp_path):
    tools = FakeTools(delay=0.05)
    pool, _, _ = make_pool(tmp_path, [], tools=tools, max_agents=2)

    def respond(request):
        body = json.loads(request.content)
        if any(m["role"] == "tool" for m in body["messages"]):
            return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})
        return httpx.Response(200, json={"choices": [{"message": {"content": "", "tool_calls": [
            {"id": "c", "type": "function", "function": {"name": "search_files", "arguments": "{}"}}]}}]})

    pool.transport = httpx.MockTransport(respond)
    jobs = [pool.start(f"find files {i}", "files") for i in range(4)]
    await asyncio.sleep(0.01)
    assert sum(j.status == JobStatus.WAITING_RESOURCE for j in jobs) == 2
    await asyncio.gather(*(finish(pool, j) for j in jobs))
    assert tools.peak <= 2 and all(j.status == JobStatus.DONE for j in jobs)


@pytest.mark.asyncio
async def test_staged_tool_waits_for_spoken_approval(tmp_path):
    tools = FakeTools()
    pool, said, _ = make_pool(tmp_path, [[("codex_run", {"prompt": "fix it"})], "Fixed the test.\n1 file"],
                              tools=tools)
    voice = BackgroundVoice(pool)
    job = pool.start("fix the failing test", "code")
    for _ in range(100):
        await asyncio.sleep(0.01)
        if job.status == JobStatus.WAITING_APPROVAL:
            break
    assert job.status == JobStatus.WAITING_APPROVAL and "approve job 1" in said[-1]
    assert not any(c[0] == "confirm_action" for c in tools.calls)
    assert voice.handle("approve job 1") == "Approved for job 1."
    await finish(pool, job)
    assert job.status == JobStatus.DONE
    # staged again, then confirmed with the fresh id
    assert [c[0] for c in tools.calls] == ["codex_run", "codex_run", "confirm_action"]
    assert tools.calls[-1][1]["action_id"] == "ab0002"


@pytest.mark.asyncio
async def test_denied_action_never_runs(tmp_path):
    tools = FakeTools()
    pool, _, requests = make_pool(tmp_path, [[("codex_run", {"prompt": "x"})], "Skipped.\nok"], tools=tools)
    job = pool.start("change the code", "code")
    while job.status != JobStatus.WAITING_APPROVAL:
        await asyncio.sleep(0.01)
    assert pool.decide(1, False)
    await finish(pool, job)
    assert [c[0] for c in tools.calls] == ["codex_run"]
    assert "declined" in [m for m in requests[1]["messages"] if m["role"] == "tool"][0]["content"]


@pytest.mark.asyncio
async def test_cancel_list_and_restart_recovery(tmp_path):
    tools = FakeTools(delay=5)
    pool, _, _ = make_pool(tmp_path, [[("search_files", {})]], tools=tools)
    voice = BackgroundVoice(pool)
    job = pool.start("find my resume", "files")
    await asyncio.sleep(0.05)
    assert "1 running" in voice.handle("what's running in the background")
    second = AgentPool(caller=tools, config=pool.config, state=tmp_path)  # simulated restart
    assert second.find(1).status == JobStatus.INTERRUPTED
    assert voice.handle("cancel job 1") == "Cancelled job 1."
    await finish(pool, job)
    assert job.status == JobStatus.CANCELLED
    assert voice.handle("cancel job 9") == "I don't have a job 9."
    third = AgentPool(caller=tools, config=pool.config, state=tmp_path)
    assert third.find(1).status == JobStatus.CANCELLED and third.start("x y z", "files").number == 2


@pytest.mark.asyncio
async def test_desktop_job_waits_for_foreground_and_shares_one_screen(tmp_path):
    started = []
    release = asyncio.Event()

    class Loop:
        def __init__(self, on_event=None):
            self.on_event = on_event

        async def start(self, goal):
            started.append(goal)
            self.on_event("confirm", "Should I click Send? Say confirm or cancel.")
            await release.wait()
            return LoopResult(LoopState.DONE, "Sent it.", [])

        def approve(self):
            release.set()
            return True

        def reject(self):
            return True

        def cancel(self):
            pass

    foreground = {"on": True}
    pool, said, _ = make_pool(tmp_path, [], loop_factory=Loop,
                              resources=Resources(foreground_active=lambda: foreground["on"]))
    job = pool.start("go ahead and send the report", "desktop")
    await asyncio.sleep(0.05)
    assert job.status == JobStatus.WAITING_RESOURCE and not started
    foreground["on"] = False
    for _ in range(60):
        await asyncio.sleep(0.05)
        if job.status == JobStatus.WAITING_APPROVAL:
            break
    assert started and pool.desktop_busy() and "approve job 1" in said[-1]

    control = TaskVoiceControl(lambda: None, said.append)
    control.pool = pool
    assert await control.handle("go ahead and open notepad")  # screen busy: refused politely
    assert "background job is using the screen" in said[-1]

    assert BackgroundVoice(pool).handle("approve job 1") == "Approved for job 1."
    await finish(pool, job)
    assert job.status == JobStatus.DONE and not pool.desktop_busy()


@pytest.mark.asyncio
async def test_start_errors_and_voice_processor(tmp_path, monkeypatch):
    pool, said, _ = make_pool(tmp_path, ["Found 2 files.\nC:/a.pdf, C:/b.pdf"])
    voice = BackgroundVoice(pool)
    assert "AUTONOMY=1" in voice.handle("in the background, go ahead and tidy my desktop")
    monkeypatch.setattr(FrameProcessor, "process_frame", AsyncMock())
    proc = BackgroundVoiceProcessor(voice)
    pushed = []
    proc.push_frame = AsyncMock(side_effect=lambda f, d=FrameDirection.DOWNSTREAM: pushed.append(f))
    await proc.process_frame(TranscriptionFrame("find my pdf files in the background", "u", "t"),
                             FrameDirection.DOWNSTREAM)
    assert any(isinstance(f, TextFrame) and f.text.startswith("Started job 1") for f in pushed)
    assert not any(isinstance(f, TranscriptionFrame) for f in pushed)
    await finish(pool, pool.find(1))
    assert any(isinstance(f, TextFrame) and "Job 1 is done" in f.text for f in pushed)
    await proc.process_frame(TranscriptionFrame("tell me a joke", "u", "t"), FrameDirection.DOWNSTREAM)
    assert isinstance(pushed[-1], TranscriptionFrame)
    assert BackgroundVoice(pool).handle("what did job 1 find").startswith("Job 1: Found 2 files.")


@pytest.mark.asyncio
async def test_dashboard_reads_jobs_from_journal(tmp_path):
    from types import SimpleNamespace
    from ultron.services.background_agents import read_jobs
    from ultron.services.control_server import ControlService
    pool, _, _ = make_pool(tmp_path, ["Found it.\nC:/cv.pdf"])
    job = pool.start("find my cv files", "files")
    await finish(pool, job)
    rows = read_jobs(tmp_path / "background-jobs.jsonl")
    assert rows[0]["status"] == "done" and rows[0]["summary"] == "Found it." and "detail" not in rows[0]
    service = ControlService.__new__(ControlService)
    service.runtime = SimpleNamespace(tasks=SimpleNamespace(path=tmp_path / "tasks.jsonl"))
    assert service.background_jobs()[0]["number"] == 1
    assert read_jobs(tmp_path / "missing.jsonl") == []
