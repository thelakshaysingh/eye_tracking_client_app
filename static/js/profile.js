// A participant's profile: who they are, their acuity, the doctor's remarks,
// their reports and every test they've done, each drawn as a small trial strip.

import { $, api, esc, eyeWord, fillAvatar, fmtBytes, fmtDate, fmtWhen, fmtWhenInline, minutesBetween, setTop, stripHTML, toast, totalOf } from "./core.js";

let current = null;   // the participant on screen

export async function show(pid) {
  setTop({ back: { label: "Participants", href: "#/participants" } });
  const data = await api("GET", `/api/participants/${pid}`);
  if (!data) { location.replace("#/participants"); return; }
  const { participant: p, reports, tests } = data;
  current = p;

  fillAvatar($("pAvatar"), p);
  $("pName").textContent = p.name;
  $("pSub").textContent = `${p.id} · ${p.gender} · ${p.age} years · registered ${fmtDate(p.created_at)}`;
  $("pEdit").href = `#/p/${p.id}/edit`;
  $("pStart").href = `#/p/${p.id}/test`;
  $("pEditRemarks").href = `#/p/${p.id}/edit`;
  document.title = `${p.name} · VFC Analyser`;

  for (const [el, value] of [[$("vaR"), p.va_right], [$("vaL"), p.va_left]]) {
    el.textContent = value || "Not measured";
    el.className = value ? "num" : "dash";
  }

  $("pRemarks").textContent = p.remarks || "No remarks yet. Add them with Edit profile.";
  $("pRemarks").className = "remarks" + (p.remarks ? "" : " dash");
  $("pUpdated").textContent = p.updated_at ? `Last edited ${fmtWhenInline(p.updated_at)}` : `Written ${fmtWhenInline(p.created_at)}`;

  renderReports(reports);

  $("pTestCount").textContent = tests.length;
  $("pTests").innerHTML = tests.length ? tests.map((t) => testRow(t, tests)).join("")
    : `<div class="empty"><b>No tests yet</b>Start the first one once ${esc(p.name.split(" ")[0])} is seated with the headset on.<br><a class="btn" href="#/p/${esc(p.id)}/test">Start test</a></div>`;
}

function renderReports(reports) {
  const p = current;
  $("pReportCount").textContent = reports.length;
  $("pReports").hidden = !reports.length;
  $("pReports").innerHTML = reports.map((r) => `
      <li><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="M14 3H6a1 1 0 0 0-1 1v16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1V8z"/><path d="M14 3v5h5"/></svg>
        <a class="fname" href="/api/participants/${esc(p.id)}/reports/${encodeURIComponent(r.name)}" target="_blank" rel="noopener">${esc(r.name)}</a>
        <span class="meta num">${fmtBytes(r.bytes)}</span></li>`).join("");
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
  $("pDropNote").textContent = "Choose files, or drop them here. PDF, PNG or JPG, up to 15 MB each.";
  if (reports) renderReports(reports);
  const added = list.length - failed.length;
  if (failed.length) toast(`${added} added. ${failed.join("; ")}.`, { bad: true });
  else toast(added === 1 ? "Report added" : `${added} reports added`);
}

// A tile opens its session; a link inside it (or a key press on the tile) wins as usual.
$("pTests").addEventListener("click", (e) => {
  if (e.target.closest("a")) return;
  const row = e.target.closest(".test-row.clickable");
  if (row) location.hash = row.dataset.href;
});
$("pTests").addEventListener("keydown", (e) => {
  const row = e.target.closest?.(".test-row.clickable");
  if (row && e.target === row && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); location.hash = row.dataset.href; }
});

$("pFiles").addEventListener("change", () => { upload($("pFiles").files); $("pFiles").value = ""; });
const drop = $("pDrop");
for (const type of ["dragenter", "dragover"]) drop.addEventListener(type, (e) => { e.preventDefault(); drop.classList.add("over"); });
for (const type of ["dragleave", "drop"]) drop.addEventListener(type, () => drop.classList.remove("over"));
drop.addEventListener("drop", (e) => { e.preventDefault(); upload(e.dataTransfer.files); });

function testRow(t, all) {
  const results = t.results ? t.results.split(" ") : [];
  const c = t.completeness;                 // sessions with a plan (2 Dec 2026 on); see relay/uploads.py completeness()
  const ok = c ? c.recorded : results.filter((r) => r === "ok").length;
  const skipped = c ? c.skipped : results.filter((r) => r === "skipped").length;
  const total = c ? c.of : totalOf(t.eye, t.results);
  const main = t.outcome === "completed" ? "Completed" : t.outcome === "running" ? "Running" : "Cancelled";
  let pill = t.outcome === "completed" ? `<span class="pill pos">Completed</span>`
    : t.outcome === "running" ? `<span class="pill">Running</span>` : `<span class="pill warn">Cancelled</span>`;
  if (t.openOn) pill = `<span class="pill">Open on ${esc(t.openOn)}</span>`;
  else if (c && t.outcome !== "running") pill = c.complete ? `<span class="pill pos">Complete</span>` : `<span class="pill warn">${c.toFill.length} to fill</span>`;

  // what the row says under the pill: counts, links to linked sessions, and when it was filled in
  const parent = t.follows && all.find((x) => x.test_id === t.follows);
  const notes = [
    c ? `Main run ${main.toLowerCase()}` : "",
    parent ? `Follow-up of ${fmtWhen(parent.started_at)}` : t.follows ? "Follow-up session" : "",
    t.fills ? `Filled in ${t.fills === 1 ? "once" : `${t.fills} times`}, last ${fmtWhen(t.lastFilled)}` : "",
    t.followUps?.length ? `${t.followUps.length} follow-up session${t.followUps.length === 1 ? "" : "s"}` : "",
  ].filter(Boolean).join(" · ");
  const counts = `${ok} of ${total} recorded${skipped ? ` · ${skipped} skipped` : ""}${c?.missing ? ` · ${c.missing} not run` : ""}${c?.inFollowUp ? ` · ${c.inFollowUp} in follow-up` : ""}`;
  const canFill = c && c.toFill.length && !t.openOn && t.outcome !== "running";
  // 18 Dec 2026: the whole tile opens the session's page (its grid); the links are shortcuts into it
  const page = `#/p/${esc(t.participant_id)}/s/${encodeURIComponent(t.test_id)}`;
  const live = t.outcome === "running" || t.openOn;
  const links = [
    live && t.plan ? `<a class="link meta" href="${page}">Return to session</a>` : "",
    canFill ? `<a class="link meta" href="${page}?fill">Fill in missing tests</a>` : "",
    t.plan ? `<a class="link meta" href="${page}/record">Session record and log</a>` : "",
  ].filter(Boolean).join("");
  const plan = t.plan ? JSON.parse(t.plan) : null;
  const open = t.plan ? ` clickable" data-href="${page}" tabindex="0" role="link" aria-label="Open the session of ${esc(fmtWhen(t.started_at))}` : "";
  return `<div class="test-row${open}">
    <div><span class="when">${fmtWhen(t.started_at)}</span>
      <span class="meta" style="display:block">${eyeWord(t.eye)} · ${esc(t.headset)} · ${minutesBetween(t.started_at, t.ended_at)} min</span>${notes ? `<span class="meta" style="display:block">${esc(notes)}</span>` : ""}</div>
    <div style="text-align:right">${pill}<span class="meta num" style="display:block;margin-top:4px">${counts}</span><div class="test-links">${links}</div></div>
    <div class="strip-wrap">${stripHTML(t.eye, t.results, plan, t.states)}</div>
  </div>`;
}
