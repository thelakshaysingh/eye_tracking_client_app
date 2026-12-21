// Starts the app and decides which screen to show.
// Each screen has its own address after the # so the browser's Back button and refresh work:
//   #/                 Home
//   #/new              New participant
//   #/participants     Participants list (?q=ana keeps the search, ?filter=fill|none the filter)
//   #/sessions         Every session of this doctor's participants, newest first
//   #/p/P001           Participant profile
//   #/p/P001/edit      Edit profile
//   #/p/P001/test      Run a test for this participant
//   #/p/P001/s/<testId>        One session, live or finished: its grid (18 Dec 2026). ?fill: same page
//   #/p/P001/s/<testId>/record Its record and log, readable
//   #/p/P001/fill/<testId>     Old address: goes to #/p/P001/s/<testId>?fill
//   #/headsets         Pair and manage headsets
//   #/password         Change password (the only screen while the admin asked the doctor to choose their own)
// The admin has a page of their own, /admin (static/admin/): signing in here as the admin goes there.

import { $, api, ask, esc, hasSession, initTheme, pauseWord, sessionHref, setHTML, setTop, showNav, signedOut, state, stopPolling, toast, whenSignedOut } from "./core.js";
import * as form from "./form.js";
import * as headsets from "./headsets.js";
import * as home from "./home.js";
import * as list from "./participants.js";
import { initPhone } from "./phone.js";
import * as profile from "./profile.js";
import * as sessions from "./sessions.js";
import * as record from "./record.js";
import * as test from "./test.js";

