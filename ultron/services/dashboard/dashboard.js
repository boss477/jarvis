"use strict";
const byId = id => document.getElementById(id);
let token = "", tools = [], screenBounds = null, enabled = true, refreshing = false;
function notice(text) { byId("notice").textContent = text; }
async function api(path, data) {
  const response = await fetch(path, {method: data === undefined ? "GET" : "POST",
    headers: {Authorization: `Bearer ${token}`, "Content-Type": "application/json"},
    body: data === undefined ? undefined : JSON.stringify(data), cache: "no-store"});
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || `Request failed (${response.status})`);
  return result;
}
function button(text, action, className = "secondary") {
  const node = document.createElement("button"); node.type = "button"; node.textContent = text; node.className = className;
  node.addEventListener("click", async () => { node.disabled = true; try { await action(); } catch (error) { notice(error.message); } finally { node.disabled = false; } });
  return node;
}
async function prepare(tool, args) {
  const result = await api("/api/tasks", {tool, args}); notice(result.reply); await refresh();
}
async function refresh() {
  if (!token || refreshing) return;
  refreshing = true;
  const requestedToken = token;
  try {
    const state = await api("/api/status");
    if (!token || token !== requestedToken) return;
    byId("connection").textContent = state.running ? "Agent online" : "Agent worker stopped";
    byId("workspace").hidden = false; byId("login").hidden = true;
    byId("disconnect").hidden = false;
    enabled = state.desktop_enabled;
    byId("desktop-toggle").textContent = enabled ? "Disable desktop access" : "Enable desktop access";
    if (!enabled) { byId("screen").hidden = true; screenBounds = null; }
    byId("composio-status").textContent = state.composio.detail;
    const selected = byId("reminder-channel").value;
    byId("reminder-channel").replaceChildren(...state.channels.map(name => new Option(name, name)));
    if (selected) byId("reminder-channel").value = selected;
    byId("tasks").replaceChildren();
    for (const task of state.tasks) {
      const row = document.createElement("article"); row.className = "task";
      const title = document.createElement("strong"); title.textContent = task.prompt;
      const status = document.createElement("span"); status.className = "badge";
      status.textContent = `${task.id} · ${task.status} · ${task.current_step}/${task.total_steps} steps`;
      if (state.notifications[task.id]) status.textContent += ` · notification: ${state.notifications[task.id]}`;
      const details = document.createElement("details"); const summary = document.createElement("summary"); summary.textContent = "Results & step details";
      const output = document.createElement("pre"); output.textContent = JSON.stringify(task.steps, null, 2); details.append(summary, output);
      row.append(title, status);
      if (task.approval_prompt || task.error) { const text = document.createElement("pre"); text.textContent = task.approval_prompt || task.error; row.append(text); }
      const actions = document.createElement("div"); actions.className = "actions";
      let available = [];
      if (task.status === "waiting_approval") available = ["approve", "deny"];
      else if (task.status === "running" || task.status === "queued") available = ["pause", "cancel"];
      else if (task.status === "paused") available = ["resume", "cancel"];
      for (const action of available) actions.append(button(action, async () => {
        notice(`Task ${action} in progress…`);
        const result = await api("/api/task-action", {id: task.id, action}); notice(result.reply); await refresh();
      }, action === "approve" ? "" : "secondary"));
      row.append(actions, details); byId("tasks").append(row);
    }
    if (!state.tasks.length) byId("tasks").textContent = "No tasks yet.";
    byId("monitor").replaceChildren();
    const monitor = state.monitor || {enabled: false};
    if (!monitor.enabled) byId("monitor").textContent = "Off. Set MONITOR_ENABLED=1 and a source in ultron/.env.";
    else {
      const head = document.createElement("p");
      head.textContent = `Watching: ${monitor.sources.join(", ")}` + (Object.keys(monitor.errors).length ? ` · couldn't check: ${Object.keys(monitor.errors).join(", ")}` : "");
      byId("monitor").append(head);
      for (const item of monitor.recent.slice().reverse()) {
        const row = document.createElement("div"); row.className = "reminder";
        const text = document.createElement("p");
        text.textContent = `${item.importance === "important" ? "★ " : ""}${item.sender ? item.sender + ": " : ""}${item.subject || item.snippet} · ${item.kind}${item.why ? " · " + item.why : ""}`;
        row.append(text); byId("monitor").append(row);
      }
    }
    byId("background-jobs").replaceChildren();
    for (const job of state.background_jobs || []) {
      const row = document.createElement("article"); row.className = "task";
      const title = document.createElement("strong"); title.textContent = `Job ${job.number}: ${job.goal}`;
      const status = document.createElement("span"); status.className = "badge";
      status.textContent = `${job.profile} · ${job.status}`;
      const text = document.createElement("pre"); text.textContent = job.summary || (job.log || []).join("\n");
      row.append(title, status, text); byId("background-jobs").append(row);
    }
    if (!(state.background_jobs || []).length) byId("background-jobs").textContent = "No background jobs yet.";
    byId("reminders").replaceChildren();
    for (const item of state.reminders.slice().reverse().slice(0, 30)) {
      const row = document.createElement("div"); row.className = "reminder";
      const text = document.createElement("p"); text.textContent = `${item.text} · ${item.status} · ${new Date(item.due_at).toLocaleString()}${item.daily ? " · daily" : ""}${item.error ? " · " + item.error : ""}`;
      row.append(text);
      if (item.status === "scheduled") row.append(button("Cancel reminder", async () => { await api("/api/reminders/cancel", {id: item.id}); await refresh(); }));
      byId("reminders").append(row);
    }
  } finally { refreshing = false; }
}
function form(id, action) {
  byId(id).addEventListener("submit", async event => {
    event.preventDefault(); const submit = event.submitter; if (submit) submit.disabled = true;
    try { await action(); } catch (error) { notice(error.message); } finally { if (submit) submit.disabled = false; }
  });
}
form("login-form", async () => { token = byId("token").value.trim(); await refresh(); byId("token").value = ""; notice("Connected. The token stays in this tab's memory."); });
byId("disconnect").addEventListener("click", () => {
  token = ""; screenBounds = null; tools = [];
  byId("workspace").hidden = true; byId("login").hidden = false; byId("disconnect").hidden = true;
  byId("screen").removeAttribute("src"); byId("screen").hidden = true;
  byId("tasks").replaceChildren(); byId("reminders").replaceChildren(); byId("window-list").textContent = "";
  byId("composio-schema").textContent = ""; byId("connection").textContent = "Disconnected"; notice("Disconnected.");
});
form("task-form", async () => { notice("Planning task…"); const result = await api("/api/tasks", {prompt: byId("prompt").value}); notice(result.reply); await refresh(); });
byId("refresh").addEventListener("click", () => refresh().catch(error => notice(error.message)));
byId("desktop-toggle").addEventListener("click", async () => { try { await api("/api/desktop/enabled", {enabled: !enabled}); await refresh(); } catch (error) { notice(error.message); } });
byId("capture").addEventListener("click", async () => {
  try { const result = await api("/api/screen"); screenBounds = result.bounds; byId("screen").src = result.image; byId("screen").hidden = false; notice("Screen snapshot refreshed."); } catch (error) { notice(error.message); }
});
byId("screen").addEventListener("click", async event => {
  if (!screenBounds) return;
  const box = event.currentTarget.getBoundingClientRect();
  const x = screenBounds.left + Math.min(screenBounds.width - 1, Math.max(0, Math.floor((event.clientX - box.left) / box.width * screenBounds.width)));
  const y = screenBounds.top + Math.min(screenBounds.height - 1, Math.max(0, Math.floor((event.clientY - box.top) / box.height * screenBounds.height)));
  try { await prepare("desktop_click", {x, y}); } catch (error) { notice(error.message); }
});
byId("windows").addEventListener("click", async () => { try { const result = await api("/api/windows"); byId("window-list").textContent = `${result.active}\n${result.windows}`; } catch (error) { notice(error.message); } });
form("desktop-form", async () => {
  const action = byId("desktop-action").value, value = byId("desktop-value").value;
  const args = action === "open" ? {target: value} : ["focus", "minimize", "maximize"].includes(action) ? {title: value}
    : action === "type" ? {text: value} : action === "hotkey" ? {combo: value} : action === "scroll" ? {dy: Number(value)} : {};
  await prepare(`desktop_${action}`, args);
});
byId("discover").addEventListener("click", async () => {
  try { notice("Discovering Composio tools…"); const result = await api("/api/composio/tools"); tools = result.tools;
    byId("composio-tool").replaceChildren(...tools.map(tool => new Option(tool.name, tool.name))); showSchema(); notice(`Discovered ${tools.length} tools.`);
  } catch (error) { notice(error.message); }
});
function showSchema() { const tool = tools.find(item => item.name === byId("composio-tool").value); byId("composio-schema").textContent = tool ? `${tool.description}\n${JSON.stringify(tool.inputSchema, null, 2)}` : ""; }
byId("composio-tool").addEventListener("change", showSchema);
form("composio-form", async () => { if (!byId("composio-tool").value) throw new Error("Discover tools first"); await prepare("composio_call", {tool: byId("composio-tool").value, arguments: JSON.parse(byId("composio-args").value)}); });
form("reminder-form", async () => {
  const due = new Date(byId("reminder-due").value); if (Number.isNaN(due.valueOf())) throw new Error("Choose a valid delivery time");
  const result = await api("/api/reminders", {text: byId("reminder-text").value, due_at: due.toISOString(), channel: byId("reminder-channel").value,
    recipient: byId("reminder-recipient").value, daily: byId("reminder-daily").checked, briefing: byId("reminder-brief").checked});
  notice(`Reminder ${result.id} scheduled.`); await refresh();
});
setInterval(() => { if (token) refresh().catch(error => { byId("connection").textContent = "Disconnected"; notice(error.message); }); }, 5000);
