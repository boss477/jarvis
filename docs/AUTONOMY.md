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

## 4. Background agents (phase 5)

On by default (`BACKGROUND_AGENTS_ENABLED=1`). Start one with **"in the
background, …"**, **"… in the background"** or **"start a background agent
to …"** and keep talking to Ultron while it works. Up to `BACKGROUND_AGENTS`
(3) run at once; more wait for a free slot.

| Profile | Picked when the request is about | Can use |
|---|---|---|
| research | anything else | Ultron's research and reading tools (`research_topic`, `comet_search`, `chatgpt_ask`, `browser_open`, `browser_read`), read-only file and memory search |
| code | code, bugs, tests, repos, Codex, Antigravity | `codex_run`, `antigravity_run`, `search_files` |
| files | finding files, documents, PDFs, downloads | read-only file, memory and screen-memory search |
| desktop | "go ahead and …", clicking, typing, the desktop | the verified see-think-act loop (needs `AUTONOMY=1`) |

Background agents can never send messages, post, fill or submit web forms,
run PowerShell, delete or move files, call Composio, or change power state.
Tools that need confirmation (Codex, Antigravity) pause the job and Ultron
says "Job 2 wants to … Say approve job 2 or deny job 2." Desktop jobs ask the
same way before anything sensitive.

Only one agent uses the mouse and keyboard at a time, and never while a spoken
foreground task is running; a desktop job waits until the screen is free, and
"go ahead and …" is refused while a background desktop job holds the screen.
Only one agent uses the automation browser at a time. Spoken browser requests
share that same browser window, so avoid them while a research job runs.

Voice commands: "what's running in the background", "how is job 2 going",
"what did job 1 find", "cancel job 2", "cancel all background jobs",
"approve job 3", "deny job 3". Ultron announces when a job finishes.

Background agents use the deep brain when `AGENT_DEEP_*` is set, otherwise
the fast brain; the model must support OpenAI-style tool calling. Research and
code jobs need the tool server (`run_ultron.bat` starts it). Jobs are journaled
in `agent-state/background-jobs.jsonl`, full write-ups are saved in
`agent-state/jobs/`, and the dashboard shows them read-only. A job interrupted
by a restart is marked interrupted and is not run again by itself.

Without voice:

```powershell
uv run python -m ultron.services.background_agents run "compare RTX 5070 and RX 9070 prices in India"
uv run python -m ultron.services.background_agents run "fix the failing test in ultron" --profile code
uv run python -m ultron.services.background_agents list
```

## 5. Watching your connected apps (phase 6)

Runs inside the persistent agent host (`run_ultron_agent_host.bat`), so it
keeps working while the voice app is closed. It is read-only: it never
replies, sends, deletes or marks anything as read.

```dotenv
MONITOR_ENABLED=1
MONITOR_INTERVAL=300            # seconds between checks
MONITOR_NOTIFY=whatsapp:+91XXXXXXXXXX   # where alerts go (a configured hub channel)
MONITOR_QUIET=23-7              # hold non-meeting alerts overnight
MONITOR_VIPS=priya@acme.com,Mom # always important
MONITOR_LLM_TRIAGE=0            # 1: the fast model also rates new mail
```

Sources, any mix:

* **Mail over IMAP:** `MONITOR_IMAP_HOST=imap.gmail.com`, `MONITOR_IMAP_USER`,
  `MONITOR_IMAP_PASSWORD` (a Google app password, not your normal password).
  Add `MONITOR_IMAP_SENT=[Gmail]/Sent Mail` for follow-ups: a question you sent
  with no reply after `MONITOR_FOLLOWUP_DAYS` (3) gets one nudge.
