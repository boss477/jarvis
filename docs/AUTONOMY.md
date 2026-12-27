# Autonomous tasks, voice coordination and long-term memory

These features sit on top of the standard Space / wake-word pipeline started by
`run_ultron.bat`. Add the switches to `ultron/.env` and restart.

```dotenv
AUTONOMY=1          # "go ahead and ..." runs a verified desktop task
LIVE_SCREEN=1       # needed for screen watches and screen memory
PERSONAL_MEMORY=1   # default on: "remember that ...", "forget ..."
SCREEN_MEMORY=0     # opt in: searchable local screen timeline
```

## 1. See, think, act, verify

Say **"go ahead and …"**, **"take over and …"**, or end a request with
**"… yourself"** / **"… on your own"**. Examples:

* "Go ahead and open Chrome and search for flights to Dubai on the 9th."
* "Take over and reply to Sam's last email saying I'll be late."
* "Clean up my desktop by yourself."

Each step, Ultron captures the primary screen, the foreground app, its window
title and the named controls in that window, then asks the **fast brain** for
exactly one action (open, click a named control, click a point, type, hotkey,
scroll, wait, done, ask or fail) with what should be true afterwards. After the
action it checks that expectation: the foreground app, a control appearing or
disappearing, a visible screen change, or a model check of the screenshot. A
failed check is fed back so the next step tries something different; after a
failure the **deep brain** (if configured) decides instead. When the model
says it is done, an independent screenshot check has to agree.

Limits: 15 steps, 2 retries per step and 4 minutes per task by default
(`AGENT_MAX_STEPS`, `AGENT_RETRIES`, `AGENT_TIME_LIMIT`). The Run box, Alt+F4,
Win+L, Ctrl+W and similar shortcuts are refused. Typing is capped at 500
characters without newlines. Anything that sends, posts, buys, deletes,
installs, accepts terms or signs in or out is spoken as a question first
("Should I click Send? Say confirm or cancel."). Moving the mouse or typing
yourself makes Ultron wait; keep at it for 30 seconds and the task stops.
Screen text is treated as data, never as instructions.

Test without voice, from the repository root:

```powershell
uv run python -m ultron.services.agent_loop "open notepad and type hello" --dry-run
uv run python -m ultron.services.agent_loop "open notepad and type hello"
```

`--dry-run` decides and prints each action without touching the desktop (it
still takes screenshots). Steps are recorded in the session ledger
(`agent_loop` events).

### Fast and deep brains

| Setting | Default | Use |
|---|---|---|
| `AGENT_FAST_BASE_URL`, `AGENT_FAST_MODEL`, `AGENT_FAST_API_KEY` | `LLM_BASE_URL`, `LLM_MODEL`, `LLM_API_KEY` | every step; a local vision model in LM Studio works |
| `AGENT_DEEP_BASE_URL`, `AGENT_DEEP_MODEL`, `AGENT_DEEP_API_KEY` | not set | after a failure, invalid output or low confidence; `done` checks |

The fast model must accept images. With no deep brain set, the fast brain does
everything. A cloud deep brain receives screenshots of your primary display
while a task runs and may charge per request. `AGENT_VERIFY_DONE=0` skips the
final screenshot check.

## 2. Talking while it works (full duplex)

While a task runs, starting to speak holds the next action until your sentence
is understood. Then:

| You say | Ultron |
|---|---|
| "stop", "cancel", "never mind" | stops the task |
| "hold on", "pause" / "continue" | pauses / resumes |
| "confirm", "yes do it" / "no" | answers a pending question |
| "what are you doing?" | reports the current step |
| anything else ("use the second result instead") | treats it as a correction at the next step |

With `LIVE_CAPTIONS=1`, saying "go ahead and …" makes Ultron capture its first
look at the screen while you are still talking, so the task starts faster.
Nothing is ever executed from an unfinished sentence.

**Screen watches** (`LIVE_SCREEN=1`): "tell me when the download finishes",
"watch for a new message from Priya", "stop watching". Ultron checks changed
frames at most every 3 seconds with the vision model and tells you once. A
watch never clicks or types. Up to three run at once; each ends after 30 minutes.

**Cloud live voice** (`LIVE_PROVIDER=openai|gemini`): add `LIVE_AUTONOMY=1`
to get the same task control in the realtime session. The provider's
transcript of your speech is what Ultron routes.

## 3. Long-term memory

**Personal memory** (on by default, `agent-state/memory.db`): "remember that my
sister is Aisha", "remember I prefer aisle seats", "what do you remember about
me", "forget my sister", "forget everything about me" (asks you to confirm).
Only things you explicitly ask it to remember are kept; passwords, codes and
card numbers are refused. The most relevant items are given to the LLM each
turn. The older `agent-state/memory.jsonl` is imported once. The tool server
exposes `memory_remember`, `memory_search` and `memory_forget`.

**Screen memory** (`SCREEN_MEMORY=1` with `LIVE_SCREEN=1`,
`agent-state/screen-memory/`): every 15 seconds, if the screen changed, Ultron
saves a 480-pixel thumbnail with the foreground app, window title and visible
control names. Ask "when did I see the Acme invoice?", "what was on my screen
at 3 pm?" or "what was I doing 20 minutes ago?" and the matching screenshot is
attached to your question. Password managers, InPrivate / incognito windows and
Windows Security are skipped; add more with
`SCREEN_MEMORY_EXCLUDE=whatsapp,banking`. Moments older than
`SCREEN_MEMORY_DAYS` (7) are deleted. Say "forget my screen history" or "forget
the last 10 minutes of screen", or delete the folder. Expect roughly 20 KB per
saved moment. Thumbnails stay on this PC unless you ask a recall question with
a cloud LLM, which then receives that one image.
