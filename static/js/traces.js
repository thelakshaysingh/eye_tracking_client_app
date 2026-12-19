// The gaze graphs on a session's page (18 Dec 2026): one small graph per recorded test, and a click opens two large
// ones (left/right and up/down over the 20 s) with a choice of attempt. Grey = the ball, green = the tested eye.
//
// The ball comes from static/trajectories/<trajectoryId>.csv, copies of the Unity project's
// Assets/Resources/Trajectories (sample,x,y,z in cm from the tested eye, 70 rows a second). If those files change
// there, copy them here too. The gaze comes from GET /api/tests/<id>/trials/<n>/trace (relay/uploads.py gaze_trace).
// Both are drawn in degrees from straight ahead and matched by trajectory row.

import { $, api, esc, fileLabel, testWords } from "./core.js";

const ROWS_PER_SECOND = 70, RANGE = 32;      // degrees shown above and below straight ahead
let shown = "";            // what the panel shows now: the session and its recorded files
let asked = "";            // the last session + attempts looked up
let retries = 0;           // a test can finish a moment before its file arrives: look again a few times
let looking = false;
let session = null, tests = [];
let big = null;            // the enlarged graph: {trial, attempt}
const cache = new Map();   // url -> promise of its data

const recorded = (t) => t.attempts.filter((a) => a.file);
const counts = (t) => recorded(t).find((a) => a.attempt === t.final?.attempt) || recorded(t).at(-1);   // the attempt that counts
const degrees = (a, ahead) => Math.atan2(a, ahead) * 180 / Math.PI;

function once(url, load) {
  if (!cache.has(url)) cache.set(url, load().then((data) => { if (!data) cache.delete(url); return data; }, () => { cache.delete(url); return null; }));
  return cache.get(url);
}

const ballOf = (id) => once(`/static/trajectories/${encodeURIComponent(id)}.csv`, async function () {
  const res = await fetch(`/static/trajectories/${encodeURIComponent(id)}.csv`);
  if (!res.ok) return null;
  const ball = { sample: [], x: [], y: [] };
  for (const line of (await res.text()).trim().split("\n").slice(1)) {
    const [sample, x, y, z] = line.split(",").map(Number);
    ball.sample.push(sample); ball.x.push(degrees(x, z)); ball.y.push(degrees(y, z));
  }
  return ball;
});

// the file name is part of the key, so a replaced attempt is read again
function gazeOf(id, t, a) {
  const url = `/api/tests/${encodeURIComponent(id)}/trials/${t.trial}/trace?attempt=${a.attempt}`;
  return once(`${url}#${a.file}`, async () => { const res = await fetch(url); return res.ok ? res.json() : null; });
}

/** Called on every redraw of the session page. `attempts`: the live headset's attempts, to notice new recordings. */
export async function showTraces(testId, attempts) {
  if (!testId) { hideTraces(); return; }
  const want = testId + JSON.stringify(attempts || null);
  if (want !== asked) { asked = want; retries = 15; } else if (!retries) return;
  if (looking) return;
  looking = true;
  const rec = await api("GET", `/api/tests/${encodeURIComponent(testId)}/session`);
  looking = false;
  if (want !== asked) return;                       // the page moved on meanwhile; the next redraw looks again
  const waiting = !rec || rec.tests.some((t) => t.attempts.some((a) => a.outcome === "ok" && !a.file));
  retries = attempts && waiting ? retries - 1 : 0;
  if (!rec) return;
  const files = testId + rec.tests.map((t) => recorded(t).map((a) => `${t.trial}:${a.attempt}`)).join();
  if (files === shown) return;
  shown = files; session = testId; tests = rec.tests.filter((t) => recorded(t).length);
  drawCards();
}

export function hideTraces() {
  shown = asked = ""; retries = 0; tests = []; session = null;
  $("tracesPanel").hidden = true;
  if ($("traceDialog").open) $("traceDialog").close();
}

async function drawCards() {
  $("tracesPanel").hidden = !tests.length;
  $("traces").innerHTML = tests.map((t) => {
    const tries = recorded(t).length;
    return `<button type="button" class="trace" data-trial="${t.trial}" aria-label="Enlarge the graphs of ${esc(testWords(t))}">
      <span class="trace-plot"><span class="note">Loading…</span></span>
      <span class="row-l"><strong>${esc(fileLabel(t))}</strong>${tries > 1 ? `<span>attempt ${counts(t).attempt}</span>` : ""}</span></button>`;
  }).join("");
  const mark = shown, queue = [...tests];
  const worker = async () => {                       // three at a time, so a full session doesn't flood the server
    for (let t = queue.shift(); t; t = queue.shift()) {
      const [ball, gaze] = await Promise.all([ballOf(t.trajectoryId), gazeOf(session, t, counts(t))]);
      if (mark !== shown) return;
      const plot = $("traces").querySelector(`[data-trial="${t.trial}"] .trace-plot`);
      if (plot) plot.innerHTML = gaze ? small(ball, gaze) : `<span class="note">This recording can't be drawn</span>`;
    }
  };
  await Promise.all([worker(), worker(), worker()]);
}

