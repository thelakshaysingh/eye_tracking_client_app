// What reacts to the mouse or moves (30 Dec 2026): the light on the card edges, the colour of the light behind the page,
// the label beside the mouse, the quick look in the participant list, reading the gaze graphs and the VFC chart,
// and the mark that slides in the sidebar. The styles are in theme.css. Nothing here talks to the server.

import { $, avatar, esc, fmtWhen } from "./core.js";
import { personById } from "./participants.js";
import { RANGE } from "./traces.js";

const root = document.documentElement, body = document.body;
const zoom = () => parseFloat(getComputedStyle(root).zoom) || 1;       // style.css draws computers' pages at 80 %
const watch = (el, run, what) => new MutationObserver(run).observe(el, what);

// ---------------- the label beside the mouse ----------------
function place(el, x, y) {
  const z = zoom(), w = el.offsetWidth, h = el.offsetHeight, W = innerWidth / z, H = innerHeight / z;
  x /= z; y /= z;
  el.style.transform = `translate(${Math.max(8, x + 18 + w > W ? x - w - 14 : x + 18)}px, ${Math.max(8, Math.min(y + 18, H - h - 8))}px)`;
}
/** Show html (already escaped) beside the mouse; hush() takes it away. */
export function say(html, e) { $("tip").innerHTML = html; $("tip").classList.add("on"); place($("tip"), e.clientX, e.clientY); }
export const hush = () => $("tip").classList.remove("on");
watch(body, hush, { attributeFilter: ["data-at"] });
// an open window covers the page, so the label moves inside it
for (const d of [$("traceDialog"), $("vfcDialog")]) watch(d, () => (d.open ? d : body).append($("tip")), { attributeFilter: ["open"] });

// ---------------- the light on the edges: each card knows where the mouse is ----------------
addEventListener("pointermove", (e) => {
  if (e.pointerType === "touch") return;
  const z = zoom();
  for (const el of document.querySelectorAll("[data-screen]:not([hidden]) :is(.card, .sitting, .trace), .banner")) {
    const r = el.getBoundingClientRect();
    if (!r.width) continue;
    el.style.setProperty("--mx", `${(e.clientX - r.left) / z}px`);
    el.style.setProperty("--my", `${(e.clientY - r.top) / z}px`);
  }
}, { passive: true });

// ---------------- the light behind the page: green while a test runs, orange while tests are missing ----------------
function mood() {
  const state = $("statePill").classList, now = body.dataset.at !== "test" ? "" : state.contains("live") ? "live" : state.contains("fill") ? "fill" : "";
  if (body.dataset.mood !== now) body.dataset.mood = now;
}
watch($("statePill"), mood, { attributes: true, childList: true });
watch(body, mood, { attributeFilter: ["data-at"] });

// ---------------- quick look: rest the mouse on a participant ----------------
{
  const look = $("look");
  let shown = "", wait = 0;
  const off = () => { clearTimeout(wait); shown = ""; look.classList.remove("on"); };
  $("listRows").addEventListener("pointermove", (e) => {
    const id = e.target.closest("tr[data-href]")?.dataset.href.split("/").pop();
    if (!id || e.pointerType === "touch") return;
    place(look, e.clientX, e.clientY);
    if (id === shown) return;
    shown = id;
    clearTimeout(wait);
    wait = setTimeout(() => {
      const p = personById(id);
      if (!p) return;
      const state = p.running ? "Running now" : p.to_fill ? `${p.to_fill} to fill` : p.tests ? "Complete" : "No tests";
      look.innerHTML = `<div class="who">${avatar(p)}<div><b>${esc(p.name)}</b><br><span>${esc(p.id)} · ${esc(p.gender)} · ${esc(p.age)} years</span></div></div>
        <dl><div><dt>Left eye</dt><dd>${esc(p.va_left || "Not measured")}</dd></div><div><dt>Right eye</dt><dd>${esc(p.va_right || "Not measured")}</dd></div>
        <div><dt>Last test</dt><dd class="t">${p.last_test ? esc(fmtWhen(p.last_test, false)) : "None yet"}</dd></div><div><dt>Status</dt><dd class="t">${state}</dd></div></dl>${p.remarks ? `<p>${esc(p.remarks)}</p>` : ""}`;
      place(look, e.clientX, e.clientY);
      look.classList.add("on");
    }, 140);
  });
  $("listRows").addEventListener("pointerleave", off);
  addEventListener("scroll", off, { passive: true });
  watch(body, off, { attributeFilter: ["data-at"] });
}

