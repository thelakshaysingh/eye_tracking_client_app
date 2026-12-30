// The command menu (30 Dec 2026): Cmd/Ctrl+K, Search in the sidebar, or the round search button on phones.
// It finds participants, sessions and actions. Arrow keys move, Enter opens.

import { $, api, avatar, esc, eyeWord, fmtWhen, sessionHref, state } from "./core.js";

const menu = $("menu");
let people = [], sessions = [], rows = [], pick = 0;

const icon = (name) => `<svg height="20" aria-hidden="true"><use href="#i-${name}"/></svg>`;
const go = (hash) => () => { location.hash = hash; };      // main.js still asks before an unsaved form is left

function results(q) {
  const has = (...words) => words.join(" ").toLowerCase().includes(q), dark = document.documentElement.dataset.theme === "dark";
  const actions = [["plus", "New participant", "", go("#/new")], ["headset", "Pair a headset", "", go("#/headsets")],
    [dark ? "sun" : "moon", dark ? "Switch to light mode" : "Switch to dark mode", "", () => $("themeBtn").click()],
    ["home", "Dashboard", "Page", go("#/")], ["person", "Participants", "Page", go("#/participants")],
    ["pulse", "Sessions", "Page", go("#/sessions")], ["key", "Change password", "Page", go("#/password")]];
  return [
    ["People", people.filter((p) => has(p.name, p.id)).slice(0, q ? 5 : 3).map((p) => ({ mark: avatar(p), name: p.name, note: p.id, run: go(`#/p/${p.id}`) }))],
    ["Sessions", sessions.filter((s) => s.has_plan && has(s.name, s.participant_id, "session")).slice(0, q ? 4 : 2).map((s) => ({ mark: icon("pulse"),
      name: `${s.name}, ${eyeWord(s.eye).toLowerCase()}`, note: s.open ? "Running" : fmtWhen(s.started_at), run: go(sessionHref(s.participant_id, s.test_id)) }))],
    ["Actions", actions.filter(([, name]) => has(name)).map(([i, name, note, run]) => ({ mark: icon(i), name, note, run }))],
  ].filter(([, list]) => list.length);
}

function draw() {
  const typed = $("menuQ").value.trim(), found = results(typed.toLowerCase());
  rows = found.flatMap(([, list]) => list);
  pick = Math.min(pick, Math.max(0, rows.length - 1));
  let n = 0;
  $("menuList").innerHTML = found.map(([group, list]) => `<h3>${group}</h3>${list.map((r) => `<button class="menu-row" type="button" role="option" id="menu${n}" tabindex="-1" data-n="${n}" aria-selected="${n++ === pick}">${r.mark}<span>${esc(r.name)}</span><span class="note">${esc(r.note)}</span></button>`).join("")}`).join("")
    || `<p class="note" style="padding: 18px 14px">Nothing matches “${esc(typed)}”.</p>`;
  mark(pick);
}
function mark(n) {
  $(`menu${pick}`)?.setAttribute("aria-selected", "false");
  pick = n;
  const row = $(`menu${n}`);
  row?.setAttribute("aria-selected", "true");
  row ? $("menuQ").setAttribute("aria-activedescendant", row.id) : $("menuQ").removeAttribute("aria-activedescendant");
}
const move = (by) => { if (rows.length) { mark((pick + by + rows.length) % rows.length); $(`menu${pick}`).scrollIntoView({ block: "nearest" }); } };

async function open() {
  if (!state.user || state.mustChange || document.querySelector("dialog[open]")) return;
  $("menuQ").value = "";
  pick = 0;
  menu.showModal();
  $("menuQ").focus();
  draw();
  const [p, s] = await Promise.all([api("GET", "/api/participants"), api("GET", "/api/sessions")]);
  if (!menu.open || !p || !s) return;
  people = p.participants;
  sessions = s.sessions;
  draw();
}
// nothing is kept once it closes: the next person to sign in here must not see these names
menu.addEventListener("close", () => { people = []; sessions = []; rows = []; $("menuList").innerHTML = ""; });

function run(n) {
  const row = rows[n];
  if (!row) return;
  menu.close();
  row.run();
}

if (!/Mac|iPhone|iPad/.test(navigator.platform)) $("menuKey").textContent = "Ctrl K";
for (const id of ["menuBtn", "mSearch"]) $(id).addEventListener("click", open);
document.addEventListener("keydown", (e) => {
  if (!(e.metaKey || e.ctrlKey) || e.key.toLowerCase() !== "k" || !state.user) return;
  e.preventDefault();
  menu.open ? menu.close() : open();
});
$("menuQ").addEventListener("input", () => { pick = 0; draw(); });
$("menuQ").addEventListener("keydown", (e) => {
  if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); move(e.key === "ArrowDown" ? 1 : -1); }
  if (e.key === "Enter" && !e.isComposing) { e.preventDefault(); run(pick); }
});
$("menuList").addEventListener("pointermove", (e) => { const r = e.target.closest(".menu-row"); if (r && +r.dataset.n !== pick) mark(+r.dataset.n); });
menu.addEventListener("click", (e) => {
  if (e.target === menu) return menu.close();              // outside the box
  const r = e.target.closest(".menu-row");
  if (r) run(+r.dataset.n);
});
