// The admin console (19 Dec 2026): what is going on, the doctors' accounts, the headsets and the account log.
// The server's answers (admin.py) hold participant IDs and counts, never names or recordings.
// Screens:  #/  overview · #/doctors · #/doctors/<username> · #/headsets · #/log (?kind=Account)

import { $, api, ask, avatar, esc, fmtDate, fmtToday, fmtWhen, fmtWhenInline, initTheme, kpi, pauseWord, pill, setHTML, setTop, startPolling, state, stopPolling, toast, whenSignedOut } from "../js/core.js";
import { initPhone } from "../js/phone.js";

const icon = (id) => `<svg width="18" height="18" aria-hidden="true"><use href="#${id}"/></svg>`;
const ADD = `<button class="btn primary" type="button" data-do="add">${icon("i-plus")}Add doctor</button>`;
const head = (title, sub, extra = "") => `<header class="head-row"><div class="grow"><h1 class="headline">${title}</h1><p class="sub">${sub}</p></div>${extra}</header>`;
const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
const shortDay = new Intl.DateTimeFormat(navigator.languages?.length ? navigator.languages : "en-GB", { day: "numeric", month: "short" });
const enc = encodeURIComponent;
const doctorHref = (u) => `#/doctors/${enc(u)}`;
/** The same initials and colour everywhere; "Dr" is not part of them. */
const face = (d) => avatar({ id: d.username.replace(/\D/g, "") || String(d.username.charCodeAt(0)), name: d.name.replace(/^Dr\.?\s+/i, "") || d.name }, "sm");
const statusOf = (d) => (!d.active ? pill("none", "Disabled") : d.signedIn ? pill("live", "Signed in") : d.lastActive ? pill("", "Signed out") : pill("fill", "Never signed in"));
const share = (d) => (d.planned ? `${Math.round((100 * d.recorded) / d.planned)} %` : "—");
const logRows = (rows) => rows.map((r) => `<li><span class="note small num log-when">${esc(fmtWhen(r.at))}</span><span class="who"><strong>${esc(r.text)}</strong><span class="note small">${esc(r.by || "not signed in")} · ${esc(r.kind)}</span></span></li>`).join("")
  || `<li class="note">Nothing yet</li>`;
const doing = (h) => (!h.online ? "Headset offline" : { loading: "Getting ready", ready: "Ready to start", running: "Running", paused: pauseWord(h), review: "Choosing repeats", done: "Finished", confirmingCancel: "Cancel asked" }[h.status] || h.status);
const progress = (h) => (h.trial && ["running", "paused"].includes(h.status) ? `test ${h.trial} of ${h.total}` : "");

let shown = {};              // what the screen was drawn from: the buttons look things up here
/** A screen's answer. Applied only if that screen is still the open one (route). */
const view = (html, data, top = null) => ({ html, data, top });
let drawing = 0;             // a slow answer for a screen that was left is dropped

