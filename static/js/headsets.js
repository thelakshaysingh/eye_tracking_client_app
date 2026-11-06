// Headsets: pair a new one with the code it shows, see what each is doing, unpair.

import { $, api, esc, headsetWords, setTop, startPolling, toast } from "./core.js";

let headsets = [];

export async function show() {
  setTop({ back: { label: "Home", href: "#/" } });
  $("code").value = ""; $("hsName").value = ""; $("e-code").textContent = "";
  await refresh();
  startPolling(refresh, 5000);
}

async function refresh() {
  const data = await api("GET", "/api/headsets");
  if (data) { headsets = data.headsets; render(); }
}

function render() {
  const online = headsets.filter((h) => h.online).length;
  $("hsSub").textContent = `${headsets.length} paired · ${online} online`;
  $("hsCount").textContent = headsets.length;
  $("hsRows").innerHTML = headsets.length ? headsets.map((h) => {
    const testing = h.online && ["running", "paused"].includes(h.status);
    const kind = h.id.startsWith("desktop") ? "Unity editor on a Mac" : "Meta Quest Pro";
    const battery = h.battery == null ? "battery unknown" : `battery ${Math.round(h.battery * 100)}%`;
    return `<div class="rowcard">
      <span class="dot${testing ? " busy" : h.online ? " on" : ""}"></span>
      <span class="grow"><span class="name">${esc(h.name)}</span><span class="meta">${esc(headsetWords(h))} · ${kind} · ${battery}</span></span>
      <span class="end" style="display:flex;gap:14px;align-items:center">
        ${testing ? `<a class="link" href="#/p/${esc(h.participant)}/test">Open test</a>` : ""}
        <button class="link neg" type="button" data-unpair="${esc(h.id)}" aria-label="Unpair ${esc(h.name)}">Unpair</button>
      </span></div>`;
  }).join("") : `<div class="empty"><b>No headsets paired</b>Open the app on the Quest and type the code from its login panel.</div>`;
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
  const id = e.target.dataset.unpair;
  const h = headsets.find((x) => x.id === id);
  if (!h || !confirm(`Unpair ${h.name}? It forgets this console and shows a new code; pair it again to use it.`)) return;
  const data = await api("DELETE", `/api/headsets/${encodeURIComponent(id)}`);
  if (data) { headsets = data.headsets; render(); toast(`${h.name} unpaired`); }
});
