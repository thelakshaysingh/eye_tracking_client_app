// Headsets: pair a new one with the code it shows, see what each is doing, rename, unpair.

import { $, api, ask, esc, fmtWhenInline, hasSession, headsetWords, pill, sessionHref, setHTML, setTop, startPolling, toast } from "./core.js";

let headsets = [];
let renaming = null;         // the id in the rename box

export async function show() {
  setTop({ nav: "headsets" });
  $("code").value = ""; $("hsName").value = ""; $("e-code").textContent = "";
  $("code").removeAttribute("aria-invalid");
  await refresh();
  startPolling(refresh, 5000);
}

async function refresh() {
  const data = await api("GET", "/api/headsets");
  if (data) { headsets = data.headsets; render(); }
}

function render() {
  const online = headsets.filter((h) => h.online).length, open = headsets.filter(hasSession).length;
  $("hsSub").textContent = headsets.length ? `${headsets.length} paired · ${online} online${open ? ` · ${open} in a session` : ""}` : "None paired yet";
  setHTML($("hsRows"), headsets.map((h) => {
    const session = hasSession(h), taken = h.status === "inUse", pct = h.battery == null ? null : Math.round(h.battery * 100);
    const kind = h.id.startsWith("desktop") ? "Unity editor on a Mac" : h.model || "Meta Quest Pro";
    const seen = h.online ? "online now" : h.lastSeen ? `last seen ${fmtWhenInline(h.lastSeen)}` : "never connected";
    const hint = !h.online ? `<p class="note small">${session ? "Its session stays open. It reconnects by itself." : "Turn it on and open the VFC app. It reconnects by itself."}</p>`
      : pct != null && pct < 30 ? `<p class="warn plain" style="font-size: 14px">Charge it before the next test</p>` : "";
    return `<article class="card"><div style="display: flex; align-items: center; gap: 12px"><span class="dot ${!h.online ? "off" : session || taken ? "ring" : "idle"}" aria-hidden="true"></span>
        <div style="min-width: 0"><h2 class="plain" style="font-size: 19px; overflow-wrap: anywhere">${esc(h.name)}</h2><span class="note small">${esc(kind)}${h.appVersion ? ` · app ${esc(h.appVersion)}` : ""}</span></div></div>
      <div>${pill(!h.online ? "none" : session ? "live" : taken ? "fill" : "", headsetWords(h) + (session && h.trial && ["running", "paused"].includes(h.status) ? `, trial ${h.trial} of ${h.total}` : ""))}</div>
      <div style="display: flex; align-items: flex-end; gap: 18px"><p class="big md num">${pct == null ? "—" : `${pct}<small>%</small>`}</p>
        <div style="flex: 1; display: flex; flex-direction: column; gap: 6px; padding-bottom: 8px"><span class="note small">Battery${pct == null ? " unknown" : ""} · ${esc(seen)}</span><span class="meter${pct != null && pct < 30 ? " low" : ""}" aria-hidden="true"><span style="width: ${pct ?? 0}%"></span></span></div></div>
      ${hint}
      <div class="toolbar" style="margin-top: auto; gap: 6px">${session ? `<a class="btn primary sm" href="${sessionHref(h.participant, h.testId)}">Open session</a>` : ""}
        <button class="link-btn" type="button" data-rename="${esc(h.id)}" aria-label="Rename ${esc(h.name)}">Rename</button><button class="link-btn neg" type="button" data-unpair="${esc(h.id)}" aria-label="Unpair ${esc(h.name)}"${taken ? " disabled" : ""}>Unpair</button></div></article>`;
  }).join("") || `<div class="empty"><b>No headsets paired</b><span>Open the app on the Quest and type the code from its login panel above.</span></div>`);
}

// show the code as "123 456" while typing
$("code").addEventListener("input", () => {
  const d = $("code").value.replace(/\D/g, "").slice(0, 6);
  $("code").value = d.length > 3 ? `${d.slice(0, 3)} ${d.slice(3)}` : d;
  $("e-code").textContent = "";
  $("code").removeAttribute("aria-invalid");
});

$("pairForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const fail = (text) => { $("e-code").textContent = text; $("code").setAttribute("aria-invalid", "true"); $("code").focus(); };
  if ($("code").value.replace(/\D/g, "").length !== 6) return fail("Enter all 6 digits");
  const data = await api("POST", "/api/pair", { code: $("code").value, name: $("hsName").value });
  if (!data) return;
  headsets = data.headsets;
  render();
  if (data.error) return fail(`${data.error}. Check the headset for a fresh code.`);
  const h = headsets.find((x) => x.id === data.paired);
  $("code").value = ""; $("hsName").value = "";
  toast(`${h.name} paired. It reconnects by itself from now on.`);
});

$("hsRows").addEventListener("click", async (e) => {
  const { rename, unpair } = e.target.dataset;
  const h = headsets.find((x) => x.id === (rename || unpair));
  if (!h) return;
  if (rename) { renaming = h.id; $("rnName").value = h.name; $("rename").showModal(); $("rnName").select(); return; }
  if (!await ask(`Unpair ${h.name}?`, "It forgets this console and shows a new code. Pair it again to use it.", "Unpair", "Keep paired")) return;
  const data = await api("DELETE", `/api/headsets/${encodeURIComponent(h.id)}`);
  if (!data) return;
  headsets = data.headsets;
  render();
  if (data.error) toast(data.error, { bad: true }); else toast(`${h.name} unpaired`);
});

$("rnCancel").addEventListener("click", () => $("rename").close());
$("renameForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const name = $("rnName").value.trim();
  if (!name) { $("rnName").focus(); return; }
  const data = await api("PATCH", `/api/headsets/${encodeURIComponent(renaming)}`, { name });
  $("rename").close();
  if (data) { headsets = data.headsets; render(); toast(`Renamed to ${name}`); }
});
