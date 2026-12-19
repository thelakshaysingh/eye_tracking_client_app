// A participant's profile: who they are, their acuity, the doctor's remarks,
// their reports and every test they've done, each drawn as a small trial strip.

import { $, api, esc, eyeWord, fillAvatar, fmtBytes, fmtDate, fmtWhen, fmtWhenInline, legend, minutesBetween, pill, sessionHref, setTop, stripHTML, toast, totalOf } from "./core.js";

let current = null;   // the participant on screen

export async function show(pid) {
  const data = await api("GET", `/api/participants/${pid}`);
  if (!data) { location.replace("#/participants"); return; }
  const { participant: p, reports, tests } = data;
  current = p;
  setTop({ nav: "participants", back: { label: "Participants", href: "#/participants" }, here: p.name });

  fillAvatar($("pAvatar"), p);
  $("pName").textContent = p.name;
  $("pSub").textContent = `${p.id} · ${p.gender} · ${p.age} years · registered ${fmtDate(p.created_at)}`;
  $("pEdit").href = `#/p/${p.id}/edit`;
  $("pStart").href = `#/p/${p.id}/test`;
  $("pEditRemarks").href = `#/p/${p.id}/edit`;
  document.title = `${p.name} · VFC Analyser`;

  for (const [el, value] of [[$("vaR"), p.va_right], [$("vaL"), p.va_left]]) {
    el.textContent = value || "Not measured";
    el.className = value ? "big md num" : "big unset";
  }

  $("pRemarks").textContent = p.remarks || "No remarks yet. Add them with Edit profile.";
  $("pRemarks").className = "remarks" + (p.remarks ? "" : " note");
  $("pUpdated").hidden = !p.remarks && !p.updated_at;
  $("pUpdated").textContent = p.updated_at ? `Last edited ${fmtWhenInline(p.updated_at)}` : `Written ${fmtWhenInline(p.created_at)}`;

  renderReports(reports);

  $("pTestCount").textContent = tests.length ? `${tests.length} session${tests.length === 1 ? "" : "s"}, newest first` : "";
  $("pLegend").innerHTML = tests.length ? legend(new Set(["ok", "fu", "skip", "todo", "none"])) : "";
  $("pTests").innerHTML = tests.length ? tests.map((t) => testTile(t, tests)).join("")
    : `<div class="empty"><b>No tests yet</b><span>Start the first one once ${esc(p.name.split(" ")[0])} is seated with the headset on.</span><a class="btn" href="#/p/${esc(p.id)}/test">Start test</a></div>`;
}

function renderReports(reports) {
  const p = current;
  $("pReports").hidden = !reports.length;
  $("pReports").innerHTML = reports.map((r) => `
      <li><a class="who" href="/api/participants/${esc(p.id)}/reports/${encodeURIComponent(r.name)}" target="_blank" rel="noopener">${esc(r.name)}</a>
        <span class="note num">${fmtBytes(r.bytes)}</span></li>`).join("");
}

// ---------------- adding reports straight from the profile ----------------
async function upload(files) {
  const p = current, list = [...files];
  if (!p || !list.length) return;
  let reports = null, failed = [];
  for (const [i, file] of list.entries()) {
    $("pDropNote").textContent = `Uploading ${i + 1} of ${list.length}…`;
    const res = await api("PUT", `/api/participants/${p.id}/reports/${encodeURIComponent(file.name)}`, file, { raw: true });
    if (!res || res.error) failed.push(res?.error || file.name);
    if (res?.reports) reports = res.reports;
  }
  $("pDropNote").innerHTML = "Drop PDF, PNG or JPG here (up to 15 MB each), or <u>choose files</u>";
  if (reports) renderReports(reports);
  const added = list.length - failed.length;
  if (failed.length) toast(`${added} added. ${failed.join("; ")}.`, { bad: true });
  else toast(added === 1 ? "Report added" : `${added} reports added`);
}

// A click anywhere on a tile opens its session; the date is the real link (for the keyboard and Cmd-click).
$("pTests").addEventListener("click", (e) => {
  if (e.target.closest("a, button")) return;
  const tile = e.target.closest("[data-href]");
  if (tile) location.hash = tile.dataset.href;
});