// ---------------- drawing ----------------
/** An SVG path through (row, degrees); a break where the gaze was lost. */
function path(line, axis, X, Y) {
  let d = "", pen = "M";
  line.sample.forEach((s, i) => {
    const v = line[axis][i];
    if (v === null) { pen = "M"; return; }
    d += `${pen}${X(s).toFixed(1)} ${Y(v).toFixed(1)}`;
    pen = "L";
  });
  return d;
}
const lastRow = (ball, gaze) => Math.max(1, (ball || gaze).sample.at(-1) || 1);

function lines(ball, gaze, axis, X, Y) {
  return `${ball ? `<path class="ball" d="${path(ball, axis, X, Y)}"/>` : ""}<path class="gaze" d="${path(gaze, axis, X, Y)}"/>`;
}

function small(ball, gaze) {
  const end = lastRow(ball, gaze), W = 240, H = 84;
  return `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" aria-hidden="true"><path class="zero" d="M0 ${H / 2}H${W}"/>`
    + `${lines(ball, gaze, "x", (s) => s / end * W, (v) => H / 2 - v / RANGE * H / 2)}</svg>`;
}

function large(ball, gaze, axis, title, up, down) {
  const W = 900, H = 230, left = 84, right = 12, top = 8, bottom = 26, end = lastRow(ball, gaze), seconds = end / ROWS_PER_SECOND;
  const X = (s) => left + s / end * (W - left - right), Y = (v) => top + (H - top - bottom) * (0.5 - v / RANGE / 2);
  const grid = [-20, 0, 20].map((v) => `<path class="${v ? "rule" : "zero"}" d="M${left} ${Y(v)}H${W - right}"/><text x="${left - 8}" y="${Y(v) + 4}" text-anchor="end">${v ? `${Math.abs(v)}° ${v > 0 ? up : down}` : "0°"}</text>`).join("");
  let ticks = "";
  for (let s = 0; s <= seconds + 0.1; s += 5) ticks += `<text x="${X(Math.min(end, s * ROWS_PER_SECOND))}" y="${H - 6}" text-anchor="${s ? (s + 5 > seconds + 0.1 ? "end" : "middle") : "start"}">${s} s</text>`;
  return `<h3>${title}</h3><svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${title} over time: the ball and the recorded gaze">${grid}${ticks}`
    + `<svg x="${left}" y="${top}" width="${W - left - right}" height="${H - top - bottom}" viewBox="${left} ${top} ${W - left - right} ${H - top - bottom}">${lines(ball, gaze, axis, X, Y)}</svg></svg>`;
}

async function enlarge(trial, attempt) {
  const t = tests.find((x) => x.trial === trial);
  if (!t) return;
  const a = recorded(t).find((x) => x.attempt === attempt) || counts(t);
  const now = big = { trial, attempt: a.attempt };
  $("traceTitle").textContent = testWords(t);
  $("traceFile").textContent = a.file;
  $("traceFile").href = `/api/tests/${encodeURIComponent(session)}/trials/${t.trial}/file?attempt=${a.attempt}`;
  const tries = recorded(t);
  $("traceAttempts").hidden = tries.length < 2;
  $("traceAttempts").innerHTML = tries.map((x) => `<button type="button" class="btn sm${x.attempt === a.attempt ? " primary" : ""}" data-attempt="${x.attempt}" aria-pressed="${x.attempt === a.attempt}">Attempt ${x.attempt}</button>`).join("");
  $("traceLarge").innerHTML = `<p class="note">Loading…</p>`;
  if (!$("traceDialog").open) $("traceDialog").showModal();
  const [ball, gaze] = await Promise.all([ballOf(t.trajectoryId), gazeOf(session, t, a)]);
  if (big !== now) return;
  $("traceLarge").innerHTML = gaze ? large(ball, gaze, "x", "Left and right", "right", "left") + large(ball, gaze, "y", "Up and down", "up", "down")
    + (ball ? "" : `<p class="note">The ball's path ${esc(t.trajectoryId || "")} isn't on this server, so only the gaze is shown.</p>`)
    : `<p class="note">This recording can't be drawn. The file can still be downloaded.</p>`;
}

$("traces").addEventListener("click", (e) => {
  const card = e.target.closest(".trace");
  if (card) enlarge(Number(card.dataset.trial));
});
$("traceAttempts").addEventListener("click", (e) => {
  const b = e.target.closest("button");
  if (b && big) enlarge(big.trial, Number(b.dataset.attempt));
});
$("traceClose").addEventListener("click", () => $("traceDialog").close());
$("traceDialog").addEventListener("click", (e) => { if (e.target === $("traceDialog")) $("traceDialog").close(); });   // outside the box
$("traceDialog").addEventListener("close", () => { big = null; });
window.addEventListener("hashchange", () => { if ($("traceDialog").open) $("traceDialog").close(); });
