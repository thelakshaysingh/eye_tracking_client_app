// Shared helpers used by every screen: finding elements, talking to the server,
// formatting dates, the toast, questions, the sidebar and back arrow, polling and the light/dark theme.

export const $ = (id) => document.getElementById(id);

export const state = {
  user: null,        // the username of who is signed in
  name: "",          // the name shown for them
  mustChange: false, // the admin asked them to choose their own password first
  options: null,     // the form's choices: genders and acuity values
};

/** Make text safe to put inside HTML (names come from people, never trust them as markup). */
export function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
}

// ---------------- talking to the server ----------------
let onSignedOut = () => {};
export const whenSignedOut = (fn) => (onSignedOut = fn);
/** The server said 401. Its reason is worth showing only when the account was opened on another computer. */
export async function signedOut(res) {
  const detail = (await res.json().catch(() => ({}))).detail;
  onSignedOut(/another computer/.test(detail) ? detail : "");
}

/** Send a request. Returns the server's JSON, or null if it failed (after showing why). */
export async function api(method, path, body, { raw = false } = {}) {
  let res;
  try {
    res = await fetch(path, {
      method,
      headers: raw ? {} : { "Content-Type": "application/json" },
      body: raw ? body : body === undefined ? undefined : JSON.stringify(body),
    });
  } catch (err) {
    toast("Can't reach the server. Is app.py running?", { bad: true });
    return null;
  }
  if (res.status === 401) { await signedOut(res); return null; }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    toast(typeof data.detail === "string" ? data.detail : "Something went wrong. Try again.", { bad: true });
    return null;
  }
  return data;
}

/** Downloads a file through fetch, so an error shows as a message and not as a broken file. */
export async function download(path, button) {
  button?.setAttribute("aria-busy", "true");
  if (button) button.disabled = true;
  try {
    const res = await fetch(path);
    if (res.status === 401) { await signedOut(res); return; }
    if (!res.ok) { toast((await res.json().catch(() => ({}))).detail || "The download failed. Try again.", { bad: true }); return; }
    const name = /filename="([^"]+)"/.exec(res.headers.get("Content-Disposition") || "")?.[1] || "download";
    const url = URL.createObjectURL(await res.blob()), a = document.createElement("a");
    a.href = url; a.download = name; a.click();
    setTimeout(() => URL.revokeObjectURL(url), 60000);
    toast(`${name} downloaded`);
  } catch (err) {
    toast("Can't reach the server. Try again.", { bad: true });
  } finally {
    button?.removeAttribute("aria-busy");
    if (button) button.disabled = false;
  }
}
// Any button with data-download="<testId>" downloads that whole session as a ZIP (relay/bundle.py).
document.addEventListener("click", (e) => {
  const b = e.target.closest("[data-download]");
  if (b) download(`/api/tests/${encodeURIComponent(b.dataset.download)}/download`, b);
});

// ---------------- dates and numbers ----------------
const locale = navigator.languages?.length ? navigator.languages : "en-GB";
const dateFmt = new Intl.DateTimeFormat(locale, { day: "numeric", month: "short", year: "numeric" });
const shortFmt = new Intl.DateTimeFormat(locale, { day: "numeric", month: "short" });
const timeFmt = new Intl.DateTimeFormat(locale, { hour: "2-digit", minute: "2-digit" });
const dayFmt = new Intl.DateTimeFormat(locale, { weekday: "long", day: "numeric", month: "long" });

const startOfDay = (d) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
export const daysAgo = (iso) => Math.round((startOfDay(new Date()) - startOfDay(new Date(iso))) / 86400000);
export const fmtDate = (iso) => (iso ? dateFmt.format(new Date(iso)) : "—");
export const fmtToday = () => dayFmt.format(new Date());
export const fmtTime = (iso) => (iso ? timeFmt.format(new Date(iso)) : "");

