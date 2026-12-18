// Shared helpers used by every screen: finding elements, talking to the server,
// formatting dates, the toast, the top row, polling and the light/dark theme.

export const $ = (id) => document.getElementById(id);

export const state = {
  user: null,        // who is signed in
  options: null,     // the form's choices: genders and acuity values
};

/** Make text safe to put inside HTML (names come from people, never trust them as markup). */
export function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
}

// ---------------- talking to the server ----------------
let onSignedOut = () => {};
export const whenSignedOut = (fn) => (onSignedOut = fn);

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
  if (res.status === 401) { onSignedOut(); return null; }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    toast(typeof data.detail === "string" ? data.detail : "Something went wrong. Try again.", { bad: true });
    return null;
  }
  return data;
}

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
export function avatar(p, big = false) {
  const n = parseInt(String(p.id).replace(/\D/g, ""), 10) || 0;
  const hue = Math.round((n * 137.5) % 360);          // neighbours land far apart on the colour wheel
  const words = String(p.name || "?").trim().split(/\s+/);
  const initials = (words.length > 1 ? words[0][0] + words[words.length - 1][0] : words[0].slice(0, 2)).toUpperCase();
  return `<span class="avatar${big ? " big" : ""}" style="--h:${hue}" aria-hidden="true">${esc(initials)}</span>`;
}
export function fillAvatar(el, p) {
  const n = parseInt(String(p.id).replace(/\D/g, ""), 10) || 0;
  el.style.setProperty("--h", Math.round((n * 137.5) % 360));
  const words = String(p.name || "?").trim().split(/\s+/);
  el.textContent = (words.length > 1 ? words[0][0] + words[words.length - 1][0] : words[0].slice(0, 2)).toUpperCase();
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

/** The small trial strip in a participant's test history: one row per eye, one cell per trial.
 *  With the session's plan (and the server's per-test states) the cells sit at their test numbers, so a follow-up
 *  session with only some tests leaves the others empty, and tests recorded in a follow-up show as such. */
export function stripHTML(eye, results, plan = null, states = null) {
  const list = results ? results.split(" ") : [];
  if (plan?.length) {
    const word = { ok: "ok", recorded: "ok", followUp: "ok fu", skipped: "skip" };
    return ["left", "right"].filter((e) => plan.some((i) => i.eye === e)).map((e) => {
      const items = plan.filter((i) => i.eye === e);
      const per = Math.max(TRIALS_PER_EYE, ...items.map((i) => i.test));
      let cells = "", ok = 0;
      for (let k = 1; k <= per; k++) {
        const it = items.find((i) => i.test === k);
        const r = it ? (states ? states[plan.indexOf(it)] : list[it.trial - 1]) : null;
        if (r === "ok" || r === "recorded" || r === "followUp") ok++;
        cells += `<i class="${!it ? "none" : word[r] || ""}"></i>`;
      }
      return `<div class="strip" role="img" aria-label="${e === "left" ? "Left" : "Right"} eye: ${ok} of ${items.length} recorded"><span class="eye">${e === "left" ? "Left" : "Right"}</span>${cells}</div>`;
    }).join("");
  }
  const n = perEye(eye, totalOf(eye, results));
  return eyesOf(eye).map((e, row) => {
    let cells = "";
    for (let k = 0; k < n; k++) {
      const r = list[row * n + k];
      cells += `<i class="${r === "ok" ? "ok" : r === "skipped" ? "skip" : ""}"></i>`;
    }
    return `<div class="strip" role="img" aria-label="${e === "left" ? "Left" : "Right"} eye: ${list.slice(row * n, row * n + n).filter((r) => r === "ok").length} of ${n} recorded"><span class="eye">${e === "left" ? "Left" : "Right"}</span>${cells}</div>`;
  }).join("");
}

/** What a headset is doing, in words. */
export function headsetWords(h) {
  if (!h.online) return "Off or asleep";
  return { login: "Waiting at login", ready: `Ready · ${h.participant}`, running: `Testing ${h.participant}`,
           paused: `Paused · ${h.participant}`, done: `Finished · ${h.participant}`,
           review: `Main run finished · ${h.participant}` }[h.status] || h.status;
}

// ---------------- the top row: product mark or a back link ----------------
export function setTop({ back = null } = {}) {
  $("brand").hidden = !!back;
  $("back").hidden = !back;
  if (back) { $("back").href = back.href; $("backLabel").textContent = back.label; }
  $("signOut").hidden = !state.user;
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
const ICONS = {
  dark: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',
  light: '<path d="M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z"/>',
};
const currentTheme = () => document.documentElement.dataset.theme || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
function drawThemeButton() {
  const theme = currentTheme();
  $("themeIcon").innerHTML = ICONS[theme];
  const next = theme === "dark" ? "light" : "dark";
  $("themeBtn").setAttribute("aria-label", `Switch to ${next} theme`);
  $("themeBtn").title = `Switch to ${next} theme`;
}
export function initTheme() {
  drawThemeButton();
  $("themeBtn").addEventListener("click", () => {
    const next = currentTheme() === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    try { localStorage.setItem("vfc.theme", next); } catch (e) { /* storage blocked: still switches */ }
    drawThemeButton();
  });
  matchMedia("(prefers-color-scheme: dark)").addEventListener("change", drawThemeButton);
}
