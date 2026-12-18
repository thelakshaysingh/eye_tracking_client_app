// Home: the greeting with today's one fact, the two choices, today's counts,
// the newest participants and the headsets.

import { $, api, avatar, daysAgo, esc, fmtTime, fmtToday, fmtWhen, fmtWhenInline, headsetWords, setTop, startPolling, state } from "./core.js";

let people = [];
let headsets = [];

export async function show() {
  setTop();
  $("greeting").textContent = `${greetingWord()}, ${state.user}`;
  $("homeQ").value = "";
  $("homeMatches").hidden = true;
  const [pd, hd] = await Promise.all([api("GET", "/api/participants"), api("GET", "/api/headsets")]);
  if (!pd || !hd) return;
  people = pd.participants;
  headsets = hd.headsets;
  render(pd);
  startPolling(refreshHeadsets, 5000);
}

function greetingWord() {
  const h = new Date().getHours();
  return h < 12 ? "Good morning" : h < 17 ? "Good afternoon" : "Good evening";
}

async function refreshHeadsets() {
  const hd = await api("GET", "/api/headsets");
  if (hd) { headsets = hd.headsets; renderHeadsets(); renderToday(lastSummary); }
}

let lastSummary = null;
function render(pd) {
  lastSummary = pd;
  renderToday(pd);
  $("nextIdLine").textContent = `The next one is saved as ${pd.next_id}.`;
  $("existingLine").textContent = people.length
    ? `Find one of ${people.length} participants by name or ID.`
    : "Nobody is registered yet. Create the first participant.";

  const week = people.filter((p) => daysAgo(p.created_at) < 7).length;
  const online = headsets.filter((h) => h.online).length;
  const newest = people[0];
  const tiles = [
    ["Participants", people.length, newest ? `Newest: ${newest.id}, ${fmtWhenInline(newest.created_at, false)}` : "None yet"],
    ["Added this week", week, "In the last 7 days"],
    ["Tests today", pd.tests_today, "Completed or cancelled"],
    ["Headsets online", `${online}<small> of ${headsets.length}</small>`, online ? "Ready when you are" : "Wake a headset to test"],
  ];
  $("kpis").innerHTML = tiles.map(([label, value, caption]) =>
    `<article class="panel tile s3"><span class="label">${label}</span><span class="value">${value}</span><span class="meta">${esc(caption)}</span></article>`).join("");

  const recent = people.slice(0, 4);
  $("recentCount").textContent = people.length;
  $("recent").innerHTML = recent.length ? recent.map((p) => `
      <a class="rowcard" href="#/p/${esc(p.id)}">
        ${avatar(p)}
        <span class="grow"><span class="name">${esc(p.name)}</span><span class="meta">${esc(p.id)} · ${esc(p.age)} years · ${esc(p.gender)}</span></span>
        <span class="end meta num">${fmtWhen(p.created_at, false)}<span class="t">, ${fmtTime(p.created_at)}</span></span>
      </a>`).join("")
    : `<div class="empty"><b>No participants yet</b>Register the first one to see them here.<br><a class="btn" href="#/new">Create participant</a></div>`;
  renderHeadsets();
}

/** The grey line under the greeting: today's date and the one thing worth knowing now. */
function renderToday(pd) {
  if (!pd) return;
  const busy = headsets.find((h) => h.online && ["running", "paused"].includes(h.status));
  const person = busy && people.find((p) => p.id === busy.participant);
  let fact;
  if (busy) fact = `${busy.name} is ${busy.status === "paused" ? "paused on" : "testing"} ${person ? person.name : busy.participant}, trial ${busy.trial} of ${busy.total}`;
  else if (!headsets.some((h) => h.online)) fact = "No headset is online";
  else fact = "No test running";
  const tests = pd.tests_today === 1 ? "1 test today" : `${pd.tests_today} tests today`;
  $("todayLine").textContent = `${fmtToday()} · ${tests} · ${fact}`;
}

function renderHeadsets() {
  $("homeHeadsets").innerHTML = headsets.length ? headsets.map((h) => {
    const testing = h.online && ["running", "paused"].includes(h.status);
    const open = h.testId && h.participant && h.status !== "login";    // any open session, even offline (18 Dec 2026)
    const link = open ? ` <a class="link" href="#/p/${esc(h.participant)}/s/${encodeURIComponent(h.testId)}">Open</a>` : "";
    return `<div class="rowcard"><span class="dot${testing ? " busy" : h.online ? " on" : ""}"></span>
      <span class="grow"><span class="name">${esc(h.name)}</span><span class="meta">${esc(headsetWords(h))}</span></span>${link ? `<span class="end">${link}</span>` : ""}</div>`;
  }).join("") : `<div class="empty"><b>No headsets paired</b><a class="link" href="#/headsets">Pair one</a></div>`;
}

// ---------------- the search in "Continue with existing" ----------------
function matches(q) {
  q = q.trim().toLowerCase();
  if (!q) return [];
  return people.filter((p) => p.name.toLowerCase().includes(q) || p.id.toLowerCase().includes(q)).slice(0, 5);
}

$("homeQ").addEventListener("input", () => {
  const q = $("homeQ").value, found = matches(q);
  $("homeMatches").hidden = !q.trim();
  $("homeMatches").innerHTML = found.length
    ? found.map((p) => `<a href="#/p/${esc(p.id)}">${avatar(p)}<span>${esc(p.name)}</span><span class="meta">${esc(p.id)}</span></a>`).join("")
    : `<p class="meta" style="padding:8px 10px">Nobody matches “${esc(q.trim())}”. Press Enter to search the full list.</p>`;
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
});
document.addEventListener("click", (e) => { if (!$("homeSearch").contains(e.target)) $("homeMatches").hidden = true; });
