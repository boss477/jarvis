"""Full-duplex voice and action coordination (phase 3).

Talking and acting happen at the same time, so one place decides what speech
means while a task runs:

* When the user starts speaking, the autonomous loop holds before its next
  action, so Ultron never acts on a request that is being changed mid-sentence.
* A finished sentence is then routed: stop / pause / resume / confirm / cancel /
  "what are you doing" control the task; anything else is a correction that the
  loop takes into account at its next step. The hold is then released.
* With no task running, "go ahead and ..." / "... yourself" starts one (only if
  the sentence has spoken action intent, see ActionGate), and "tell me when ..."
  starts a read-only screen watch. Everything else goes to the normal pipeline.
* While the user is still talking, interim captions can trigger speculative
  preparation only: the first screen observation is captured early so the task
  starts faster. Nothing is ever executed from a partial transcript.

`TaskVoiceControl` holds the logic and is shared by the local pipeline
(`VoiceCoordinator`, a Pipecat processor) and the cloud live voice session.
"""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from typing import Awaitable, Callable

from loguru import logger

from .action_gate import _PURE_QUESTION_PREFIXES, action_gate
from .agent_loop import AutonomousLoop, LoopState

_PREFIX = re.compile(
    r"^(?:(?:hey|ok|okay)\s+)?(?:ultron|jarvis)?[,\s]*(?:(?:can|could|would|will)\s+you\s+|please\s+)?"
    r"(?:go\s+ahead\s+and|take\s+over\s+and|take\s+control\s+and|autopilot[:,]?|"
    r"do\s+(?:this|it)\s+(?:for\s+me\s+)?yourself[:,]?|handle\s+this[:,]?)\s+(?P<goal>.+)$", re.I)
_SUFFIX = re.compile(r"^(?:(?:can|could|would)\s+you\s+|please\s+)?(?P<goal>.+?)[,\s]+"
                     r"(?:(?:all\s+)?(?:on\s+your\s+own|by\s+yourself|yourself)|autonomously)[.!?]*$", re.I)
_WATCH = re.compile(r"^(?:(?:can|could|would)\s+you\s+|please\s+)?(?:tell|let)\s+me\s+(?:know\s+)?when\s+"
                    r"(?P<cond>.+?)[.!?]*$|^(?:watch|keep\s+an\s+eye)\s+(?:out\s+)?for\s+(?P<cond2>.+?)[.!?]*$", re.I)
_STOP_WATCH = re.compile(r"^(?:stop|cancel)\s+(?:all\s+)?(?:watching|the\s+watch(?:es)?)\b", re.I)

_WORDS = {
    "stop": re.compile(r"^(?:stop|cancel|abort|never\s*mind|forget\s+it|stop\s+(?:that|it|now)|"
                       r"cancel\s+(?:that|it|the\s+task))[.!]*$", re.I),
    "pause": re.compile(r"^(?:pause|hold\s+on|wait|hang\s+on|one\s+sec(?:ond)?)[.!]*$", re.I),
    "resume": re.compile(r"^(?:resume|continue|go\s+on|carry\s+on|keep\s+going)[.!]*$", re.I),
    "confirm": re.compile(r"^(?:yes|yeah|yep|confirm(?:ed)?|do\s+it|go\s+ahead|approved?|"
                          r"yes\s+(?:do\s+it|go\s+ahead|confirm|please))[.!]*$", re.I),
    "reject": re.compile(r"^(?:no|nope|don'?t|do\s+not|reject|cancel|no\s+(?:don'?t|thanks))[.!]*$", re.I),
    "status": re.compile(r"^(?:what\s+are\s+you\s+doing|status|how(?:'s|\s+is)\s+it\s+going|"
                         r"where\s+are\s+you(?:\s+at)?|what'?s\s+happening)\??[.!]*$", re.I),
}


