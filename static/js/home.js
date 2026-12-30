// The dashboard: the greeting with today's one fact, the participant search, the open sessions,
// the newest participants, the headsets and the sessions of the last 14 days (overview.js).

import { $, api, avatar, esc, fmtToday, fmtWhen, hasSession, headsetWords, sessionHref, setHTML, setTop, startPolling, state } from "./core.js";
import { drawDays, drawLive } from "./overview.js";

let people = [];
let headsets = [];
let summary = null;          // the last GET /api/participants
let owner = "";              // whose data is on the page
let openNow = "";            // the open sessions; when they change, the last 14 days are loaded again

export async function show() {
  setTop({ nav: "home" });
  $("greeting").textContent = `${greetingWord()}, ${state.name}`;
  $("homeQ").value = "";
  $("homeMatches").hidden = true;
  if (owner !== state.user) {                        // another doctor signed in here: never show the earlier one's people
    owner = state.user;
    people = [];
    $("recent").innerHTML = "";
    setHTML($("homeHeadsets"), "");
    $("todayLine").textContent = "\u00a0";
    drawLive([], []);
    drawDays([]);
  }
  loadDays();
  const [pd, hd] = await Promise.all([api("GET", "/api/participants"), api("GET", "/api/headsets")]);
  if (!pd || !hd) return;
  people = pd.participants;
  headsets = hd.headsets;
  summary = pd;
  renderRecent();
  openNow = openKey();
  render();
  startPolling(refreshHeadsets, 5000);
}

function greetingWord() {
  const h = new Date().getHours();
  return h < 12 ? "Good morning" : h < 17 ? "Good afternoon" : "Good evening";
}

async function refreshHeadsets() {
  const hd = await api("GET", "/api/headsets");
  if (!hd) return;
  headsets = hd.headsets;
  render();
  if (openKey() !== openNow) { openNow = openKey(); loadDays(); }
}

const openKey = () => headsets.filter(hasSession).map((h) => h.testId).sort().join(" ");
async function loadDays() {
  const asked = state.user, data = await api("GET", "/api/sessions");
  if (data && state.user === asked) drawDays(data.sessions);
}

/** Everything that depends on the headsets: the grey line, the numbers and the headset list. */
function render() {
  const online = headsets.filter((h) => h.online).length;
  const today = summary.tests_today;
  drawLive(headsets, people);

  const busy = headsets.find((h) => h.online && ["running", "paused"].includes(h.status));
  const person = busy && people.find((p) => p.id === busy.participant);
  const fact = busy ? `${busy.name} is ${busy.status === "paused" ? "paused on" : "testing"} ${person ? person.name : busy.participant}, trial ${busy.trial} of ${busy.total}`
    : headsets.some((h) => h.status === "inUse") ? "No test of yours is running" : online ? "No test running" : "No headset is online";
  $("todayLine").textContent = `${fmtToday()} · ${today === 1 ? "1 test" : `${today} tests`} today · ${fact}`;

  setHTML($("homeHeadsets"), headsets.map((h) => {
    const dot = !h.online ? "off" : hasSession(h) || h.status === "inUse" ? "ring" : "idle";
    const battery = h.online && h.battery != null ? ` · ${Math.round(h.battery * 100)}%${h.battery < 0.3 ? ", charge soon" : ""}` : "";
    return `<li><span class="dot ${dot}" aria-hidden="true"></span><span class="who"><strong>${esc(h.name)}</strong><span class="note small">${esc(headsetWords(h) + battery)}</span></span>
      ${hasSession(h) ? `<a class="btn soft sm" href="${sessionHref(h.participant, h.testId)}" aria-label="Open the session of ${esc(h.participant)}">Open</a>` : ""}</li>`;
  }).join("") || `<li class="empty" style="display: flex"><b>No headsets paired</b><span>Open the app on the Quest and type the code it shows.</span><a class="btn sm" href="#/headsets">Pair a headset</a></li>`);
}

function renderRecent() {
  $("recent").innerHTML = people.slice(0, 4).map((p) => `<li>${avatar(p)}<span class="who"><a href="#/p/${esc(p.id)}">${esc(p.name)}</a>
      <span class="note small">${esc(p.id)} · ${esc(p.gender)} · ${esc(p.age)} years</span></span><span class="note small num">${esc(fmtWhen(p.created_at, false))}</span></li>`).join("")
    || `<li class="empty" style="display: flex"><b>No participants yet</b><span>Register the first one to see them here.</span><a class="btn sm" href="#/new">New participant</a></li>`;
}

// ---------------- the participant search ----------------
function matches(q) {
  q = q.trim().toLowerCase();
  if (!q) return [];
  return people.filter((p) => p.name.toLowerCase().includes(q) || p.id.toLowerCase().includes(q)).slice(0, 5);
}

$("homeQ").addEventListener("input", () => {
  const q = $("homeQ").value, found = matches(q);
  $("homeMatches").hidden = !q.trim();
  $("homeMatches").innerHTML = found.length
    ? found.map((p) => `<a href="#/p/${esc(p.id)}">${avatar(p)}<span>${esc(p.name)}</span><span class="note">${esc(p.id)}</span></a>`).join("")
    : `<p class="note">Nobody matches “${esc(q.trim())}”.</p>`;
});

$("homeSearch").addEventListener("submit", (e) => {
  e.preventDefault();
  const q = $("homeQ").value.trim(), found = matches(q);
  location.hash = found.length === 1 ? `#/p/${found[0].id}` : `#/participants${q ? `?q=${encodeURIComponent(q)}` : ""}`;
});

$("homeQ").addEventListener("keydown", (e) => {
  if (e.key === "Escape") { $("homeQ").value = ""; $("homeMatches").hidden = true; }
  if (e.key === "ArrowDown") { e.preventDefault(); $("homeMatches").querySelector("a")?.focus(); }
});
$("homeMatches").addEventListener("keydown", (e) => {
  const links = [...$("homeMatches").querySelectorAll("a")], i = links.indexOf(document.activeElement);
  if (e.key === "ArrowDown") { e.preventDefault(); links[Math.min(i + 1, links.length - 1)]?.focus(); }
  if (e.key === "ArrowUp") { e.preventDefault(); (i <= 0 ? $("homeQ") : links[i - 1]).focus(); }
  if (e.key === "Escape") { $("homeMatches").hidden = true; $("homeQ").focus(); }
});
document.addEventListener("click", (e) => { if (!$("homeSearch").contains(e.target)) $("homeMatches").hidden = true; });
