import asyncio
import json
from unittest.mock import AsyncMock

import pytest
from pipecat.frames.frames import TextFrame, TranscriptionFrame, UserStartedSpeakingFrame
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from ultron.services.agent_loop import AutonomousLoop, LoopState, Verifier
from ultron.services.duplex import TaskVoiceControl, VoiceCoordinator, autonomy_goal, route
from ultron.services.live_voice import Protocol, Session, Speaker
from ultron.services.screen_watch import WatchManager
from ultron.tests.test_agent_loop import FakeExecutor, FakePerceiver, ScriptedRouter, obs, step


def test_routes():
    assert autonomy_goal("go ahead and open chrome and search for flights") == "open chrome and search for flights"
    assert autonomy_goal("Ultron, take over and reply to Sam on Slack") == "reply to Sam on Slack"
    assert autonomy_goal("can you clean up my desktop by yourself?") == "clean up my desktop"
    assert autonomy_goal("open chrome") is None
    assert route("tell me when the download finishes", active=False, awaiting=False).text == "the download finishes"
    assert route("watch for a new email from Priya", active=False, awaiting=False).kind == "watch"
    assert route("stop watching", active=False, awaiting=False).kind == "stop_watch"
    assert route("what's the time", active=False, awaiting=False).kind == "pass"
    assert route("stop", active=True, awaiting=False).kind == "stop"
    assert route("hold on", active=True, awaiting=False).kind == "pause"
    assert route("keep going", active=True, awaiting=False).kind == "resume"
    assert route("what are you doing?", active=True, awaiting=False).kind == "status"
    assert route("yes do it", active=True, awaiting=True).kind == "confirm"
    assert route("no", active=True, awaiting=True).kind == "reject"
    assert route("no", active=True, awaiting=False).kind == "steer"
    assert route("use the second result instead", active=True, awaiting=False).kind == "steer"


def make_control(replies, frames, said):
    router = ScriptedRouter(replies)
    holder = {}

    def factory():
        loop = AutonomousLoop(router, FakePerceiver(frames), FakeExecutor(), Verifier(router, judge_done=False),
                              settle=0, on_event=lambda k, t: holder["c"].on_loop_event(k, t))
        holder["loop"] = loop
        return loop

    control = TaskVoiceControl(factory, lambda text: said.append(text))
    holder["c"] = control
    return control, holder


@pytest.mark.asyncio
async def test_speech_holds_task_and_correction_steers():
    said = []
    control, holder = make_control(
        [step("open", {"change": True}, target="chrome"), step("done", summary="Found it")],
        [obs(), obs(gray=50), obs(gray=50)], said)
    control.on_speech_start()
    assert await control.handle("go ahead and open chrome and find flights")
    loop = holder["loop"]
    assert loop.active and said[0] == "On it."
    control.on_speech_start()  # user talks again before the first action
    for _ in range(10):
        await asyncio.sleep(0)
    assert not loop.executor.done
    assert await control.handle("only direct flights please")
    result = await loop._task
    assert result.status == LoopState.DONE
    assert "only direct flights please" in loop.router.prompts[0]
    assert "Found it" in said


@pytest.mark.asyncio
async def test_confirm_and_stop_by_voice():
    said = []
    control, holder = make_control([step("click_element", target="Send"), step("done", summary="sent")],
                                   [obs()] * 4, said)
    assert await control.handle("go ahead and send the reply")
    loop = holder["loop"]
    while loop.state != LoopState.AWAITING_CONFIRMATION:
        await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert any("Should I click Send" in s for s in said)
    assert await control.handle("confirm")
    result = await loop._task
    assert result.status == LoopState.DONE and loop.executor.done

    control2, holder2 = make_control([step("wait", seconds=5)] * 3, [obs()] * 3, said)
    assert await control2.handle("go ahead and open the downloads page")
    await asyncio.sleep(0.01)
    assert await control2.handle("stop")
    with pytest.raises(asyncio.CancelledError):
        await holder2["loop"]._task
    assert "Stopped." in said


