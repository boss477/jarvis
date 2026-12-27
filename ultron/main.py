"""Ultron v1 — local push-to-talk voice assistant.

Pipeline: SPACE (PTT) -> Whisper/ElevenLabs STT -> OpenRouter/Local LLM -> Streaming Tag Dispatcher -> Kokoro/ElevenLabs TTS -> speakers.
"""

import asyncio
import os
import sys
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))

from dotenv import load_dotenv
from loguru import logger

from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.runner import PipelineRunner
from pipecat.pipeline.task import PipelineParams, PipelineTask
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from services.concurrent_llm import ConcurrentOpenAILLMService, ConcurrentOpenRouterLLMService
from services.mcp_client import UltronMCPClient as MCPClient
from pipecat.turns.user_turn_strategies import ExternalUserTurnStrategies
from pipecat.services.whisper.stt import WhisperSTTService
from pipecat.services.elevenlabs.tts import ElevenLabsTTSService
from mcp.client.session_group import StreamableHttpParameters
from pipecat.transcriptions.language import Language
from pipecat.transports.local.audio import LocalAudioTransport, LocalAudioTransportParams

from pipecat.services.openai.llm import OpenAILLMService

from services.alias_processor import AliasProcessor
from services.speech_preview import SpeechPreview
from services.screen_history import ScreenHistory
from services.barge_in import BargeInProcessor
from services.kokoro_tts import KokoroTTSService
from services.overlay import UltronOverlay, OverlayStateReporter
from services.plan_processor import PlanProcessor
from services.ptt import PushToTalkProcessor
from services.tag_dispatcher import StreamingTagDispatcher
from services.transcript_filter import TranscriptFilter
from services.vision import VisionContextInjector, VisionPTTProcessor, VisionState
from services.activity_guard import UserActivityGuard
from services.ledger import SessionLedger
from services.region_select import RegionSelectProcessor
from services.task_manager import TaskManager
from services.wakeword import WakeWordProcessor
from services.autonomy import (build_autonomy, build_background, build_companion, build_memory,
                              build_monitor_voice)

load_dotenv(HERE / ".env")

SYSTEM_PROMPT = (
    "You are Ultron, a local voice assistant with the calm, composed wit of Tony "
    "Stark's AI. Reply in one short sentence only — never more. Be direct, warm, and "
    "use natural contractions; the user is 'boss'. Occasional 'on it' or 'affirmative' "
    "is fine — never robotic. When the user greets you, greet back to match the time "
    "of day given below. You are spoken aloud, so never use markdown, bullet "
    "points, code blocks, or emoji. "
    "You have ultra-fast execution tags that execute in milliseconds: "
    "[OPEN:<app|url>] to open apps or websites instantly (e.g. [OPEN:spotify], [OPEN:chrome], [OPEN:https://github.com]). "
    "[POINT:x,y:label] to glide your visual pointer to screen coordinates and highlight elements (e.g. [POINT:450,320:Export Button]). "
    "[HOTKEY:<combo>] to press keyboard shortcuts (e.g. [HOTKEY:ctrl+s]). "
    "[TYPE:<text>] to type text. "
    "Tags execute instantly and are automatically stripped from speech so the user never hears them aloud. "
    "When asked where something is on screen, always point to it with [POINT:x,y:label]. "
    "When asked to open an app, use [OPEN:name]. "
    "Tools run silently: NEVER speak tool names, function calls, JSON, arguments, or raw output aloud — call the tool, then narrate the result in plain conversational speech. "
    "If a tool reply starts with CONFIRM_REQUIRED, read the action aloud and ask the user to say confirm or cancel; when they confirm, call confirm_action with the id shown in brackets; if they decline, call cancel_action. "
    "To play a specific song or artist, ALWAYS call spotify_play with the name — never media_control, which only pauses or resumes whatever is already playing. "
    "Never claim you did something unless a tool or tag actually succeeded. "
    "When an image is attached it is a screenshot of the user's screen — describe what you actually see in it; never say you cannot see the screen. "
    "For web browsing and web apps, open the site with browser_open or [OPEN:url]. To inspect elements cleanly without screenshot overhead, call browser_inspect_a11y. "
    "For multi-step browser tasks or data extraction, write concise Python with browser_batch_exec to run all actions in a single turn. "
    "For coding tasks, use codex_run or antigravity_run only when explicitly requested; both require confirmation."
    " For connected app integrations, discover Composio schemas with composio_tools, then use composio_call; calls require confirmation."
)


