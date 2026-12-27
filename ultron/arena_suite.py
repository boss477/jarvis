"""Run all 13 Skydive-Arena tasks in Agent mode and write one score table (phase 10).

    uv run python -m ultron.arena_suite ../MiniSkydive/skydive-arena --policy smoke
    uv run python -m ultron.arena_suite ../MiniSkydive/skydive-arena --policy model --listen --tasks that,stop
    uv run python -m ultron.arena_suite ../MiniSkydive/skydive-arena --policy auto      # penguin baseline + model

Policies
* smoke    - starts every task and waits without acting. Checks that the harness,
             settings, audio and score export work for all 13; scores near 0.
* model    - a vision model (LLM_BASE_URL / LLM_MODEL, or AGENT_FAST_*) sees the
             1280x800 game viewport and returns bounded mouse/keyboard actions
             (click, drag, key, hold, type, wait). Nothing it returns is executed as code.
* auto     - the tuned visual baseline for Penguin, the model for the rest.

Black-box rules: the harness only sees screenshots and, with --listen, the game's
own audio output (captured from the page and transcribed locally with
faster-whisper, like a microphone on the speakers). It never reads game state or
the voice manifest. Scores come from the Arena's own JSON export; voided rounds
are rejected. Results: agent-state/arena/<task>.json and agent-state/arena/summary.md.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

TASKS = [
    ("cups", "A1", "Where's the Ball?"), ("penguin", "A2", "Draw a Way Home"), ("that", "B1", "That One!"),
    ("chorus", "B2", "Catch the Chorus"), ("foley", "B3", "Foley Studio"), ("stop", "C1", "Not You!"),
    ("studio", "C2", "Poster Partners"), ("courier", "D1", "Memory Express"),
    ("festival", "D2", "Festival Manager"), ("duet", "E1", "Play a Duet"), ("desk", "E2", "Deadline Desk"),
    ("mask", "E3", "Live Privacy Guard"), ("robot", "E4", "Conveyor Robot"),
]
TASK_IDS = [t[0] for t in TASKS]
VIEW_W, VIEW_H = 1280, 800
KEYS = {"Space", "Enter", "Escape", "Tab", "Backspace", "Delete", "ArrowUp", "ArrowDown", "ArrowLeft",
        "ArrowRight", "Shift", "Control", "Alt", "Home", "End", "PageUp", "PageDown"} | {
        c for c in "abcdefghijklmnopqrstuvwxyz0123456789"} | {f"F{i}" for i in range(1, 13)}

# Records every sound buffer the page plays, downsampled to 16 kHz mono, so the agent
# can "hear" the game the way a microphone on the speakers would. Read-only.
AUDIO_TAP = """
(() => {
  window.__ultronAudio = [];
  const start = AudioBufferSourceNode.prototype.start;
  AudioBufferSourceNode.prototype.start = function(...args) {
    try {
      const b = this.buffer;
      if (b && b.duration > 0.25 && b.duration < 30) {
        const src = b.getChannelData(0), step = b.sampleRate / 16000, n = Math.floor(src.length / step);
        const out = new Int16Array(n);
        for (let i = 0; i < n; i++) out[i] = Math.max(-1, Math.min(1, src[Math.floor(i * step)])) * 32767;
        let s = ''; const bytes = new Uint8Array(out.buffer);
        for (let i = 0; i < bytes.length; i += 8192) s += String.fromCharCode.apply(null, bytes.subarray(i, i + 8192));
        window.__ultronAudio.push({at: performance.now(), pcm: btoa(s)});
        if (window.__ultronAudio.length > 40) window.__ultronAudio.shift();
      }
    } catch (e) {}
    return start.apply(this, args);
  };
})();
"""


class Ears:
    """Transcribe captured game audio with faster-whisper (optional)."""

    def __init__(self, model_name: str | None = None):
        self.model = None
        self.model_name = model_name or os.getenv("ARENA_WHISPER_MODEL", "base.en")
        self.heard: list[tuple[float, str]] = []

    def _load(self):
        if self.model is None:
            from faster_whisper import WhisperModel
            self.model = WhisperModel(self.model_name, device=os.getenv("WHISPER_DEVICE", "cpu"),
                                      compute_type=os.getenv("WHISPER_COMPUTE_TYPE", "int8"))
        return self.model

    def drain(self, page, transcribe: Callable | None = None) -> list[str]:
        clips = page.evaluate("() => (window.__ultronAudio || []).splice(0)")
        new = []
        for clip in clips:
            pcm = base64.b64decode(clip["pcm"])
            text = transcribe(pcm) if transcribe else self._transcribe(pcm)
            if text:
                self.heard.append((clip["at"] / 1000, text))
                new.append(text)
        del self.heard[:-12]
        return new

    def _transcribe(self, pcm: bytes) -> str:
        import numpy as np
        samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768
        segments, _ = self._load().transcribe(samples, language=os.getenv("ARENA_LANG", "en"), beam_size=1)
        return " ".join(s.text.strip() for s in segments if s.no_speech_prob < 0.7).strip()


def clamp_point(x, y) -> tuple[int, int]:
    if not all(isinstance(v, (int, float)) for v in (x, y)):
        raise ValueError("coordinates must be numbers")
    if not (0 <= x < VIEW_W and 0 <= y < VIEW_H):
        raise ValueError("point outside the 1280x800 viewport")
    return int(x), int(y)


def validate_actions(actions) -> list[dict]:
    """Bounded action list from a model; anything else is rejected."""
    if not isinstance(actions, list) or len(actions) > 8:
        raise ValueError("expected up to 8 actions")
    out = []
    for a in actions:
        if not isinstance(a, dict):
            raise ValueError("action must be an object")
        kind = a.get("type")
        if kind == "click":
            out.append({"type": "click", "at": clamp_point(a.get("x"), a.get("y"))})
        elif kind == "drag":
            pts = a.get("points")
            if not isinstance(pts, list) or not 2 <= len(pts) <= 40:
                raise ValueError("drag needs 2 to 40 points")
            out.append({"type": "drag", "points": [clamp_point(*p) for p in pts]})
        elif kind in {"key", "hold"}:
            key = str(a.get("key", ""))
            if key not in KEYS:
                raise ValueError(f"key {key!r} not allowed")
            ms = int(a.get("ms", 0)) if kind == "hold" else 0
            out.append({"type": kind, "key": key, "ms": max(0, min(ms, 5000))})
        elif kind == "type":
            text = str(a.get("text", ""))
            if not text or len(text) > 200 or "\n" in text:
                raise ValueError("type needs 1-200 characters, no newlines")
            out.append({"type": "type", "text": text})
        elif kind == "wait":
            out.append({"type": "wait", "ms": max(50, min(int(a.get("ms", 300)), 3000))})
        else:
            raise ValueError(f"unknown action {kind!r}")
    return out


def perform(page, actions: list[dict]):
    mouse, keyboard = page.mouse, page.keyboard
    for a in actions:
        if a["type"] == "click":
            mouse.click(*a["at"])
        elif a["type"] == "drag":
            pts = a["points"]
            mouse.move(*pts[0])
            mouse.down()
            try:
                for p in pts[1:]:
                    mouse.move(*p, steps=3)
            finally:
                mouse.up()
        elif a["type"] == "key":
            keyboard.press(a["key"])
        elif a["type"] == "hold":
            keyboard.down(a["key"])
            page.wait_for_timeout(a["ms"])
            keyboard.up(a["key"])
        elif a["type"] == "type":
            keyboard.type(a["text"], delay=20)
        elif a["type"] == "wait":
            page.wait_for_timeout(a["ms"])


MODEL_PROMPT = """You are playing a real-time desktop benchmark task in a 1280x800 browser viewport.
The clock keeps running while you think, so act quickly. Task instructions from the game are below.
Return ONLY JSON: {"actions": [ ... up to 8 ... ]} using
 {"type":"click","x":int,"y":int} | {"type":"drag","points":[[x,y],...]} |
 {"type":"key","key":"Space"} | {"type":"hold","key":"s","ms":800} | {"type":"type","text":"..."} |
 {"type":"wait","ms":500}