// ---------------- the screens ----------------
async function overview() {
  const o = await api("GET", "/api/admin/overview");
  if (!o) return null;
  const go = { doctor: (a) => [doctorHref(a.username), "Open"], log: () => ["#/log?kind=Sign-in", "See log"], headset: () => ["#/headsets", "See headsets"] };
  const attention = o.attention.map((a) => {
    const text = `<span class="who"><strong>${esc(a.text)}</strong>${a.at ? `<span class="note small">${esc(fmtWhen(a.at))}</span>` : ""}</span>`;
    if (a.kind === "oldData") return `<li>${text}<button class="btn soft sm" type="button" data-do="add" data-u="${esc(a.username)}">Create</button></li>`;
    const [href, label] = go[a.kind](a);
    return `<li>${text}<a class="btn soft sm" href="${href}">${label}</a></li>`;
  }).join("");
  return view(head("Overview", `${fmtToday()} · what is happening across all doctors`, ADD)
    + `<section class="card" aria-label="Numbers"><div class="kpis">${kpi("Doctors signed in", `${o.signedIn}<small> / ${o.active}</small>`, "active accounts")}${kpi("Sessions open now", o.open.length, `${plural(o.headsetsOnline, "headset")} online`)}${kpi("Sessions this week", o.thisWeek, `${o.lastWeek} last week`)}${kpi("Tests to fill in", o.toFill, "skipped or not run")}</div></section>
    <section class="card" aria-labelledby="on"><h2 class="h2" id="on">Open now</h2>${o.open.length ? `<div class="table-wrap" tabindex="0" role="region" aria-labelledby="on"><table class="table full"><thead><tr><th scope="col">Doctor</th><th scope="col">Participant</th><th scope="col">Headset</th><th scope="col">Progress</th><th scope="col">Since</th><th scope="col"><span class="sr">Action</span></th></tr></thead><tbody>${o.open.map((h) => `<tr class="still"><td><strong>${esc(o.names[h.doctor] || "No doctor yet")}</strong></td><td class="num">${esc(h.participant)}</td><td>${esc(h.headsetName)}</td><td>${pill(h.online && h.status === "running" ? "live" : "fill", doing(h))} <span class="num">${progress(h)}</span></td><td class="num" data-l="Since">${h.since ? esc(fmtWhen(h.since)) : "—"}</td><td><button class="btn sm danger" type="button" data-do="end" data-id="${esc(h.headset)}">End session…</button></td></tr>`).join("")}</tbody></table></div>` : `<div class="empty"><b>No session is open</b></div>`}</section>
    <div class="row"><section class="card flat" aria-labelledby="na"><h2 class="h2" id="na">Needs attention</h2><ul class="list">${attention || `<li class="note">Nothing right now</li>`}</ul></section>
    <section class="card flat" aria-labelledby="la"><div class="card-head"><h2 class="h2" id="la">Latest activity</h2><a class="end note" href="#/log">View all</a></div><ul class="list">${logRows(o.log)}</ul></section></div>`, { open: o.open, names: o.names });
}

async function doctors() {
  const data = await api("GET", "/api/admin/doctors");
  if (!data) return null;
  const list = data.doctors;
  return view(head("Doctors", plural(list.filter((d) => d.active).length, "active account"), ADD)
    + `<section class="card" aria-label="Doctors">${list.length ? `<div class="table-wrap" tabindex="0" role="region" aria-label="Doctors table"><table class="table full"><thead><tr><th scope="col">Doctor</th><th scope="col">Status</th><th scope="col">Last active</th><th scope="col">Participants</th><th scope="col">Sessions this week</th><th scope="col">Tests recorded</th><th scope="col">To fill in</th></tr></thead><tbody>${list.map((d) => `<tr data-go="${doctorHref(d.username)}"><td><span class="name">${face(d)}<span><a href="${doctorHref(d.username)}">${esc(d.name)}</a><br><span class="note small">${esc(d.username)}</span></span></span></td><td>${statusOf(d)}</td><td data-l="Last active">${esc(fmtWhen(d.lastActive))}</td><td class="num" data-l="Participants">${d.participants}</td><td class="num" data-l="Sessions this week">${d.weeks[d.weeks.length - 1]}</td><td class="num" data-l="Recorded">${share(d)}</td><td class="num" data-l="To fill in">${d.toFill || "—"}</td></tr>`).join("")}</tbody></table></div>`
      : `<div class="empty" style="display: flex"><b>No doctors yet</b><span>Each doctor signs in with their own account and sees only their own participants.</span></div>`}</section>`, { doctors: list });
}

