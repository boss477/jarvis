# Ultron (Jarr) — Capabilities & Feature Reference

**Ultron** (also referenced as **Ultron** or **Jarr** in the codebase) is a low-latency, fully local, voice-driven AI assistant built to control your Windows PC. It combines local GPU speech-to-text, local text-to-speech, local or cloud LLM reasoning, screen vision, and an extensible MCP (Model Context Protocol) tool server to execute real actions on your computer.

---

## 1. Interaction & Voice Modes

Ultron provides multiple ways to interact with zero guesswork and minimal latency:

- **Push-to-Talk (Hold `SPACE`)**:
  - Instant voice input via keyboard listener (`pynput`).
  - Releases speech frames immediately with zero Voice Activity Detection (VAD) silence lag.
- **Wake Word (Hands-Free "Hey Ultron")**:
  - Background audio listener powered by a local `openWakeWord` ONNX model.
  - Automatically activates turn on "Hey Ultron" and uses local `Silero VAD` to detect when you finish speaking.
- **Screen Vision (Hold `F9`)**:
  - Takes a high-resolution screenshot via Pillow `ImageGrab`.
  - Injects the screen image directly into the multimodal LLM context so Ultron can see your screen, inspect errors, read documents, explain diagrams, or review code.
- **Floating Companion Overlay (Clicky-Style)**:
  - Interactive desktop companion with expressive states:
    - ⚪ **IDLE**: Breathing & eye blinking
    - 🟢 **LISTENING**: Awake glowing eyes & sound ring
    - 🔵 **THINKING**: Orbital processing particle
    - 🟣 **WORKING**: Active tool execution ring
    - 🟠 **SPEAKING**: Soundwave pulsation synced to audio
    - 🔷 **POINTING (Guide Mode)**: Cyan targeting reticle & coordinate gliding
  - Draggable anywhere on screen (toggleable via `OVERLAY=1/0`).
- **Barge-In (Interruptibility)**:
  - If Ultron is speaking and you press `SPACE` or invoke the wake word, Ultron immediately stops speaking to listen to your new command.

---

## 2. Ultra-Fast Execution Paths & Streaming Tag Dispatcher

To eliminate delay and eliminate the 2-turn LLM latency trap, Ultron uses concurrent streaming tag parsing:

- **Streaming Tag Dispatcher (`StreamingTagDispatcher`)**:
  - Sits directly between the streaming LLM and TTS.
  - Intercepts inline execution tags:
    - `[OPEN:<app|url>]` — Launches apps or URLs in <15ms.
    - `[POINT:x,y:label]` — Guide mode: glides desktop companion to `(x, y)` and highlights element.
    - `[HOTKEY:<combo>]` — Emulates keyboard shortcuts via direct `SendInput` (`ctypes`).
    - `[TYPE:<text>]` — Types text via `SendInput` (newlines stripped to prevent accidental submission).
    - `[CLICK:<ref|x,y>]` — Clicks UI controls or coordinates.
  - **Zero Speech Delay**: Strips all tags from the spoken stream so TTS (ElevenLabs/Kokoro) speaks natural voice in ~300ms without reading code or JSON aloud.
  - **Concurrent Execution**: Action handlers run in background tasks concurrently while audio is playing.
- **Spoken Action Security Gate (`ActionGate`)**:
  - Protects against indirect prompt injection from screen text or untrusted web pages.
  - Act tags (`[CLICK]`, `[TYPE]`, `[HOTKEY]`) require the user's spoken audio prompt in the current turn to contain explicit action intent (e.g. *open, launch, click, type, press*).
  - Passive questions (*"what is this error"*, *"where is the button"*) automatically block Act tags.
  - Guide tags (`[POINT]`) are read-only and always permitted.
- **Universal App Indexer (`AppIndexer`)**:
  - Scans Windows Start Menu shortcuts (`.lnk`), `shell:AppsFolder`, and registered execution aliases at startup into memory.
  - Resolves friendly app names (`chrome`, `vscode`, `word`, `excel`, `figma`, `spotify`, etc.) in <1ms without LLM overhead.
- **Instant Alias Processor (Fast-Path)**:
  - Common single-action commands execute in **milliseconds** via regex matching, completely skipping the LLM:
    - *"What's the time?"* → Spoken local clock time.
    - *"Set volume to 50"*, *"Mute"*, *"Unmute"*.
    - *"Pause"*, *"Resume"*, *"Next track"*, *"Previous track"*.
    - *"Lock the screen"*, *"Set brightness to 40"*.
- **Compound Plan Processor**:
  - For multi-step commands (e.g., *"Open Chrome and then search for Solana hackathons and set volume to 50"*):
    - Uses a lightweight planner prompt to generate a JSON step sequence.
    - Executes tools sequentially over MCP and provides a clean summary aloud in a single turn.
- **Whisper Hallucination Filter**:
  - Automatically filters out phantom transcriptions (like *"Thank you."* or *"Thanks for watching."*) caused by background silence.

---

## 3. Computer Control & System Superpowers

Ultron exposes **specialized tools** running on a local FastMCP server (`http://127.0.0.1:8765/mcp/`):

### 🖥️ Window & App Management
- **`open_app`**: Launches applications via the universal Start Menu indexer or registered alias.
- **`close_app`**: Closes running applications by process name.
- **`get_active_window`**: Identifies the currently focused window and application process.
- **`list_windows`**: Lists all open, visible windows across your desktop.
- **`focus_window`**: Brings any application window to the foreground by matching title.
- **`minimize_window` & `maximize_window`**: Controls window state.
- **`open_url`**: Opens URLs directly in your default browser.
- **`web_search`**: Launches a Google search query in your browser.