/** "Today, 14:02", "Yesterday, 11:40", "28 Oct, 09:10" or "28 Oct 2025" */
export function fmtWhen(iso, withTime = true) {
  if (!iso) return "—";
  const d = new Date(iso), n = daysAgo(iso);
  const time = withTime ? `, ${timeFmt.format(d)}` : "";
  if (n === 0) return `Today${time}`;
  if (n === 1) return `Yesterday${time}`;
  if (d.getFullYear() === new Date().getFullYear()) return shortFmt.format(d) + time;
  return dateFmt.format(d);
}

/** fmtWhen for the middle of a sentence: "today, 14:02" but "28 Oct, 09:10" */
export const fmtWhenInline = (iso, withTime = true) => fmtWhen(iso, withTime).replace(/^(Today|Yesterday)/, (w) => w.toLowerCase());

export function fmtBytes(n) {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${Math.round(n / 1024)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

export const minutesBetween = (a, b) => Math.max(1, Math.round((new Date(b) - new Date(a)) / 60000));

// ---------------- people ----------------
/** A person's initials on a pale tint of their own hue. The hue comes from the ID, so it never changes. */
const hueOf = (id) => Math.round(((parseInt(String(id).replace(/\D/g, ""), 10) || 0) * 137.5) % 360);   // neighbours land far apart
export function initials(name) {
  const words = String(name || "?").trim().split(/\s+/);
  return (words.length > 1 ? words[0][0] + words[words.length - 1][0] : words[0].slice(0, 2)).toUpperCase();
}
export const avatar = (p, size = "") => `<span class="avatar ${size}" style="--hue:${hueOf(p.id)}" aria-hidden="true">${esc(initials(p.name))}</span>`;
export function fillAvatar(el, p) {
  el.style.setProperty("--hue", hueOf(p.id));
  el.textContent = initials(p.name);
}

// ---------------- small pieces every screen shares ----------------
/** A status label. kind: "" grey, "live" green with a dot, "fill" orange, "none" dashed. */
export const pill = (kind, text, size = "") => `<span class="pill ${kind} ${size}">${kind === "live" ? '<span class="dot"></span>' : ""}${esc(text)}</span>`;
/** One large number with its label. value and note are HTML: escape anything that came from people. */
export const kpi = (label, value, note = "") => `<div class="kpi"><p class="label">${label}</p><p class="big md num">${value}</p>${note ? `<p class="note">${note}</p>` : ""}</div>`;
/** The key under a grid: only the kinds of cell that are in it. */
const KEY = [["ok", "Recorded", "background:var(--ok)"], ["fu", "Recorded in a follow-up", "background:var(--fu)"], ["now", "Now", "border:2px solid var(--text)"],
  ["skip", "Skipped", "background:var(--skip)"], ["todo", "Not run", "background:var(--line)"], ["none", "Not in this session", "border:1.5px dashed var(--line-strong)"]];
export const legend = (kinds) => KEY.filter(([k]) => kinds.has(k)).map(([k, text, css]) => `<span><i style="${css}"></i>${text}</span>`).join("");
/** Write HTML only when it changed, so a poll never closes an open list or takes the keyboard focus away. */
const written = new WeakMap();
export function setHTML(el, html) {
  if (written.get(el) === html) return;
  el.innerHTML = html;
  written.set(el, html);
}

export const acuityText = (p) => (p.va_right || p.va_left ? `R ${p.va_right || "—"} · L ${p.va_left || "—"}` : "Not measured");

// ---------------- trials ----------------
export const eyeWord = (eye) => ({ left: "Left eye", right: "Right eye", both: "Both eyes" })[eye] || "—";
// Tests per eye in a NEW test (2 Dec 2026: 1-6 smooth pursuit, 7-12 saccadic). The server owns the real list
// (relay/protocol.py TRIAL_SETS, sent to this page as `plan`); this number is only a fallback for drawing.
export const TRIALS_PER_EYE = 12;
export const trialsFor = (eye) => (eye === "both" ? 2 : 1) * TRIALS_PER_EYE;
const eyesOf = (eye) => (eye === "both" ? ["left", "right"] : [eye]);
/** Trials per eye of a test, from its total (a live test) or its results (older tests had 1 or 12). */
export const perEye = (eye, total) => Math.max(1, Math.ceil((total || trialsFor(eye)) / eyesOf(eye).length));
export const totalOf = (eye, results) => perEye(eye, results ? results.split(" ").length : trialsFor(eye)) * eyesOf(eye).length;

/** A test in words, from its plan entry: "Left eye, saccadic 3 (left_sa_3)". fileLabel is also its file name
 *  (18 Dec 2026; same rule as relay/protocol.py file_label). */
export const kindNo = (item) => (item.kind === "saccadic" && item.test > 6 ? item.test - 6 : item.test);
export const fileLabel = (item) => `${item.eye}_${item.kind === "saccadic" ? "sa" : "sm"}_${kindNo(item)}`;
export const testWords = (item) => `${item.eye === "left" ? "Left" : "Right"} eye, ${item.kind} ${kindNo(item)} (${fileLabel(item)})`;

/** One row of the trial grid. cells: HTML per test, in order; 12 are split into smooth 1-6 and saccadic 1-6. */
export const gridRow = (name, cells, attrs = "") => (cells.length === 12
  ? `<div class="grid-row two-groups"${attrs}><b>${name}</b>${cells.slice(0, 6).join("")}<span class="gap" aria-hidden="true"></span>${cells.slice(6).join("")}</div>`
  : `<div class="grid-row one-group" style="--n:${cells.length}"${attrs}><b>${name}</b>${cells.join("")}</div>`);

/** The small trial strip in a participant's test history: one row per eye, one cell per trial.
 *  With the session's plan (and the server's per-test states) the cells sit at their test numbers, so a follow-up
 *  session with only some tests leaves the others empty, and tests recorded in a follow-up show as such. */
export function stripHTML(eye, results, plan = null, states = null) {
  const list = results ? results.split(" ") : [];
  const kind = { ok: "ok", recorded: "ok", followUp: "fu", skipped: "skip" };
  const row = (e, cells, of) => {
    const ok = cells.filter((c) => c === "ok").length, fu = cells.filter((c) => c === "fu").length;
    const words = `${eyeWord(e)}: ${ok} of ${of} recorded${fu ? `, ${fu} more in a follow-up` : ""}`;
    return gridRow(e === "left" ? "Left" : "Right", cells.map((c) => `<span class="cell ${c}"></span>`), ` role="img" aria-label="${words}"`);
  };
  if (plan?.length) {
    return ["left", "right"].filter((e) => plan.some((i) => i.eye === e)).map((e) => {
      const items = plan.filter((i) => i.eye === e);
      const per = Math.max(TRIALS_PER_EYE, ...items.map((i) => i.test));
      return row(e, Array.from({ length: per }, (_, k) => {
        const it = items.find((i) => i.test === k + 1);
        return it ? kind[states ? states[plan.indexOf(it)] : list[it.trial - 1]] || "todo" : "none";
      }), items.length);
    }).join("");
  }
  const n = perEye(eye, totalOf(eye, results));
  return eyesOf(eye).map((e, at) => row(e, Array.from({ length: n }, (_, k) => kind[list[at * n + k]] || "todo"), n)).join("");
}

/** What a headset is doing, in words. */
export function headsetWords(h) {
  if (!h.online) return "Off or asleep";
  if (h.status === "login") return "Ready";
  if (h.status === "inUse") return "In use by another doctor";
  const doing = { loading: "Getting ready", ready: "Ready to start", running: "Testing", paused: pauseWord(h), done: "Finished",
    review: "Choosing repeats", confirmingCancel: "Cancel asked" }[h.status] || h.status;
  return h.participant ? `${doing} · ${h.participant}` : doing;
}
export const pauseWord = (h) => ({ rest: "Rest between eyes", headsetRemoved: "Headset taken off" })[h.pauseReason] || "Paused";
/** A session is open on this headset (also while the headset is offline). */
export const hasSession = (h) => !!(h.testId && h.participant && h.status !== "login");
export const sessionHref = (pid, testId) => `#/p/${encodeURIComponent(pid)}/s/${encodeURIComponent(testId)}`;

// ---------------- the sidebar's marked page, the back arrow and "where you are" ----------------
/** The sidebar, and on phones the top row and the tabs. */
export function showNav(on) { for (const id of ["sidebar", "mTop", "tabs"]) $(id).hidden = !on; }
/** nav: the sidebar item (and phone tab) to mark; back: {label, href}; here: what this page is called;
 *  phoneBack: the back arrow shows on phones only. */
export function setTop({ nav = "", back = null, here = "", phoneBack = false } = {}) {
  showNav(!!state.user);
  for (const a of document.querySelectorAll("[data-nav]")) a.dataset.nav === nav ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current");
  $("crumbs").hidden = !back;
  $("crumbs").classList.toggle("phone-only", phoneBack);
  if (back) {
    $("back").href = back.href;
    $("back").setAttribute("aria-label", `Back to ${back.label}`);
    $("crumbText").textContent = [back.label, here].filter(Boolean).join(" / ");
  }
}

/** The numbers in the sidebar that come from the participants list. Call it with every GET /api/participants. */
export function countPeople(pd) {
  $("navCount").textContent = pd.participants.length;
  const fill = pd.participants.filter((p) => p.to_fill).length;
  for (const id of ["navFill", "tabFill"]) {
    $(id).hidden = !fill;
    $(id).textContent = fill;
    $(id).setAttribute("aria-label", `${fill} participant${fill === 1 ? "" : "s"}`);
  }
}

// ---------------- questions: the page's own dialog instead of confirm() ----------------
/** Asks, and resolves to true only for the yes button (Escape and "no" are false). One question at a time. */
export function ask(title, text, yes, no) {
  const d = $("confirm");
  if (d.open) return Promise.resolve(false);
  $("cTitle").textContent = title; $("cText").textContent = text;
  $("cYes").textContent = yes; $("cNo").textContent = no;
  return new Promise((resolve) => {
    let answer = false;
    $("cYes").onclick = () => { answer = true; d.close(); };
    $("cNo").onclick = () => d.close();
    d.onclose = () => resolve(answer);
    d.showModal();
    $("cNo").focus();
  });
}

// ---------------- toast: one short message at the bottom ----------------
let toastTimer;
export function toast(text, { bad = false, action = null } = {}) {
  const el = $("toast");
  el.innerHTML = esc(text) + (action ? ` <a href="${esc(action.href)}">${esc(action.label)}</a>` : "");
  el.className = "toast show" + (bad ? " bad" : "");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (el.className = "toast" + (bad ? " bad" : "")), action ? 6000 : 3500);
}

// ---------------- polling: ask the server again every few seconds ----------------
let pollTimer = null;
export function startPolling(fn, ms) { stopPolling(); pollTimer = setInterval(fn, ms); }
export function stopPolling() { clearInterval(pollTimer); pollTimer = null; }

// ---------------- light and dark ----------------
const system = matchMedia("(prefers-color-scheme: dark)");
const saved = () => { try { return localStorage.getItem("vfc.theme"); } catch (e) { return null; } };
function applyTheme(theme) {
  document.documentElement.dataset.theme = theme;
  $("themeIcon").setAttribute("href", theme === "dark" ? "#i-sun" : "#i-moon");
  $("themeLabel").textContent = theme === "dark" ? "Light mode" : "Dark mode";
  $("themeBtn").setAttribute("aria-label", `Switch to ${theme === "dark" ? "light" : "dark"} mode`);
}
export function initTheme() {
  applyTheme(document.documentElement.dataset.theme);       // index.html chose it before the first paint
  $("themeBtn").addEventListener("click", () => {
    const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    applyTheme(next);
    try { localStorage.setItem("vfc.theme", next); } catch (e) { /* storage blocked: still switches */ }
  });
  system.addEventListener("change", () => { if (!["light", "dark"].includes(saved())) applyTheme(system.matches ? "dark" : "light"); });
}
