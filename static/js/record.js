// One session's record and log, readable (18 Dec 2026). Address: #/p/<ID>/s/<testId>/record.
// Everything comes from GET /api/tests/<testId>/session (relay/uploads.py session_record), the same data as the
// session.json in the session folder: how complete it is, its sittings, every test with its attempts and files,
// linked sessions, and the log. The raw JSON is one click away (Download session.json).

import { $, api, esc, eyeWord, fillAvatar, fmtTime, fmtWhen, minutesBetween, setTop, stripHTML } from "./core.js";

const kindWord = (k) => ({ smooth: "Smooth", saccadic: "Saccadic" })[k] || k || "";
const testName = (t) => `${t.eye === "left" ? "Left" : "Right"} ${t.test}`;
const outcomeWord = { ok: "recorded", skipped: "skipped", repeated: "repeated", restarted: "restarted" };
const clock = (iso) => (iso ? new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "");
const endedWord = (how) => ({ ended: "the headset went back to login", interrupted: "interrupted (server restart, refused or unpaired)" })[how] || how;

export async function show(pid, testId) {
  const page = `#/p/${pid}/s/${encodeURIComponent(testId)}`;
  setTop({ back: { label: "Session", href: page } });
  const [pd, rec] = await Promise.all([api("GET", `/api/participants/${pid}`), api("GET", `/api/tests/${encodeURIComponent(testId)}/session`)]);
  if (!pd || !rec || rec.participant !== pid) { location.replace(`#/p/${pid}`); return; }
  const p = pd.participant;
  document.title = `Session record · ${p.name} · VFC Analyser`;

  fillAvatar($("rAvatar"), p);
  $("rName").textContent = `Session of ${fmtWhen(rec.started)}`;
  const main = { completed: "Main run completed", cancelled: "Main run cancelled", running: "Main run in progress" }[rec.outcome] || "";
  $("rSub").textContent = [`${p.id} ${p.name}`, eyeWord(rec.eye), rec.trialSet ? `set ${rec.trialSet}` : "", main].filter(Boolean).join(" · ");
  $("rGrid").href = page;
  $("rJson").href = `/api/tests/${encodeURIComponent(testId)}/session`;
  $("rJson").download = `session-${testId}.json`;

  renderSummary(rec, pd.tests);
  renderSittings(rec);
  renderTests(rec, testId);
  renderLog(rec);
}

function renderSummary(rec, tests) {
  const c = rec.completeness;
  const counters = [["Recorded", `${c.recorded}<small> of ${c.of}</small>`], ["Skipped", c.skipped], ["Not run", c.missing], ["In a follow-up", c.inFollowUp]];
  $("rCounts").innerHTML = counters.map(([k, v]) => `<div><dt>${k}</dt><dd>${v}</dd></div>`).join("");
  const plan = rec.tests.map(({ trial, eye, test, kind }) => ({ trial, eye, test, kind }));
  $("rStrip").innerHTML = stripHTML(rec.eye, null, plan, rec.tests.map((t) => t.state));
  $("rState").innerHTML = c.complete ? `<span class="pill pos">Complete</span>` : `<span class="pill warn">${c.toFill.length} to fill</span>`;

  const pid = rec.participant, when = (id) => fmtWhen(tests.find((t) => t.test_id === id)?.started_at);
  const links = [];
  if (rec.follows) links.push(`Follow-up of the <a class="link" href="#/p/${esc(pid)}/s/${encodeURIComponent(rec.follows)}/record">session of ${esc(when(rec.follows))}</a>.`);
  for (const f of rec.followUps) {
    links.push(`<a class="link" href="#/p/${esc(pid)}/s/${encodeURIComponent(f.testId)}/record">Follow-up session of ${esc(fmtWhen(f.started))}</a>: `
      + `${f.recorded.length ? `recorded ${esc(f.recorded.join(", "))}` : "nothing recorded"} (asked for ${esc(f.tests.join(", "))}).`);
  }
  $("rLinks").hidden = !links.length;
  $("rLinks").innerHTML = links.map((l) => `<p>${l}</p>`).join("");
}

function renderSittings(rec) {
  $("rSittingCount").textContent = rec.segments.length;
  $("rSittings").innerHTML = rec.segments.map((s) => {
    const title = s.kind === "fill" ? `Fill-in ${s.segment - 1}` : "Main run";
    const time = s.openedAt ? `${fmtWhen(s.openedAt)}${s.closedAt ? ` to ${fmtTime(s.closedAt)} · ${minutesBetween(s.openedAt, s.closedAt)} min` : " · open now"}` : "";
    const facts = [
      s.headset ? `${esc(s.headset)}${s.appVersion ? ` (app ${esc(s.appVersion)})` : ""}` : "",
      s.openedBy ? `Opened by ${esc(s.openedBy)}` : "",
      s.reason ? `Reason: ${esc(s.reason)}` : "",
      s.requested?.length ? `Tests asked for: ${esc(s.requested.map((n) => testName(rec.tests.find((t) => t.trial === n) || { eye: "?", test: n })).join(", "))}` : "",
      s.closedHow ? `Ended: ${esc(endedWord(s.closedHow))}` : "",
    ].filter(Boolean);
    return `<div class="sitting seg-${s.segment % 4}"><b>${title}</b><span class="meta">${esc(time)}</span>${facts.map((f) => `<span class="meta">${f}</span>`).join("")}</div>`;
  }).join("");
}

