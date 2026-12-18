// Run a test for one participant: choose a headset and an eye, start, then watch the trials.
// While a test runs the page asks the server for news every second.
//
// 2 Dec 2026: a test is 12 tests per eye (smooth pursuit 1-6, then saccadic 1-6), from the server's `plan`.
// After the main run the headset waits in "review": tick tests in the grid (skipped ones start ticked) and
// Repeat selected runs them again in the same session, each as a new attempt.
//
// 4 Dec 2026: the same page fills in a finished session (#/p/<ID>/fill/<testId>). The grid shows that session;
// skipped and never-run tests start ticked. "Same session" reopens it on the headset (new attempts, same folder);
// "New session" starts a follow-up session with only the ticked tests, linked to it. A reason is required.
//
// 18 Dec 2026: every session has its own address, #/p/<ID>/s/<testId>, live or finished. A live session shows its
// controls (so Back, a closed tab or the banner can always return to it); a finished one shows its grid, and the
// fill-in panel shows while a test is ticked; the missing and skipped tests start ticked (?fill is an old alias).
// A new test (#/p/<ID>/test) moves to its session address as soon as the server gives it a testId.

import { $, TRIALS_PER_EYE, acuityText, api, esc, eyeWord, fillAvatar, fmtWhen, headsetWords, perEye, setTop, startPolling, testWords, toast, trialsFor } from "./core.js";
import { hideTraces, showTraces } from "./traces.js";

// About how long one trial takes on the headset (1 s hold, 20 s path, 1 s hold, fades).
const SECONDS_PER_TRIAL = 25;
const howLong = (trials) => { const s = trials * SECONDS_PER_TRIAL; return s < 90 ? `${s} seconds` : `${Math.round(s / 60)} minutes`; };

let person = null;
let headsets = [];
let chosenId = null;     // the headset picked in the select
let busy = false;        // a button press is waiting for the server
let earlier = 0;         // how many tests this participant already has
const plans = {};        // eye -> the plan a new test would run (from the server)
let selected = new Set();   // review: the trials ticked for repeating
let selectedFor = null;     // the testId `selected` belongs to
let fill = null;            // filling in a finished session: {id, record} (record = its session.json)
let sessionId = null;       // the session this page's address names (#/p/<ID>/s/<testId>), or null for a new test

const fillMode = () => document.querySelector("#tFillMode input:checked").value;   // reopen | followup

export async function show(pid, id = null) {
  person = null;
  fill = null;
  sessionId = id;
  hideTraces();
  const [pd, hd, rec] = await Promise.all([api("GET", `/api/participants/${pid}`), api("GET", "/api/headsets"),
    id ? api("GET", `/api/tests/${encodeURIComponent(id)}/session`) : null]);
  if (!pd || !hd) { location.replace("#/participants"); return; }
  if (id && (!rec || rec.participant !== pid)) { toast("That session can't be opened here", { bad: true }); location.replace(`#/p/${pid}`); return; }
  headsets = hd.headsets;
  // A live main run is driven like a new test; a finished session (or a fill-in sitting open now) uses `fill`.
  const live = id && headsets.find((h) => h.testId === id && h.status !== "login");
  const open = rec?.segments.find((s) => !s.closedAt);
  if (rec && !(live && (!open || open.kind === "main"))) {
    fill = { id, record: rec };
    selected = new Set(rec.completeness.toFill);       // the missing and skipped tests start ticked (Ayush, 18 Dec 2026)
    selectedFor = null;
    $(`eye-${rec.eye}`).checked = true;
    $("fm-reopen").checked = true;
    $("tReason").value = "";
    $("tReasonOther").value = "";
    $("tReasonOther").hidden = true;
  }
  $("controlsTitle").textContent = fill ? "Fill in" : "Test";
  person = pd.participant;
  earlier = pd.tests.length;
  headsets = hd.headsets;
  $("tHistory").href = `#/p/${person.id}`;
  setTop({ back: { label: person.name, href: `#/p/${person.id}` } });
  fillAvatar($("tAvatar"), person);
  $("tName").textContent = person.name;
  $("tSub").textContent = `${person.id} · visual acuity ${acuityText(person)}`;
  chosenId = (mine() || headsets.find((h) => h.online && h.status === "login") || headsets.find((h) => h.online) || headsets[0])?.id || null;
  render();
  loadPlan(document.querySelector("#tEye input:checked").value);
  startPolling(refresh, 1000);
}