### ⚙️ System, Hardware & Power Controls
- **`set_volume`**: Adjusts master system audio volume (0–100%) via `pycaw`.
- **`toggle_mute`**: Mutes or unmutes system sound.
- **`set_brightness`**: Controls display brightness (0–100%) via WMI.
- **`media_control`**: Triggers media transport (`play_pause`, `next`, `previous`).
- **`lock_screen`**: Instantly locks Windows session (`user32.dll,LockWorkStation`).
- **`sleep_pc`**: Puts computer into sleep mode.
- **`power_action`**: Restarts or shuts down PC (*Gated by safety confirmation*).
- **`system_info`**: Reads live battery percentage, charging state, CPU load %, and RAM usage.
- **`get_context`**: Takes an instant snapshot of your PC's active window, time, battery, CPU, and clipboard content.

### 🖱️ UI Automation & Input Emulation
- **`click_element`**: Clicks UI controls by their accessible text name using `pywinauto`'s UI Automation (UIA) Invoke pattern.
- **`list_elements`**: Inspects and lists all named interactive controls in the active foreground window.
- **`type_text`**: Emulates keyboard typing (newlines stripped to prevent accidental submission).
- **`press_hotkey`**: Triggers keyboard combinations (`ctrl+c`, `win+d`, etc.; dangerous combos like `alt+f4` or `win+r` are safety gated).

### 📁 Sandboxed Filesystem Operations
- **`search_files`**: Recursively searches for files matching a query/pattern within the user home directory.
- **`open_path`**: Opens files or folders in Explorer or their default viewer.
- **`create_folder`**: Creates new directory paths.
- **`delete_path`**: Deletes files or folders (*Sandboxed & safety gated*).
- **`move_path`**: Moves or renames files or directories (*Sandboxed & safety gated*).

### 🌐 Persistent Browser Automation (Playwright)
Ultron controls a dedicated, persistent Chrome instance that preserves logins:
- **`browser_open`**: Navigates to any web address.
- **`browser_read`**: Reads the text and DOM contents of the active webpage.
- **`browser_click`**: Clicks buttons, links, or elements by selector or text.
- **`browser_fill`**: Fills out input fields and forms.
- **`browser_close`**: Closes the browser session.

### 🧠 Deep Research & AI Tools
- **`research_topic`**: Queries **Perplexity.ai** via headless browser automation, waits for full synthesis, and extracts deep research summaries.
- **`chatgpt_ask`**: Automates ChatGPT Web to submit prompts, wait for streaming completion, and extract responses.

---

## Autonomous Tasks, Duplex Voice & Long-Term Memory

Details and settings: [docs/AUTONOMY.md](docs/AUTONOMY.md).

- **See-think-act loop (`AUTONOMY=1`)**: "go ahead and …" observes the screen, foreground app and UI controls, picks one action at a time, executes it, and verifies the expected outcome before moving on.
- **Self-correction**: failed checks are fed back, steps are retried a different way, a deep model takes over after a failure, and "done" claims are checked against a screenshot.
- **Safety**: fixed action set, blocked escape hotkeys, bounded typing, spoken confirmation before sending, buying, deleting or posting, and yielding to your own mouse and keyboard.
- **Full-duplex control**: speaking holds the next action; "stop", "pause", "continue", "confirm", "what are you doing?" and spoken corrections steer the running task. Interim captions only pre-capture the first observation.
- **Screen watches**: "tell me when the download finishes" (read-only).
- **Personal memory**: "remember that …", "forget …", relevant memories added to every turn, `memory_*` MCP tools.
- **Screen memory (`SCREEN_MEMORY=1`)**: local, searchable screen timeline with privacy exclusions and retention; "when did I see …?" attaches the remembered screenshot.
- **Background agents**: "in the background, …" runs research, code, file and desktop agents in parallel with one-at-a-time screen and browser access, spoken approval for staged tools, finish announcements, and a read-only dashboard list.
- **Connected-app monitor (`MONITOR_ENABLED=1`)**: read-only IMAP mail, calendar (iCal) and Composio sources checked in the agent host; VIP and urgency triage, quiet hours, meeting reminders, unanswered-question follow-ups, WhatsApp alerts, inbox and calendar lines in the daily briefing, and "what's new?" by voice.
- **AI phone calls**: incoming calls (owner PIN check, briefing and task requests by phone, screening and message-taking for everyone else) and WhatsApp summaries after every call, on the existing Twilio webhook.
- **Cloud relay & device pairing**: a deployable relay (`Dockerfile.relay`) queues phone messages while the PC is off, answers plain questions from the cloud, and pairs devices with single-use 6-digit codes and hashed, revocable tokens ([docs/CLOUD.md](docs/CLOUD.md)).
- **Android companion**: an installable web app served by the relay for chatting with Ultron, approvals, tasks and briefings from your phone.
- **Companion guidance**: "show me how to …" points at each next control and waits for your click; selected-text questions read the UI Automation selection; follow-cursor or dock-to-window modes; optional context hints.
- **Skydive-Arena suite**: `ultron.arena_suite` runs all 13 benchmark tasks in Agent mode with a smoke, model or auto policy, optional local transcription of game audio, and a score table.