const routes = [
  [/^#?\/?$/, "home", () => home.show()],
  [/^#\/new$/, "form", () => form.show(null)],
  [/^#\/participants(?:\?(.*))?$/, "participants", (m) => list.show(new URLSearchParams(m[1] || ""))],
  [/^#\/sessions$/, "sessions", () => sessions.show()],
  [/^#\/p\/(P\d+)$/, "profile", (m) => profile.show(m[1])],
  [/^#\/p\/(P\d+)\/edit$/, "form", (m) => form.show(m[1])],
  [/^#\/p\/(P\d+)\/test$/, "test", (m) => test.show(m[1])],
  [/^#\/p\/(P\d+)\/s\/([A-Za-z0-9_.-]+)(\?fill)?$/, "test", (m) => test.show(m[1], m[2])],
  [/^#\/p\/(P\d+)\/s\/([A-Za-z0-9_.-]+)\/record$/, "record", (m) => record.show(m[1], m[2])],
  [/^#\/p\/(P\d+)\/fill\/([A-Za-z0-9_.-]+)$/, "test", (m) => location.replace(`#/p/${m[1]}/s/${m[2]}?fill`)],
  [/^#\/headsets$/, "headsets", () => headsets.show()],
  [/^#\/password$/, "password", () => showPassword()],
];

function showScreen(name) {
  document.body.dataset.at = name;                    // phone.css: which screens have the tabs, which a button bar
  for (const section of document.querySelectorAll("[data-screen]")) section.hidden = section.dataset.screen !== name;
}

let currentHash = location.hash;
let current = null;

function route() {
  stopPolling();
  if (!state.user) { setTop(); document.title = "VFC Analyser"; showScreen("signin"); $("user").focus(); return; }
  if (state.mustChange) { current = "password"; document.title = "VFC Analyser"; showScreen("password"); showPassword(); showNav(false); return; }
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
/** Remember who signed in. The admin goes to their own page; returns false then. */
function setUser(me) {
  if (me?.role === "admin") { location.replace("/admin"); return false; }
  state.user = me?.user || null;
  state.name = me?.name || "";
  state.mustChange = !!me?.mustChange;
  $("whoAmI").textContent = state.user ? `Signed in as ${state.user}` : "Account";
  return true;
}
const signinError = (text) => { $("signinError").textContent = text; $("signinError").hidden = !text; };
const agoWords = (s) => (s < 60 ? "less than a minute ago" : s < 120 ? "1 minute ago" : `${Math.floor(s / 60)} minutes ago`);

const post = (body) => fetch("/api/login", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }).catch(() => null);

$("signinForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const username = $("user").value.trim(), password = $("pass").value;
  if (!username || !password) return signinError("Enter your username and password.");
  $("signinBtn").setAttribute("aria-busy", "true");
  let res = await post({ username, password });
  if (res?.status === 409) {                         // one sign-in per account: it is open on another computer
    const { quietSeconds } = await res.json();
    if (await ask("Already signed in elsewhere", `${username} is signed in on another computer, active ${agoWords(quietSeconds)}. Sign in here and sign it out? A running test goes on.`,
      "Sign in here", "Cancel")) res = await post({ username, password, takeover: true });
    else { $("signinBtn").removeAttribute("aria-busy"); return; }
  }
  $("signinBtn").removeAttribute("aria-busy");
  if (!res) return signinError("Can't reach the server. Is app.py running?");
  if (!res.ok) {
    // Show the server's reason (wrong password, disabled, blocked for 5 minutes), not always "wrong password".
    const detail = (await res.json().catch(() => ({}))).detail;
    signinError(typeof detail === "string" ? detail : `Sign-in failed (error ${res.status}). Try again.`);
    $("pass").select();
    return;
  }
  signinError("");
  $("pass").value = "";
  if (!setUser(await res.json())) return;
  if (location.search) history.replaceState(null, "", "/#/");   // a doctor who signed in on the admin's sign-in page
  route();
  checkLive();
});

async function signOut() {
  await api("POST", "/api/logout");
  setUser(null);
  form.markClean();
  history.replaceState(null, "", "#/");
  currentHash = "#/";
  route();
}
$("signOut").addEventListener("click", signOut);
$("pwSignOut").addEventListener("click", signOut);

whenSignedOut((why) => {
  for (const d of document.querySelectorAll("dialog[open]")) d.close();
  setUser(null);
  route();
  if (why) signinError(why);
});

// ---------------- changing the password ----------------
function showPassword() {
  setTop({ nav: "password" });
  for (const id of ["pwOld", "pwNew", "pwAgain"]) $(id).value = "";
  $("pwUser").value = state.user;                    // for the browser's password manager
  $("pwError").hidden = true;
  $("pwTitle").textContent = state.mustChange ? "Choose your own password" : "Change password";
  $("pwSub").textContent = state.mustChange ? "The admin made the one you used just now. Replace it to go on." : `For the account ${state.user}.`;
  $("pwSignOut").hidden = !state.mustChange;
  $("pwOld").focus();
}
$("passwordForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const fail = (text, id) => { $("pwError").textContent = text; $("pwError").hidden = false; $(id).focus(); };
  if ($("pwNew").value.length < 12) return fail("The new password needs at least 12 characters.", "pwNew");
  if ($("pwNew").value !== $("pwAgain").value) return fail("The two new passwords differ.", "pwAgain");
  const data = await api("POST", "/api/me/password", { current: $("pwOld").value, new: $("pwNew").value });
  if (!data) return;
  if (data.error) return fail(`${data.error}.`, /current password is wrong/.test(data.error) ? "pwOld" : "pwNew");
  state.mustChange = false;
  toast("Password changed");
  if (location.hash === "#/password" || !location.hash) { history.replaceState(null, "", "#/"); currentHash = "#/"; }
  route();
});

// ---------------- the "session running" banner (18 Dec 2026) ----------------
// On every screen after sign-in, any session open on a headset (running, paused, resting, in review, or with the
// headset offline) gets a line with a way back to it, so Back or a closed tab never hides a running test.
// It has its own timer: route() stops the screen's poller on every change.
// The same answer fills the sidebar: one line per open session and the headsets online.
const liveWords = (h) => ({ loading: "getting ready", ready: "ready to start", running: h.phase === "retake" ? "repeating tests" : "test running", paused: pauseWord(h).toLowerCase(),
  review: "tests done, choosing what to repeat", done: "finished, session still open", confirmingCancel: "cancel asked on the headset" })[h.status] || "session open";
const inTrial = (h) => ["running", "paused"].includes(h.status) && h.trial;

async function checkLive() {
  if (!state.user || state.mustChange) { $("liveBanner").hidden = true; return; }
  const asked = state.user, res = await fetch("/api/headsets").catch(() => null);
  if (state.user !== asked) return;
  if (res?.status === 401) return signedOut(res);  // signed out, or this account was opened on another computer
  const hd = res?.ok ? await res.json().catch(() => null) : null;
  if (!hd || state.user !== asked) return;         // a missed answer changes nothing: the next one is 3 s away
  if (hd.user !== state.user) { location.reload(); return; }       // another tab signed in with another account
  const live = hd.headsets.filter(hasSession), here = location.hash.split("?")[0];
  const away = live.filter((h) => here !== sessionHref(h.participant, h.testId));
  $("liveBanner").hidden = !away.length;
  setHTML($("liveBanner"), away.map((h) => `<div class="line"><span class="dot ${h.online ? "ring" : "off"}" aria-hidden="true"></span>
      <p><strong>${esc(h.participant)}</strong>: ${esc(liveWords(h))}${inTrial(h) ? `, trial ${h.trial} of ${h.total}` : ""} on ${esc(h.name)}${h.online ? "" : " (headset offline)"}</p>
      <a class="btn soft sm" href="${sessionHref(h.participant, h.testId)}">Return to session</a></div>`).join(""));
  // phones: the same lines sit above the tabs, in reach of the thumb
  document.body.style.setProperty("--lives", away.length);
  setHTML($("tabLive"), away.map((h) => `<a class="live-line" href="${sessionHref(h.participant, h.testId)}"><span class="dot ${h.online ? "ring" : "off"}" aria-hidden="true"></span>
      <span><strong>${esc(h.participant)}</strong> ${esc(liveWords(h))}${inTrial(h) ? `, ${h.trial} of ${h.total}` : ""}${h.online ? "" : " (offline)"}</span><strong>Return</strong></a>`).join(""));
  // under Sessions: the running session(s) only, nothing when none runs (21 Dec 2026)
  $("navLive").hidden = !live.length;
  setHTML($("navLive"), live.map((h) => `<a class="nav-sub" href="${sessionHref(h.participant, h.testId)}"${here === sessionHref(h.participant, h.testId) ? ' aria-current="page"' : ""}>${esc(h.participant)}<span class="badge live num" style="padding: 0 8px">${inTrial(h) ? `${h.trial} / ${h.total}` : "open"}</span></a>`).join(""));
  $("navHeadsets").textContent = `${hd.headsets.filter((h) => h.online).length} / ${hd.headsets.length}`;
}
setInterval(checkLive, 3000);
window.addEventListener("hashchange", checkLive);

// ---------------- start ----------------
initTheme();
initPhone();
// "Skip to content" moves the focus itself: following #main would be read as an address and lead Home.
$("skip").addEventListener("click", (e) => { e.preventDefault(); $("main").focus(); });
// Cmd/Ctrl+K: the participant search, from any screen
if (!/Mac|iPhone|iPad/.test(navigator.platform)) $("homeKey").textContent = "Ctrl K";
document.addEventListener("keydown", (e) => {
  if (!(e.metaKey || e.ctrlKey) || e.key.toLowerCase() !== "k" || !state.user || document.querySelector("dialog[open]")) return;
  e.preventDefault();
  if (current === "home") $("homeQ").focus(); else { home.focusSearch(); location.hash = "#/"; }
});
// /?signin=admin: the admin console sends its sign-in here. It shows the sign-in form even when a doctor is signed in
// in this browser, since the admin's sign-in is kept apart from the doctor's (21 Dec 2026).
const forAdmin = new URLSearchParams(location.search).get("signin") === "admin";
const me = forAdmin ? null : await fetch("/api/me").then((r) => (r.ok ? r.json() : null)).catch(() => null);
if (setUser(me)) {
  route();
  let why = "";
  try { why = sessionStorage.getItem("vfc.why") || ""; sessionStorage.removeItem("vfc.why"); } catch (e) { /* storage blocked */ }
  if (why && !state.user) signinError(why);          // the admin's page was signed out by another computer
  checkLive();
}
