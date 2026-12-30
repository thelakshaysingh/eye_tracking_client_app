// Two cards on the dashboard (30 Dec 2026): each open session, large, and the sessions of the last 14 days.
// home.js fetches the data and calls these.

import { $, esc, eyeWord, hasSession, headsetWords, kindNo, sessionHref, setHTML } from "./core.js";
import { hush, say } from "./touches.js";

const MINUTES_PER_TEST = 25 / 60, AROUND = 2 * Math.PI * 48;      // the same 25 s a test as test.js; the ring's length

/** One card per session open on a headset. While a card shows, theme.css hides the "session running" line here. */
export function drawLive(headsets, people) {
  const open = headsets.filter(hasSession);
  $("liveCards").hidden = !open.length;
  setHTML($("liveCards"), open.map((h) => {
    const name = people.find((p) => p.id === h.participant)?.name || h.participant;
    const on = ["running", "paused"].includes(h.status) && h.trial > 0, still = !h.online || h.status !== "running", t = on && h.plan[h.trial - 1];
    const done = h.results.filter((r) => r === "ok" || r === "skipped").length, of = h.total || h.results.length || 1, now = on ? h.trial : done;
    const left = on && h.online && h.phase !== "retake" ? ` · about ${Math.max(1, Math.round((of - h.trial + 1) * MINUTES_PER_TEST))} min left` : "";
    const what = !h.online ? "Headset offline" : h.status === "running" ? (h.phase === "retake" ? "Repeating tests" : "Testing now") : headsetWords(h).split(" · ")[0];
    const steps = h.results.map((r, i) => `<i class="${on && i === h.trial - 1 ? `now${still ? " still" : ""}` : r === "ok" ? "ok" : r === "skipped" ? "skip" : ""}"></i>`).join("");
    return `<section class="card live-card" aria-label="Session of ${esc(name)}"><div class="lc-ring num"><svg viewBox="0 0 104 104" aria-hidden="true"><circle cx="52" cy="52" r="48"/><circle cx="52" cy="52" r="48" stroke-dasharray="${AROUND}" stroke-dashoffset="${AROUND * (1 - Math.min(1, (on ? h.trial - 1 : done) / of))}"/></svg><span>${now}<small> / ${of}</small></span></div>
      <div class="lc-main"><div><h2>${esc(name)}</h2><p>${esc(what)}${on && !still ? " on" : " ·"} ${esc(h.name)}${t ? ` · ${esc(eyeWord(t.eye))}, ${esc(t.kind)} ${kindNo(t)}` : ""}${left}</p></div><div class="lc-steps" aria-hidden="true">${steps}</div></div>
      <a class="btn primary" href="${sessionHref(h.participant, h.testId)}">Open session</a></section>`;
  }).join(""));
}

/** How a session ended, in one word, with its colour: the same rules as sessionPill() in sessions.js. */
function ending(s) {
  if (s.open) return ["live", "running"];
  if (!s.has_plan) return s.outcome === "completed" ? ["", "completed"] : ["fill", "cancelled"];
  if (s.follows) return ["", "follow-up"];
  return s.to_fill ? ["fill", "incomplete"] : ["", "complete"];
}

const midnight = (when, back = 0) => { const d = new Date(when); return new Date(d.getFullYear(), d.getMonth(), d.getDate() - back).getTime(); };

export function drawDays(sessions) {
  const now = Date.now(), days = Array.from({ length: 14 }, (_, i) => ({ start: midnight(now, 13 - i), list: [] }));
  for (const s of sessions) days.find((d) => d.start === midnight(s.started_at))?.list.push(s);
  const most = Math.max(1, ...days.map((d) => d.list.length)), total = days.reduce((n, d) => n + d.list.length, 0);
  $("daysCount").textContent = `${total} session${total === 1 ? "" : "s"}`;
  const step = Math.min(30, 112 / most), gap = step > 8 ? 4 : 1;         // a busy day still fits the card
  setHTML($("days"), days.map((d, i) => {
    const date = new Date(d.start), day = date.toLocaleDateString("en", { month: "short", day: "numeric" }), names = d.list.map((s) => `${s.name}, ${ending(s)[1]}`);
    return `<div class="day${i === 13 ? " today" : ""}" tabindex="0" role="img" data-day="${day}" data-list="${esc(names.join("\n"))}" aria-label="${day}: ${esc(names.join("; ")) || "no sessions"}" style="--h: ${step - gap}px; --gap: ${gap}px"><span class="stack">${d.list.map((s) => `<i class="${ending(s)[0]}"></i>`).join("")}</span><span class="num">${date.getDate()}</span></div>`;
  }).join(""));
}

/** The names of a day, beside the mouse. */
$("days").addEventListener("pointermove", (e) => {
  const day = e.target.closest(".day");
  if (!day) return hush();
  const names = day.dataset.list ? day.dataset.list.split("\n") : ["No sessions"], more = names.length - 8;
  say(`<b>${day.dataset.day}</b><br><span>${names.slice(0, 8).map(esc).join("<br>")}${more > 0 ? `<br>and ${more} more` : ""}</span>`, e);
});
$("days").addEventListener("pointerleave", hush);
