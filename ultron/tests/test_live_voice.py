import sys
import asyncio
import base64
import json
from unittest.mock import AsyncMock, Mock

import pytest
from ultron.services.live_voice import Actions, Protocol, Session, Speaker, commands, setup
from ultron.arena import apply_drag, validate


@pytest.mark.parametrize("name", ["openai", "gemini"])
@pytest.mark.asyncio
async def test_handshake_audio(name):
    protocol = Protocol(name)
    ws = AsyncMock()
    ws.recv.return_value = '{"type":"session.updated"}' if protocol.openai else '{"setupComplete":{}}'
    await setup(ws, protocol, False)
    assert "voice chat only" in ws.send.call_args.args[0]
    data = protocol.audio(b"abcd")
    if protocol.openai:
        assert data["type"] == "input_audio_buffer.append"
        audio = data["audio"]
    else:
        blob = data["realtimeInput"]["audio"]
        assert blob["mimeType"] == "audio/pcm;rate=16000"
        audio = blob["data"]
    assert base64.b64decode(audio) == b"abcd"


@pytest.mark.asyncio
async def test_openai_late_transcript_and_audio():
    session = Session(AsyncMock(), Protocol("openai"), Speaker(), Mock())
    await session.receive({"type":"response.created", "response":{"id":"a"}})
    delta = {"type":"response.output_audio.delta","item_id":"item","response_id":"a",
             "delta":base64.b64encode(b"a"*96).decode()}
    await session.receive(delta)
    out = bytearray(48)
    session.speaker.render(out)
    assert out == b"a"*48
    for turn in ["old","new"]:
        await session.receive({"type":"input_audio_buffer.speech_started","item_id":turn})
    assert json.loads(session.ws.send.call_args.args[0])["audio_end_ms"] == 1
    await session.receive(delta)
    session.speaker.render(out)
    assert out == bytes(48)
    for turn in ["old","new","new"]:
        await session.receive({"type":"conversation.item.input_audio_transcription.completed",
                               "item_id":turn, "transcript":"open paint"})
    session.actions.submit.assert_called_once_with("open paint",session.notify)


@pytest.mark.asyncio
async def test_gemini_interrupt_and_final():
    session = Session(AsyncMock(), Protocol("gemini"), Speaker(), Mock())
    await session.receive({"serverContent":{"modelTurn":{"parts":[
        {"inlineData":{"mimeType":"audio/pcm;rate=24000","data":"YWJjZA=="}}]}}})
    assert session.speaker.data == b"abcd"
    await session.receive({"serverContent":{"interrupted":True}})
    assert not session.speaker.data
    for fragment in ["open", " paint"]:
        await session.receive({"serverContent":{"inputTranscription":{"text":fragment}}})
    session.actions.submit.assert_not_called()
    await session.receive({"serverContent":{"turnComplete":True}})
    session.actions.submit.assert_called_once_with("open paint", session.notify)


@pytest.mark.asyncio
async def test_launch_interrupt():
    actions = Actions(True)
    actions.desktop = Mock()
    notify = AsyncMock()
    actions.submit("Open Calculator and then open Paint.", notify)
    async with asyncio.timeout(3):
        while not notify.await_count:
            await asyncio.sleep(.01)
    actions.interrupt()
    await asyncio.gather(actions.task, return_exceptions=True)
    actions.desktop.perform.assert_called_once_with("open", {"target":"calculator"})


def test_app_scope():
    assert commands("open calculator and open chrome") == ["calculator","chrome"]
    for text in ["open cmd", "open chrome & calc", "don't open paint", "open paint then run terminal"]:
        assert not commands(text)
    actions = Actions(False)
    actions.submit("open chrome", AsyncMock())
    assert actions.task is None


def test_arena_validation():
    report = dict(id="penguin", role="agent", mode="single", level=1, score=941, voided=False)
    assert validate(report, 1) == 941
    with pytest.raises(ValueError):
        validate(dict(report,voided=True), 1)
    mouse = Mock()
    with pytest.raises(ValueError):
        apply_drag(mouse, [[0,0],[1280,800]])
    mouse.down.assert_not_called()
    apply_drag(mouse, [[1,1],[8,8]])
    mouse.up.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["openai", "gemini"])
