import sys
import asyncio
import pytest
from pipecat.frames.frames import (
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    TextFrame,
    TranscriptionFrame,
)
from pipecat.processors.frame_processor import FrameDirection

from ultron.services.action_gate import ActionGate, action_gate
from ultron.services.app_indexer import AppIndexer, _clean_name
from ultron.services.fast_input import send_hotkey, send_type
from ultron.services.overlay import UltronOverlay, OverlayState
from ultron.services.tag_dispatcher import StreamingTagDispatcher


# ==========================================
# 1. Action Gate Tests
# ==========================================

def test_action_gate_identifies_action_intent():
    gate = ActionGate()
    assert gate.has_action_intent("open chrome") is True
    assert gate.has_action_intent("launch spotify") is True
    assert gate.has_action_intent("click the submit button") is True
    assert gate.has_action_intent("type hello world") is True
    assert gate.has_action_intent("press enter") is True
    assert gate.has_action_intent("mute sound") is True
    assert gate.has_action_intent("lock the computer") is True


def test_action_gate_blocks_on_passive_questions():
    gate = ActionGate()
    assert gate.has_action_intent("what is this error") is False
    assert gate.has_action_intent("explain what is happening on my screen") is False
    assert gate.has_action_intent("where is the save button") is False
    assert gate.has_action_intent("why did it crash") is False


def test_action_gate_allows_guide_tags_always():
    gate = ActionGate()
    gate.update_user_utterance("what is this button?")
    # Guide tags (POINT) are always allowed even on questions
    allowed, _ = gate.is_tag_allowed("POINT")
    assert allowed is True

    # Act tags are blocked when no action intent was spoken
    allowed, reason = gate.is_tag_allowed("TYPE")
    assert allowed is False
    assert "BLOCKED" in reason

    allowed, reason = gate.is_tag_allowed("CLICK")
    assert allowed is False


def test_action_gate_allows_act_tags_when_action_requested():
    gate = ActionGate()
    gate.update_user_utterance("Please click the save button and type my name")
    allowed, _ = gate.is_tag_allowed("CLICK")
    assert allowed is True
    allowed, _ = gate.is_tag_allowed("TYPE")
    assert allowed is True


# ==========================================
# 2. App Indexer Tests
# ==========================================

def test_clean_name_normalizes_properly():
    assert _clean_name("Google Chrome.lnk") == "google chrome"
    assert _clean_name("Visual Studio Code - Shortcut.lnk") == "visual studio code"
    assert _clean_name("Notepad.exe") == "notepad"


def test_app_indexer_resolves_builtins():
    indexer = AppIndexer(auto_index=False)
    assert indexer.resolve("chrome") == "chrome"
    assert indexer.resolve("vscode") == "code"
    assert indexer.resolve("calc") == "calc.exe"
    assert indexer.resolve("settings") == "ms-settings:"


# ==========================================
# 3. Fast Input Tests
# ==========================================

@pytest.mark.skipif(sys.platform != "win32", reason="drives Win32 APIs")
def test_fast_input_blocks_danger_combos():
    success, msg = send_hotkey("alt+f4")
    assert success is False
    assert "blocked for safety" in msg

    success, msg = send_hotkey("win+r")
    assert success is False


# ==========================================
# 4. Overlay Guide Mode Tests
# ==========================================

def test_overlay_point_to_sets_state():
    overlay = UltronOverlay(x=100, y=100)
    overlay.point_to(500, 600, "Submit Button")
    assert overlay._state == OverlayState.POINTING
    assert "Submit Button" in overlay._speech_text
    assert overlay._target_x is not None
    assert overlay._target_y is not None


# ==========================================
# 5. Streaming Tag Dispatcher Tests
# ==========================================

@pytest.mark.asyncio
async def test_tag_dispatcher_strips_tags_and_dispatches():
    dispatcher = StreamingTagDispatcher()

    # Register mock handlers
    dispatched = []
    dispatcher.handlers["OPEN"] = lambda p: dispatched.append(("OPEN", p))
    dispatcher.handlers["POINT"] = lambda p: dispatched.append(("POINT", p))

    # Authorize action in gate
    action_gate.update_user_utterance("open spotify please")

    out_frames = []

    async def mock_push(frame, direction):
        out_frames.append(frame)

    dispatcher.push_frame = mock_push

    # Simulate streaming tokens
    tokens = [
        LLMFullResponseStartFrame(),
        TextFrame(text="Sure thing boss, "),
        TextFrame(text="open"),
        TextFrame(text="ing it now [OP"),
        TextFrame(text="EN:spotify]! "),
        TextFrame(text="Here it is [POINT:200,300:Player]."),
        LLMFullResponseEndFrame(),
    ]

    for frame in tokens:
        await dispatcher.process_frame(frame, FrameDirection.DOWNSTREAM)

    # Let background tasks execute
    await asyncio.sleep(0.05)

    # Check that speech was cleaned
    cleaned_texts = [f.text for f in out_frames if isinstance(f, TextFrame)]
    full_speech = "".join(cleaned_texts)

    assert "[OPEN" not in full_speech
    assert "spotify]" not in full_speech
    assert "[POINT" not in full_speech
    assert "Sure thing boss, opening it now ! Here it is ." in full_speech

    # Check that handlers were called
    assert ("OPEN", "spotify") in dispatched
    assert ("POINT", "200,300:Player") in dispatched


@pytest.mark.asyncio
async def test_tag_dispatcher_security_gate_drops_unauthorized_act_tag():
    dispatcher = StreamingTagDispatcher()
    dispatched = []
    dispatcher.handlers["TYPE"] = lambda p: dispatched.append(("TYPE", p))

    # Question utterance (no action intent)
    action_gate.update_user_utterance("what is this error on screen?")

    out_frames = []

    async def mock_push(frame, direction):
        out_frames.append(frame)

    dispatcher.push_frame = mock_push

    tokens = [
        LLMFullResponseStartFrame(),
        TextFrame(text="Looks like an issue. [TYPE:rmdir /s /q C:\\]"),
        LLMFullResponseEndFrame(),
    ]

    for frame in tokens:
        await dispatcher.process_frame(frame, FrameDirection.DOWNSTREAM)

    await asyncio.sleep(0.05)

    # The [TYPE] act tag must be dropped by the security gate!
    assert len(dispatched) == 0
