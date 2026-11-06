// Run a test for one participant: choose a headset and an eye, start, then watch the trials.
// While a test runs the page asks the server for news every second.

import { $, acuityText, api, esc, eyeWord, fillAvatar, headsetWords, setTop, startPolling, toast, trialsFor } from "./core.js";

let person = null;
let headsets = [];
let chosenId = null;     // the headset picked in the select
let busy = false;        // a button press is waiting for the server
let earlier = 0;         // how many tests this participant already has

export async function show(pid) {
  person = null;
  const [pd, hd] = await Promise.all([api("GET", `/api/participants/${pid}`), api("GET", "/api/headsets")]);
  if (!pd || !hd) { location.replace("#/participants"); return; }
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
  startPolling(refresh, 1000);
}

const mine = () => headsets.find((h) => h.participant === person?.id && h.status !== "login");
const chosen = () => headsets.find((h) => h.id === chosenId);

async function refresh() {
  if (busy || !person) return;
  const before = mine()?.status;
  const hd = await api("GET", "/api/headsets");
  if (!hd) return;
  headsets = hd.headsets;
  if (before === "running" && mine()?.status === "done") toast("Test finished and saved to the profile");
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

// ---------------- drawing ----------------
function render() {
  const active = mine();               // the headset already testing this participant, if any
  const h = active || chosen();

  // the headset select: locked to the active headset while a test runs
  $("tHeadset").innerHTML = headsets.map((x) => `<option value="${esc(x.id)}"${x.id === h?.id ? " selected" : ""}>${esc(x.name)} · ${esc(headsetWords(x))}</option>`).join("")
    || `<option value="">No headsets paired</option>`;
  $("tHeadset").disabled = !!active || busy;

  const status = active ? active.status : "setup";
  for (const r of document.querySelectorAll("#tEye input")) r.disabled = !!active || busy;
  if (active?.eye) $(`eye-${active.eye}`).checked = true;
  const eye = active?.eye || document.querySelector("#tEye input:checked").value;

  // the one main button changes with the state
  const main = { setup: "Start test", ready: "Start test", running: "Pause", paused: "Resume", done: "End session" }[status];
  $("tMain").textContent = main;
  $("tMain").setAttribute("aria-busy", busy ? "true" : "false");
  $("tSkip").hidden = $("tCancel").hidden = !["running", "paused"].includes(status);

  // the status card
  const total = active?.total || trialsFor(eye);
  const results = active?.results || [];
  const skipped = results.filter((r) => r === "skipped").length;
  const word = { setup: "Not started", ready: "Ready to start", running: "Running", paused: "Paused", done: "Test finished" }[status];
  $("stateWord").textContent = word;
  $("statePill").textContent = h ? (h.online ? "Headset online" : "Headset off") : "No headset";
  $("statePill").className = "pill" + (h?.online ? " pos" : "");

  let finding = "", note = "";
  if (!h) finding = "Pair a headset first. Headsets are managed from Home.";
  else if (status === "setup" || status === "ready") {
    if (!h.online) finding = `${h.name} is off or asleep. Wake it, or choose another headset.`;
    else if (h.status !== "login" && h.participant !== person.id) {
      finding = `${h.name} is busy with ${h.participant}. Choose another headset, or end that session first.`;
      note = `Open ${h.participant}'s test to end it.`;
    } else finding = `Choose the eye, then start. ${eyeWord(eye)}: ${total} trials, about ${Math.round(total * 10 / 60)} minutes with a real headset.`;
  } else if (status === "running") {
    finding = `${trialEye(active)} eye, trial ${((active.trial - 1) % 12) + 1} of 12 · ${results.length} of ${total} done${skipped ? `, ${skipped} skipped` : ""}.`;
    note = "Pause keeps the place. Resume restarts the current trial from its beginning.";
  } else if (status === "paused") {
    finding = `Paused on ${trialEye(active).toLowerCase()} eye trial ${((active.trial - 1) % 12) + 1}. Resume restarts it from its beginning.`;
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
    ["Trial", active && status !== "done" ? `${active.trial}<small> of ${total}</small>` : `—<small> of ${total}</small>`],
    ["Battery", battery],
  ];
  $("facts").innerHTML = facts.map(([k, v]) => `<div><dt>${k}</dt><dd>${v}</dd></div>`).join("");
  $("track").innerHTML = trackHTML(eye, active, status);
  const ok = results.filter((r) => r === "ok").length;
  $("tSummary").textContent = active && status !== "ready"
    ? `${ok} of ${total} recorded · ${skipped} skipped`
    : earlier ? `${earlier} earlier test${earlier === 1 ? "" : "s"} for ${person.name.split(" ")[0]}` : `First test for ${person.name.split(" ")[0]}`;
}

const trialEye = (h) => (h.eye === "both" ? (h.trial <= 12 ? "Left" : "Right") : h.eye === "left" ? "Left" : "Right");

/** The big trial track: 12 cells per eye. Teal = recorded, outline = skipped, ring = now. */
function trackHTML(eye, active, status) {
  const eyes = eye === "both" ? ["left", "right"] : [eye];
  return eyes.map((e, row) => {
    let cells = "";
    for (let k = 1; k <= 12; k++) {
      const n = row * 12 + k, r = active?.results[n - 1];
      let cls = "cell", what = "to go";
      if (r === "ok") { cls += " ok"; what = "recorded"; }
      else if (r === "skipped") { cls += " skip"; what = "skipped"; }
      else if (active && active.trial === n && ["running", "paused"].includes(status)) { cls += " now" + (status === "paused" ? " paused" : ""); what = "now"; }
      cells += `<div class="${cls}" role="listitem" aria-label="${e} eye trial ${k}: ${what}">${k}</div>`;
    }
    return `<div class="track-row"><span class="meta">${e === "left" ? "Left" : "Right"} eye</span><div class="cells" role="list">${cells}</div></div>`;
  }).join("");
}

// ---------------- buttons ----------------
$("tHeadset").addEventListener("change", (e) => { chosenId = e.target.value; render(); });
$("tEye").addEventListener("change", render);

$("tMain").addEventListener("click", async () => {
  const active = mine();
  if (!active || active.status === "ready") {
    const h = chosen();
    if (!h) return toast("Pair a headset first", { bad: true });
    await send(`/api/participants/${person.id}/start`, { headset: h.id, eye: document.querySelector("#tEye input:checked").value });
    return;
  }
  const command = { running: "test.pause", paused: "test.resume", done: "session.end" }[active.status];
  const ok = await send(`/api/headsets/${active.id}/command`, { command });
  if (ok && command === "session.end") { toast("Session ended. The headset is free."); location.hash = `#/p/${person.id}`; }
});

$("tSkip").addEventListener("click", () => {
  const active = mine();
  if (active) send(`/api/headsets/${active.id}/command`, { command: "test.skipTrial" });
});

$("tCancel").addEventListener("click", async () => {
  const active = mine();
  if (!active || !confirm(`Cancel ${person.name}'s test? The headset returns to login. The trials done so far are saved as a cancelled test.`)) return;
  const ok = await send(`/api/headsets/${active.id}/command`, { command: "test.cancel" });
  if (ok) { toast("Test cancelled. What was done is saved."); location.hash = `#/p/${person.id}`; }
});