async function loadPlan(eye) {
  if (plans[eye]) return;
  const data = await api("GET", `/api/trial-sets/current?eye=${eye}`);
  if (data) { plans[eye] = data.plan; render(); }
}

// The headset testing this participant; when filling in, only one that has this session open.
const mine = () => headsets.find((h) => h.participant === person?.id && h.status !== "login" && (!sessionId || h.testId === sessionId));
const chosen = () => headsets.find((h) => h.id === chosenId);

async function refresh() {
  if (busy || !person) return;
  const before = mine()?.status;
  const hd = await api("GET", "/api/headsets");
  if (!hd) return;
  headsets = hd.headsets;
  const now = mine()?.status;
  if (before === "running" && now === "review") toast(fill ? "Filled in and saved. Tick more tests, or finish." : "Main run finished and saved. Repeat tests, or end the session.");
  if (before === "running" && now === "done") toast("Test finished and saved to the profile");
  const active = mine();
  if (active?.testId && !sessionId) {               // a new test got its testId: give the page the session's address
    sessionId = active.testId;
    history.replaceState(null, "", `#/p/${person.id}/s/${encodeURIComponent(sessionId)}`);
  }
  if (before && !now && sessionId) { show(person.id, sessionId); return; }   // the sitting ended: show the finished session
  render();
}

async function send(path, body) {
  busy = true; render();
  const data = await api("POST", path, body);
  busy = false;
  if (data) { headsets = data.headsets; if (data.error) toast(data.error, { bad: true }); }
  render();
  return data && !data.error;
}

/** The final word per trial: ok if any attempt was ok, else the last skip. */
const outcomeOf = (active, trial) => active?.results?.[trial - 1];
/** How many times a test was started (every attempt: ok, skipped or restarted). */
const attemptsOf = (active, trial) => (active?.attempts?.[String(trial)] || []).length;

