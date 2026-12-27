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
