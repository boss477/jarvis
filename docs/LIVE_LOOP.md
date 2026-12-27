# Windows voice and screen controls

Start with run_ultron.bat. These options belong in ultron/.env. Restart after changes.

```dotenv
LIVE_SCREEN=1
LIVE_CAPTIONS=1
```

Both default to off and work independently. Set either to 0 to disable it.

## Speaking and interrupting

Hold Space or use the configured wake word. A new turn clears pending voice tags, including waits, and prevents a multi-step voice plan from starting its next tool. Windows input and MCP calls already submitted can still finish. This does not cancel independently scheduled tasks or dashboard jobs.

With captions enabled, the overlay shows tentative English Whisper text and checks local app names while you speak. A preview never authorizes execution. It uses up to five seconds of recent 16 kHz mono audio and can increase CPU use and final transcription latency. Leave OVERLAY enabled.

## Screen questions

With LIVE_SCREEN enabled the voice process samples the primary screen roughly every 400 ms plus capture time. Try “What is on my screen?” or “What was on my screen 10 seconds ago?” Use digits in transcripts for relative time. F9 or an explicit region selection takes priority. A vision-capable model is required to interpret an image.

The local buffer holds up to 120 changed images over at most two minutes. A busy screen can shorten that window. Screen images can contain private information. The sampler writes no image files. Images attached to questions enter conversation context and may be sent to your configured model provider and retained beyond the buffer window. Disable capture before handling sensitive content.

After a streamed OPEN, CLICK, TYPE or HOTKEY, Ultron checks for a visible change for about 1.5 seconds. If none appears or capture fails it drops the rest of that action sequence. Check screen_feedback in the session ledger. Changes elsewhere on screen can count, and small edits can go undetected. The check cannot establish that the intended task succeeded. Alias shortcuts, direct MCP tools and dashboard actions do not use the visual check.

## Cloud voice sessions

The default LIVE_PROVIDER=off keeps the existing Space and wake-word pipeline.
For continuous voice, set LIVE_PROVIDER=openai and OPENAI_API_KEY, or
LIVE_PROVIDER=gemini and GEMINI_API_KEY in ultron/.env. Existing process environment
variables take priority, including expired keys. Use a key from the selected
provider. The default models are gpt-realtime and gemini-4-live. Override them
with OPENAI_REALTIME_MODEL or GEMINI_LIVE_MODEL when necessary.

Check setup from the repository root without opening audio devices.

```powershell
uv run python -m ultron.services.live_voice --check openai
uv run python -m ultron.services.live_voice --check gemini
```

Launch run_ultron.bat with your chosen setting, or run
`uv run python -m ultron.services.live_voice openai` directly (substitute gemini
for Google). The dedicated command skips the MCP server. After setup, the
microphone streams continuously to the selected provider, including during
playback. Provider charges may apply. Use headphones to reduce feedback and
press Ctrl+C to disconnect. Authentication or connection failures end the
session. A new session requires a restart.

* LIVE_APP_ACTIONS=1 allows nearby speech to launch up to three of Calculator,
  Notepad, Paint, Chrome and Spotify in order without a confirmation prompt.
  Try “Open calculator and then open paint”. Leave this off on a shared PC.
  Actions require a matching completed transcript. Model output cannot launch apps.
  Speech interruption clears buffered playback and cancels pending launches.
  Already submitted OS actions can finish. The cloud voice path has no generic
  shell, MCP or dashboard authority.
* Optional **LIVE_VERIFY_APPS=1** (default off) verifies only the expected
  foreground executable before advancing the live voice launch sequence.
  Enable it separately in the environment alongside LIVE_APP_ACTIONS=1.
  No screenshot is needed. Two consecutive fresh matching observations within
  two seconds are required after each launch or before treating an already-open
  app as present. A verified already-open app is not launched again. Missing
  foreground data, an unexpected app, or a changed foreground between steps
  stops the sequence; there are no automatic launch retries. The desktop
  disable switch and speech interruption still take precedence.
  This confirms the named foreground app only, not a newly created window,
  document state or arbitrary task success. Some Windows packaged apps may
  report a generic host executable instead of an app-specific process; those
  are deliberately unverified. Foreground reads stay local; only the requested
  app name and verification status enter the existing live response channel.
  With verification off, the original launch-request/screen-feedback behavior
  remains unchanged.