// ---------------- drawing ----------------
function render() {
  const active = mine();               // the headset already testing this participant, if any
  const h = active || chosen();

  // the headset select: locked to the active headset while a test runs
  $("tHeadset").innerHTML = headsets.map((x) => `<option value="${esc(x.id)}"${x.id === h?.id ? " selected" : ""}>${esc(x.name)} · ${esc(headsetWords(x))}</option>`).join("")
    || `<option value="">No headsets paired</option>`;
  $("tHeadset").disabled = !!active || busy;

  const status = active ? active.status : "setup";
  const filling = !!fill && !active;            // choosing what to fill in; the headset doesn't have the session yet
  for (const r of document.querySelectorAll("#tEye input")) r.disabled = !!active || busy || !!fill;
  if (active?.eye) $(`eye-${active.eye}`).checked = true;
  const eye = active?.eye || fill?.record.eye || document.querySelector("#tEye input:checked").value;
  const plan = active?.plan?.length ? active.plan : fill ? fill.record.tests : plans[eye] || [];
  const item = (trial) => plan.find((i) => i.trial === trial);

  // review: start with every skipped test ticked, once per test
  if (status === "review" && selectedFor !== active.testId) {
    selectedFor = active.testId;
    selected = new Set(plan.filter((i) => outcomeOf(active, i.trial) === "skipped").map((i) => i.trial));
  }
  if (status !== "review" && !filling) { selected = new Set(); if (status !== "running" && status !== "paused") selectedFor = null; }
  const retaking = active?.phase === "retake";

  // what each grid cell shows: the live test, or (filling in) the finished session's record
  const stateOf = (trial) => fill?.record.tests.find((t) => t.trial === trial);
  const look = active ? { outcome: (n) => outcomeOf(active, n), tries: (n) => attemptsOf(active, n) }
    : filling ? { outcome: (n) => ({ recorded: "ok", followUp: "fu", skipped: "skipped" })[stateOf(n)?.state], tries: (n) => stateOf(n)?.attempts.length || 0 }
    : { outcome: () => undefined, tries: () => 0 };
  $("tFill").hidden = !filling || !selected.size;
  $("controlsTitle").textContent = filling && !selected.size ? "Session" : fill ? "Fill in" : "Test";    // a finished session: the fill-in choices appear once a test is ticked

  // the one main button changes with the state
  const main = filling ? (!selected.size ? "Tick tests to fill in or redo" : fillMode() === "followup" ? `Start follow-up session (${selected.size})` : `Fill in selected (${selected.size})`)
    : fill && status === "review" ? "Finish filling in"
    : { setup: "Start test", ready: "Start test", running: "Pause", paused: "Resume", done: "End session", review: "End session" }[status];
  $("tMain").textContent = main;
  $("tMain").disabled = filling && (busy || !selected.size);
  $("tMain").setAttribute("aria-busy", busy ? "true" : "false");
  $("tMain").className = "btn block" + (status === "review" && selected.size ? "" : " primary");
  const live = ["running", "paused"].includes(status);
  $("tSkip").hidden = $("tRepeat").hidden = $("tCancel").hidden = !live;
  $("tSkip").parentElement.hidden = !live;
  if (active?.pauseReason === "rest") $("tRepeat").hidden = true;   // the next test hasn't started: nothing to repeat
  $("tCancel").textContent = retaking ? "Stop repeating" : "Cancel test";
  $("tRetake").hidden = status !== "review";
  $("tRetake").disabled = busy || !selected.size;
  $("tRetake").className = "btn block" + (selected.size ? " primary" : "");
  $("tRetake").textContent = selected.size ? `Repeat selected (${selected.size})` : "Repeat selected";

  // the status card
  const total = active?.total || plan.length || trialsFor(eye);
  const results = (active?.results || []).filter((r) => r !== "-");
  const skipped = results.filter((r) => r === "skipped").length;
  const word = filling ? "Fill in a session" : { setup: "Not started", ready: "Ready to start", running: retaking ? "Repeating" : "Running", paused: active?.pauseReason === "rest" ? "Rest between eyes" : "Paused", done: "Test finished", review: "Main run finished" }[status];
  $("stateWord").textContent = word;
  $("statePill").textContent = h ? (h.online ? "Headset online" : "Headset off") : "No headset";
  $("statePill").className = "pill" + (h?.online ? " pos" : "");

  const current = active?.trial ? item(active.trial) : null;
  const where = current ? `${testWords(current)}${active.attempt > 1 ? `, attempt ${active.attempt}` : ""}` : "";
  let finding = "", note = "";
  if (!h) finding = "Pair a headset first. Headsets are managed from Home.";
  else if (filling) {
    const c = fill.record.completeness;
    const redo = [...selected].filter((n) => stateOf(n)?.state === "recorded").length;
    finding = `Session of ${fmtWhen(fill.record.started)}, ${eyeWord(eye).toLowerCase()}: ${c.recorded} of ${c.of} recorded, ${c.toFill.length} to fill. The ticked tests will run on ${h.name}${h.online ? "" : " (off or asleep now)"}.`;
    note = (fillMode() === "followup"
      ? "New session: its own folder with only the ticked tests, linked to this session."
      : "Same session: new attempts in the original folder (e.g. _a2). Earlier files are kept.")
      + (redo ? ` ${redo} ticked test${redo === 1 ? " is" : "s are"} already recorded and will be redone.` : "") + " Everything is written to the session log.";
  } else if (status === "setup" || status === "ready") {
    if (!h.online) finding = `${h.name} is off or asleep. Wake it, or choose another headset.`;
    else if (h.status !== "login" && h.participant !== person.id) {
      finding = `${h.name} is busy with ${h.participant}. Choose another headset, or end that session first.`;
      note = `Open ${h.participant}'s test to end it.`;
    } else finding = `Choose the eye, then start. ${eyeWord(eye)}${eye === "both" ? " (left eye first, a rest, then the right eye)" : ""}: ${total} tests, about ${howLong(total)} with a real headset. 6 smooth pursuit (sm), then 6 saccadic (sa) per eye.`;
  } else if (status === "running") {
    finding = retaking ? `Repeating: ${where}.` : `${where} · ${results.length} of ${total} done${skipped ? `, ${skipped} skipped` : ""}.`;
    note = "Pause keeps the place. Repeat test restarts this test as a new attempt.";
  } else if (status === "paused" && active.pauseReason === "rest") {
    finding = `The left eye is done. Rest, then Resume starts the right eye (${where}).`;
  } else if (status === "paused") {
    finding = `Paused on ${where}. Resume restarts it from its beginning.`;
  } else if (status === "review" && fill) {
    finding = `Filled in: ${results.filter((r) => r === "ok").length} of ${total} recorded in this session. Tick more tests to run, or Finish filling in.`;
    note = "Each run is saved as a new attempt; earlier files are kept.";
  } else if (status === "review") {
    finding = `All ${total} tests run${skipped ? `, ${skipped} skipped` : ""}. The test is saved. Tick tests in the grid to run them again, or end the session.`;
    note = "Skipped tests start ticked. Each repeat is saved as a new attempt; earlier files are kept.";
  } else if (status === "done") {
    finding = `All ${total} trials finished${skipped ? `, ${skipped} skipped` : ""}. The test is saved to ${person.name.split(" ")[0]}'s profile.`;
    note = "End session to free the headset for the next participant.";
  }
  $("finding").textContent = finding;
  $("tNote").textContent = note;

  const battery = h?.battery == null ? "Unknown" : `${Math.round(h.battery * 100)}<small>%</small>`;
  const facts = [
    ["Headset", h ? esc(h.name) : "—"],
    ["Eye", { left: "Left", right: "Right", both: "Both" }[eye]],
    ["Test", current && live ? `${current.test}<small> of ${perEye(eye, total)}</small>` : `—<small> of ${perEye(eye, total)}</small>`],
    ["Battery", battery],
  ];
  $("facts").innerHTML = facts.map(([k, v]) => `<div><dt>${k}</dt><dd>${v}</dd></div>`).join("");
  showTraces(sessionId || active?.testId, active?.attempts);       // the gaze graphs under the grid
  $("track").innerHTML = trackHTML(eye, plan, active, status, look, !busy && (status === "review" || filling));
  const ok = results.filter((r) => r === "ok").length;
  $("tSummary").textContent = filling ? `${fill.record.completeness.recorded} of ${fill.record.completeness.of} recorded · ${selected.size} ticked`
    : active && status !== "ready"
    ? `${ok} of ${total} recorded · ${skipped} skipped`
    : earlier ? `${earlier} earlier test${earlier === 1 ? "" : "s"} for ${person.name.split(" ")[0]}` : `First test for ${person.name.split(" ")[0]}`;
}

