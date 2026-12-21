// The Sessions page: every session of this doctor's participants, newest first (21 Dec 2026).
// sessionRow() also draws the Recent sessions card on the dashboard.

import { $, api, avatar, esc, eyeWord, fmtWhen, pill, sessionHref, setTop } from "./core.js";

let sessions = [];

/** Running, Complete, Incomplete (tests skipped or not run), Follow-up, or for sessions from before 2 Dec 2026 how they ended. */
export function sessionPill(s) {
  if (s.open) return pill("live", "Running");
  if (!s.has_plan) return s.outcome === "completed" ? pill("", "Completed") : pill("none", "Cancelled");
  if (s.follows) return pill("", "Follow-up");
  return s.to_fill ? pill("fill", "Incomplete") : pill("", "Complete");
}

/** One line of a session list: who, when, which eye and headset, and its status. Opens the session's page. */
export function sessionRow(s) {
  const href = s.has_plan ? sessionHref(s.participant_id, s.test_id) : `#/p/${encodeURIComponent(s.participant_id)}`;
  return `<li class="tile-link" data-href="${href}">${avatar({ id: s.participant_id, name: s.name })}<span class="who"><a href="${href}">${esc(s.name)}</a>
      <span class="note small">${esc(s.participant_id)} · ${esc(fmtWhen(s.started_at))} · ${esc(eyeWord(s.eye))}</span></span>${sessionPill(s)}</li>`;
}

export async function show() {
  setTop({ nav: "sessions" });
  $("sessionsQ").value = "";
  const data = await api("GET", "/api/sessions");
  if (!data) return;
  sessions = data.sessions;
  $("sessionsSub").textContent = sessions.length ? `${sessions.length} session${sessions.length === 1 ? "" : "s"} of all your participants, newest first` : "No sessions yet";
  render();
}

function render() {
  const q = $("sessionsQ").value.trim().toLowerCase();
  const shown = sessions.filter((s) => !q || s.name.toLowerCase().includes(q) || s.participant_id.toLowerCase().includes(q));
  $("sessionsCount").textContent = sessions.length ? `${shown.length} of ${sessions.length}` : "";
  $("sessionRows").innerHTML = shown.map(sessionRow).join("");
  $("sessionRows").hidden = !shown.length;
  $("sessionsEmpty").hidden = !!shown.length;
  $("sessionsEmpty").innerHTML = !sessions.length ? `<b>No sessions yet</b><span>Open a participant and start a test to see it here.</span><a class="btn" href="#/participants">Participants</a>`
    : `<b>Nobody matches “${esc(q)}”</b><span>Try part of the name, or the ID such as P003.</span>`;
}

$("sessionsQ").addEventListener("input", render);

// A click anywhere on a line opens it; the name is the real link (for the keyboard and Cmd-click).
export function openOnClick(list) {
  list.addEventListener("click", (e) => {
    if (e.target.closest("a, button")) return;
    const row = e.target.closest("[data-href]");
    if (row) location.hash = row.dataset.href;
  });
}
openOnClick($("sessionRows"));