function renderTests(rec, testId) {
  $("rTests").innerHTML = rec.tests.map((t) => {
    const f = t.final;
    const chips = t.attempts.length ? t.attempts.map((a) => `<span class="att ${a.outcome}" title="Attempt ${a.attempt}${a.recordedOn ? `, ${a.recordedOn}` : ""}${a.segment > 1 ? `, fill-in ${a.segment - 1}` : ""}">a${a.attempt} ${esc(outcomeWord[a.outcome] || a.outcome)}</span>`).join("")
      : `<span class="meta">${t.state === "followUp" ? "recorded in a follow-up" : "not run"}</span>`;
    const counted = t.attempts.find((a) => f && a.attempt === f.attempt);
    const file = f?.file ? `<a class="link" href="/api/tests/${encodeURIComponent(testId)}/trials/${t.trial}/file?attempt=${f.attempt}">${esc(f.file)}</a>` : `<span class="meta">—</span>`;
    const rows = counted?.samples ?? null, valid = counted?.validPercent ?? null;
    const lowRows = rows !== null && rows < 1400, lowValid = valid !== null && valid < 80;   // a full trial is 1400 rows
    return `<tr class="${t.state}">
      <td>${testName(t)}</td><td>${esc(kindWord(t.kind))}</td><td class="meta">${esc(t.trajectoryId || "")}</td>
      <td><div class="atts">${chips}</div></td><td>${f && f.outcome === "ok" ? `a${f.attempt}` : "—"}</td><td>${file}</td>
      <td class="num${lowRows ? " low" : ""}">${rows ?? "—"}</td><td class="num${lowValid ? " low" : ""}">${valid === null ? "—" : `${Math.round(valid * 10) / 10} %`}</td></tr>`;
  }).join("");
}

// The server's log lines in words. Unknown events show their name and details, so nothing is hidden.
function sentence(line, rec) {
  const item = line.trial ? rec.tests.find((t) => t.trial === line.trial) : null;
  const which = item ? `${testName(item)} (${kindWord(item.kind).toLowerCase()})` : line.trial ? `trial ${line.trial}` : "";
  const by = line.by ? ` by ${line.by}` : "";
  switch (line.event) {
    case "session started": return `Session started${by}${line.headset ? ` on ${line.headset}` : ""}${line.eye ? `, ${eyeWord(line.eye).toLowerCase()}` : ""}`;
    case "follow-up session started":
      return line.followUp ? `Follow-up session started${by}: ${(line.tests || []).join(", ")}${line.reason ? `. Reason: ${line.reason}` : ""}`
        : `Session started${by} as a follow-up${line.headset ? ` on ${line.headset}` : ""}`;
    case "attempt": return `${which}, attempt ${line.attempt}: ${outcomeWord[line.outcome] || line.outcome}${line.phase && line.phase !== "main" ? ` (${line.phase})` : ""}`;
    case "file received": return `File ${line.file} received${which ? ` for ${which}` : ""}: ${line.samples ?? "?"} rows, ${line.validPercent ?? "?"} % valid`;
    case "reopened to fill in": return `Reopened to fill in${by}${line.headset ? ` on ${line.headset}` : ""}${line.reason ? `. Reason: ${line.reason}` : ""}${line.trials?.length ? `. Tests: ${line.trials.map((n) => { const t = rec.tests.find((x) => x.trial === n); return t ? testName(t) : n; }).join(", ")}` : ""}`;
    default: {
      if (line.event.startsWith("main run ")) {
        const r = (line.results || "").split(" ").filter(Boolean);
        return `Main run ${line.event.slice(9)}: ${r.filter((x) => x === "ok").length} recorded, ${r.filter((x) => x === "skipped").length} skipped`;
      }
      const { at, event, segment, by: _b, ...rest } = line;
      const extra = Object.entries(rest).map(([k, v]) => `${k} ${typeof v === "object" ? JSON.stringify(v) : v}`).join(", ");
      return `${event[0].toUpperCase()}${event.slice(1)}${by}${extra ? `: ${extra}` : ""}`;
    }
  }
}

function renderLog(rec) {
  $("rLogCount").textContent = rec.log.length;
  let day = "";
  $("rLog").innerHTML = rec.log.length ? rec.log.map((line) => {
    const d = fmtWhen(line.at, false), head = d !== day ? `<li class="day">${esc(d)}</li>` : "";
    day = d;
    const kind = line.event === "file received" ? "file" : line.event === "attempt" ? `attempt ${line.outcome}` : "mark";
    return `${head}<li class="${esc(kind)} seg-${(line.segment || 1) % 4}"><time class="num">${esc(clock(line.at))}</time><span>${esc(sentence(line, rec))}</span></li>`;
  }).join("") : `<li class="meta">Nothing logged. Sessions from before 4 Dec 2026 have no log.</li>`;
}
