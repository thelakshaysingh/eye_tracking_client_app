// The Participants list: search, then click a row to open the profile.

import { $, acuityText, api, avatar, esc, fmtDate, setTop } from "./core.js";

let people = [];

export async function show(params) {
  setTop({ back: { label: "Home", href: "#/" } });
  $("listQ").value = params.get("q") || "";
  const data = await api("GET", "/api/participants");
  if (!data) return;
  people = data.participants;
  $("listSub").textContent = people.length === 1 ? "1 registered · newest first" : `${people.length} registered · newest first`;
  render();
}

function render() {
  const q = $("listQ").value.trim().toLowerCase();
  const shown = q ? people.filter((p) => p.name.toLowerCase().includes(q) || p.id.toLowerCase().includes(q)) : people;
  $("listCount").textContent = q ? `${shown.length} of ${people.length}` : "";
  $("listRows").innerHTML = shown.map((p) => `
    <tr data-href="#/p/${esc(p.id)}">
      <td class="c-person"><span class="person">${avatar(p)}<span style="min-width:0"><a href="#/p/${esc(p.id)}">${esc(p.name)}</a>
        <span class="sub-line">${esc(p.id)} · ${esc(p.age)} · ${esc(p.gender)} · ${esc(acuityText(p))}</span></span></span></td>
      <td class="c-id id">${esc(p.id)}</td>
      <td class="c-age num">${esc(p.age)}</td>
      <td class="c-gender">${esc(p.gender)}</td>
      <td class="c-va ${p.va_right || p.va_left ? "" : "dash"}">${esc(acuityText(p))}</td>
      <td class="c-tests num">${p.tests}</td>
      <td class="c-created num">${fmtDate(p.created_at)}</td>
      <td class="c-open"><a class="link" href="#/p/${esc(p.id)}" aria-label="View ${esc(p.name)}">View</a></td>
    </tr>`).join("");

  const empty = !shown.length;
  $("listEmpty").hidden = !empty;
  $("listRows").closest("table").hidden = empty;
  $("listEmpty").innerHTML = people.length
    ? `<b>Nobody matches “${esc(q)}”</b>Try part of the name, or the ID such as P003.`
    : `<b>No participants yet</b>Create the first one and it appears here.<br><a class="btn" href="#/new">Create participant</a>`;
}

// Typing filters straight away and keeps the search in the address, so Back returns to it.
$("listQ").addEventListener("input", () => {
  const q = $("listQ").value.trim();
  history.replaceState(null, "", `#/participants${q ? `?q=${encodeURIComponent(q)}` : ""}`);
  render();
});

// The whole row opens the profile; the name and "View" are real links, so Cmd-click opens a new tab.
$("listRows").addEventListener("click", (e) => {
  if (e.target.closest("a")) return;
  const row = e.target.closest("tr[data-href]");
  if (row) location.hash = row.dataset.href;
});