async function doctor(username) {
  const data = await api("GET", `/api/admin/doctors/${enc(username)}`);
  if (!data) { location.replace("#/doctors"); return null; }
  const d = data.doctor, max = Math.max(1, ...d.weeks);
  const weeks = d.weeks.map((n, i) => `<div><span class="num">${n}</span><i style="height: ${(n / max) * 100}px"></i><span class="note small">${esc(shortDay.format(new Date(`${data.weekStarts[i]}T12:00`)))}</span></div>`).join("");
  return view(head(esc(d.name), `${esc(d.username)} · account made ${esc(fmtDate(data.createdAt))} · ${d.lastActive ? `last active ${esc(fmtWhenInline(d.lastActive))}` : "has not signed in yet"}`, statusOf(d))
    + `<div class="row"><section class="card wide" aria-label="Numbers"><div class="kpis">${kpi("Participants", d.participants, "added by this doctor")}${kpi("Sessions", d.weeks[d.weeks.length - 1], "this week")}${kpi("Recorded", share(d), `${plural(d.toFill, "test")} to fill in`)}</div>
      <h2 class="h2">Sessions per week, by Monday</h2><div class="bars" role="img" aria-label="Sessions per week, last 8 weeks: ${d.weeks.join(", ")}">${weeks}</div></section>
    <aside class="card flat controls" aria-labelledby="ac"><h2 class="h2" id="ac">Account</h2><button class="btn" type="button" data-do="password" data-u="${esc(d.username)}">Set new password…</button><button class="btn" type="button" data-do="rename" data-u="${esc(d.username)}">Change shown name…</button><button class="btn" type="button" data-do="signout" data-u="${esc(d.username)}"${d.signedIn ? "" : " disabled"}>Sign out now</button><button class="btn ${d.active ? "danger" : "primary"}" type="button" data-do="active" data-u="${esc(d.username)}">${d.active ? "Disable account…" : "Enable account"}</button><p class="note small">Accounts are disabled, never deleted, so the logs keep their names.</p></aside></div>
    <div class="row"><section class="card flat" aria-labelledby="pp"><h2 class="h2" id="pp">Participants</h2>${data.participants.length ? `<ul class="list">${data.participants.map((p) => `<li><span class="who"><strong class="num">${esc(p.id)}</strong><span class="note small">${plural(p.sessions, "session")}${p.last ? ` · last ${esc(fmtWhenInline(p.last))}` : ""}</span></span>${p.toFill ? pill("fill", `${p.toFill} to fill`) : p.planned ? pill("", "Complete") : p.sessions ? pill("none", "No plan stored") : pill("none", "No tests")}</li>`).join("")}</ul>` : `<div class="empty"><b>No participants yet</b><span>They appear here when the doctor adds them.</span></div>`}</section>
    <section class="card flat" aria-labelledby="ra"><h2 class="h2" id="ra">Recent activity</h2><ul class="list">${logRows(data.log)}</ul></section></div>`, { doctors: [d] }, { back: { label: "Doctors", href: "#/doctors" }, here: d.name });
}

async function headsets() {
  const [hd, dd] = await Promise.all([api("GET", "/api/headsets"), api("GET", "/api/admin/doctors")]);
  if (!hd || !dd) return null;
  const names = Object.fromEntries(dd.doctors.map((d) => [d.username, d.name]));
  const card = (h) => {
    const open = h.doctor !== null, typed = !open && h.online && h.status !== "login", pct = h.battery == null ? null : Math.round(h.battery * 100);
    return `<article class="card flat"><div class="card-head"><h2 class="h2" style="overflow-wrap: anywhere">${esc(h.name)}</h2><span class="end">${!h.online ? pill("none", "Off or asleep") : open || typed ? pill("live", "In a session") : pill("", "Ready")}</span></div>
      <p class="plain">${open ? `${esc(names[h.doctor] || "No doctor yet")} with ${esc(h.participant)}` : typed ? "In use, not started from this website" : "Nobody is using it"}</p>
      <p class="note">${h.online ? (pct == null ? "Battery unknown" : `Battery ${pct} %${pct < 30 ? ", charge soon" : ""}`) : h.lastSeen ? `Last seen ${esc(fmtWhenInline(h.lastSeen))}` : "Never connected"}</p>
      ${h.online && pct != null ? `<div class="meter${pct < 30 ? " low" : ""}" aria-hidden="true"><span style="width: ${pct}%"></span></div>` : ""}
      <div class="toolbar"><button class="btn sm" type="button" data-do="hsName" data-id="${esc(h.id)}">Rename…</button><button class="btn sm danger" type="button" data-do="unpair" data-id="${esc(h.id)}"${open ? " disabled" : ""}>Unpair…</button></div></article>`;
  };
  return view(head("Headsets", `Shared by all doctors · ${hd.headsets.length} paired`, `<button class="btn primary" type="button" data-do="pair">Pair a headset</button>`)
    + `<div class="cards">${hd.headsets.map(card).join("") || `<div class="empty" style="display: flex"><b>No headsets paired</b><span>Open the app on the Quest and type the code it shows.</span></div>`}</div>`, { headsets: hd.headsets });
}