/** The trial grid: one row per eye, smooth 1-6 then saccadic 7-12. Teal = recorded, outline = skipped, ring = now.
 *  Cells sit at their test number from the plan, so a follow-up session with only some tests shows the others as
 *  dashed "not in this session". In review (or when choosing what to fill in) each cell is a button that ticks it. */
function trackHTML(eye, plan, active, status, look, pick) {
  const eyes = eye === "both" ? ["left", "right"] : [eye];
  const per = plan.length ? Math.max(TRIALS_PER_EYE, ...plan.map((i) => i.test)) : perEye(eye, active?.total || trialsFor(eye));
  const head = per === 12 ? `<div class="track-row track-head"><span></span><div class="groups"><span>Smooth pursuit (sm 1–6)</span><span>Saccadic (sa 1–6)</span></div></div>` : "";
  return head + eyes.map((e, row) => {
    const cells = [], short = (k) => (per === 12 && k > 6 ? k - 6 : k);      // 7-12 are saccadic 1-6
    const name = (k) => (per === 12 ? `${e} eye ${k > 6 ? "saccadic" : "smooth"} ${short(k)}` : `${e} eye test ${k}`);
    for (let k = 1; k <= per; k++) {
      const it = plan.length ? plan.find((i) => i.eye === e && i.test === k) : null;
      if (plan.length && !it) {
        cells.push(`<div class="cell none" role="listitem" aria-label="${name(k)}: not in this session"><span>${short(k)}</span></div>`);
        continue;
      }
      const n = it ? it.trial : row * per + k, r = look.outcome(n);
      const tries = look.tries(n);
      let cls = "cell", what = "to go";
      if (r === "ok") { cls += " ok"; what = "recorded"; }
      else if (r === "fu") { cls += " fu"; what = "recorded in a follow-up session"; }
      else if (r === "skipped") { cls += " skip"; what = "skipped"; }
      if (active && active.trial === n && ["running", "paused"].includes(status)) { cls += " now" + (status === "paused" ? " paused" : ""); what = "now"; }
      if (selected.has(n)) cls += " sel";
      const label = `${name(k)}: ${what}${tries > 1 ? `, ${tries} attempts` : ""}`;
      const text = `<span>${short(k)}${tries > 1 ? `<sup>×${tries}</sup>` : ""}</span>`;
      cells.push(pick
        ? `<button type="button" class="${cls}" data-trial="${n}" aria-pressed="${selected.has(n)}" aria-label="${label}. Repeat this test">${text}</button>`
        : `<div class="${cls}" role="listitem" aria-label="${label}">${text}</div>`);
    }
    const body = per === 12
      ? `<div class="groups"><div class="cells" role="list">${cells.slice(0, 6).join("")}</div><div class="cells" role="list">${cells.slice(6).join("")}</div></div>`
      : `<div class="cells" role="list">${cells.join("")}</div>`;
    return `<div class="track-row"><span class="meta">${e === "left" ? "Left" : "Right"} eye</span>${body}</div>`;
  }).join("");
}

