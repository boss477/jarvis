# Cloud relay, device pairing and the Android companion (phases 8 and 11)

Your PC stays the place where Ultron acts. The relay is a small queue in the
cloud that lets your phone reach the PC agent from anywhere, holds your
messages while the PC is off, and can answer plain questions on its own.

```
Android companion (web app) ──HTTPS──> relay ──HTTPS poll──> PC agent host
```

## 1. Deploy the relay (once)

Any host that runs a Docker container over HTTPS works. On Render:

1. Copy `render.relay.yaml` to `render.yaml` and deploy the repo as a Blueprint
   (or create a Docker web service with `Dockerfile.relay`).
2. Render generates `RELAY_ADMIN_TOKEN`; copy it. Keep the 1 GB disk mounted at
   `/data`, or paired devices are forgotten on every restart.
3. Optional: `RELAY_LLM_BASE_URL`, `RELAY_LLM_MODEL`, `RELAY_LLM_API_KEY` for an
   OpenAI-compatible model that answers questions while the PC is off. It never
   receives anything from your PC, and it never handles actions.

Render's paid instance and disk cost money; check the price before you deploy.
Locally: `RELAY_ADMIN_TOKEN=<40 random chars> uv run python -m ultron.cloud.relay`.

## 2. Pair the PC

In `ultron/.env` on the PC:

```dotenv
RELAY_URL=https://your-relay.onrender.com
RELAY_ADMIN_TOKEN=...   # only for this step
```

```powershell
uv run python -m ultron.services.cloud_link pair-pc
```

The PC's own token is saved to `agent-state/relay-token`; remove
`RELAY_ADMIN_TOKEN` from the PC afterwards. Restart `run_ultron_agent_host.bat`.

## 3. Pair your phone (the Android companion)

```powershell
uv run python -m ultron.services.cloud_link pair-phone
```

Open the relay address in Chrome on Android, type the 6-digit code, then use
Chrome's menu → **Add to Home screen** to install it as an app. Codes last 10
minutes, work once, and burn after 5 wrong guesses.

The companion shows whether your PC is online, lets you message Ultron, and has
buttons for what's new, waiting approvals (`/pending`), tasks (`/check`) and the
briefing. Messages are handled by the PC agent exactly like WhatsApp messages,
so approvals work the same way. While the app is open it checks for new
messages every 5 seconds and can show a notification; it does not get push
notifications while closed. For alerts on your phone when the app is closed,
keep WhatsApp alerts on.

To send monitor alerts and call summaries to every paired phone, set
`MONITOR_NOTIFY=cloud:*` (or `OWNER_NOTIFY=cloud:*`).

## Remote control and security

* Tokens are random 256-bit values stored on the relay only as SHA-256 hashes.
  Revoke a device with `uv run python -m ultron.services.cloud_link revoke dev_…`.
  The phone keeps its token in the browser's storage; unpair it from the app
  menu if you lose the phone, then revoke it from the PC.
* By default a phone can plan tasks and approve them, but owner-only tools
  (desktop control, Composio) stay refused. To allow them from one phone, add
  its device id to `AGENT_REMOTE_OWNERS`:
  `[{"channel":"cloud","sender_id":"dev_…","conversation_id":"dev_…"}]`.
  Anyone holding that phone's token could then control your PC.
* The relay sees your messages in plain text (it has to queue them). Host it
  yourself and keep `RELAY_ADMIN_TOKEN` secret.
* When the PC is off, actions wait in the queue and run when it is back, so a
  message sent at night can act in the morning. Check `/pending` after the PC
  starts if that matters.