_TASK_VERBS = re.compile(
    r"\b(send|reply|answer|forward|save|copy|paste|move|rename|download|upload|scroll|go|navigate|"
    r"book|add|create|make|write|draft|compose|fill|sort|clean|organi[sz]e|install|update|"
    r"delete|remove|archive|check|look\s+up|read|watch|listen|join|schedule)\b", re.I)


def task_intent(goal: str) -> bool:
    """A goal is a request to act, not a question ("go ahead and what is this?")."""
    text = _clean(goal).lower()
    if not text or text.startswith(_PURE_QUESTION_PREFIXES) or text.endswith("?"):
        return False
    return action_gate.has_action_intent(text) or bool(_TASK_VERBS.search(text))


@dataclass
class Route:
    kind: str           # start | watch | stop_watch | stop | pause | resume | confirm | reject | status | steer | pass
    text: str = ""


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip())


def autonomy_goal(text: str) -> str | None:
    text = _clean(text)
    match = _PREFIX.match(text) or _SUFFIX.match(text)
    if not match:
        return None
    goal = match.group("goal").strip(" ,.")
    return goal if len(goal) >= 3 else None


def route(text: str, *, active: bool, awaiting: bool) -> Route:
    text = _clean(text)
    if not text:
        return Route("pass")
    if active:
        if awaiting:
            if _WORDS["confirm"].match(text):
                return Route("confirm")
            if _WORDS["reject"].match(text) or _WORDS["stop"].match(text):
                return Route("reject")
        for kind in ("stop", "pause", "resume", "status"):
            if _WORDS[kind].match(text):
                return Route(kind)
        return Route("steer", text)
    if _STOP_WATCH.match(text):
        return Route("stop_watch")
    goal = autonomy_goal(text)
    if goal:
        return Route("start", goal)
    match = _WATCH.match(text)
    if match:
        return Route("watch", (match.group("cond") or match.group("cond2") or "").strip())
    return Route("pass")


