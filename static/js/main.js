// Starts the app and decides which screen to show.
// Each screen has its own address after the # so the browser's Back button and refresh work:
//   #/                 Home
//   #/new              New participant
//   #/participants     Participants list (#/participants?q=ana keeps the search)
//   #/p/P001           Participant profile
//   #/p/P001/edit      Edit profile
//   #/p/P001/test      Run a test for this participant
//   #/p/P001/s/<testId>        One session, live or finished: its grid (18 Dec 2026). ?fill: same page
//   #/p/P001/s/<testId>/record Its record and log, readable
//   #/p/P001/fill/<testId>     Old address: goes to #/p/P001/s/<testId>?fill
//   #/headsets         Pair and manage headsets

import { $, api, esc, initTheme, setTop, state, stopPolling, whenSignedOut } from "./core.js";
import * as form from "./form.js";
import * as headsets from "./headsets.js";
import * as home from "./home.js";
import * as list from "./participants.js";
import * as profile from "./profile.js";
import * as record from "./record.js";
import * as test from "./test.js";

const routes = [
  [/^#?\/?$/, "home", () => home.show()],
  [/^#\/new$/, "form", () => form.show(null)],
  [/^#\/participants(?:\?(.*))?$/, "participants", (m) => list.show(new URLSearchParams(m[1] || ""))],
  [/^#\/p\/(P\d+)$/, "profile", (m) => profile.show(m[1])],
  [/^#\/p\/(P\d+)\/edit$/, "form", (m) => form.show(m[1])],
  [/^#\/p\/(P\d+)\/test$/, "test", (m) => test.show(m[1])],
  [/^#\/p\/(P\d+)\/s\/([A-Za-z0-9_.-]+)(\?fill)?$/, "test", (m) => test.show(m[1], m[2])],
  [/^#\/p\/(P\d+)\/s\/([A-Za-z0-9_.-]+)\/record$/, "record", (m) => record.show(m[1], m[2])],
  [/^#\/p\/(P\d+)\/fill\/([A-Za-z0-9_.-]+)$/, "test", (m) => location.replace(`#/p/${m[1]}/s/${m[2]}?fill`)],
  [/^#\/headsets$/, "headsets", () => headsets.show()],
];

function showScreen(name) {
  for (const section of document.querySelectorAll("[data-screen]")) section.hidden = section.dataset.screen !== name;
}

let currentHash = location.hash;
let current = null;

function route() {
  stopPolling();
  if (!state.user) { setTop(); showScreen("signin"); $("user").focus(); return; }
  const hash = location.hash || "#/";
  for (const [pattern, name, show] of routes) {
    const m = hash.match(pattern);
    if (m) {
      current = name;
      document.title = "VFC Analyser";
      showScreen(name);
      window.scrollTo(0, 0);
      show(m);
      return;
    }
  }
  location.replace("#/");   // an address we don't know: go home
}

// Leaving the form with unsaved changes asks first.
let restoring = false;
window.addEventListener("hashchange", () => {
  if (restoring) { restoring = false; return; }
  if (current === "form" && form.isDirty() && !confirm("Leave without saving? Your changes to this participant will be lost.")) {
    restoring = true;
    location.hash = currentHash;
    return;
  }
  form.markClean();
  currentHash = location.hash;
  route();
});
window.addEventListener("beforeunload", (e) => { if (current === "form" && form.isDirty()) e.preventDefault(); });

// ---------------- signing in and out ----------------
$("signinForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const username = $("user").value.trim(), password = $("pass").value;
  const show = (text) => { $("signinError").textContent = text; $("signinError").hidden = !text; };
  if (!username || !password) return show("Enter your username and password.");
  $("signinBtn").setAttribute("aria-busy", "true");
  const res = await fetch("/api/login", { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username, password }) }).catch(() => null);
  $("signinBtn").removeAttribute("aria-busy");
  if (!res) return show("Can't reach the server. Is app.py running?");
  if (!res.ok) {
    // Show the server's reason (wrong password, or sign-in not set up on Cloudflare), not always "wrong password".
    const detail = (await res.json().catch(() => ({}))).detail;
    show(typeof detail === "string" ? detail : `Sign-in failed (error ${res.status}). Try again.`);
    $("pass").select();
    return;
  }
  show("");
  $("pass").value = "";
  state.user = (await res.json()).user;
  route();
  checkLive();
});

$("signOut").addEventListener("click", async () => {
  await api("POST", "/api/logout");
  state.user = null;
  history.replaceState(null, "", "#/");
  currentHash = "#/";
  route();
});

whenSignedOut(() => { state.user = null; route(); });

// ---------------- the "session running" banner (18 Dec 2026) ----------------
// On every screen after sign-in, any session open on a headset (running, paused, resting, in review, or with the
// headset offline) gets a line with a way back to it, so Back or a closed tab never hides a running test.
// It has its own timer: route() stops the screen's poller on every change.
const liveWords = (h) => ({ ready: "ready to start", running: "test running", paused: h.pauseReason === "rest" ? "resting between eyes" : "paused",
  review: "tests done, choosing what to repeat", done: "finished, session still open" })[h.status] || "session open";

async function checkLive() {
  const banner = $("liveBanner");
  if (!state.user) { banner.hidden = true; return; }
  const hd = await fetch("/api/headsets").then((r) => (r.ok ? r.json() : null)).catch(() => null);
  const live = (hd?.headsets || []).filter((h) => h.testId && h.participant && h.status !== "login");
  const here = location.hash.split("?")[0];
  const show = live.filter((h) => here !== `#/p/${h.participant}/s/${encodeURIComponent(h.testId)}`);
  banner.hidden = !show.length;
  const html = show.map((h) => {
    const where = h.status === "running" || h.status === "paused" ? `, trial ${h.trial} of ${h.total}` : "";
    return `<div class="live-line"><span class="dot busy" aria-hidden="true"></span>
      <span class="grow"><b>${esc(h.participant)}</b>: ${esc(liveWords(h))}${esc(where)} on ${esc(h.name)}${h.online ? "" : " (headset offline)"}</span>
      <a class="btn small primary" href="#/p/${esc(h.participant)}/s/${encodeURIComponent(h.testId)}">Return to session</a></div>`;
  }).join("");
  if (html !== banner.dataset.html) { banner.innerHTML = html; banner.dataset.html = html; }   // unchanged: keep the button under the pointer
}
setInterval(checkLive, 3000);
window.addEventListener("hashchange", checkLive);

// ---------------- start ----------------
initTheme();
const me = await fetch("/api/me").then((r) => (r.ok ? r.json() : null)).catch(() => null);
state.user = me?.user || null;
route();
checkLive();