async def test_duplex_with_mock_devices(monkeypatch, provider):
    import sys
    from contextlib import nullcontext
    from ultron.services.live_voice import duplex

    callbacks = {}
    device = Mock()

    def register(direction, **kwargs):
        callbacks[direction] = kwargs["callback"]
        return nullcontext()

    device.RawInputStream.side_effect = lambda **kw: register("in", **kw)
    device.RawOutputStream.side_effect = lambda **kw: register("out", **kw)
    monkeypatch.setitem(sys.modules, "sounddevice", device)
    sent = asyncio.Queue()

    class Connection:
        async def send(self, msg):
            await sent.put(json.loads(msg))

        async def __aiter__(self):
            audio = base64.b64encode(b"abcdefgh").decode()
            if provider == "openai":
                yield json.dumps({"type":"response.created", "response":{"id":"r"}})
                yield json.dumps({"type":"response.output_audio.delta","item_id":"i",
                                  "response_id":"r","delta":audio})
            else:
                yield json.dumps({"serverContent":{"modelTurn":{"parts":[
                    {"inlineData":{"mimeType":"audio/pcm;rate=24000","data":audio}}]}}})
            callbacks["in"](b"live")
            out = bytearray(4)
            callbacks["out"](out)
            assert out == b"abcd"
            assert await sent.get() == Protocol(provider).audio(b"live")
            if provider == "openai":
                yield json.dumps({"type":"input_audio_buffer.speech_started","item_id":"interrupt"})
            else:
                yield json.dumps({"serverContent":{"interrupted":True}})
            callbacks["out"](out)
            assert out == bytes(4)

    async with asyncio.timeout(3):
        await duplex(Connection(), Protocol(provider), Actions(False))


def test_model_trial_is_screen_only(monkeypatch):
    from ultron import arena
    monkeypatch.setenv("LLM_BASE_URL", "http://localhost:11434/v1")
    monkeypatch.setenv("LLM_MODEL", "test")
    page = Mock()
    page.is_visible.return_value = False
    page.screenshot.return_value = b"game"
    client = Mock()
    client.post.return_value.json.return_value = {
        "choices":[{"message":{"content":'{"drag":[[10,30],[50,60]]}'}}]}
    from contextlib import nullcontext
    monkeypatch.setattr(arena.httpx, "Client", lambda **kw: nullcontext(client))
    arena.model_play(page, "game prompt", 1)
    client.post.assert_called_once()
    page.mouse.up.assert_called_once()
    assert "Z2FtZQ==" in str(client.post.call_args)


@pytest.mark.asyncio
async def test_changed_screen_is_not_proof_of_expected_app(monkeypatch):
    monkeypatch.setenv("LIVE_VERIFY_APPS", "1")
    history = AsyncMock()
    history.feedback.return_value = "changed"
    actions = Actions(True, history)
    actions.desktop = Mock()
    # A notification changed the screen, but Calculator never appeared.
    actions.desktop.foreground_process.return_value = "explorer.exe"
    notify = AsyncMock()
    actions.submit("Open calculator and then open paint.", notify)
    await asyncio.wait_for(actions.task, timeout=5)
    actions.desktop.perform.assert_called_once_with("open", {"target": "calculator"})
    assert "unverified" in notify.await_args.args[0].lower()


@pytest.mark.asyncio
async def test_already_foreground_must_be_stable(monkeypatch):
    monkeypatch.setenv("LIVE_VERIFY_APPS", "1")
    actions = Actions(True)
    actions.desktop = Mock()
    # Paint steals focus immediately after the first Notepad observation.
    actions.desktop.foreground_process.side_effect = iter(["notepad.exe"] + ["mspaint.exe"] * 30)
    notify = AsyncMock()
    actions.submit("Open notepad", notify)
    await asyncio.wait_for(actions.task, timeout=5)
    actions.desktop.perform.assert_not_called()
    assert "unverified" in notify.await_args.args[0].lower()


@pytest.mark.asyncio
async def test_verified_plan_advances_only_on_exact_foreground(monkeypatch):
    monkeypatch.setenv("LIVE_VERIFY_APPS", "1")
    history = AsyncMock()
    actions = Actions(True, history)
    actions.desktop = Mock()
    actions.desktop.foreground_process.side_effect = iter([
        "explorer.exe", "CalculatorApp.exe", "calculatorapp.exe",
        "CalculatorApp.exe", "mspaint.exe", "mspaint.exe"])
    notify = AsyncMock()
    actions.submit("Open calculator and then open paint", notify)
    await asyncio.wait_for(actions.task, timeout=5)
    assert [c.args[1]["target"] for c in actions.desktop.perform.call_args_list] == ["calculator", "paint"]
    assert notify.await_count == 2
    assert all("verified in foreground" in c.args[0] for c in notify.await_args_list)
    history.sample.assert_not_awaited()
    history.feedback.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("observation", ["", RuntimeError("synthetic observer unavailable")])