$("pFiles").addEventListener("change", () => { upload($("pFiles").files); $("pFiles").value = ""; });
const drop = $("pDrop");
for (const type of ["dragenter", "dragover"]) drop.addEventListener(type, (e) => { e.preventDefault(); drop.classList.add("over"); });
for (const type of ["dragleave", "drop"]) drop.addEventListener(type, () => drop.classList.remove("over"));
drop.addEventListener("drop", (e) => { e.preventDefault(); upload(e.dataTransfer.files); });

function testTile(t, all) {
  const results = t.results ? t.results.split(" ") : [];
  const c = t.completeness;                 // sessions with a plan (2 Dec 2026 on); see relay/uploads.py completeness()
  const ok = c ? c.recorded : results.filter((r) => r === "ok").length;
  const skipped = c ? c.skipped : results.filter((r) => r === "skipped").length;
  const total = c ? c.of : totalOf(t.eye, t.results);
  const main = t.outcome === "completed" ? "Completed" : t.outcome === "running" ? "Running" : "Cancelled";
  const label = t.openOn ? pill("live", `Open on ${t.openOn}`) : t.outcome === "running" ? pill("live", "Running")
    : c ? (c.complete ? pill("", "Complete") : pill("fill", `${c.toFill.length} to fill`)) : pill("", main);

  // what the row says under the pill: counts, links to linked sessions, and when it was filled in
  const parent = t.follows && all.find((x) => x.test_id === t.follows);
  const notes = [
    c ? `Main run ${main.toLowerCase()}` : "From before 2 Dec 2026, so it can't be opened",
    parent ? `Follow-up of ${fmtWhenInline(parent.started_at)}` : t.follows ? "Follow-up session" : "",
    t.fills ? `Filled in ${t.fills === 1 ? "once" : `${t.fills} times`}, last ${fmtWhenInline(t.lastFilled)}` : "",
    t.followUps?.length ? `${t.followUps.length} follow-up session${t.followUps.length === 1 ? "" : "s"}` : "",
  ].filter(Boolean).join(" · ");
  const counts = `${ok} of ${total} recorded${skipped ? ` · ${skipped} skipped` : ""}${c?.missing ? ` · ${c.missing} not run` : ""}${c?.inFollowUp ? ` · ${c.inFollowUp} in follow-up` : ""}`;
  const canFill = c && c.toFill.length && !t.openOn && t.outcome !== "running";
  // 18 Dec 2026: the whole tile opens the session's page (its grid); the links are shortcuts into it
  const page = sessionHref(t.participant_id, t.test_id);
  const live = t.outcome === "running" || t.openOn;
  const links = [
    live && t.plan ? `<a href="${page}">Return to session</a>` : "",
    canFill ? `<a href="${page}?fill">Fill in missing tests</a>` : "",
    t.plan ? `<a href="${page}/record">Session record and log</a>` : "",
    !t.plan && !t.openOn ? `<button class="link-btn" type="button" data-download="${esc(t.test_id)}">Download session</button>` : "",
  ].filter(Boolean).join("");
  const when = esc(fmtWhen(t.started_at)), title = "font-size: 17px; font-weight: 600; text-decoration: none";
  return `<article class="card tight flat${t.plan ? ` tile-link" data-href="${page}` : ""}">
    <div class="card-head" style="align-items: center"><div style="flex: 1 1 240px; display: flex; flex-direction: column; gap: 3px">
      ${t.plan ? `<a href="${page}" style="${title}">${when}</a>` : `<span style="${title}">${when}</span>`}
      <span class="note small">${eyeWord(t.eye)} · ${esc(t.headset)}${t.ended_at ? ` · ${minutesBetween(t.started_at, t.ended_at)} min` : ""}</span></div>${label}</div>
    ${notes ? `<p class="plain" style="font-size: 14px">${esc(notes)}</p>` : ""}
    <div class="grid strip">${stripHTML(t.eye, t.results, t.plan ? JSON.parse(t.plan) : null, t.states)}</div>
    <div class="toolbar note small"><span class="num">${counts}</span><span class="end links">${links}</span></div></article>`;
}
