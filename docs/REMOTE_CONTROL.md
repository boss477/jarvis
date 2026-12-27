# Ultron dashboard, reminders, Composio, and Windows control

Start from the repository root:

```powershell
.\run_ultron_agent_host.bat
```

Open http://127.0.0.1:8770/ in a browser. The host prints the location of its
private login token file, normally `agent-state/control-token`. Open that file
locally and paste its contents into the login form. The token stays in the tab's
memory and is required for every API operation. It grants owner-level access to
task history and actions, including tasks created through other channels.
An existing `AGENT_CONTROL_TOKEN` environment value overrides the token file;
it must contain at least 32 random ASCII characters. State and the token file
must remain private and outside version control.

WhatsApp credentials are optional for the dashboard. A local/cloud model is
needed for natural-language task planning. The direct desktop, integration,
and reminder forms work without an LLM. Existing `--check` still checks the
WhatsApp-specific prerequisites separately.

## Task dashboard

Prepare a natural-language task or use one of the direct forms. Inspect the
exact pending action and select **approve** or **deny**. Task cards show steps,
results, errors, and history. Pause/resume/cancel controls share the persistent
task log with the composer and channel agent. Pausing or cancellation cannot
undo an operation already executing. Interrupted operations are quarantined
after restart; verify their destination before preparing another attempt.

## Windows remote control

The screen button captures the entire Windows virtual desktop, including
multiple monitors. Clicking the resized snapshot prepares a click in the
original desktop coordinates. Refresh the screen and check the target before
approving a click. Supported actions are application/URL opening, focus,
minimize/maximize, mouse movement/clicks, scrolling, text entry, keyboard
shortcuts, and workstation locking. Text entry strips line breaks; use an
approved Enter shortcut if submission is intended.

Every desktop change requires a task approval. **Disable desktop access**
blocks screen/window inspection and future desktop action executions,
including actions in tasks that were already approved. It does not reverse an
in-flight operation. Set `AGENT_DESKTOP_ENABLED=0` in `ultron/.env` to start
with desktop access disabled. The controls need an interactive, signed-in
Windows desktop; they cannot bypass the lock screen or Windows elevation prompts.
This release provides snapshots and discrete controls, not live video/audio
streaming or unattended remote installation.

Desktop and Composio tools are restricted to the authenticated dashboard,
allowlisted WhatsApp direct conversations, or explicit owner tuples. A valid
provider signature alone does not grant ownership. To grant another channel
access, add its exact sender and conversation identifiers to `ultron/.env`:

```ini
AGENT_REMOTE_OWNERS=[{"channel":"telegram","sender_id":"123456","conversation_id":"123456"}]
```

The same sender in a different conversation does not inherit that grant.
Task approvals still apply after the owner check.

The control listener defaults to `127.0.0.1:8770` and rejects public/LAN binds.
To use it from another computer, forward that port through your existing
authenticated private network or SSH connection.

For Tailscale, sign in and connect on both devices, start Ultron, and run this
from an Administrator PowerShell terminal:

```powershell
.\setup_ultron_remote.ps1
```