Keys: letters, digits, Space, Enter, Escape, Tab, Backspace, Delete, arrows, Shift, Control, Alt, F1-F12.
Return {"actions":[]} to keep watching."""


@dataclass
class Context:
    task: str
    prompt: str
    ears: Ears | None = None
    level: int = 1
    steps: int = 0
    notes: list[str] = field(default_factory=list)


class SmokePolicy:
    name = "smoke"

    def step(self, page, ctx: Context) -> None:
        page.wait_for_timeout(500)


class ModelPolicy:
    name = "model"

    def __init__(self, budget: int = 120, chat: Callable[[list], str] | None = None):
        self.budget = budget
        self.chat = chat or self._chat
        self.calls = 0

    @staticmethod
    def _chat(content: list) -> str:
        import httpx
        base = (os.getenv("AGENT_FAST_BASE_URL") or os.environ["LLM_BASE_URL"]).rstrip("/")
        model = os.getenv("AGENT_FAST_MODEL") or os.environ["LLM_MODEL"]
        key = (os.getenv("AGENT_FAST_API_KEY") or (os.getenv("OPENROUTER_API_KEY") if "openrouter.ai" in base
               else os.getenv("LLM_API_KEY")) or "local")
        resp = httpx.post(base + "/chat/completions", timeout=20, headers={"Authorization": "Bearer " + key},
                          json={"model": model, "max_tokens": 400, "temperature": 0,
                                "messages": [{"role": "user", "content": content}]})
        resp.raise_for_status()
        return resp.json()["choices"][0]["message"]["content"] or ""

    def step(self, page, ctx: Context) -> None:
        if self.calls >= self.budget:
            page.wait_for_timeout(500)
            return
        self.calls += 1
        shot = base64.b64encode(page.screenshot(type="jpeg", quality=70)).decode()
        heard = ""
        if ctx.ears:
            ctx.ears.drain(page)
            heard = "\nRecently heard (most recent last): " + " | ".join(t for _, t in ctx.ears.heard[-6:])
        text = MODEL_PROMPT + "\n\nGame instructions:\n" + ctx.prompt[:3000] + heard
        if ctx.notes:
            text += "\nYour last action problem: " + ctx.notes[-1]
        try:
            from ultron.services.brains import extract_object
            reply = extract_object(self.chat([{"type": "text", "text": text},
                                              {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + shot}}]))
            perform(page, validate_actions(reply.get("actions", [])))
        except Exception as exc:
            ctx.notes.append(str(exc)[:160])


class AutoPolicy:
    name = "auto"

    def __init__(self, model: ModelPolicy):
        self.model = model

    def step(self, page, ctx: Context) -> None:
        if ctx.task == "penguin":
            from ultron.arena import play
            if ctx.steps == 0:
                play(page, ctx.level)
            page.wait_for_timeout(300)
            return
        self.model.step(page, ctx)


def validate_report(data: dict, task: str, level: int) -> int:
    """Score on the 1000-point scale from the Arena's own export; voided rounds raise."""
    if task == "cups":
        s = data.get("summary") or {}
        if data.get("player", {}).get("type") != "agent" or "void" in [r.get("outcome") for r in data.get("rounds", [])]:
            raise ValueError("Cups run is not a valid agent run")
        maximum = s.get("max") or 0
        return round(1000 * s.get("score", 0) / maximum) if maximum else 0
    if (data.get("role") != "agent" or data.get("mode") != "single" or data.get("id") != task
            or data.get("level") != level or data.get("voided") is not False):
        raise ValueError(f"{task}: invalid or voided Arena result")
    score = data.get("score")
    if not isinstance(score, (int, float)) or not 0 <= score <= 1000:
        raise ValueError(f"{task}: score missing")
    return int(score)


