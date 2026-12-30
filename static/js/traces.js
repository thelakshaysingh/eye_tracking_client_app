// The gaze graphs on a session's page (18 Dec 2026): one small graph per recorded test, and a click opens two large
// ones (x and y over the 20 s; x is positive to the right, y is positive upwards) with a choice of attempt. Grey = the ball, green = the tested eye.
//
// The ball comes from static/trajectories/<trajectoryId>.csv, copies of the Unity project's
// Assets/Resources/Trajectories (sample,x,y,z in cm from the tested eye, any number of rows over 20 s). If those files change
// there, copy them here too. The gaze comes from GET /api/tests/<id>/trials/<n>/trace (relay/uploads.py gaze_trace).
// Both are drawn in cm on the plane the ball moves on, 120 cm ahead; 0 = straight ahead of the tested eye. They are
// matched by time along the path, so the recording and the path can have different numbers of rows (27 Dec 2026).

import { $, api, esc, fileLabel, testWords } from "./core.js";

const SECONDS = 20;                  // how long a path lasts
export const RANGE = 75;             // cm shown each side of straight ahead
let shown = "";            // what the panel shows now: the session and its recorded files
let asked = "";            // the last session + attempts looked up
let retries = 0;           // a test can finish a moment before its file arrives: look again a few times
let looking = false;
let session = null, all = [];                  // all = every test of the session's record
const IDLE = { now: null, selected: new Set(), canPick: false };
let live = IDLE;           // what the live test is doing (markTraces)
let big = null;            // the enlarged graph: {trial, attempt}
const cache = new Map();   // url -> promise of its data

const recorded = (t) => t.attempts.filter((a) => a.file);
const counts = (t) => recorded(t).find((a) => a.attempt === t.final?.attempt) || recorded(t).at(-1);   // the attempt that counts

function once(url, load) {
  if (!cache.has(url)) cache.set(url, load().then((data) => { if (!data) cache.delete(url); return data; }, () => { cache.delete(url); return null; }));
  return cache.get(url);
}

