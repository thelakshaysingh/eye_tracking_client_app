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
//
// 19 Dec 2026 (redesign): the buttons follow the headset's own list of commands it accepts now (`allowed`), the
// headset and eye are asked only before a run, and "Headset taken off" and "Headset offline" are states of their own.
//
// A new test (#/p/<ID>/test) moves to its session address as soon as the server gives it a testId.

import { $, TRIALS_PER_EYE, acuityText, api, ask, esc, eyeWord, fileLabel, fmtWhenInline, gridRow, headsetWords, kindNo, kpi, legend, pauseWord, perEye, sessionHref, setHTML, setTop, startPolling, toast, trialsFor } from "./core.js";
import { hideTraces, markTraces, showTraces } from "./traces.js";

// About how long one trial takes on the headset (1 s hold, 20 s path, 1 s hold, fades).
const SECONDS_PER_TRIAL = 25;
const howLong = (trials) => { const s = trials * SECONDS_PER_TRIAL; return s < 90 ? `${s} seconds` : `${Math.round(s / 60)} minutes`; };

let person = null;
let headsets = [];
let chosenId = null;     // the headset picked in the select
let busy = false;        // a button press is waiting for the server
const plans = {};        // eye -> the plan a new test would run (from the server)
let selected = new Set();   // the trials ticked for repeating: in review, or from a graph while the run goes on
let selectedFor = null;     // the testId `selected` belongs to
let fill = null;            // filling in a finished session: {id, record} (record = its session.json)
let sessionId = null;       // the session this page's address names (#/p/<ID>/s/<testId>), or null for a new test

const fillMode = () => document.querySelector("#tFillMode input:checked").value;   // reopen | followup