* LIVE_SCREEN=1 enables local screen feedback for launches when foreground
  verification is off. Set
  LIVE_SHARE_SCREEN=1 **as well** to send changed primary-display images to
  the provider up to once per 1.2 seconds. This can expose private information
  and increase cost. No screenshots leave the machine in cloud voice mode
  with LIVE_SHARE_SCREEN=0. The standard voice pipeline has separate image
  behavior described above.
* Live mode uses provider transcripts and voices. Local Whisper preview,
  F9, Space and wake-word controls belong to the standard pipeline.

## Skydive-Arena

Run the official files from a separate checkout. The revision used for
development was ea8252910bd03098c0fe0563aabea74e0f2f65fd.

```powershell
git clone --filter=blob:none --sparse https://github.com/MiG-NJU/MiniSkydive.git ../MiniSkydive
git -C ../MiniSkydive sparse-checkout set skydive-arena
git -C ../MiniSkydive checkout ea8252910bd03098c0fe0563aabea74e0f2f65fd
uv run playwright install chromium
uv run python -m ultron.arena ../MiniSkydive/skydive-arena --level 1 --report agent-state/baseline.json
```

This runs one English single-level Penguin trial (Draw a Way Home), in Agent
mode with the official seed. The local baseline detects banks in screenshots
and draws bridges with Playwright. It was tuned on level 1. Scores from that
policy do not measure LLM, speech or general desktop performance. Higher
levels include hazards the baseline does not handle. Playwright saves the
Arena JSON export and rejects voided rounds.

To test a vision-capable OpenAI-compatible chat model instead, configure
LLM_BASE_URL, LLM_MODEL and LLM_API_KEY (OPENROUTER_API_KEY for OpenRouter).
Only the isolated game viewport and task instructions go to that endpoint.
The model can request bounded mouse strokes inside the browser. A remote
endpoint may charge per request. This path uses chat completions, independently
of LIVE_PROVIDER. Use a separate output file per trial.

```powershell
uv run python -m ultron.arena ../MiniSkydive/skydive-arena --model-calls 20 --report agent-state/model.json
```


## All 13 Skydive-Arena tasks

`ultron.arena_suite` runs every task (A1 Cups to E4 Robot) in Agent mode with
the official seed, turns the game sound on, saves each Arena JSON export and
writes `agent-state/arena/summary.md`. Use the same MiniSkydive checkout as
above, but check out the whole `skydive-arena` folder.

```powershell
uv run playwright install chromium
uv run python -m ultron.arena_suite ../MiniSkydive/skydive-arena --policy smoke
uv run python -m ultron.arena_suite ../MiniSkydive/skydive-arena --policy auto --listen --model-calls 120
uv run python -m ultron.arena_suite ../MiniSkydive/skydive-arena --tasks stop,that --policy model --listen --headed
```

* `smoke` only checks that every task starts and exports a score; it does not
  play.
* `model` sends the 1280x800 game viewport to your vision model and executes
  only bounded clicks, drags, key presses, holds, short typing and waits.
* `auto` uses the tuned Penguin baseline and the model for the other 12.
* `--listen` records the game's own audio output inside the page and
  transcribes it locally with faster-whisper (`ARENA_WHISPER_MODEL`, default
  `base.en`); the model sees the last few lines heard. Speech-heavy tasks
  (That, Stop, Courier, Festival, Desk, Studio, Mask) score near zero without it.
* The harness never reads game state or the voice manifest; scores come only
  from the Arena's own export, and voided rounds are rejected.

Expect low scores from a model that answers in seconds: these tasks run on a
live clock. The published MiniSkydive average is 453/1000.