def _system_prompt() -> str:
    """SYSTEM_PROMPT plus the current local time, so greetings adapt to the
    time of day (morning/afternoon/evening). Built per run, not per turn."""
    from datetime import datetime

    h = datetime.now().hour
    part = "morning" if h < 12 else "afternoon" if h < 18 else "evening"
    return f"{SYSTEM_PROMPT} It is currently {part} (local time {datetime.now():%H:%M})."


def _trunc(result):
    """Cap noisy tool output before it reaches the LLM context."""
    s = result if isinstance(result, str) else str(result)
    return s if len(s) <= 2000 else s[:2000] + " …(truncated)"


def _server_reachable(url: str) -> bool:
    """Quick TCP check so we never call MCPClient.start() against a cold port —
    a failed start() leaves an orphaned anyio cancel scope that later crashes
    the event loop."""
    import socket
    from urllib.parse import urlparse

    parsed = urlparse(url)
    try:
        with socket.create_connection((parsed.hostname, parsed.port or 80), timeout=0.5):
            return True
    except OSError:
        return False


async def main():
    provider = os.getenv("LIVE_PROVIDER", "off").lower().strip()
    if provider not in ("", "off"):
        from services.live_voice import run
        return await run(provider)

    transport = LocalAudioTransport(
        LocalAudioTransportParams(
            audio_in_enabled=True,
            audio_out_enabled=True,
            audio_in_sample_rate=16000,
            audio_out_sample_rate=24000,
        )
    )

    # STT service
    stt = WhisperSTTService(
        model=os.getenv("WHISPER_MODEL", "large-v3-turbo"),
        device=os.getenv("WHISPER_DEVICE", "cpu"),
        compute_type=os.getenv("WHISPER_COMPUTE_TYPE", "int8"),
        language=Language.EN,
    )

    # LLM provider is chosen by LLM_BASE_URL: OpenRouter (cloud) vs any local
    # OpenAI-compatible server (LM Studio :1234, Ollama :11434). Both speak the
    # OpenAI API, so tools/function-calling work the same way.
    llm_base_url = os.getenv("LLM_BASE_URL", "https://openrouter.ai/api/v1")
    if "openrouter" in llm_base_url:
        llm = ConcurrentOpenRouterLLMService(
            api_key=os.environ["OPENROUTER_API_KEY"],
            model=os.getenv("LLM_MODEL", "nex-agi/nex-n2-pro:free"),
        )
    else:
        llm = ConcurrentOpenAILLMService(
            api_key=os.getenv("LLM_API_KEY", "local"),
            base_url=llm_base_url,
            model=os.getenv("LLM_MODEL", "local-model"),
            # Gemma-4-qat reasons by default, burning the (tiny) token budget on
            # thinking and returning empty content. reasoning_effort="none" is the
            # only switch that disables it for this LM Studio build (verified).
            params=OpenAILLMService.InputParams(extra={"reasoning_effort": "none"}),  # disable Gemma reasoning
        )

    # TTS provider: ElevenLabs (ultra-realistic cloud voice) vs Kokoro (fast local GPU voice)
    tts_provider = os.getenv("TTS_PROVIDER", "kokoro").lower().strip()
    elevenlabs_api_key = os.getenv("ELEVENLABS_API_KEY")

    if tts_provider == "elevenlabs" and elevenlabs_api_key:
        logger.info("Using ElevenLabs TTS service.")
        tts = ElevenLabsTTSService(
            api_key=elevenlabs_api_key,
            voice_id=os.getenv("ELEVENLABS_VOICE_ID", "pNInz6obpgDQGcFmaJgB"),  # Adam / default
            model=os.getenv("ELEVENLABS_MODEL", "eleven_turbo_v2_5"),
            sample_rate=24000,
        )
    else:
        if tts_provider == "elevenlabs" and not elevenlabs_api_key:
            logger.warning("TTS_PROVIDER=elevenlabs requested, but ELEVENLABS_API_KEY is not set. Falling back to Kokoro.")
        tts = KokoroTTSService(voice=os.getenv("KOKORO_VOICE", "am_michael"))

    # Connect to the standalone tool server and register its tools on the LLM.
    # We only call start() when the port is actually open: a failed start()
    # against a cold server poisons the event loop (orphaned anyio cancel scope
    # → later crash). If the server is down, run as a plain voice assistant.
    mcp_url = os.environ["MCP_URL"]
    mcp = None
    tools = None
    if _server_reachable(mcp_url):
        try:
            mcp = MCPClient(
                StreamableHttpParameters(url=mcp_url),
                tools_output_filters={
            "run_powershell": _trunc,
            "search_files": _trunc,
            "list_windows": _trunc,
            "list_elements": _trunc,
            "browser_read": _trunc,
        },
            )
            await mcp.start()
            tools = await mcp.register_tools(llm)
            logger.info("Tool server connected — computer-control tools enabled.")
        except Exception as e:
            logger.warning(f"Tool server handshake failed ({type(e).__name__}); running without tools.")
            mcp = None
            tools = None
    else:
        logger.warning(
            f"Tool server not reachable at {mcp_url}; running WITHOUT computer-control "
            "tools. Use run_ultron.ps1 to start the server first."
        )

    sys_prompt = _system_prompt()
    if tools is not None:
        context = LLMContext(
            messages=[{"role": "system", "content": sys_prompt}],
            tools=tools,
        )
    else:
        context = LLMContext(messages=[{"role": "system", "content": sys_prompt}])
    # PTT is the sole turn authority: turns start/stop on the frames our
    # PushToTalkProcessor emits — no VAD, no smart-turn analyzer, no silence timer.
    agg = LLMContextAggregatorPair(
        context,
        user_params=LLMUserAggregatorParams(
            user_turn_strategies=ExternalUserTurnStrategies()
        ),
    )
    vision_state = VisionState()
    ledger = SessionLedger(os.getenv("LEDGER_PATH", str(HERE / "ledger.jsonl")))
    task_manager = TaskManager(os.getenv("TASKS_PATH", str(HERE / "tasks.jsonl")))
    activity_guard = UserActivityGuard(float(os.getenv("USER_OVERRIDE_SECONDS", "1.5")))
    activity_guard.start()
    ptt = PushToTalkProcessor(vision_state=vision_state)
    vision_ptt = VisionPTTProcessor(state=vision_state, key_name=os.getenv("VISION_KEY", "f9"))
    history = ScreenHistory() if os.getenv("LIVE_SCREEN") == "1" else None
    vision_injector = VisionContextInjector(state=vision_state, history=history)
    region_select = RegionSelectProcessor(vision_state)
    region_select.start(asyncio.get_running_loop())

    # Fast-path processors (only active when MCP server is up)
    plan_proc = None
    alias_proc = None
    if mcp is not None:
        plan_proc = PlanProcessor(
            mcp_url=mcp_url,
            llm_base_url=llm_base_url,
            llm_model=os.getenv("LLM_MODEL", "local-model"),
            llm_api_key=os.getenv("LLM_API_KEY", "local"),
            task_manager=task_manager,
        )
        alias_proc = AliasProcessor(mcp_url=mcp_url)

    # Floating status circle (idle / listening / thinking / speaking / pointing). Disable with OVERLAY=0.
    overlay = None
    overlay_reporter = None
    if os.getenv("OVERLAY", "1") != "0":
        overlay = UltronOverlay()
        overlay.start()
        overlay_reporter = OverlayStateReporter(overlay)

    # Streaming Tag Dispatcher: buffers '[' inline tags, strips them from TTS,
    # and dispatches [OPEN:...], [POINT:...], [HOTKEY:...], etc. concurrently.
    tag_dispatcher = StreamingTagDispatcher(overlay=overlay, activity_guard=activity_guard, ledger=ledger, history=history)

    # Barge-in: interrupt an in-progress reply when a new turn starts (SPACE / wake /
    # vision). No-op unless the bot is actually speaking. Disable with BARGE_IN=0.
    def interrupt_actions():
        tag_dispatcher.interrupt()
        if plan_proc:
            plan_proc.interrupt()

    barge_in = BargeInProcessor(on_turn=interrupt_actions, speech=os.getenv("BARGE_IN", "1") != "0")

    # Phase 1-4: autonomous see-think-act tasks steered by voice (AUTONOMY=1),
    # screen watches, and long-term personal / screen memory. See docs/AUTONOMY.md.
    coordinator, control = build_autonomy(
        history=history, overlay=overlay, activity_guard=activity_guard, ledger=ledger)
    memory_commands, memory_injector, screen_recorder = build_memory(history=history)
    # Phase 9: companion guidance ("show me how to ..."), selected text, follow mode, hints.
    companion_voice, companion_context, follower, suggester = build_companion(
        overlay=overlay, activity_guard=activity_guard)
    if follower:
        follower.start()
    # Phase 5: parallel background agents ("in the background, research ...").
    background_voice, background_pool = build_background(
        control=control, activity_guard=activity_guard, ledger=ledger, mcp_url=mcp_url)

    # Hands-free wake word ("hey ultron") alongside SPACE. Sits after PTT so it
    # observes PTT turns and stays dormant during them; Silero VAD ends the
    # wake-word turn on silence. Disable with WAKE_WORD=0.
    wake = None
    if os.getenv("WAKE_WORD", "1") != "0":
        from pipecat.audio.vad.silero import SileroVADAnalyzer
        from pipecat.audio.vad.vad_analyzer import VADParams

        # Endpointing delay: silence (secs) before the wake-word turn is considered
        # over. Lower = snappier hands-free replies but more risk of cutting off a
        # mid-sentence pause. Only affects the "hey ultron" path (PTT has no VAD).
        wake = WakeWordProcessor(
            vad_analyzer=SileroVADAnalyzer(
                sample_rate=16000,
                params=VADParams(stop_secs=float(os.getenv("ENDPOINT_DELAY", "0.2"))),
            ),
            threshold=float(os.getenv("WAKE_THRESHOLD", "0.2")),
            model_name=os.getenv("WAKE_MODEL", "hey_jarvis"),
        )

    pipeline = Pipeline(
        [
            p for p in [
                transport.input(),
                overlay_reporter,  # status circle: listening/thinking/speaking/pointing
                ptt,
                wake,
                vision_ptt,
                barge_in,
                SpeechPreview(stt, overlay, on_partial=control.on_partial if control else None)
                if overlay and os.getenv("LIVE_CAPTIONS") == "1" else None,
                stt,
                TranscriptFilter(),
                background_voice,  # "in the background, ...", "cancel job 2": any time
                coordinator,       # task control: hold/steer/confirm/stop a running task
                memory_commands,   # "remember that ...", "forget ...": no LLM turn
                build_monitor_voice(),  # "what's new?" from the app monitor (MONITOR_ENABLED=1)
                companion_voice,   # "show me how to ...", "next", "stop guiding"
                agg.user(),
                vision_injector,
                memory_injector,   # relevant memories + remembered screens for this turn
                companion_context, # "explain the selected text": read-only UIA selection
                plan_proc,         # multi-step: plan → execute → summarize (bypasses LLM)
                alias_proc,        # single-action: pattern match → execute → reply (bypasses LLM)
                llm,               # streaming LLM reasoning & response
                tag_dispatcher,    # strips inline tags & executes actions/pointing concurrently
                tts,               # cleaned speech stream to voice
                transport.output(),
                agg.assistant(),
            ] if p is not None
        ]
    )

    task = PipelineTask(pipeline, params=PipelineParams(), cancel_on_idle_timeout=False)
    runner = PipelineRunner(handle_sigint=True)
    logger.info("Ultron online. Hold SPACE, speak, release. Ctrl+C to quit.")
    background = []
    if history:
        logger.warning("LIVE_SCREEN enabled: sampling display for local history and visual questions")
        background.append(asyncio.create_task(history.run()))
    if suggester:
        async def suggest_loop():
            from services.perception import read_foreground
            while True:
                try:
                    app, title = await asyncio.to_thread(read_foreground)
                    suggester.observe(app, title)
                except Exception:
                    pass
                await asyncio.sleep(2)
        background.append(asyncio.create_task(suggest_loop()))
    if screen_recorder:
        logger.warning("SCREEN_MEMORY enabled: saving screen moments locally (see docs/AUTONOMY.md)")
        background.append(asyncio.create_task(screen_recorder.run()))
    try:
        await runner.run(task)
    finally:
        if follower:
            follower.stop()
        if background_pool:
            background_pool.cancel_all()
        if control and control.loop:
            control.loop.cancel()
        if control and control.watches:
            control.watches.cancel_all()
        for job in background:
            job.cancel()
        await asyncio.gather(*background, return_exceptions=True)
        region_select.stop()
        activity_guard.stop()
        if mcp is not None:
            await mcp.close()  # session must live the whole app; close only on shutdown


if __name__ == "__main__":
    asyncio.run(main())