// ---------------- the large gaze graphs: gaze, ball and the gap at the mouse, on both graphs at once ----------------
{
  const box = $("traceLarge"), SVG = "http://www.w3.org/2000/svg";
  let graphs = null;
  const points = (path) => [...(path?.getAttribute("d") || "").matchAll(/[ML](-?[\d.]+) (-?[\d.]+)/g)].map((m) => [+m[1], +m[2]]);
  const nearest = (list, x) => { let best = null; for (const p of list) if (!best || Math.abs(p[0] - x) < Math.abs(best[0] - x)) best = p; return best && Math.abs(best[0] - x) < 3 ? best : null; };
  const load = () => [...box.querySelectorAll(":scope > svg")].map((svg) => ({ svg, left: +svg.dataset.left, end: +svg.dataset.end, w: svg.viewBox.baseVal.width, h: svg.viewBox.baseVal.height,
    gaze: points(svg.querySelector(".gaze")), ball: points(svg.querySelector(".ball")) }));
  const add = (svg, tag, attrs) => { const el = document.createElementNS(SVG, tag); for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v); svg.append(el); };
  const clear = () => { box.querySelectorAll(".cross, .at").forEach((x) => x.remove()); hush(); };
  watch(box, () => { graphs = null; }, { childList: true });                 // another test or attempt was drawn
  function read(e) {
    clear();
    const svg = e.target.closest("#traceLarge > svg");
    if (!svg) return;
    graphs ||= load();
    const r = svg.getBoundingClientRect(), g0 = graphs[0], x = (e.clientX - r.left) / r.width * g0.w;
    if (x < g0.left || x > g0.w - 12) return;
    const cm = (g, y) => (0.5 - (y - 8) / (g.h - 34)) * 2 * RANGE, words = (v) => `${v <= -0.05 ? "−" : ""}${Math.abs(v).toFixed(1)}`;
    const lines = graphs.map((g, i) => {
      const gaze = nearest(g.gaze, x), ball = nearest(g.ball, x);
      add(g.svg, "path", { class: "cross", d: `M${x} 8V${g.h - 26}` });
      if (ball) add(g.svg, "circle", { class: "at b", cx: ball[0], cy: ball[1], r: 5 });
      if (gaze) add(g.svg, "circle", { class: "at", cx: gaze[0], cy: gaze[1], r: 5 });
      return `${i ? "y" : "x"}: ${gaze ? `gaze <b>${words(cm(g, gaze[1]))}</b>` : "gaze lost"}${ball ? `, ball <b>${words(cm(g, ball[1]))}</b>` : ""}${gaze && ball ? `, apart <b>${Math.abs(cm(g, gaze[1]) - cm(g, ball[1])).toFixed(1)}</b>` : ""} cm`;
    });
    say(`<b>${((x - g0.left) / (g0.w - g0.left - 12) * g0.end).toFixed(1)} s</b><br><span>${lines.join("<br>")}</span>`, e);
  }
  box.addEventListener("pointermove", read);
  box.addEventListener("pointerdown", read);
  box.addEventListener("pointerleave", (e) => { if (e.pointerType !== "touch") clear(); });     // a finger's reading stays
  $("traceDialog").addEventListener("close", clear);
}

// ---------------- the VFC chart opens from the centre, and each square can be read ----------------
{
  const box = $("vfcBody"), band = (el) => [...el.classList].find((c) => c.startsWith("v-")), names = {};
  watch(box, () => {
    box.querySelectorAll(".vfc-grid span").forEach((s) => { const [row, col] = s.style.gridArea.split("/").map(parseFloat); s.style.setProperty("--d", `${Math.hypot(row - 5.5, col - 5.5) * 0.07}s`); });
    box.querySelectorAll(".vfc-legend > div").forEach((d) => { const word = d.querySelector("small")?.textContent; if (word) names[band(d.querySelector("i"))] = word; });
  }, { childList: true, subtree: true });
  box.addEventListener("pointermove", (e) => {
    const s = e.target.closest(".vfc-grid span");
    if (!s?.textContent) return hush();
    const word = names[band(s)];
    say(band(s) === "v-blind" ? "<b>Blind spot</b>" : `<b>${esc(s.textContent)} dB</b>${word ? `<br><span>${esc(word)}</span>` : ""}`, e);
  });
  box.addEventListener("pointerleave", hush);
  $("vfcDialog").addEventListener("close", hush);
}

// ---------------- the mark slides to the open page in the sidebar ----------------
{
  const bar = $("sidebar"), mark = $("navMark");
  const move = () => {
    const a = bar.querySelector('.nav-sub[aria-current="page"]') || bar.querySelector('.nav-item[aria-current="page"]');
    mark.style.opacity = a ? 1 : 0;
    if (a?.offsetHeight) { mark.style.height = `${a.offsetHeight}px`; mark.style.transform = `translateY(${a.offsetTop}px)`; }
  };
  watch(bar, move, { subtree: true, childList: true, attributes: true, attributeFilter: ["aria-current", "hidden"] });
  addEventListener("resize", move);
}