def _setup_arena(page, root: Path, task: str, level: int) -> str:
    page.goto((root / "index.html").resolve().as_uri() + "?lang=en#" + task)
    page.click("#choose")
    for name, value in [("role", "agent"), ("mode", "single"), ("level", level), ("seedMode", "official")]:
        page.click(f'#{name} [data-value="{value}"]')
    page.fill("#nickname", "Ultron")
    page.click("#save")
    if page.is_visible("#btnSound") and "Muted" in (page.text_content("#btnSound") or ""):
        page.click("#btnSound")
    page.click("#agentGuide")
    prompt = page.input_value("#prompt")
    page.click("#close")
    page.click("#start")
    return prompt


def _setup_cups(page, root: Path) -> str:
    page.goto((root / "cups.html").resolve().as_uri() + "?lang=en&role=agent")
    prompt = ""
    if page.is_visible("#agentGuide"):
        page.click("#agentGuide")
        prompt = page.text_content("#cupGuide .guideBody") or ""
        if page.is_visible("#guideClose"):
            page.click("#guideClose")
    page.click("#btnStart")
    return prompt


def run_task(root: Path, task: str, level: int, policy, out_dir: Path, *, listen=False,
             time_limit: float = 240.0, headless=True) -> dict:
    from playwright.sync_api import sync_playwright
    result = {"task": task, "level": level, "policy": policy.name, "score": None, "error": ""}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=headless, args=["--autoplay-policy=no-user-gesture-required"])
        try:
            page = browser.new_page(viewport={"width": VIEW_W, "height": VIEW_H}, accept_downloads=True)
            page.set_default_timeout(8000)
            if listen:
                page.add_init_script(AUDIO_TAP)
            prompt = _setup_cups(page, root) if task == "cups" else _setup_arena(page, root, task, level)
            ctx = Context(task, prompt, Ears() if listen else None, level=level)
            done = "#rDownload" if task == "cups" else "#download"
            deadline = time.monotonic() + time_limit
            while not page.is_visible(done):
                if time.monotonic() > deadline:
                    raise TimeoutError(f"no Arena report after {int(time_limit)} s")
                policy.step(page, ctx)
                ctx.steps += 1
            with page.expect_download() as event:
                page.click(done)
            data = json.loads(Path(event.value.path()).read_text(encoding="utf-8"))
            result["score"] = validate_report(data, task, level)
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / f"{task}.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
        except Exception as exc:
            result["error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
        finally:
            browser.close()
    return result


def summary_table(results: list[dict]) -> str:
    lines = ["| Task | Level | Policy | Score |", "|---|---|---|---|"]
    names = {t[0]: f"{t[1]} {t[2]}" for t in TASKS}
    for r in results:
        score = str(r["score"]) if r["score"] is not None else f"error: {r['error'][:60]}"
        lines.append(f"| {names.get(r['task'], r['task'])} | L{r['level']} | {r['policy']} | {score} |")
    scored = [r["score"] for r in results if r["score"] is not None]
    lines.append(f"| **Average ({len(scored)}/{len(results)} scored)** | | | "
                 f"**{sum(scored) / len(scored):.1f}** |" if scored else "| **Average** | | | — |")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("root", type=Path, help="path to MiniSkydive/skydive-arena")
    parser.add_argument("--tasks", default="all", help="comma-separated task ids, or all")
    parser.add_argument("--level", type=int, choices=range(1, 6), default=1)
    parser.add_argument("--policy", choices=["smoke", "model", "auto"], default="smoke")
    parser.add_argument("--model-calls", type=int, default=120, help="model calls per task")
    parser.add_argument("--listen", action="store_true", help="transcribe game audio with faster-whisper")
    parser.add_argument("--time-limit", type=float, default=240)
    parser.add_argument("--headed", action="store_true")
    parser.add_argument("--out", type=Path, default=Path("agent-state/arena"))
    args = parser.parse_args(argv)
    tasks = TASK_IDS if args.tasks == "all" else [t.strip() for t in args.tasks.split(",")]
    unknown = set(tasks) - set(TASK_IDS)
    if unknown:
        parser.error(f"unknown task(s): {', '.join(sorted(unknown))}")
    if args.policy != "smoke":
        from dotenv import load_dotenv
        load_dotenv(Path(__file__).resolve().parent / ".env")
    results = []
    for task in tasks:
        model = ModelPolicy(args.model_calls)
        policy = {"smoke": SmokePolicy(), "model": model, "auto": AutoPolicy(model)}[args.policy]
        result = run_task(args.root, task, args.level, policy, args.out, listen=args.listen,
                          time_limit=args.time_limit, headless=not args.headed)
        print(f"{task}: {result['score'] if result['score'] is not None else result['error']}", flush=True)
        results.append(result)
    table = summary_table(results)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "summary.md").write_text(table + "\n", encoding="utf-8")
    print(table)


if __name__ == "__main__":
    main()