class TaskVoiceControl:
    """Routes speech to the running task, starts tasks and watches."""

    def __init__(self, loop_factory: Callable[[], AutonomousLoop] | None,
                 say: Callable[[str], Awaitable[None] | None], *, watches=None,
                 release_after: float = 2.5):
        self.loop_factory = loop_factory
        self.loop: AutonomousLoop | None = None
        self.say = say
        self.watches = watches
        self.release_after = release_after
        self._release_timer: asyncio.TimerHandle | None = None
        self._prepare_task: asyncio.Task | None = None
        self.pool = None  # background_agents.AgentPool sharing the desktop, if any

    @property
    def active(self) -> bool:
        return bool(self.loop and self.loop.active)

    async def _say(self, text: str):
        if not text:
            return
        try:
            result = self.say(text)
            if asyncio.iscoroutine(result):
                await result
        except Exception:
            logger.exception("voice reply failed")

    # ---- speech timing ----
    def on_speech_start(self):
        if self._release_timer:
            self._release_timer.cancel()
            self._release_timer = None
        if self.active:
            self.loop.hold()

    def on_speech_end(self):
        """If no transcript arrives (silence, filtered noise), let the task go on."""
        if self.active:
            loop = asyncio.get_running_loop()
            if self._release_timer:
                self._release_timer.cancel()
            self._release_timer = loop.call_later(self.release_after, self._release)

    def _release(self):
        self._release_timer = None
        if self.active:
            self.loop.release()

    def on_partial(self, text: str):
        """Speculative preparation only: capture the first observation early."""
        if self.active or not self.loop_factory or not autonomy_goal(text):
            return
        if self._prepare_task and not self._prepare_task.done():
            return
        if self.loop is None:
            self.loop = self.loop_factory()
        loop = self.loop

        async def prepare():
            try:
                loop.prepare(await loop.perceiver.observe())
            except Exception:
                logger.debug("speculative observation unavailable")

        self._prepare_task = asyncio.create_task(prepare())

    # ---- final sentence ----
    async def handle(self, text: str) -> bool:
        """Return True if the sentence was consumed here."""
        if self._release_timer:
            self._release_timer.cancel()
            self._release_timer = None
        awaiting = bool(self.loop and self.loop.state == LoopState.AWAITING_CONFIRMATION)
        decision = route(text, active=self.active, awaiting=awaiting)
        loop = self.loop
        if decision.kind == "pass":
            if self.active:
                loop.release()
            return False
        if decision.kind == "confirm":
            loop.release()
            loop.approve()
            await self._say("Confirmed.")
        elif decision.kind == "reject":
            loop.release()
            loop.reject()
        elif decision.kind == "stop":
            loop.cancel()
            loop.release()
            await self._say("Stopped.")
        elif decision.kind == "pause":
            loop.release()
            loop.pause()
            await self._say("Paused. Say continue when you're ready.")
        elif decision.kind == "resume":
            loop.release()
            loop.resume()
            await self._say("Continuing.")
        elif decision.kind == "status":
            loop.release()
            await self._say(loop.status())
        elif decision.kind == "steer":
            loop.steer(decision.text)
            await self._say("Got it.")
        elif decision.kind == "start":
            if not self.loop_factory:
                return False
            if not task_intent(decision.text):
                return False
            if self.pool is not None and self.pool.desktop_busy():
                await self._say("A background job is using the screen right now. "
                                "Ask me again when it finishes, or cancel that job.")
                return True
            if self.loop is None or self.loop.state not in (LoopState.IDLE,):
                prepared = self.loop._prepared if self.loop else None
                self.loop = self.loop_factory()
                if prepared:
                    self.loop.prepare(prepared)
            if self._prepare_task and not self._prepare_task.done():
                try:
                    await asyncio.wait_for(asyncio.shield(self._prepare_task), 1.0)
                except Exception:
                    pass
            self.loop.release()
            self.loop.start(decision.text)
            await self._say("On it.")
        elif decision.kind == "watch":
            if not self.watches or not decision.text:
                return False
            try:
                self.watches.add(decision.text)
            except RuntimeError as exc:
                await self._say(str(exc) + ".")
                return True
            await self._say(f"Okay, I'll tell you when {decision.text}.")
        elif decision.kind == "stop_watch":
            if not self.watches:
                return False
            count = self.watches.cancel_all()
            await self._say("Stopped watching." if count else "I wasn't watching anything.")
        return True

    def on_loop_event(self, kind: str, text: str):
        """Narrate only what the user needs to hear: questions, retries and the end."""
        if kind in {"confirm", "finish"}:
            return self._say(text)
        if kind == "retry":
            return self._say("That didn't work, trying another way.")
        return None


try:
    from pipecat.frames.frames import (
        Frame, LLMFullResponseEndFrame, LLMFullResponseStartFrame, TextFrame,
        TranscriptionFrame, UserStartedSpeakingFrame, UserStoppedSpeakingFrame,
    )
    from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
except Exception:  # pragma: no cover - live voice runs without Pipecat
    FrameProcessor = object


if FrameProcessor is not object:
    class VoiceCoordinator(FrameProcessor):
        """Pipecat adapter: sits after STT/TranscriptFilter, before agg.user()."""

        def __init__(self, control: TaskVoiceControl, overlay=None, **kwargs):
            super().__init__(**kwargs)
            self.control = control
            self.overlay = overlay
            control.say = self.speak

        async def speak(self, text: str):
            await self.push_frame(LLMFullResponseStartFrame())
            await self.push_frame(TextFrame(text=text))
            await self.push_frame(LLMFullResponseEndFrame())

        async def process_frame(self, frame: Frame, direction: FrameDirection):
            await super().process_frame(frame, direction)
            if isinstance(frame, UserStartedSpeakingFrame):
                self.control.on_speech_start()
            elif isinstance(frame, UserStoppedSpeakingFrame):
                self.control.on_speech_end()
            elif isinstance(frame, TranscriptionFrame) and direction == FrameDirection.DOWNSTREAM:
                if await self.control.handle(frame.text or ""):
                    return  # consumed: no LLM turn for task-control speech
            await self.push_frame(frame, direction)
