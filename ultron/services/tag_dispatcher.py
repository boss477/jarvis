"""Streaming Tag Dispatcher for Ultron Guide & Act Pipeline.

Sits between the streaming LLM and TTS.
1. Intercepts streaming TextFrames.
2. Buffers on '[' to catch inline tags: [OPEN:...], [POINT:x,y:...], [HOTKEY:...], [TYPE:...], [CLICK:...].
3. Strips all bracketed tags from the text stream so TTS never speaks code aloud.
4. Executes tag handlers in order without blocking TTS speech.
5. Applies ActionGate security checks to prevent indirect prompt injection from screen text.
6. Implements Graceful Degradation: If [CLICK:<ref>] fails to invoke, it falls back to
   Guide Mode by finding the element bounds and triggering [POINT:x,y:label] on the overlay!
"""

import asyncio
import inspect
import re
from typing import Any, Callable
from loguru import logger

from pipecat.frames.frames import (
    Frame,
    LLMContextFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    TextFrame,
    TranscriptionFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from .action_gate import action_gate
from .app_indexer import app_indexer
from .fast_input import send_hotkey, send_type
from .activity_guard import UserActivityGuard
from .ledger import SessionLedger

# Maximum chars to buffer for a tag before assuming it's not a tag and flushing
MAX_TAG_BUFFER = 200

# Regex matching valid tags: [TAG_NAME:PAYLOAD] or [TAG_NAME]
TAG_PATTERN = re.compile(r"^\[([A-Za-z0-9_]+)(?::(.*))?\]$", re.DOTALL)


class StreamingTagDispatcher(FrameProcessor):
    """Streaming tag interceptor, TTS stripper, and ordered action dispatcher."""

    def __init__(self, overlay: Any = None, activity_guard=None, ledger=None, history=None, **kwargs):
        super().__init__(**kwargs)
        self._overlay = overlay
        self._buffer = ""
        self._in_tag = False
        self._activity_guard = activity_guard
        self._ledger = ledger
        self.history = history
        self._queue = asyncio.Queue(maxsize=32)
        self._worker = None
        self._interrupted = False

        # Tag handler registry
        self.handlers: dict[str, Callable[[str], Any]] = {
            "OPEN": self._handle_open,
            "POINT": self._handle_point,
            "HOTKEY": self._handle_hotkey,
            "TYPE": self._handle_type,
            "CLICK": self._handle_click,
            "WAIT": self._handle_wait,
        }

    def set_overlay(self, overlay: Any) -> None:
        self._overlay = overlay

    async def _handle_open(self, target: str) -> None:
        """Launch app, shortcut, or URL in background thread."""
        target = target.strip()
        logger.info(f"[tag_dispatcher] executing [OPEN:{target}]")
        success, msg = await asyncio.to_thread(app_indexer.launch, target)
        logger.debug(f"[tag_dispatcher] [OPEN] result: {msg}")
        return success

    async def _handle_point(self, payload: str) -> None:
        """Guide mode: point companion at coordinate and display label."""
        parts = [p.strip() for p in payload.split(":", 2)]
        coords = parts[0].split(",")
        try:
            x = int(coords[0].strip())
            y = int(coords[1].strip())
        except (IndexError, ValueError):
            logger.warning(f"[tag_dispatcher] invalid coords in [POINT:{payload}]")
            return

        label = parts[1] if len(parts) > 1 else ""
        logger.info(f"[tag_dispatcher] guide pointing to ({x}, {y}) '{label}'")
        if self._overlay and hasattr(self._overlay, "point_to"):
            self._overlay.point_to(x, y, label)

    async def _handle_hotkey(self, combo: str) -> None:
        """Press keyboard shortcut."""
        logger.info(f"[tag_dispatcher] executing [HOTKEY:{combo}]")
        success, msg = await asyncio.to_thread(send_hotkey, combo)
        logger.debug(f"[tag_dispatcher] [HOTKEY] result: {msg}")
        return success

    async def _handle_type(self, text: str) -> None:
        """Type text via SendInput."""
        logger.info(f"[tag_dispatcher] executing [TYPE:{text[:30]}...]")
        success, msg = await asyncio.to_thread(send_type, text)
        logger.debug(f"[tag_dispatcher] [TYPE] result: {msg}")
        return success

    async def _handle_click(self, target: str) -> None:
        """Click coordinate or accessible element with graceful degradation to [POINT]."""
        target = target.strip()
        logger.info(f"[tag_dispatcher] executing [CLICK:{target}]")
        # Check if coordinates (x, y)
        if "," in target:
            try:
                coords = [int(p.strip()) for p in target.split(",")]
                x, y = coords[0], coords[1]
                import ctypes
                ctypes.windll.user32.SetCursorPos(x, y)
                ctypes.windll.user32.mouse_event(2, 0, 0, 0, 0)  # MOUSEEVENTF_LEFTDOWN
                ctypes.windll.user32.mouse_event(4, 0, 0, 0, 0)  # MOUSEEVENTF_LEFTUP
                return
            except Exception as e:
                logger.warning(f"[tag_dispatcher] coordinate click failed: {e}")

        # Otherwise try UIA invoke with graceful degradation to [POINT]
        try:
            from mcp_server.uia import click_element, find_element_bounds
            res = await asyncio.to_thread(click_element, target)
            logger.debug(f"[tag_dispatcher] UIA click result: {res}")
            # Graceful degradation fallback: if element could not be clicked, point to it!
            if "No element named" in res or "Error" in res:
                logger.info(f"[tag_dispatcher] click failed, attempting graceful degradation to [POINT] for '{target}'")
                bounds = await asyncio.to_thread(find_element_bounds, target)
                if bounds and self._overlay and hasattr(self._overlay, "point_to"):
                    cx = (bounds[0] + bounds[2]) // 2
                    cy = (bounds[1] + bounds[3]) // 2
                    self._overlay.point_to(cx, cy, target)
                return False
        except Exception as exc:
            logger.warning(f"[tag_dispatcher] UIA click for '{target}' failed: {exc}")
            return False

    async def _handle_wait(self, seconds_str: str) -> None:
        """Wait pause."""
        try:
            sec = float(seconds_str.strip())
            await asyncio.sleep(sec)
        except Exception:
            pass

    def _dispatch_tag(self, raw_tag: str) -> None:
        """Parse tag, verify security gate, and launch handler task."""
        if self._interrupted:
            return
        m = TAG_PATTERN.match(raw_tag.strip())
        if not m:
            logger.debug(f"[tag_dispatcher] unrecognized tag syntax: {raw_tag}")
            return

        tag_name = m.group(1).upper()
        payload = m.group(2) or ""

        if self._activity_guard and self._activity_guard.blocked() and tag_name in {"CLICK", "TYPE", "HOTKEY", "OPEN"}:
            logger.info("[tag_dispatcher] action yielded to recent user input")
            self.interrupt()
            if self._ledger: self._ledger.record("action_paused", tag=tag_name, payload=payload)
            return

        # Security check: verify user voice audio intent
        allowed, reason = action_gate.is_tag_allowed(tag_name)
        if not allowed:
            logger.warning(f"[tag_dispatcher] dropped tag [{tag_name}:{payload}]: {reason}")
            return

        if self._ledger: self._ledger.record("tag_dispatched", tag=tag_name, payload=payload)

        handler = self.handlers.get(tag_name)
        if handler:
            if self._queue.full():
                logger.warning("Action queue full, dropping remaining actions")
                self.interrupt()
                return
            self._queue.put_nowait((tag_name, handler, payload))
            if not self._worker or self._worker.done():
                self._worker = asyncio.create_task(self._drain())

    def interrupt(self):
        self._interrupted = True
        self._buffer = ""
        self._in_tag = False
        while not self._queue.empty():
            self._queue.get_nowait()
            self._queue.task_done()
        if self._worker and self._worker is not asyncio.current_task() and not self._worker.done():
            self._worker.cancel()
        self._worker = None

    async def cleanup(self):
        worker = self._worker
        self.interrupt()
        if worker:
            await asyncio.gather(worker, return_exceptions=True)
        await super().cleanup()

    async def _drain(self):
        while not self._queue.empty():
            name, handler, payload = self._queue.get_nowait()
            act = name in {"OPEN", "TYPE", "HOTKEY", "CLICK"}
            try:
                before = await self.history.sample() if act and self.history else None
                if act and self._activity_guard and self._activity_guard.blocked():
                    self.interrupt()
                    return
                result = handler(payload)
                if inspect.isawaitable(result):
                    result = await result
                if result is False:
                    logger.warning(f"{name} failed, stopping queued actions")
                    self.interrupt()
                    return
                if act and self.history:
                    outcome = await self.history.feedback(before)
                    if self._ledger:
                        self._ledger.record("screen_feedback", tag=name, outcome=outcome)
                    if outcome != "changed":
                        logger.warning(f"{name} visual feedback {outcome}, stopping queue")
                        self.interrupt()
                        return
            except Exception:
                logger.exception("Desktop action failed")
                self.interrupt()
                return

            finally:
                self._queue.task_done()

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)

        # Track spoken utterances for the security gate
        if isinstance(frame, TranscriptionFrame):
            if hasattr(frame, "text") and frame.text:
                action_gate.update_user_utterance(frame.text)
            await self.push_frame(frame, direction)
            return

        if isinstance(frame, LLMContextFrame):
            # Extract last user message if present
            if hasattr(frame, "context") and hasattr(frame.context, "messages"):
                for msg in reversed(frame.context.messages):
                    if msg.get("role") == "user":
                        content = msg.get("content", "")
                        if isinstance(content, str):
                            action_gate.update_user_utterance(content)
                        break
            await self.push_frame(frame, direction)
            return

        if isinstance(frame, LLMFullResponseStartFrame):
            self._interrupted = False
            self._buffer = ""
            self._in_tag = False
            await self.push_frame(frame, direction)
            return

        if isinstance(frame, LLMFullResponseEndFrame):
            # Flush any remaining text in buffer if unclosed
            if self._buffer:
                # If it's a closed tag, dispatch it
                if self._buffer.startswith("[") and self._buffer.endswith("]"):
                    self._dispatch_tag(self._buffer)
                else:
                    await self.push_frame(TextFrame(text=self._buffer), direction)
                self._buffer = ""
                self._in_tag = False
            await self.push_frame(frame, direction)
            return

        if isinstance(frame, TextFrame):
            incoming_text = frame.text
            clean_speech = ""

            for char in incoming_text:
                if char == "[":
                    self._in_tag = True
                    self._buffer = "["
                elif char == "]" and self._in_tag:
                    self._buffer += "]"
                    # Tag is complete: dispatch and strip from speech
                    self._dispatch_tag(self._buffer)
                    self._buffer = ""
                    self._in_tag = False
                elif self._in_tag:
                    self._buffer += char
                    # Prevent runaway buffering if an unclosed '[' appears
                    if len(self._buffer) > MAX_TAG_BUFFER:
                        clean_speech += self._buffer
                        self._buffer = ""
                        self._in_tag = False
                else:
                    clean_speech += char

            # Push cleaned speech downstream to TTS immediately
            if clean_speech:
                await self.push_frame(TextFrame(text=clean_speech), direction)
            return

        await self.push_frame(frame, direction)