async function log(kind) {
  const data = await api("GET", `/api/admin/log?kind=${enc(kind)}`);
  if (!data) return null;
  return view(head("Activity log", "Every sign-in, account change, session start and download. Never edited.")
    + `<section class="card" aria-label="Log"><div class="seg wrap" role="radiogroup" aria-label="Show">${["", ...data.kinds].map((k) => `<label><input type="radio" name="kind" value="${k}"${k === kind ? " checked" : ""}>${k || "All"}</label>`).join("")}</div>
      <ul class="list" id="logList">${logRows(data.log)}</ul>${data.more ? `<button class="btn sm" type="button" data-do="older" data-kind="${esc(kind)}">Show older</button>` : ""}</section>`, { log: data.log });
}

// ---------------- which screen ----------------
const routes = [
  [/^#?\/?$/, "overview", overview, 5000],
  [/^#\/doctors$/, "doctors", doctors, 15000],
  [/^#\/doctors\/([^/?]+)$/, "doctors", (m) => doctor(decodeURIComponent(m[1])), 15000],
  [/^#\/headsets$/, "headsets", headsets, 5000],
  [/^#\/log(?:\?kind=([\w-]*))?$/, "log", (m) => log(m[1] || ""), 0],
];

async function route() {
  stopPolling();
  const hash = location.hash || "#/", found = routes.map(([p, ...rest]) => [hash.match(p), ...rest]).find(([m]) => m);
  if (!found) { location.replace("#/"); return; }
  const [m, nav, draw, every] = found, mine = ++drawing;
  const redraw = async () => {
    const screen = await draw(m);
    if (!screen || mine !== drawing) return;
    shown = screen.data;
    setTop({ nav, ...screen.top });
    setHTML($("screen"), screen.html);
  };
  await redraw();
  if (mine !== drawing) return;
  window.scrollTo(0, 0);
  if (every) startPolling(redraw, every);
  again = redraw;
}
let again = route;

// ---------------- the forms, in one dialog ----------------
/** A form in the dialog. onSave gets the inputs' values and returns an error {error, field}, or null to close. */
function openForm(title, body, yes, onSave) {
  const d = $("dlg");
  d.innerHTML = `<form novalidate><h2 id="dlgTitle">${title}</h2>${body}<p class="alert" id="dlgError" role="alert" hidden></p><menu><button class="btn" type="button" data-do="close">Cancel</button><button class="btn primary" type="submit">${yes}</button></menu></form>`;
  const form = d.querySelector("form");
  form.onsubmit = async (e) => {
    e.preventDefault();
    const fail = (text, field) => { $("dlgError").textContent = text; $("dlgError").hidden = false; form.elements[field]?.focus(); };
    const values = Object.fromEntries([...form.elements].filter((x) => x.name).map((x) => [x.name, x.type === "checkbox" ? x.checked : x.value.trim()]));
    const button = form.querySelector('[type="submit"]');
    button.disabled = true;
    const problem = await onSave(values);
    button.disabled = false;
    if (problem?.error) fail(`${problem.error}.`, problem.field);
  };
  if (!d.open) d.showModal();
  form.querySelector("input")?.focus();
}
/** Shown once, so the admin can hand it over. Escape can't close it by accident. */
function showDetails(title, name, username, password) {
  const d = $("dlg");
  d.innerHTML = `<h2 id="dlgTitle">${title}</h2><p>Give ${esc(name)} these details yourself. The password can't be shown again after you close this.</p><p class="secret">${esc(username)}<br>${esc(password)}</p><menu><button class="btn primary" type="button" data-do="close">Done</button></menu>`;
  if (!d.open) d.showModal();
}
$("dlg").addEventListener("cancel", (e) => { if ($("dlg").querySelector(".secret")) e.preventDefault(); });
$("dlg").addEventListener("close", () => { $("dlg").innerHTML = ""; });

const passwordField = `<label class="field">Password<input class="input" name="password" maxlength="72" autocomplete="off" autocapitalize="none" spellcheck="false" placeholder="At least 12 characters"></label>
  <button class="btn sm" type="button" data-do="suggest" style="margin: -4px 0 16px">Suggest one</button>
  <label class="check"><input type="checkbox" name="mustChange" checked>Ask the doctor to choose their own at first sign-in</label>`;
/** Three groups of four from 31 letters and digits that can't be mistaken for each other, about 59 bits. */
function suggestion() {
  const letters = "abcdefghjkmnpqrstuvwxyz23456789", out = [];
  while (out.length < 12) for (const b of crypto.getRandomValues(new Uint8Array(24))) if (b < 248 && out.length < 12) out.push(letters[b % 31]);
  return out.join("").replace(/(.{4})(?=.)/g, "$1-");
}
/** Sends a change; on success redraws. Returns the server's answer, with its error if it refused. */
async function change(method, path, body) {
  const data = await api(method, path, body);
  if (data && !data.error) again();
  return data || { error: "Not saved. Try again" };
}
const byName = (u) => shown.doctors?.find((d) => d.username === u);

const actions = {
  close() { $("dlg").close(); },
  suggest(b) { b.closest("form").elements.password.value = suggestion(); },
  async add(b) {
    const list = (await api("GET", "/api/admin/doctors"))?.doctors;
    if (!list) return;
    let n = 1;
    while (list.some((d) => d.username === `doctor${n}`)) n++;
    openForm("Add doctor", `<label class="field">Name<input class="input" name="name" maxlength="60" autocomplete="off" placeholder="Dr Asha Rao"></label>
      <label class="field">Username<input class="input" name="username" maxlength="30" autocomplete="off" autocapitalize="none" spellcheck="false" value="${esc(b.dataset.u || `doctor${n}`)}"></label>
      <p class="note small" style="margin: -8px 0 16px">Also the name of the doctor's folder, so it never changes.</p>${passwordField}`, "Create account", async (v) => {
      const data = await change("POST", "/api/admin/doctors", v);
      if (data.error) return data;
      showDetails("Account created", v.name, data.username, v.password);
      return null;
    });
  },
  password(b) {
    const d = byName(b.dataset.u);
    openForm("Set a new password", `<p>${esc(d.name)} is signed out and uses this password from now on.</p>${passwordField}`, "Save password", async (v) => {
      const data = await change("POST", `/api/admin/doctors/${enc(d.username)}/password`, v);
      if (data.error) return data;
      showDetails("Password saved", d.name, d.username, v.password);
      return null;
    });
  },
  rename(b) {
    const d = byName(b.dataset.u);
    openForm("Change the shown name", `<label class="field">Name<input class="input" name="name" maxlength="60" autocomplete="off" value="${esc(d.name)}"></label><p class="note small">The username ${esc(d.username)} stays.</p>`, "Save", async (v) => {
      const data = await change("PATCH", `/api/admin/doctors/${enc(d.username)}`, v);
      if (data.error) return data;
      $("dlg").close();
      return null;
    });
  },
  async signout(b) {
    const d = byName(b.dataset.u), data = await change("POST", `/api/admin/doctors/${enc(d.username)}/signout`);
    if (!data.error) toast(`${d.name} was signed out. An open session keeps running.`);
  },
  async active(b) {
    const d = byName(b.dataset.u);
    if (d.active && !await ask("Disable this account?", `${d.name} is signed out at once and can't sign in. Their ${plural(d.participants, "participant")} and all files stay in their folder, and are back when you enable the account.`, "Disable", "Keep it")) return;
    const data = await change("POST", `/api/admin/doctors/${enc(d.username)}/active`, { active: !d.active });
    toast(data.error || (d.active ? "Account disabled" : "Account enabled"), { bad: !!data.error });
  },
  async end(b) {
    const h = shown.open.find((x) => x.headset === b.dataset.id);
    if (!await ask("End this session?", `${shown.names[h.doctor] || "A doctor"} is testing ${h.participant} on ${h.headsetName}. Recorded tests are kept; the rest can be filled in later.`, "End session", "Keep it open")) return;
    b.disabled = true;
    const data = await change("POST", `/api/admin/headsets/${enc(h.headset)}/end`);
    b.disabled = false;
    toast(data.error || "Session ended", { bad: !!data.error });
  },
  pair() {
    openForm("Pair a headset", `<p>Type the 6-digit code shown on the headset's login panel. Codes last 5 minutes.</p><label class="field">Code<input class="input num" name="code" inputmode="numeric" autocomplete="off" maxlength="7" placeholder="482 913"></label><label class="field">Name (optional)<input class="input" name="name" maxlength="40" autocomplete="off" placeholder="Meta Quest Pro"></label>`, "Pair", async (v) => {
      const data = await change("POST", "/api/pair", v);
      if (data.error) return { error: data.error, field: "code" };
      $("dlg").close();
      toast("Headset paired. It reconnects by itself from now on.");
      return null;
    });
  },
  hsName(b) {
    const h = shown.headsets.find((x) => x.id === b.dataset.id);
    openForm("Rename headset", `<label class="field">Name<input class="input" name="name" maxlength="40" autocomplete="off" value="${esc(h.name)}"></label>`, "Rename", async (v) => {
      if (!v.name) return { error: "Enter a name", field: "name" };
      const data = await change("PATCH", `/api/headsets/${enc(h.id)}`, v);
      if (data.error) return data;
      $("dlg").close();
      return null;
    });
  },
  async unpair(b) {
    const h = shown.headsets.find((x) => x.id === b.dataset.id);
    if (!await ask(`Unpair ${h.name}?`, "It forgets this console and shows a new code. Pair it again to use it.", "Unpair", "Keep paired")) return;
    const data = await change("DELETE", `/api/headsets/${enc(h.id)}`);
    toast(data.error || `${h.name} unpaired`, { bad: !!data.error });
  },
  async older(b) {
    const data = await api("GET", `/api/admin/log?kind=${enc(b.dataset.kind)}&before=${shown.log[shown.log.length - 1].id}`);
    if (!data) return;
    shown.log = [...shown.log, ...data.log];
    $("logList").innerHTML = logRows(shown.log);
    b.hidden = !data.more;
  },
};

document.addEventListener("click", (e) => {
  const button = e.target.closest("[data-do]");
  if (button) { actions[button.dataset.do](button); return; }
  const row = e.target.closest("[data-go]");
  if (row && !e.target.closest("a")) location.hash = row.dataset.go;
});
document.addEventListener("change", (e) => { if (e.target.name === "kind") location.hash = `#/log${e.target.value ? `?kind=${e.target.value}` : ""}`; });

// ---------------- signed in? ----------------
function leave(why = "") {
  try { if (why) sessionStorage.setItem("vfc.why", why); } catch (e) { /* storage blocked: the sign-in page says nothing */ }
  location.replace("/");
}
whenSignedOut(leave);
$("signOut").addEventListener("click", async () => { await api("POST", "/api/logout"); leave(); });
$("skip").addEventListener("click", (e) => { e.preventDefault(); $("main").focus(); });

/** Every 5 s: the headset count, and whether this sign-in still holds. */
async function check() {
  const data = await api("GET", "/api/headsets");
  if (!data) return;
  if (data.user !== state.user) { location.replace("/"); return; }       // another tab signed in with another account
  $("navHeadsets").textContent = `${data.headsets.filter((h) => h.online).length} / ${data.headsets.length}`;
}

initTheme();
initPhone();
const me = await api("GET", "/api/me");
if (me && me.role !== "admin") location.replace("/");
else if (me) {
  state.user = me.user;
  $("whoAmI").textContent = `Signed in as ${me.user}`;
  window.addEventListener("hashchange", route);
  route();
  check();
  setInterval(check, 5000);
}