* **Calendar:** `MONITOR_ICS_URL` = the calendar's private iCal address
  (Google Calendar: Settings → your calendar → "Secret address in iCal
  format"). You get "Standup starts in 15 minutes" (`MONITOR_MEETING_LEAD`).
* **Composio apps** (Gmail, Slack, Teams, Outlook…): `MONITOR_COMPOSIO` is a
  JSON list of read-only tools, e.g.
  `[{"name":"slack","tool":"SLACK_FETCH_CONVERSATION_HISTORY","args":{"channel":"C123"}}]`.
  Tools whose names send, create, delete, update, reply, move or mark are refused.
  Use the exact tool names from the dashboard's Composio "Discover tools".

On the first check Ultron learns what is already in your inbox and only alerts
on newer items. Important items come from your VIP list, time-sensitive words
(interview, deadline, due today, action required…), or the model when
`MONITOR_LLM_TRIAGE=1`. Newsletters and promotions are dropped. With no
`MONITOR_NOTIFY`, alerts are only logged and shown on the dashboard.

The daily briefing (`/dailybrief` on WhatsApp) now includes today's calendar,
what needs you in the inbox, and any source Ultron couldn't check. In the voice
app (with `MONITOR_ENABLED=1` in the same .env), ask "what's new?", "anything
important?" or "check my inbox". Alerts are journaled in
`agent-state/monitor-alerts.jsonl`.

## 6. AI phone calls (phase 7)

Needs a Twilio number: `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`,
`TWILIO_FROM_NUMBER`, and `PUBLIC_VOICE_WEBHOOK_URL` (a public HTTPS address
that forwards to the agent host's voice webhook on port 8768; see
docs/REMOTE_CONTROL.md for the reverse-proxy setup). Twilio charges per call.

* **Outgoing:** unchanged. A call is a `voice` task that waits for your
  approval, then Ultron says it is an AI assistant and talks only about the
  approved purpose.
* **Incoming (`VOICE_INBOUND=1`):** set your Twilio number's voice webhook to
  `PUBLIC_VOICE_WEBHOOK_URL`. From a number in `VOICE_OWNER_NUMBERS` Ultron
  asks for `VOICE_OWNER_PIN` (4 to 8 digits, spoken), because caller ID can be
  faked. After the PIN: "what's new", "what's my briefing", "add a task to …"
  (planned like any other task, so approvals still come to WhatsApp or the
  dashboard), "bye". Three wrong PINs end the call and alert you. Everyone else
  is told they've reached an AI assistant; Ultron takes a message and never
  shares anything about you.
* **Summaries:** after each call, what the other person said goes to
  `OWNER_NOTIFY` (falls back to `MONITOR_NOTIFY`), e.g. `whatsapp:+91XXXXXXXXXX`.

WhatsApp was already the persistent agent's main channel (`/check`, `/pending`,
`/dailybrief`, task approvals). Phase 6 alerts and these call summaries go
there too.

## 7. Desktop companion (phase 9)

* **Step-by-step guidance** (on by default with the overlay): "show me how to
  export this as PDF". The companion points at the next control with a short
  spoken instruction, waits for your click and a screen change, then points
  at the next one. Say "next" to move on or "stop guiding". It never clicks or
  types. Needs the same vision model as autonomous tasks. `COMPANION_GUIDE=0`
  turns it off.
* **Selected text:** "explain the selected text", "translate this",
  "summarise what I selected". Ultron reads the selection from the focused
  control through UI Automation, without copying it. Some apps (games,
  canvas-based editors) don't expose a selection; use Ctrl+Alt+C to capture a
  region instead. `COMPANION_SELECTION=0` turns it off.
* **Follow mode:** `COMPANION_FOLLOW=cursor` keeps the companion beside your
  mouse; `COMPANION_FOLLOW=window` docks it at the top-right of the active
  window. Dragging it pauses following for 3 seconds; pointing always wins.
* **Hints:** `COMPANION_SUGGEST=1` shows a one-line hint when the active window
  looks like an error, a sign-in screen, an update prompt or your inbox. Hints
  are text only.
* The listening, thinking, working, speaking and pointing animations were
  already in place.