This configures a private HTTPS Serve route on port 8443 and prints its URL.
The setup script refuses to overwrite another app's route or use a port with
public Funnel access. The control token is still required. If you customize
ports, pass `-ControlPort 8770 -HttpsPort 8443` with your values. Remove only
the matching Ultron route with `-Remove` and the same port arguments. HTTPS
may need to be enabled in your Tailscale account before Serve is available.
See [Tailscale Serve documentation](https://tailscale.com/docs/reference/tailscale-cli/serve).

Alternatively, if your Windows
PC already has a reachable SSH server, run this on your other computer:

```sh
ssh -N -L 8770:127.0.0.1:8770 windows-user@windows-pc
```

Then open http://127.0.0.1:8770/ on that computer and use the control token.
This command assumes SSH has already been configured; Ultron does not enable
Windows SSH or install a relay. Use HTTPS and access controls for any reverse
proxy. Keep the dashboard separate from the public WhatsApp callback: the
existing WhatsApp proxy only forwards `/whatsapp` and never forwards this port.
No internet tunnel or device pairing service is created automatically.

## Composio MCP

Ultron uses the existing FastMCP dependency; no Composio SDK is required. In
`ultron/.env`, configure either Composio Connect or your session endpoint.

For Connect, copy the consumer key from Composio's AI Clients setup:

```ini
COMPOSIO_MCP_URL=https://connect.composio.dev/mcp
COMPOSIO_CONSUMER_API_KEY=your-consumer-key
COMPOSIO_MCP_HEADERS={}
```

For a Composio developer session, copy the exact URL and header object returned
by `session.mcp`:

```ini
COMPOSIO_MCP_URL=https://app.composio.dev/your-returned-session-path/mcp
COMPOSIO_MCP_HEADERS={"x-api-key":"your-session-credential"}
```

The session URL above is an illustration, not a real endpoint. Headers depend
on your credential type; preserve the returned object exactly. Explicit JSON
headers take precedence over the consumer-key setting. Restart the host after
editing configuration. Only official Composio HTTPS origins are accepted;
redirects are not followed with credential headers.

Select **Discover tools**, inspect the tool's schema, and prepare a JSON call.
Review and approve the exact call in the task list. Results and OAuth links
appear in step details. Complete app authorization in your own browser. Slack,
Teams, Instagram, X, and other apps depend on Composio's current catalog,
provider permissions, and your connected accounts; installing this bridge does
not connect those accounts automatically. Discovery itself does not mutate
an app; every Composio tool invocation requires approval.

The voice MCP server also exposes `composio_tools` and `composio_call`. The
persistent planner uses the same discovery/call workflow. It discovers schemas
first; ask it to execute a particular operation in a subsequent turn after
reviewing the discovery result. This planner does not automatically replan a
multi-stage discovery/authentication/execution flow in one turn.

References: [Composio Connect](https://docs.composio.dev/docs/composio-connect),
[session MCP URLs and headers](https://docs.composio.dev/docs/sessions-via-mcp).

## Reminders, briefings, and notifications

The dashboard reminder form schedules a message to an explicitly chosen
channel and destination. The time picker uses the browser's timezone; delivery
is stored with an explicit offset. Daily schedules repeat every 24 hours, so
adjust them if your desired local time changes with daylight saving time.

The channel agent accepts:

```text
/tasks
/history
/brief
/remind 2030-01-02T09:00:00+05:30 Review the report
/dailybrief 2030-01-02T09:00:00+05:30
/reminders
/unremind <reminder-id>
```

Replace the example dates with future times. Slash commands schedule directly
from the authenticated conversation; reminders and task listings are scoped to
that channel, sender, and conversation. Natural-language reminder creation
uses a task approval and cannot change the invoking conversation's destination.
The daily brief summarizes Ultron tasks, pending work, and recent outcomes; it
does not yet read email/calendar through Composio automatically.

Completed/failed action tasks generate one additional status notification to
their originating supported channel. Ordinary answer-only tasks do not generate
extra notifications. Existing finished tasks are not announced when first
installing the scheduler. Delivery status is persisted in `schedule.jsonl`.
Dashboard-originated tasks are visible in the dashboard rather than sent to an
unconfigured notification destination.

The host and Windows PC must be running. On wake/restart, overdue reminders
are delivered once and missed daily occurrences are skipped. A delivery that
was in flight during a crash is marked uncertain rather than automatically
resent. Failed or uncertain sends remain visible for review; rescheduling is
explicit. WhatsApp proactive messages remain subject to Meta's messaging window
and template requirements; this reminder sender does not create templates.

## Relevant settings

```ini
AGENT_CONTROL_ENABLED=1
AGENT_CONTROL_HOST=127.0.0.1
AGENT_CONTROL_PORT=8770
AGENT_CONTROL_TOKEN=
AGENT_DESKTOP_ENABLED=1
```

The voice launcher now uses `ULTRON_MCP_PORT` (default `8765`) for both its
server readiness check and `MCP_URL`. `browser_batch_exec` stages arbitrary
local Python for confirmation before creating a browser session or running
the supplied code. Browser Python remains full local code execution once
approved, not a sandbox.
