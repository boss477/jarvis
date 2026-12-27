import asyncio
from unittest.mock import AsyncMock
from PIL import Image
import pytest
from pipecat.frames.frames import LLMContextFrame, UserStartedSpeakingFrame
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.frame_processor import FrameProcessor, FrameDirection
from ultron.services import plan_processor
from ultron.services.action_gate import action_gate
from ultron.services.barge_in import BargeInProcessor
from ultron.services.screen_history import ScreenHistory, Sample
from ultron.services.tag_dispatcher import StreamingTagDispatcher
from ultron.services.vision import VisionContextInjector, VisionState


def sample(t, gray):
    return Sample(t, str(t), Image.new("L", (96, 54), gray))


@pytest.mark.asyncio
async def test_history():
    frames = iter([sample(1, 0), sample(2, 2), sample(3, 200), sample(124, 200)])
    history = ScreenHistory(lambda: next(frames))
    first = await history.sample()
    assert await history.feedback(first, 0) == "unchanged"
    assert await history.feedback(first, 0) == "changed"
    assert history.recall(2, now=4) is first
    assert len(history.frames) == 2
    await history.sample()
    assert history.recall(10, now=124) is None


@pytest.mark.asyncio
async def test_silent_interrupt(monkeypatch):
    monkeypatch.setattr(FrameProcessor, "process_frame", AsyncMock())
    action_gate.update_user_utterance("open chrome")
    d = StreamingTagDispatcher()
    calls = []
    d.handlers["OPEN"] = calls.append
    d._dispatch_tag("[WAIT:1]")
    d._dispatch_tag("[OPEN:chrome]")
    worker = d._worker
    await asyncio.sleep(0)
    barge = BargeInProcessor(on_turn=d.interrupt)
    barge.push_frame = AsyncMock()
    await barge.process_frame(UserStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
    await asyncio.gather(worker, return_exceptions=True)
    d._dispatch_tag("[OPEN:stale]")
    assert not calls and d._queue.empty() and d._worker is None


@pytest.mark.asyncio
async def test_feedback_stops_next_action():
    history = AsyncMock()
    history.feedback.return_value = "unchanged"
    d = StreamingTagDispatcher(history=history)
    action_gate.update_user_utterance("open chrome")
    calls = []
    d.handlers["OPEN"] = calls.append
    d._dispatch_tag("[OPEN:chrome]")
    d._dispatch_tag("[OPEN:spotify]")
    await d._worker
    assert calls == ["chrome"]


@pytest.mark.asyncio
async def test_recall_only_requested(monkeypatch):
    monkeypatch.setattr(FrameProcessor, "process_frame", AsyncMock())
    import time
    history = ScreenHistory()
    history.frames.append(sample(time.time()-8, 100))
    proc = VisionContextInjector(state=VisionState(), history=history)
    proc.push_frame = AsyncMock()
    for question in ["hello", "what was on screen 5 seconds ago"]:
        ctx = LLMContext(messages=[{"role":"user","content":question}])
        await proc.process_frame(LLMContextFrame(ctx), FrameDirection.DOWNSTREAM)
        assert isinstance(ctx.messages[-1]["content"], list) == ("screen" in question)


@pytest.mark.asyncio
@pytest.mark.parametrize("interrupt", [True, False])
async def test_plan_stops(monkeypatch, interrupt):
    monkeypatch.setattr(FrameProcessor, "process_frame", AsyncMock())
    plan = plan_processor.PlanProcessor("mock", "mock", "model", "key")
    plan.push_frame = AsyncMock()
    plan._make_plan = AsyncMock(return_value=[{"tool":"open_app"}]*2)
    client = AsyncMock()
    client.__aenter__.return_value = client
    monkeypatch.setattr(plan_processor, "MCPClient", lambda url: client)
    async def invoke(*args):
        if interrupt:
            plan.interrupt()
            return "ok"
        raise RuntimeError("failed")
    client.call_tool.side_effect = invoke
    ctx = LLMContext(messages=[{"role":"user","content":"open chrome and then open spotify"}])
    await plan.process_frame(LLMContextFrame(ctx), FrameDirection.DOWNSTREAM)
    assert client.call_tool.await_count == 1
    assert plan.push_frame.await_count == (0 if interrupt else 3)

@pytest.mark.asyncio
async def test_partial_captions_are_read_only_and_discarded_on_stop(monkeypatch):
    from ultron.services import speech_preview
    from unittest.mock import Mock
    from pipecat.frames.frames import InputAudioRawFrame, UserStoppedSpeakingFrame
    monkeypatch.setattr(FrameProcessor, "process_frame", AsyncMock())
    monkeypatch.setattr(speech_preview, "decode", lambda *args: "open chrome")
    monkeypatch.setattr(speech_preview.app_indexer, "resolve", lambda name: "chrome.exe")
    launch = Mock()
    monkeypatch.setattr(speech_preview.app_indexer, "launch", launch)
    overlay = Mock()
    proc = speech_preview.SpeechPreview(Mock(), overlay)
    proc.push_frame = AsyncMock()
    async def send(frame):
        await proc.process_frame(frame, FrameDirection.DOWNSTREAM)
    await send(UserStartedSpeakingFrame())
    audio = InputAudioRawFrame(audio=bytes(24000), sample_rate=16000, num_channels=1)
    await send(audio)
    await proc.pending
    assert "open chrome" in overlay.set_text.call_args.args[0]
    await send(audio)
    await send(UserStoppedSpeakingFrame())
    await proc.pending
    overlay.set_text.assert_called_with("")
    launch.assert_not_called()