const ballOf = (id) => once(`/static/trajectories/${encodeURIComponent(id)}.csv`, async function () {
  const res = await fetch(`/static/trajectories/${encodeURIComponent(id)}.csv`);
  if (!res.ok) return null;
  const ball = { t: [], x: [], y: [] }, rows = (await res.text()).trim().split("\n").slice(1);
  for (const line of rows) {
    const [sample, x, y] = line.split(",").map(Number);
    ball.t.push(sample * SECONDS / rows.length); ball.x.push(x); ball.y.push(y);      // 1400 rows = 70 a second, 1200 = 60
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
  const waiting = !rec || rec.tests.some((t) => t.attempts.some((a) => a.outcome === "ok" && !a.file && !a.replaced));
  retries = attempts && waiting ? retries - 1 : 0;
  if (!rec) return;
  const files = testId + rec.tests.map((t) => recorded(t).map((a) => `${t.trial}:${a.attempt}`)).join();
  if (files === shown) return;
  const newest = (trial) => recorded(all.find((t) => t.trial === trial) || { attempts: [] }).at(-1)?.attempt || 0, had = big && newest(big.trial);
  shown = files; session = testId; all = rec.tests;
  drawCards();
  if (big && newest(big.trial) > had) enlarge(big.trial);       // its repeat just arrived: show the new recording
}

export function hideTraces() {
  shown = asked = ""; retries = 0; all = []; session = null; live = IDLE;
  $("tracesPanel").hidden = true;
  $("traces").replaceChildren();
  if ($("traceDialog").open) $("traceDialog").close();
}

/** What the live test is doing, from test.js on every redraw: `now` = the trial running, `repeating`, `paused`,
 *  `selected` = trials ticked to repeat, `canPick`, `later` = they wait for the main run, `toggle(trial)`. */
export function markTraces(next) {
  const before = waitingCard();
  live = next;
  if (session && waitingCard() !== before) drawCards(); else mark();
}

/** A skipped test that is being repeated has no recording yet: it gets an empty card while it runs. */
function waitingCard() {
  const t = live.repeating && all.find((x) => x.trial === live.now);
  return t && !recorded(t).length ? t.trial : null;
}

/** Keeps the cards whose recording didn't change, so only a repeated test's graph is drawn again. */
async function drawCards() {
  const list = all.filter((t) => recorded(t).length || t.trial === waitingCard());
  $("tracesPanel").hidden = !list.length;
  const old = new Map([...$("traces").children].map((c) => [c.dataset.key, c])), fresh = [];
  const focused = document.activeElement?.closest?.("#traces .trace")?.dataset.trial;
  $("traces").replaceChildren(...list.map((t) => {
    const a = counts(t), key = `${session} ${t.trial} ${a?.attempt || ""} ${a?.file || ""}`;
    if (old.has(key)) return old.get(key);
    const card = document.createElement("button");
    card.type = "button"; card.className = "trace"; card.dataset.trial = t.trial; card.dataset.key = key;
    card.innerHTML = `<span class="trace-plot"><span class="note">${a ? "Loading…" : "No recording yet"}</span></span>
      <span class="row-l"><strong>${esc(fileLabel(t))}</strong><span class="trace-tag"></span></span>`;
    if (a) fresh.push([card, t, a]);
    return card;
  }));
  if (focused) $("traces").querySelector(`[data-trial="${focused}"]`)?.focus();
  mark();
  const worker = async () => {                       // three at a time, so a full session doesn't flood the server
    for (let job = fresh.shift(); job; job = fresh.shift()) {
      const [card, t, a] = job, [ball, gaze] = await Promise.all([ballOf(t.trajectoryId), gazeOf(session, t, a)]);
      if (!card.isConnected) return;
      card.querySelector(".trace-plot").innerHTML = gaze ? small(ball, gaze) : `<span class="note">This recording can't be drawn</span>`;
    }
  };
  await Promise.all([worker(), worker(), worker()]);
}

/** Highlights the graph of the test that runs now, and shows which ones are ticked to repeat. */
function mark() {
  for (const card of $("traces").children) {
    const t = all.find((x) => x.trial === Number(card.dataset.trial));
    if (!t) continue;
    const now = t.trial === live.now, added = !now && live.canPick && live.selected.has(t.trial);
    card.classList.toggle("now", now);
    card.classList.toggle("paused", now && live.paused);
    card.classList.toggle("added", added);
    const tag = now ? (live.paused ? "Paused" : recorded(t).length ? "Repeating" : "Recording") : added ? "To repeat" : "";
    const el = card.querySelector(".trace-tag");
    if (el.textContent !== tag) el.textContent = tag;
    card.setAttribute("aria-label", `Enlarge the graphs of ${testWords(t)}${tag ? `, ${tag.toLowerCase()}` : ""}`);
  }
  const b = $("traceRepeat");
  b.hidden = !big || !(live.canPick || big.trial === live.now);
  if (b.hidden) return;
  const running = big.trial === live.now, added = live.selected.has(big.trial);
  b.disabled = running;
  b.setAttribute("aria-pressed", String(!running && added));
  b.className = `btn sm${running || added ? "" : " primary"}`;
  // 21 Dec 2026: once queued, the button takes it off again: a red cross and "Don't repeat"
  if (!running && added) b.innerHTML = `<svg class="dont-repeat" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg>Don't repeat`;
  else b.textContent = running ? (live.paused ? "Paused on this test" : "Running now") : live.later ? "Add to repeat after this run" : "Add to repeat";
}

// ---------------- drawing ----------------
/** An SVG path through (seconds, cm); a break where the gaze was lost. */
function path(line, axis, X, Y) {
  let d = "", pen = "M";
  line.t.forEach((s, i) => {
    const v = line[axis][i];
    if (v === null) { pen = "M"; return; }
    d += `${pen}${X(s).toFixed(1)} ${Y(v).toFixed(1)}`;
    pen = "L";
  });
  return d;
}
const lastTime = (ball, gaze) => Math.max(1, (ball || gaze).t.at(-1) || 1);

function lines(ball, gaze, axis, X, Y) {
  return `${ball ? `<path class="ball" d="${path(ball, axis, X, Y)}"/>` : ""}<path class="gaze" d="${path(gaze, axis, X, Y)}"/>`;
}

function small(ball, gaze) {
  const end = lastTime(ball, gaze), W = 240, H = 84;
  return `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" aria-hidden="true"><path class="zero" d="M0 ${H / 2}H${W}"/>`
    + `${lines(ball, gaze, "x", (s) => s / end * W, (v) => H / 2 - v / RANGE * H / 2)}</svg>`;
}

function large(ball, gaze, axis) {
  const phone = matchMedia("(max-width: 680px)").matches;       // a narrower drawing, so its words stay readable
  const W = phone ? 350 : 900, H = phone ? 210 : 230, left = phone ? 38 : 52, right = 12, top = 8, bottom = 26, end = lastTime(ball, gaze);
  const X = (s) => left + s / end * (W - left - right), Y = (v) => top + (H - top - bottom) * (0.5 - v / RANGE / 2);
  const grid = [-50, 0, 50].map((v) => `<path class="${v ? "rule" : "zero"}" d="M${left} ${Y(v)}H${W - right}"/><text x="${left - 8}" y="${Y(v) + 4}" text-anchor="end">${v < 0 ? "−" : ""}${Math.abs(v)}</text>`).join("");
  let ticks = "";
  for (let s = 0; s <= end + 0.1; s += 5) ticks += `<text x="${X(Math.min(end, s))}" y="${H - 6}" text-anchor="${s ? (s + 5 > end + 0.1 ? "end" : "middle") : "start"}">${s} s</text>`;
  return `<h3>${axis} (cm)</h3><svg viewBox="0 0 ${W} ${H}" data-left="${left}" data-end="${end}" role="img" aria-label="${axis} in centimetres over time: the ball and the recorded gaze">${grid}${ticks}`
    + `<svg x="${left}" y="${top}" width="${W - left - right}" height="${H - top - bottom}" viewBox="${left} ${top} ${W - left - right} ${H - top - bottom}">${lines(ball, gaze, axis, X, Y)}</svg></svg>`;
}

async function enlarge(trial, attempt) {
  const t = all.find((x) => x.trial === trial);
  if (!t || !recorded(t).length) return;
  const a = recorded(t).find((x) => x.attempt === attempt) || counts(t);
  const now = big = { trial, attempt: a.attempt };
  $("traceTitle").textContent = testWords(t);
  $("traceFile").textContent = a.file.split("/").at(-1);
  $("traceFile").href = `/api/tests/${encodeURIComponent(session)}/trials/${t.trial}/file?attempt=${a.attempt}`;
  const tries = recorded(t);
  $("traceAttempts").hidden = tries.length < 2;
  $("traceAttempts").innerHTML = tries.map((x) => `<button type="button" class="btn sm${x.attempt === a.attempt ? " primary" : ""}" data-attempt="${x.attempt}" aria-pressed="${x.attempt === a.attempt}">Attempt ${x.attempt}</button>`).join("");
  mark();
  $("traceLarge").innerHTML = `<p class="note">Loading…</p>`;
  if (!$("traceDialog").open) $("traceDialog").showModal();
  const [ball, gaze] = await Promise.all([ballOf(t.trajectoryId), gazeOf(session, t, a)]);
  if (big !== now) return;
  $("traceLarge").innerHTML = gaze ? large(ball, gaze, "x") + large(ball, gaze, "y")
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
$("traceRepeat").addEventListener("click", () => { if (big) live.toggle(big.trial); });
$("traceClose").addEventListener("click", () => $("traceDialog").close());
$("traceDialog").addEventListener("click", (e) => { if (e.target === $("traceDialog")) $("traceDialog").close(); });   // outside the box
$("traceDialog").addEventListener("close", () => { big = null; });
window.addEventListener("hashchange", () => { if ($("traceDialog").open) $("traceDialog").close(); });
