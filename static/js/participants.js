// The Participants list: search, filter, then click a row to open the profile.

import { $, acuityText, api, avatar, esc, fmtDate, pill, setTop } from "./core.js";

let people = [];
/** One row of the list as last loaded: the quick look in touches.js. */
export const personById = (id) => people.find((p) => p.id === id);
const filter = () => document.querySelector("#listFilter input:checked").value;      // all | fill | none
const FILTERS = { all: () => true, fill: (p) => p.to_fill, none: (p) => !p.tests };

export async function show(params) {
  $("listQ").value = params.get("q") || "";
  const want = params.get("filter");
  document.querySelector(`#listFilter input[value="${want in FILTERS ? want : "all"}"]`).checked = true;
  mark();
  const data = await api("GET", "/api/participants");
  if (!data) return;
  people = data.participants;
  $("listSub").textContent = people.length ? `${people.length} registered, newest first · the next one is saved as ${data.next_id}` : "Nobody is registered yet";
  render();
}
const mark = () => setTop({ nav: "participants" });

// 21 Dec 2026: no tests "–"; tests still skipped, not run or running now "Incomplete"; otherwise "Complete"
const status = (p) => (!p.tests ? `<span class="note" aria-label="No tests">–</span>` : p.to_fill || p.running ? pill("fill", "Incomplete") : pill("", "Complete"));

function render() {
  const q = $("listQ").value.trim().toLowerCase();
  const shown = people.filter(FILTERS[filter()]).filter((p) => !q || p.name.toLowerCase().includes(q) || p.id.toLowerCase().includes(q));
  $("listCount").textContent = people.length ? `${shown.length} of ${people.length}` : "";
  $("listRows").innerHTML = shown.map((p) => `
    <tr data-href="#/p/${esc(p.id)}">
      <th scope="row"><span class="name">${avatar(p, "sm")}<span><a href="#/p/${esc(p.id)}">${esc(p.name)}</a><span class="note small sub-line">${esc(p.id)} · ${esc(p.age)} · ${esc(p.gender)}</span></span></span></th>
      <td class="num wide-only">${esc(p.id)}</td><td class="num wide-only">${esc(p.age)}</td><td class="wide-only">${esc(p.gender)}</td>
      <td class="wide-only">${esc(acuityText(p))}</td><td class="num">${p.tests}</td><td>${status(p)}</td><td class="note num wide-only">${fmtDate(p.created_at)}</td>
    </tr>`).join("");

  const empty = !shown.length;
  $("listEmpty").hidden = !empty;
  $("listRows").closest("table").hidden = empty;
  $("listEmpty").innerHTML = !people.length ? `<b>No participants yet</b><span>Create the first one and it appears here.</span><a class="btn" href="#/new">New participant</a>`
    : q ? `<b>Nobody matches “${esc(q)}”</b><span>Try part of the name, or the ID such as P003.</span>`
    : filter() === "fill" ? `<b>Nobody is incomplete</b><span>Every finished session is complete.</span>` : `<b>Everyone has been tested</b>`;
}

// Typing and filtering apply straight away and stay in the address, so Back returns to them.
function changed() {
  const params = new URLSearchParams(), q = $("listQ").value.trim();
  if (q) params.set("q", q);
  if (filter() !== "all") params.set("filter", filter());
  history.replaceState(null, "", `#/participants${params.size ? `?${params}` : ""}`);
  mark();
  render();
}
$("listQ").addEventListener("input", changed);
$("listFilter").addEventListener("change", changed);

// The whole row opens the profile; the name is a real link, so Cmd-click opens a new tab.
$("listRows").addEventListener("click", (e) => {
  if (e.target.closest("a")) return;
  const row = e.target.closest("tr[data-href]");
  if (row) location.hash = row.dataset.href;
});