// ---------------- buttons ----------------
$("tHeadset").addEventListener("change", (e) => { chosenId = e.target.value; render(); });
$("tEye").addEventListener("change", () => { render(); loadPlan(document.querySelector("#tEye input:checked").value); });
$("tFillMode").addEventListener("change", () => render());
$("tReason").addEventListener("change", () => { $("tReasonOther").hidden = $("tReason").value !== "other"; if (!$("tReasonOther").hidden) $("tReasonOther").focus(); });

$("track").addEventListener("click", (e) => {
  const cell = e.target.closest("button.cell");
  if (!cell) return;
  const n = Number(cell.dataset.trial);
  if (selected.has(n)) selected.delete(n); else selected.add(n);
  render();
});

$("tMain").addEventListener("click", async () => {
  const active = mine();
  if (fill && !active) {                       // fill in the finished session: reopen it, or a follow-up session
    const h = chosen();
    if (!h) return toast("Pair a headset first", { bad: true });
    const reason = $("tReason").value === "other" ? $("tReasonOther").value.trim() : $("tReason").value;
    if (!reason) { toast("Choose a reason first", { bad: true }); $("tReason").focus(); return; }
    const mode = fillMode();
    const ok = await send(`/api/tests/${encodeURIComponent(fill.id)}/fill`, { headset: h.id, trials: [...selected].sort((a, b) => a - b), reason, mode });
    if (ok && mode === "followup") { toast("Follow-up session started"); location.hash = `#/p/${person.id}/test`; }   // moves to the new session's address
    else if (ok) toast("Session reopened. The ticked tests run now.");
    return;
  }
  if (!active || active.status === "ready") {
    const h = chosen();
    if (!h) return toast("Pair a headset first", { bad: true });
    await send(`/api/participants/${person.id}/start`, { headset: h.id, eye: document.querySelector("#tEye input:checked").value });
    return;
  }
  const command = { running: "test.pause", paused: "test.resume", done: "session.end", review: "session.end" }[active.status];
  if (command === "session.end" && active.status === "review" && selected.size
      && !confirm(`End the session without repeating the ${selected.size} selected test${selected.size === 1 ? "" : "s"}?`)) return;
  const ok = await send(`/api/headsets/${active.id}/command`, { command });
  if (ok && command === "session.end") { toast("Session ended. The headset is free."); location.hash = `#/p/${person.id}`; }
});

$("tRetake").addEventListener("click", () => {
  const active = mine();
  if (active && selected.size) send(`/api/headsets/${active.id}/command`, { command: "test.retake", trials: [...selected].sort((a, b) => a - b) });
});

$("tSkip").addEventListener("click", () => {
  const active = mine();
  if (active) send(`/api/headsets/${active.id}/command`, { command: "test.skipTrial" });
});

$("tRepeat").addEventListener("click", () => {
  const active = mine();
  if (active) send(`/api/headsets/${active.id}/command`, { command: "test.repeatTrial" });
});

$("tCancel").addEventListener("click", async () => {
  const active = mine();
  if (!active) return;
  if (active.phase === "retake") {
    if (confirm("Stop repeating? The main run is already saved, and finished repeats are kept.")) send(`/api/headsets/${active.id}/command`, { command: "test.cancel" });
    return;
  }
  if (!confirm(`Cancel ${person.name}'s test? The headset returns to login. The trials done so far are saved as a cancelled test.`)) return;
  const ok = await send(`/api/headsets/${active.id}/command`, { command: "test.cancel" });
  if (ok) { toast("Test cancelled. What was done is saved."); location.hash = `#/p/${person.id}`; }
});
