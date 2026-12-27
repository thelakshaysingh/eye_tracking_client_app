// Show VFC on a session's page (27 Dec 2026): a window with the visual field chart of each eye.
//
// The server (relay/vfc.py) says what each eye has: ready, generating, missing (not all 12 tests recorded), failed,
// outdated (a test was repeated after the chart was made) or none. Opening the window generates what is "none"; the
// window then asks again every second until it is done. The server carries on if the window is closed.
// A chart is 76 numbers in dB, row by row from the top (30-2 layout). The blind spot is coloured by its place, never
// by its value, so it can't look like severe loss.

import { $, api, esc, eyeWord, setHTML } from "./core.js";

const ROWS = [4, 6, 8, 10, 10, 10, 10, 8, 6, 4];
const BLIND = { left: "5-3", right: "5-8" };                  // row-column, counted from 1; the right eye is mirrored
const BANDS = [[10, "severe", "< 10 dB", "Severe"], [15, "b10", "10–15", ""], [20, "b15", "15–20", "Mild"],
  [25, "b20", "20–25", ""], [30, "b25", "25–30", ""], [Infinity, "normal", "≥ 30 dB", "Normal"]];
const SIDES = { left: ["Temporal", "Nasal"], right: ["Nasal", "Temporal"] };

let shown = null;          // the session whose window is open
let timer = null;

/** The value as the chart prints it, so its colour always matches the number: 29.6 is shown as 30 and coloured as 30. */
const whole = (v) => Math.round(v);
const bandOf = (v) => BANDS.find(([below]) => v < below);

function grid(eye, values) {
  let i = 0;
  const cells = ROWS.flatMap((n, r) => Array.from({ length: n }, (_, k) => {
    const row = r + 1, col = (10 - n) / 2 + k + 1, v = values && whole(values[i++]);
    const cls = !values ? "wait" : BLIND[eye] === `${row}-${col}` ? "blind" : bandOf(v)[1];
    return `<span class="v-${cls}" style="grid-area: ${row} / ${col}${values ? "" : `; animation-delay: ${col * 0.09}s`}">${values ? String(v).replace("-", "−") : ""}</span>`;
  }));
  return `<div class="vfc-grid" role="img" aria-label="${eyeWord(eye)}: ${values ? words(eye, values) : "not ready yet"}">${cells.join("")}</div>
    <div class="vfc-sides"><span>${SIDES[eye][0]}</span><span>${SIDES[eye][1]}</span></div>`;
}

/** The chart in words, for screen readers: how many points are in each band. */
function words(eye, values) {
  let i = 0;
  const counts = new Map();
  ROWS.forEach((n, r) => { for (let k = 0; k < n; k++) {
    const v = whole(values[i++]);
    if (BLIND[eye] !== `${r + 1}-${(10 - n) / 2 + k + 1}`) counts.set(bandOf(v), (counts.get(bandOf(v)) || 0) + 1);
  } });
  return BANDS.filter((b) => counts.has(b)).map((b) => `${counts.get(b)} point${counts.get(b) === 1 ? "" : "s"} ${b[2].replace("< ", "under ").replace("≥ ", "at least ").replace(/^(\d+–\d+)$/, "$1 dB")}`).join(", ");
}

function eyePanel(e) {
  let body;
  if (e.state === "missing") body = `<div class="vfc-box"><strong>Data not found</strong><p>${e.recorded} of ${e.of} recordings are here. Missing: ${esc(e.missing.join(", "))}.</p></div>`;
  else if (e.state === "failed") body = `<div class="vfc-box"><strong>The VFC couldn't be generated</strong><p>The recordings are safe. Try again, and if it keeps failing, tell the admin.</p><button class="btn sm primary" type="button" data-again>Try again</button></div>`;
  else body = grid(e.eye, e.values);
  return `<section class="vfc-eye"><h3>${eyeWord(e.eye)}</h3>${body}</section>`;
}

/** Above both charts, so they stay side by side at the same height. */
function outdatedNote(eyes) {
  const old = eyes.filter((e) => e.state === "outdated").map((e) => e.eye);
  if (!old.length) return "";
  return `<div class="vfc-box line"><p>${old.length > 1 ? "Tests of both eyes were" : `A ${old[0]} eye test was`} repeated after ${old.length > 1 ? "these charts were" : "its chart was"} made.</p><button class="btn sm primary" type="button" data-again>Generate again</button></div>`;
}

const legend = () => `<div class="vfc-legend">${[...BANDS, [0, "blind", "Blind spot", ""]].map(([, cls, range, word]) =>
  `<div><i class="v-${cls}"></i>${range}${word ? `<small>${word}</small>` : ""}</div>`).join("")}</div>`;

function draw(data) {
  const eyes = data.eyes, busy = eyes.some((e) => e.state === "generating"), charts = eyes.filter((e) => e.values);
  $("vfcDialog").classList.toggle("one", eyes.length === 1);
  $("vfcWait").hidden = !busy;
  setHTML($("vfcBody"), `${outdatedNote(eyes)}<div class="vfc-eyes">${eyes.map(eyePanel).join("")}</div>`
    + (charts.length ? `${legend()}<p class="vfc-foot">${charts.some((e) => e.sample) ? `<span class="pill warnish">Sample values, not this participant's result</span>` : ""}<span class="note">Numbers are sensitivity in dB, one square every 6°.</span></p>` : ""));
  return busy;
}

/** Asks the server, draws, and asks again in a second while something is being generated. */
async function refresh(testId, method = "GET", body) {
  clearTimeout(timer);
  const data = await api(method, `/api/tests/${encodeURIComponent(testId)}/vfc`, body);
  if (shown !== testId) return;                     // closed, or another session, meanwhile
  if (!data) { $("vfcDialog").close(); return; }    // api() has said why
  if (draw(data)) timer = setTimeout(() => refresh(testId), 1000);
}

/** `about`: "Name, session of Dec 19, 06:22 PM". */
export function openVfc(testId, about) {
  shown = testId;
  $("vfcAbout").textContent = about;
  $("vfcWait").hidden = true;
  $("vfcDialog").classList.remove("one");
  setHTML($("vfcBody"), `<p class="note">Loading…</p>`);
  if (!$("vfcDialog").open) $("vfcDialog").showModal();
  refresh(testId, "POST", {});                      // starts only what was never generated
}

$("vfcBody").addEventListener("click", (e) => {
  const b = e.target.closest("[data-again]");
  if (!b || !shown) return;
  b.disabled = true;
  refresh(shown, "POST", { again: true });
});
$("vfcClose").addEventListener("click", () => $("vfcDialog").close());
$("vfcDialog").addEventListener("click", (e) => { if (e.target === $("vfcDialog")) $("vfcDialog").close(); });   // outside the box
$("vfcDialog").addEventListener("close", () => {
  if ($("vfcDialog").open) return;                  // this event comes a moment late: already opened again
  shown = null; clearTimeout(timer);
});
window.addEventListener("hashchange", () => { if ($("vfcDialog").open) $("vfcDialog").close(); });
