// Starts the app and decides which screen to show.
// Each screen has its own address after the # so the browser's Back button and refresh work:
//   #/                 Home
//   #/new              New participant
//   #/participants     Participants list (?q=ana keeps the search, ?filter=fill|none the filter)
//   #/p/P001           Participant profile
//   #/p/P001/edit      Edit profile
//   #/p/P001/test      Run a test for this participant
//   #/p/P001/s/<testId>        One session, live or finished: its grid (18 Dec 2026). ?fill: same page
//   #/p/P001/s/<testId>/record Its record and log, readable
//   #/p/P001/fill/<testId>     Old address: goes to #/p/P001/s/<testId>?fill
//   #/headsets         Pair and manage headsets

import { $, api, ask, countPeople, esc, hasSession, initTheme, pauseWord, sessionHref, setHTML, setTop, state, stopPolling, whenSignedOut } from "./core.js";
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
  if (!state.user) { setTop(); document.title = "VFC Analyser"; showScreen("signin"); $("user").focus(); return; }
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
window.addEventListener("hashchange", async () => {
  if (restoring) { restoring = false; return; }
  if (current === "form" && form.isDirty()) {          // put the form's address back, ask, then go on only for a yes
    const target = location.hash;
    if (target === currentHash) return;
    restoring = true;
    location.hash = currentHash;
    if (await ask("Leave without saving?", "Your changes to this participant will be lost.", "Leave", "Keep editing")) { form.markClean(); location.hash = target; }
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
  refreshCounts();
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
// The same answer fills the sidebar: one line per open session and the headsets online.
const liveWords = (h) => ({ loading: "getting ready", ready: "ready to start", running: h.phase === "retake" ? "repeating tests" : "test running", paused: pauseWord(h).toLowerCase(),
  review: "tests done, choosing what to repeat", done: "finished, session still open", confirmingCancel: "cancel asked on the headset" })[h.status] || "session open";
const inTrial = (h) => ["running", "paused"].includes(h.status) && h.trial;

let openBefore = "";
async function checkLive() {
  if (!state.user) { $("liveBanner").hidden = true; return; }
  const hd = await fetch("/api/headsets").then((r) => (r.ok ? r.json() : null)).catch(() => null);
  if (!hd || !state.user) return;                  // a missed answer changes nothing: the next one is 3 s away
  const live = hd.headsets.filter(hasSession), here = location.hash.split("?")[0];
  const away = live.filter((h) => here !== sessionHref(h.participant, h.testId));
  $("liveBanner").hidden = !away.length;
  setHTML($("liveBanner"), away.map((h) => `<div class="line"><span class="dot ${h.online ? "ring" : "off"}" aria-hidden="true"></span>
      <p><strong>${esc(h.participant)}</strong>: ${esc(liveWords(h))}${inTrial(h) ? `, trial ${h.trial} of ${h.total}` : ""} on ${esc(h.name)}${h.online ? "" : " (headset offline)"}</p>
      <a class="btn soft sm" href="${sessionHref(h.participant, h.testId)}">Return to session</a></div>`).join(""));
  setHTML($("navLive"), live.map((h) => `<a class="nav-sub" href="${sessionHref(h.participant, h.testId)}"${here === sessionHref(h.participant, h.testId) ? ' aria-current="page"' : ""}>${esc(h.participant)}<span class="badge live num" style="padding: 0 8px">${inTrial(h) ? `${h.trial} / ${h.total}` : "open"}</span></a>`).join("")
    || `<span class="nav-sub none">None running</span>`);
  $("navHeadsets").textContent = `${hd.headsets.filter((h) => h.online).length} / ${hd.headsets.length}`;
  const open = live.map((h) => h.testId).join();
  if (open !== openBefore) { openBefore = open; refreshCounts(); }        // a session opened or closed: "To fill in" may have changed
}
async function refreshCounts() {
  const pd = await fetch("/api/participants").then((r) => (r.ok ? r.json() : null)).catch(() => null);
  if (pd && state.user) countPeople(pd);
}
setInterval(checkLive, 3000);
window.addEventListener("hashchange", checkLive);

// ---------------- start ----------------
initTheme();
// "Skip to content" moves the focus itself: following #main would be read as an address and lead Home.
$("skip").addEventListener("click", (e) => { e.preventDefault(); $("main").focus(); });
// Cmd/Ctrl+K: the participant search, from any screen
if (!/Mac|iPhone|iPad/.test(navigator.platform)) $("homeKey").textContent = "Ctrl K";
document.addEventListener("keydown", (e) => {
  if (!(e.metaKey || e.ctrlKey) || e.key.toLowerCase() !== "k" || !state.user || document.querySelector("dialog[open]")) return;
  e.preventDefault();
  if (current === "home") $("homeQ").focus(); else { home.focusSearch(); location.hash = "#/"; }
});
const me = await fetch("/api/me").then((r) => (r.ok ? r.json() : null)).catch(() => null);
state.user = me?.user || null;
$("demoHint").hidden = !["localhost", "127.0.0.1"].includes(location.hostname);   // the demo account exists only on the laptop
route();
checkLive();
if (state.user) refreshCounts();