async def test_missing_foreground_refuses_before_launch(monkeypatch, observation):
    monkeypatch.setenv("LIVE_VERIFY_APPS", "1")
    actions = Actions(True)
    actions.desktop = Mock()
    if isinstance(observation, Exception):
        actions.desktop.foreground_process.side_effect = observation
    else:
        actions.desktop.foreground_process.return_value = observation
    notify = AsyncMock()
    actions.submit("Open calculator and then open paint", notify)
    await actions.task
    actions.desktop.perform.assert_not_called()
    assert "not attempted" in notify.await_args.args[0]


@pytest.mark.asyncio
async def test_intervening_user_focus_change_stops_remaining_plan(monkeypatch):
    monkeypatch.setenv("LIVE_VERIFY_APPS", "1")
    actions = Actions(True)
    actions.desktop = Mock()
    actions.desktop.foreground_process.side_effect = iter([
        "explorer.exe", "calc.exe", "calc.exe", "explorer.exe"])
    notify = AsyncMock()
    actions.submit("Open calculator and then open paint", notify)
    await asyncio.wait_for(actions.task, timeout=5)
    actions.desktop.perform.assert_called_once_with("open", {"target": "calculator"})
    assert "changed" in notify.await_args.args[0]


@pytest.mark.asyncio
async def test_verified_already_open_app_does_not_launch_duplicate(monkeypatch):
    monkeypatch.setenv("LIVE_VERIFY_APPS", "1")
    actions = Actions(True)
    actions.desktop = Mock()
    actions.desktop.foreground_process.return_value = "NOTEPAD.EXE"
    notify = AsyncMock()
    actions.submit("Open notepad", notify)
    await asyncio.wait_for(actions.task, timeout=5)
    actions.desktop.perform.assert_not_called()
    assert "already in foreground" in notify.await_args.args[0]


@pytest.mark.asyncio
async def test_verified_open_failure_never_retries(monkeypatch):
    monkeypatch.setenv("LIVE_VERIFY_APPS", "1")
    actions = Actions(True)
    actions.desktop = Mock()
    actions.desktop.foreground_process.return_value = "explorer.exe"
    actions.desktop.perform.side_effect = RuntimeError("synthetic launch failure")
    notify = AsyncMock()
    actions.submit("Open calculator and then open paint", notify)
    await actions.task
    actions.desktop.perform.assert_called_once_with("open", {"target": "calculator"})
    assert "unverified" in notify.await_args.args[0]


@pytest.mark.asyncio
async def test_verified_launch_barge_in_cancels_next_step(monkeypatch):
    monkeypatch.setenv("LIVE_VERIFY_APPS", "1")
    actions = Actions(True)
    actions.desktop = Mock()
    actions.desktop.foreground_process.return_value = "explorer.exe"
    notify = AsyncMock()
    actions.submit("Open calculator and then open paint", notify)
    async with asyncio.timeout(3):
        while not actions.desktop.perform.called:
            await asyncio.sleep(.01)
    actions.interrupt()
    await asyncio.gather(actions.task, return_exceptions=True)
    actions.desktop.perform.assert_called_once_with("open", {"target": "calculator"})


@pytest.mark.asyncio
async def test_foreground_verification_default_off(monkeypatch):
    monkeypatch.delenv("LIVE_VERIFY_APPS", raising=False)
    actions = Actions(True)
    actions.desktop = Mock()
    notify = AsyncMock()
    actions.submit("Open notepad", notify)
    await actions.task
    actions.desktop.perform.assert_called_once_with("open", {"target": "notepad"})
    actions.desktop.foreground_process.assert_not_called()
    assert "unchecked" in notify.await_args.args[0]


@pytest.mark.skipif(sys.platform != "win32", reason="drives Win32 APIs")
def test_foreground_reader_is_read_only_and_respects_disable(monkeypatch):
    from ultron.services.desktop_control import DesktopControl
    from ultron.mcp_server import windows
    read = Mock(return_value=("private window title", "notepad.exe"))
    monkeypatch.setattr(windows, "active_window", read)
    controller = DesktopControl()
    controller.set_enabled(False)
    with pytest.raises(PermissionError):
        controller.foreground_process()
    read.assert_not_called()
    controller.set_enabled(True)
    assert controller.foreground_process() == "notepad.exe"
    read.assert_called_once_with()