export async function show(pid, id = null) {
  person = null;
  fill = null;
  if (id !== sessionId) selected = new Set();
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
  if (!id) $("eye-left").checked = true;             // a new test never keeps the eye of the session shown before it
  person = pd.participant;
  setTop({ nav: mine() ? "" : "participants", back: { label: person.name, href: `#/p/${person.id}` }, here: rec ? `Session of ${fmtWhenInline(rec.started)}` : "New test" });
  $("tName").textContent = person.name;
  $("tSub").textContent = `${person.id} · visual acuity ${acuityText(person).replace(/^Not/, "not")}`;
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
    history.replaceState(null, "", sessionHref(person.id, sessionId));
    setTop({ nav: "", back: { label: person.name, href: `#/p/${person.id}` }, here: "Open session" });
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
const COMMAND = { running: "test.pause", paused: "test.resume", done: "session.end", review: "session.end" };    // the main button
/** "Left eye, saccadic 3" */
const shortWords = (item) => `${eyeWord(item.eye)}, ${item.kind} ${kindNo(item)}`;
const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;

function render() {
  const active = mine();               // the headset already testing this participant, if any
  const h = active || chosen();
  const status = active ? active.status : "setup";
  const filling = !!fill && !active;            // choosing what to fill in; the headset doesn't have the session yet
  if (active?.eye) $(`eye-${active.eye}`).checked = true;
  const eye = active?.eye || fill?.record.eye || document.querySelector("#tEye input:checked").value;
  const plan = active?.plan?.length ? active.plan : fill ? fill.record.tests : plans[eye] || [];

  // review: start with every skipped test ticked, once per test, and those added from their graphs during the run
  if (status === "review" && selectedFor !== active.testId) {
    selectedFor = active.testId;
    selected = new Set([...selected, ...plan.filter((i) => outcomeOf(active, i.trial) === "skipped").map((i) => i.trial)]);
  }
  const running = ["running", "paused", "confirmingCancel"].includes(status);
  if (status !== "review" && !filling && !running) { selected = new Set(); selectedFor = null; }

  // what each grid cell shows: the live test, or (filling in) the finished session's record
  const stateOf = (trial) => fill?.record.tests.find((t) => t.trial === trial);
  const look = active ? { outcome: (n) => outcomeOf(active, n), tries: (n) => attemptsOf(active, n) }
    : filling ? { outcome: (n) => ({ recorded: "ok", followUp: "fu", skipped: "skipped" })[stateOf(n)?.state], tries: (n) => stateOf(n)?.attempts.length || 0 }
    : { outcome: () => undefined, tries: () => 0 };
  const results = (active?.results || []).filter((r) => r !== "-");
  const view = { active, h, status, filling, eye, plan, stateOf,
    total: active?.total || plan.length || trialsFor(eye),
    done: results.length, ok: results.filter((r) => r === "ok").length, skipped: results.filter((r) => r === "skipped").length,
    retaking: active?.phase === "retake", offline: !!active && !active.online,
    current: active?.trial ? plan.find((i) => i.trial === active.trial) : null };

  document.querySelector('[data-screen="test"]').dataset.state = filling ? "fill" : status;      // phone.css
  drawStatus(view);
  drawControls(view);
  drawGrid(trackHTML(eye, plan, active, status, look, !busy && (status === "review" || filling)));
  showTraces(sessionId || active?.testId, active?.attempts);       // the gaze graphs under the grid
  markTraces({ now: ["running", "paused"].includes(status) && active.pauseReason !== "rest" ? active.trial : null, paused: status === "paused",
    repeating: view.retaking, selected, canPick: running || status === "review" || filling, later: running, toggle: tick });
}

/** The status card: a pill, a heading, one or two sentences, and four numbers. */
function drawStatus({ active, h, status, filling, eye, total, done, ok, skipped, retaking, offline, current }) {
  const name = current ? shortWords(current) : "", again = active?.attempt > 1 ? `, attempt ${active.attempt}` : "";
  const file = current ? fileLabel(current) : "";
  const c = filling ? fill.record.completeness : null;
  const left = howLong(Math.max(1, total - done));
  let kind = "", word, title, text;
  if (filling) {
    [kind, word] = c.complete ? ["", "Complete"] : ["fill", `${c.toFill.length} to fill`];
    title = `${fill.record.follows ? "Follow-up session" : "Session"} of ${fmtWhenInline(fill.record.started)}`;
    text = `${c.recorded} of ${c.of} recorded${c.inFollowUp ? `, ${c.inFollowUp} more in a follow-up` : ""}. `
      + (c.complete ? "Tick a test to redo it." : "The skipped and missing tests start ticked; tick others to redo them.");
  } else if (offline) {
    kind = "none"; word = "Headset offline"; title = `Waiting for ${h.name}`;
    text = `${h.lastSeen ? `Last heard from ${fmtWhenInline(h.lastSeen)}` : "No contact"}${current ? `, during ${shortWords(current).replace(/^./, (a) => a.toLowerCase())}` : ""}. The session stays open and the headset reconnects by itself.`;
  } else switch (status) {
    case "setup": case "ready":
      word = status === "ready" ? "Ready to start" : "Not started";
      title = !h ? "Pair a headset first" : status === "ready" ? "The headset is ready" : "Choose the headset and the eye";
      text = `${eye === "both" ? "Both eyes, left first, with a rest in between" : eyeWord(eye)}: ${total} tests, about ${howLong(total)} with a real headset. Each eye runs 6 smooth pursuit, then 6 saccadic.`;
      break;
    case "loading":
      word = "Getting ready"; title = `${h.name} is getting ready`; text = "It greets the participant and opens the test room. This takes a few seconds.";
      break;
    case "running":
      kind = "live"; word = retaking ? "Repeating" : "Running"; title = name + again;
      text = retaking ? `${file}. The main run is already saved.` : `${file} · ${done} of ${total} done${skipped ? `, ${skipped} skipped` : ""}. About ${left} left.`;
      break;
    case "paused":
      kind = "warnish"; word = pauseWord(active);
      if (active.pauseReason === "rest") { title = "Left eye done, time for a rest"; text = `Start the right eye when the participant is ready. It begins with ${file}.`; }
      else if (active.pauseReason === "headsetRemoved") { title = "The headset was taken off"; text = `${name} (${file}) stopped by itself. Put the headset back on, then Resume runs that test again from its beginning.`; }
      else { title = `Paused on ${name.replace(/^./, (a) => a.toLowerCase())}${again}`; text = `Resume runs ${file} again from its beginning.`; }
      break;
    case "review":
      word = fill ? "Filled in" : "Main run finished";
      title = fill ? `${ok} of ${total} recorded in this session` : `All ${total} tests run and saved`;
      text = `Tick tests in the grid to run them again, or ${fill ? "finish filling in" : "end the session"}.${skipped ? " Skipped tests start ticked." : ""}`;
      break;
    case "done":
      word = "Test finished"; title = `All ${total} tests run and saved`; text = "End the session to free the headset for the next participant.";
      break;
    case "confirmingCancel":
      kind = "warnish"; word = "Cancel asked"; title = "The participant pressed Cancel"; text = "The headset is asking them to confirm. The test goes on if they choose to keep going.";
      break;
    default:
      word = title = status; text = "";
  }
  $("statePill").className = `pill lg ${kind}`;
  setHTML($("statePill"), `${kind === "live" ? '<span class="dot"></span>' : ""}<span>${esc(word)}</span>`);
  $("stateWord").textContent = title;
  $("finding").textContent = text;
  $("tRecord").hidden = !sessionId;
  $("tDownload").hidden = !sessionId || !!active;         // not while it is open on a headset: it isn't complete yet
  if (sessionId) $("tDownload").dataset.download = sessionId;
  if (sessionId) $("tRecord").href = `${sessionHref(person.id, sessionId)}/record`;
  $("tMore").hidden = !sessionId;                         // phones: the same two, at the end of the page
  $("tRecord2").href = $("tRecord").href;
  $("tDownload2").hidden = $("tDownload").hidden;
  $("tDownload2").dataset.download = sessionId || "";

  const battery = h?.battery == null ? kpi("Battery", "—", "Unknown") : kpi("Battery", `${Math.round(h.battery * 100)}<small>%</small>`, h.battery < 0.3 ? "Charge soon" : "");
  const before = ["setup", "ready", "loading"].includes(status);
  setHTML($("facts"), filling
    ? kpi("Recorded", `${c.recorded}<small> / ${c.of}</small>`) + kpi("Skipped", c.skipped) + kpi("Not run", c.missing) + kpi("In a follow-up", c.inFollowUp)
    : before ? kpi("Tests", total) + kpi("About", `${Math.max(1, Math.round(total * SECONDS_PER_TRIAL / 60))}<small> min</small>`) + battery
    : kpi("Test", current && ["running", "paused"].includes(status) ? `${current.trial}<small> / ${total}</small>` : `${done}<small> / ${total}</small>`) + kpi("Recorded", ok) + kpi("Skipped", skipped) + battery);
}

/** The controls card: only what this state needs, and only enabled when the headset accepts it now. */
function drawControls({ active, h, status, filling, retaking, offline, stateOf }) {
  const n = selected.size, live = ["running", "paused"].includes(status), choosing = !active;      // choosing = nothing open on a headset
  const can = (command) => !busy && !!active?.online && (active.allowed || []).includes(command);
  const show = (id, on) => { $(id).hidden = !on; };

  // before a run: what to run on. The list is written only when it changed, so an open list stays open.
  setHTML($("tHeadset"), headsets.map((x) => `<option value="${esc(x.id)}">${esc(x.name)} · ${esc(headsetWords(x))}</option>`).join("") || `<option value="">No headsets paired</option>`);
  if (h) $("tHeadset").value = h.id;
  $("tHeadset").disabled = busy;
  show("tHeadsetField", choosing && (!filling || n));
  show("tEyeField", choosing && !filling);
  for (const r of document.querySelectorAll("#tEye input")) r.disabled = busy;
  show("tFill", filling && n);

  // why it can't start
  let notice = "", blocked = false;
  if (choosing && (!filling || n)) {
    if (!h) notice = "No headset is paired. Pair one on the Headsets page first.";
    else if (!h.online) notice = `${h.name} is off or asleep. Wake it, or choose another headset.`;
    else if (h.status === "inUse") notice = `${h.name} is in use by another doctor. Choose another headset.`;
    else if (h.status !== "login" && h.participant !== person.id) notice = `${h.name} is busy with ${h.participant}. Choose another headset, or end that session first.`;
    blocked = !!notice;
  } else if (offline) notice = "The buttons come back when the headset does.";
  show("tNotice", notice);
  if ($("tNotice").textContent !== notice) $("tNotice").textContent = notice;

  $("controlsTitle").textContent = filling ? (n ? `Fill in ${plural(n, "test")}` : "Fill in") : choosing ? "New test" : status === "review" ? (fill ? "Fill in more or finish" : "Repeat or finish") : "Controls";
  const rest = active?.pauseReason === "rest";
  $("tMain").textContent = filling ? (!n ? "Nothing ticked" : fillMode() === "followup" ? `Start follow-up session (${n})` : `Fill in selected (${n})`)
    : fill && status === "review" ? "Finish filling in"
    : rest ? "Start right eye"
    : { setup: "Start test", ready: "Start test", running: "Pause", paused: "Resume", done: "End session", review: "End session", loading: "Getting ready…", confirmingCancel: "Waiting for the participant" }[status] || "Please wait";
  $("tMain").disabled = filling ? busy || !n || blocked : choosing ? busy || blocked : status === "ready" ? busy || !active.online : !can(COMMAND[status]);
  $("tMain").setAttribute("aria-busy", busy ? "true" : "false");
  $("tMain").className = "btn lg" + (status === "review" && n ? "" : " primary");
  show("tRetake", status === "review");
  $("tRetake").disabled = !n || !can("test.retake");
  $("tRetake").className = "btn lg" + (n ? " primary" : "");
  $("tRetake").textContent = n ? `Repeat selected (${n})` : "Repeat selected";
  show("tClear", (status === "review" || filling) && n);

  show("tPair", live);
  show("tRepeat", !rest);                       // resting: the next test hasn't started, so there is nothing to repeat
  $("tPair").className = rest ? "" : "btn-pair";
  $("tSkip").disabled = !can("test.skipTrial");
  $("tRepeat").disabled = !can("test.repeatTrial");
  show("tCancel", live || status === "confirmingCancel");
  $("tCancel").textContent = retaking ? "Stop repeating…" : "Cancel test…";
  $("tCancel").disabled = !can("test.cancel");

  const redo = [...selected].filter((t) => stateOf(t)?.state === "recorded").length;
  const note = filling ? (!n ? "Tick tests in the grid to run them now."
      : (fillMode() === "followup" ? "A follow-up session with only the ticked tests, linked to this one." : "New recordings go in this session's folder.")
        + (redo ? ` ${plural(redo, "ticked test")} ${redo === 1 ? "is" : "are"} already recorded: the new recording overwrites the old one.` : ""))
    : live && n ? `${plural(n, "test")} added to repeat. ${n === 1 ? "It starts" : "They start"} ticked when ${retaking ? "these repeats are" : "the run is"} finished.`
    : status === "running" ? "Pause stops this test now; Resume runs it again from its beginning. Repeat starts it over as a new attempt."
    : status === "review" ? "A repeat overwrites the earlier recording of that test. If it is skipped, the earlier one stays." : "";
  if ($("tNote").textContent !== note) $("tNote").textContent = note;
  show("tNote", note);
  show("tConn", !!active);
  if (active) setHTML($("tConn"), [["Headset", active.name], ["Eyes", { left: "Left", right: "Right", both: "Both" }[active.eye] || "—"], ["Connection", active.online ? "Online" : "Offline"]]
    .map(([k, v]) => `<dt class="note">${k}</dt><dd>${esc(v)}</dd>`).join(""));
}

/** Writes the grid when it changed, and keeps the keyboard focus on the same cell. */
function drawGrid({ html, kinds }) {
  const focused = document.activeElement?.closest?.("#track") ? document.activeElement.dataset.trial : null;
  setHTML($("track"), html);
  if (focused) $("track").querySelector(`[data-trial="${focused}"]`)?.focus();
  setHTML($("tLegend"), legend(kinds));
}

/** The trial grid: one row per eye, smooth 1-6 then saccadic 7-12. Green = recorded, orange = skipped, outline = now.
 *  Cells sit at their test number from the plan, so a follow-up session with only some tests shows the others as
 *  dashed "not in this session". In review (or when choosing what to fill in) each cell is a button that ticks it. */
function trackHTML(eye, plan, active, status, look, pick) {
  const eyes = eye === "both" ? ["left", "right"] : [eye], kinds = new Set();
  const per = plan.length ? Math.max(TRIALS_PER_EYE, ...plan.map((i) => i.test)) : perEye(eye, active?.total || trialsFor(eye));
  const head = per === 12 ? `<div class="grid-row two-groups head" aria-hidden="true"><span></span><span>Smooth pursuit (sm 1–6)</span><span>Saccadic (sa 1–6)</span></div>` : "";
  const rows = eyes.map((e, row) => {
    const cells = [], short = (k) => (per === 12 && k > 6 ? k - 6 : k);      // 7-12 are saccadic 1-6
    const name = (k) => (per === 12 ? `${eyeWord(e)}, ${k > 6 ? "saccadic" : "smooth"} ${short(k)}` : `${eyeWord(e)}, test ${k}`);
    for (let k = 1; k <= per; k++) {
      const it = plan.length ? plan.find((i) => i.eye === e && i.test === k) : null;
      if (plan.length && !it) {
        kinds.add("none");
        cells.push(`<span class="cell none" role="listitem" aria-label="${name(k)}: not in this session">${short(k)}</span>`);
        continue;
      }
      const n = it ? it.trial : row * per + k, tries = look.tries(n);
      let [cls, what] = { ok: ["ok", "recorded"], fu: ["fu", "recorded in a follow-up session"], skipped: ["skip", "skipped"] }[look.outcome(n)] || ["todo", "not run"];
      if (active && active.trial === n && ["running", "paused"].includes(status)) { cls = "now"; what = "now"; }
      kinds.add(cls);
      const label = `${name(k)}: ${what}${tries > 1 ? `, ${tries} attempts` : ""}`, text = `${short(k)}${tries > 1 ? `<sup>×${tries}</sup>` : ""}`;
      cells.push(pick
        ? `<button type="button" class="cell ${cls}" data-trial="${n}" aria-pressed="${selected.has(n)}" aria-label="${label}. Run again">${text}</button>`
        : `<span class="cell ${cls}${cls === "now" && status === "paused" ? " paused" : ""}" role="listitem" aria-label="${label}">${text}</span>`);
    }
    return gridRow(e === "left" ? "Left" : "Right", cells, pick ? ` role="group" aria-label="${eyeWord(e)}"` : ` role="list" aria-label="${eyeWord(e)}"`);
  }).join("");
  return { html: head + rows, kinds };
}

// ---------------- buttons ----------------
$("tHeadset").addEventListener("change", (e) => { chosenId = e.target.value; render(); });
$("tEye").addEventListener("change", () => { render(); loadPlan(document.querySelector("#tEye input:checked").value); });
$("tFillMode").addEventListener("change", () => render());
$("tReason").addEventListener("change", () => { $("tReasonOther").hidden = $("tReason").value !== "other"; if (!$("tReasonOther").hidden) $("tReasonOther").focus(); });

/** Ticks or unticks a test to run again (a grid cell, or the button in its enlarged graph). */
function tick(n) {
  if (selected.has(n)) selected.delete(n); else selected.add(n);
  render();
}
/** The server took these: they are running now, so they aren't waiting any more. */
function sent(trials) { for (const t of trials) selected.delete(t); render(); }

$("track").addEventListener("click", (e) => {
  const cell = e.target.closest("button.cell");
  if (cell) tick(Number(cell.dataset.trial));
});
$("tClear").addEventListener("click", () => { selected = new Set(); render(); });

$("tMain").addEventListener("click", async () => {
  const active = mine();
  if (fill && !active) {                       // fill in the finished session: reopen it, or a follow-up session
    const h = chosen();
    if (!h) return toast("Pair a headset first", { bad: true });
    const reason = $("tReason").value === "other" ? $("tReasonOther").value.trim() : $("tReason").value;
    if (!reason) { toast("Choose a reason first", { bad: true }); $("tReason").focus(); return; }
    const mode = fillMode();
    const trials = [...selected].sort((a, b) => a - b);
    const ok = await send(`/api/tests/${encodeURIComponent(fill.id)}/fill`, { headset: h.id, trials, reason, mode });
    if (ok) sent(trials);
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
  const command = COMMAND[active.status];
  if (!command) return;
  if (command === "session.end" && active.status === "review" && selected.size
      && !await ask("End without repeating?", `${plural(selected.size, "ticked test")} will not be run again now. You can still fill in later from the profile.`, "End session", "Keep session open")) return;
  const ok = await send(`/api/headsets/${active.id}/command`, { command });
  if (ok && command === "session.end") { toast("Session ended. The headset is free."); location.hash = `#/p/${person.id}`; }
});

$("tRetake").addEventListener("click", async () => {
  const active = mine(), trials = [...selected].sort((a, b) => a - b);
  if (active && trials.length && await send(`/api/headsets/${active.id}/command`, { command: "test.retake", trials })) sent(trials);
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
    if (await ask("Stop repeating?", "The main run is already saved, and finished repeats are kept.", "Stop repeating", "Keep repeating")) send(`/api/headsets/${active.id}/command`, { command: "test.cancel" });
    return;
  }
  if (!await ask(`Cancel ${person.name}'s test?`, "The headset returns to login. The trials done so far are saved as a cancelled test.", "Cancel test", "Keep testing")) return;
  const ok = await send(`/api/headsets/${active.id}/command`, { command: "test.cancel" });
  if (ok) { toast("Test cancelled. What was done is saved."); location.hash = `#/p/${person.id}`; }
});