@pytest.mark.asyncio
async def test_no_task_without_spoken_action_intent_and_silence_releases():
    said = []
    control, holder = make_control([step("done", summary="x")], [obs()], said)
    assert not await control.handle("what's on my screen")
    assert not await control.handle("go ahead and what is this?")  # question, no action intent
    control.release_after = 0.01
    assert await control.handle("go ahead and open notepad")
    loop = holder["loop"]
    control.on_speech_start()
    control.on_speech_end()   # nothing transcribed: the hold must lift on its own
    await asyncio.wait_for(loop._task, 1)


@pytest.mark.asyncio
async def test_partial_transcript_only_prepares():
    said = []
    control, holder = make_control([step("done", summary="x")], [obs("chrome.exe"), obs()], said)
    control.on_partial("go ahead and open chr")
    await control._prepare_task
    loop = holder["loop"]
    assert loop._prepared is not None and not loop.active and not loop.executor.done
    await control.handle("go ahead and open chrome")
    await loop._task


@pytest.mark.asyncio
async def test_voice_coordinator_consumes_control_speech(monkeypatch):
    monkeypatch.setattr(FrameProcessor, "process_frame", AsyncMock())
    said = []
    control, holder = make_control([step("wait", seconds=5)] * 3, [obs()] * 3, said)
    coord = VoiceCoordinator(control)
    pushed = []
    coord.push_frame = AsyncMock(side_effect=lambda f, d=FrameDirection.DOWNSTREAM: pushed.append(f))
    await coord.process_frame(TranscriptionFrame("go ahead and open notepad", "u", "t"), FrameDirection.DOWNSTREAM)
    assert not any(isinstance(f, TranscriptionFrame) for f in pushed)
    assert any(isinstance(f, TextFrame) and f.text == "On it." for f in pushed)
    await coord.process_frame(UserStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
    assert holder["loop"]._held
    await coord.process_frame(TranscriptionFrame("tell me a joke", "u", "t"), FrameDirection.DOWNSTREAM)
    assert holder["loop"].notes == ["tell me a joke"]  # mid-task speech is a correction
    holder["loop"].cancel()
    await asyncio.gather(holder["loop"]._task, return_exceptions=True)
    await coord.process_frame(TranscriptionFrame("tell me a joke", "u", "t"), FrameDirection.DOWNSTREAM)
    assert isinstance(pushed[-1], TranscriptionFrame)


@pytest.mark.asyncio
async def test_screen_watch_reports_once_and_never_acts():
    class History:
        def __init__(self):
            self.frames = []

    class F:
        def __init__(self, u):
            self.url = u

    history = History()
    router = ScriptedRouter([])
    router.ask = AsyncMock(side_effect=[{"match": False}, {"match": True, "reason": "100% shown"}])
    said = []
    manager = WatchManager(history, router, lambda t: said.append(t))
    watch = manager.add("the download finishes", interval=0)
    history.frames.append(F("a"))
    await asyncio.sleep(0.6)
    history.frames.append(F("b"))
    assert await asyncio.wait_for(watch.task, 3) is True
    assert said == ["Heads up: the download finishes. 100% shown"]
    with pytest.raises(RuntimeError):
        WatchManager(None, router, print).add("x")


@pytest.mark.asyncio
async def test_live_session_routes_task_speech_before_app_launches():
    ws = AsyncMock()
    actions = AsyncMock()
    actions.submit = lambda *a: submitted.append(a)
    submitted = []
    control = AsyncMock()
    control.handle = AsyncMock(side_effect=[True, False])
    control.on_speech_start = lambda: starts.append(1)
    starts = []
    session = Session(ws, Protocol("openai"), Speaker(), actions, control)
    session.actions.interrupt = lambda: None
    await session.receive({"type": "input_audio_buffer.speech_started", "item_id": "i1"})
    await session.receive({"type": "conversation.item.input_audio_transcription.completed",
                           "item_id": "i1", "transcript": "stop"})
    await session.receive({"type": "input_audio_buffer.speech_started", "item_id": "i2"})
    await session.receive({"type": "conversation.item.input_audio_transcription.completed",
                           "item_id": "i2", "transcript": "open paint"})
    assert starts == [1, 1] and len(submitted) == 1 and submitted[0][0] == "open paint"
