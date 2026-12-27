"""Build the phase 1-4 pieces for the voice pipeline from ultron/.env settings.

AUTONOMY=1        "go ahead and ..." runs a verified see-think-act task (agent_loop)
                  and speech while it runs holds, steers, confirms or stops it (duplex).
                  "tell me when ..." watches the screen (needs LIVE_SCREEN=1).
PERSONAL_MEMORY=1 (default) "remember that ..." / "forget ..." and relevant memories
                  added to each LLM turn.
SCREEN_MEMORY=1   searchable local screen timeline (needs LIVE_SCREEN=1).
BACKGROUND_AGENTS_ENABLED=1 (default) "in the background, ..." runs parallel agents;
                  desktop jobs additionally need AUTONOMY=1.
"""
from __future__ import annotations

import os

from loguru import logger


def build_autonomy(*, history=None, overlay=None, activity_guard=None, ledger=None):
    """(VoiceCoordinator or None, TaskVoiceControl or None)."""
    if os.getenv("AUTONOMY", "0") != "1":
        return None, None
    if os.getenv("AGENT_DESKTOP_ENABLED") == "0":
        logger.warning("AUTONOMY=1 ignored: AGENT_DESKTOP_ENABLED=0")
        return None, None
    from .agent_loop import AutonomousLoop
    from .brains import BrainRouter
    from .duplex import TaskVoiceControl, VoiceCoordinator
    from .screen_watch import WatchManager

    try:
        router = BrainRouter.from_env()
    except ValueError as exc:
        logger.warning(f"AUTONOMY=1 ignored: {exc}")
        return None, None

    control = TaskVoiceControl(None, lambda text: None)

    def on_event(kind, text):
        if overlay is not None:
            try:
                from .overlay import OverlayState
                if kind in {"act", "retry", "confirm", "yield"}:
                    overlay.set_text(text, ttl=4)
                if kind == "state":
                    overlay.set_state(OverlayState.WORKING if text == "running" else OverlayState.IDLE)
            except Exception:
                pass
        return control.on_loop_event(kind, text)

    control.loop_factory = lambda: AutonomousLoop(router, activity_guard=activity_guard,
                                                  ledger=ledger, on_event=on_event)
    if history is not None:
        control.watches = WatchManager(history, router, lambda text: control.say(text))
    else:
        logger.info("Screen watches need LIVE_SCREEN=1")
    deep = router.deep.config.model if router.deep else "none"
    logger.warning(f"AUTONOMY enabled: fast brain {router.fast.config.model}, deep brain {deep}")
    return VoiceCoordinator(control, overlay), control


def build_memory(*, history=None):
    """(MemoryCommandProcessor, MemoryContextInjector, ScreenRecorder) — any may be None."""
    personal_on = os.getenv("PERSONAL_MEMORY", "1") != "0"
    screen_on = os.getenv("SCREEN_MEMORY", "0") == "1"
    if not personal_on and not screen_on:
        return None, None, None
    from .long_memory import PersonalMemory, ScreenMemory, ScreenRecorder, STATE
    from .memory_voice import MemoryCommandProcessor, MemoryContextInjector, MemoryVoice

    personal = None
    if personal_on:
        personal = PersonalMemory()
        old = STATE / "memory.jsonl"
        marker = STATE / ".memory-imported"
        if old.exists() and not marker.exists():
            count = personal.import_jsonl(old)
            marker.write_text(str(count), encoding="utf-8")
            logger.info(f"Imported {count} memories from memory.jsonl")
    screen = recorder = None
    if screen_on:
        if history is None:
            logger.warning("SCREEN_MEMORY=1 needs LIVE_SCREEN=1; screen memory is off")
        else:
            screen = ScreenMemory()
            recorder = ScreenRecorder(history, screen)
    voice = MemoryVoice(personal, screen)
    return MemoryCommandProcessor(voice), MemoryContextInjector(voice), recorder


def build_background(*, control=None, activity_guard=None, ledger=None, mcp_url=None):
    """(BackgroundVoiceProcessor, AgentPool) or (None, None)."""
    if os.getenv("BACKGROUND_AGENTS_ENABLED", "1") == "0":
        return None, None
    from .background_agents import AgentPool, BackgroundVoice, BackgroundVoiceProcessor, MCPToolCaller, Resources
    from .brains import BrainConfig

    config = BrainConfig.from_env("deep") or BrainConfig.from_env("fast")
    loop_factory = None
    if control is not None and control.loop_factory is not None:
        from .agent_loop import AutonomousLoop
        from .brains import BrainRouter
        router = BrainRouter.from_env()
        loop_factory = lambda on_event=None: AutonomousLoop(  # noqa: E731
            router, activity_guard=activity_guard, ledger=ledger, on_event=on_event)
    if config is None and loop_factory is None:
        logger.info("Background agents off: no LLM configured")
        return None, None
    resources = Resources(foreground_active=lambda: bool(control and control.active))
    pool = AgentPool(caller=MCPToolCaller(mcp_url), config=config, loop_factory=loop_factory,
                     resources=resources)
    if control is not None:
        control.pool = pool
    logger.info(f"Background agents ready (up to {pool.max_agents} at once)")
    return BackgroundVoiceProcessor(BackgroundVoice(pool)), pool


def build_monitor_voice():
    """'What's new?' / 'check my inbox' answered from the agent host's app monitor."""
    if os.getenv("MONITOR_ENABLED", "0") != "1":
        return None
    from .app_monitor import MonitorVoiceProcessor
    from .long_memory import STATE
    return MonitorVoiceProcessor(STATE / "monitor-alerts.jsonl")


def build_companion(*, overlay=None, activity_guard=None):
    """(before_agg CompanionProcessor, after_agg CompanionProcessor, follower, suggester)."""
    from .companion import (CompanionFollower, CompanionProcessor, CompanionVoice, ContextSuggester,
                            GuideSession)
    guide_factory = None
    before = CompanionProcessor(None, selection=None)
    if overlay is not None and os.getenv("COMPANION_GUIDE", "1") != "0":
        try:
            from .brains import BrainRouter
            router = BrainRouter.from_env()

            def say(text):
                overlay.set_text(text, ttl=8)
                return before.speak(text)

            guide_factory = lambda: GuideSession(  # noqa: E731
                router, point=lambda x, y, label: overlay.point_to(x, y, label, ttl=20), say=say,
                user_clicked=lambda: getattr(activity_guard, "last_click", 0.0))
        except ValueError:
            guide_factory = None
    before.voice = CompanionVoice(guide_factory)
    after = CompanionProcessor(None) if os.getenv("COMPANION_SELECTION", "1") != "0" else None
    follower = CompanionFollower(overlay) if overlay is not None else None
    suggester = None
    if overlay is not None and os.getenv("COMPANION_SUGGEST", "0") == "1":
        suggester = ContextSuggester(lambda hint: overlay.set_text(hint, ttl=6))
    return before, after, follower, suggester
