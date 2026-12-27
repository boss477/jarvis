"use strict";
const $ = id => document.getElementById(id);
let token = localStorage.getItem("ultron-token") || "";
let since = Number(localStorage.getItem("ultron-since") || 0);
const chatLog = JSON.parse(localStorage.getItem("ultron-chatLog") || "[]");

async function api(path, body) {
  const res = await fetch(path, {method: body ? "POST" : "GET", headers: {
    "Content-Type": "application/json", ...(token ? {Authorization: "Bearer " + token} : {})},
    body: body ? JSON.stringify(body) : undefined});
  const data = await res.json().catch(() => ({}));
  if (res.status === 401) { forget(); throw new Error("This phone is no longer paired."); }
  if (!res.ok) throw new Error(data.error || "Request failed");
  return data;
}
function save() {
  localStorage.setItem("ultron-chatLog", JSON.stringify(chatLog.slice(-200)));
  localStorage.setItem("ultron-since", String(since));
}
function render() {
  const box = $("messages"); box.replaceChildren();
  for (const m of chatLog) {
    const div = document.createElement("div");
    div.className = "msg " + (m.mine ? "me" : "them " + (m.kind || ""));
    div.textContent = m.text;
    const t = document.createElement("span"); t.className = "time";
    t.textContent = new Date(m.at * 1000).toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"});
    div.append(t); box.append(div);
  }
  window.scrollTo(0, document.body.scrollHeight);
}
function show() {
  $("pair").hidden = !!token; $("chat").hidden = !token;
  if (token) { render(); poll(); }
}
function forget() { token = ""; localStorage.removeItem("ultron-token"); show(); }
async function poll() {
  if (!token || document.hidden) return;
  try {
    const data = await api("/api/inbox?since=" + since);
    $("pc").textContent = data.pc_online ? "PC online" : "PC offline";
    $("pc").className = "pill " + (data.pc_online ? "on" : "off");
    for (const m of data.messages) { chatLog.push({text: m.text, at: m.at, kind: m.kind}); since = Math.max(since, m.at); }
    if (data.messages.length) {
      save(); render();
      if (document.hidden && "Notification" in window && Notification.permission === "granted")
        navigator.serviceWorker?.ready.then(r => r.showNotification("Ultron", {body: data.messages.at(-1).text.slice(0, 120)}));
    }
  } catch (e) { $("pc").textContent = e.message.slice(0, 30); }
}
async function send(text) {
  chatLog.push({text, at: Date.now() / 1000, mine: true}); save(); render();
  try { await api("/api/messages", {text}); setTimeout(poll, 1500); }
  catch (e) { chatLog.push({text: "Not sent: " + e.message, at: Date.now() / 1000, kind: "queued"}); save(); render(); }
}
$("pair-form").addEventListener("submit", async e => {
  e.preventDefault(); $("pair-error").textContent = "";
  try {
    const data = await api("/api/pair/claim", {code: $("code").value, name: $("device-name").value});
    if (data.role !== "phone") throw new Error("That code was for a PC. Make a phone code instead.");
    token = data.token; localStorage.setItem("ultron-token", token); since = 0; save();
    if ("Notification" in window && Notification.permission === "default") Notification.requestPermission();
    show();
  } catch (err) { $("pair-error").textContent = err.message; }
});
$("send-form").addEventListener("submit", e => { e.preventDefault(); const t = $("text").value.trim(); if (t) { $("text").value = ""; send(t); } });
document.querySelectorAll(".quick button").forEach(b => b.addEventListener("click", () => send(b.dataset.text)));
$("unpair").addEventListener("click", () => { if (confirm("Unpair this phone? You'll need a new code.")) { chatLog.length = 0; save(); forget(); } });
document.addEventListener("visibilitychange", poll);
setInterval(poll, 5000);
if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js");
show();
