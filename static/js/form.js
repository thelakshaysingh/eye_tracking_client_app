// New participant and Edit profile: one form for both.
// Saving sends the details first, then each chosen report file as its own request.

import { $, api, ask, esc, fillAvatar, fmtBytes, fmtWhenInline, setTop, state, toast } from "./core.js";

const FIELDS = ["name", "gender", "age", "va_right", "va_left", "remarks"];
const TYPES = [".pdf", ".png", ".jpg", ".jpeg"];
const MAX_BYTES = 15 * 1024 * 1024;

let editing = null;      // the participant being edited, or null for a new one
let nextId = "P000";
let newFiles = [];       // File objects chosen but not uploaded yet
let snapshot = "";       // the form's values when it opened, to notice unsaved changes

export const isDirty = () => snapshot !== "" && (JSON.stringify(values()) !== snapshot || newFiles.length > 0);
export const markClean = () => { snapshot = ""; newFiles = []; };

export async function show(pid) {
  editing = null;
  newFiles = [];
  clearErrors();
  $("saveStatus").textContent = "";

  const opts = await api("GET", "/api/options");
  if (!opts) return;
  state.options = opts;
  nextId = opts.next_id;
  buildChoices(opts);

  if (pid) {
    const data = await api("GET", `/api/participants/${pid}`);
    if (!data) return;
    editing = data.participant;
    setTop({ nav: "participants", back: { label: editing.name, href: `#/p/${editing.id}` }, here: "Edit profile" });
    $("formTitle").textContent = `Edit ${editing.name}`;
    $("formSub").textContent = `${editing.id} · registered ${fmtWhenInline(editing.created_at)}`;
    $("saveBtn").textContent = "Save changes";
    $("cancelLink").href = `#/p/${editing.id}`;
    fill(editing);
    renderExisting(data.reports);
  } else {
    setTop({ nav: "participants", back: { label: "Participants", href: "#/participants" }, phoneBack: true });
    $("formTitle").textContent = "New participant";
    $("formSub").textContent = `Saved as ${nextId}`;
    $("saveBtn").textContent = "Create participant";
    $("cancelLink").href = "#/";
    fill({ name: "", gender: "", age: "", va_right: "", va_left: "", remarks: "" });
    renderExisting([]);
  }
  renderNewFiles();
  renderPreview();
  snapshot = JSON.stringify(values());
  if (matchMedia("(pointer: fine)").matches) $("f-name").focus();   // no auto-focus on phones: it pops the keyboard up
}

function buildChoices(opts) {
  $("f-gender").innerHTML = opts.genders.map((g, i) =>
    `<label><input type="radio" name="gender" id="g-${i}" value="${esc(g)}">${esc(g)}</label>`).join("");
  const options = `<option value="">Not measured</option>` + opts.acuity.map((v) => `<option>${esc(v)}</option>`).join("");
  $("f-va_right").innerHTML = options;
  $("f-va_left").innerHTML = options;
}

function fill(p) {
  $("f-name").value = p.name;
  $("f-age").value = p.age;
  $("f-va_right").value = p.va_right;
  $("f-va_left").value = p.va_left;
  $("f-remarks").value = p.remarks;
  for (const r of document.querySelectorAll("#f-gender input")) r.checked = r.value === p.gender;
}

function values() {
  return {
    name: $("f-name").value,
    gender: document.querySelector("#f-gender input:checked")?.value || "",
    age: $("f-age").value,
    va_right: $("f-va_right").value,
    va_left: $("f-va_left").value,
    remarks: $("f-remarks").value,
  };
}

// ---------------- the "What gets saved" summary ----------------
function renderPreview() {
  const v = values(), id = editing ? editing.id : nextId;
  const reports = newFiles.length + (editing ? $("existingFiles").children.length : 0);
  fillAvatar($("pvAvatar"), { id, name: v.name.trim() });
  $("pvName").textContent = v.name.trim() || "No name yet";
  $("pvMeta").textContent = [id, v.gender, v.age && `${v.age} years`].filter(Boolean).join(" · ");
  const rows = [
    ["Visual acuity", v.va_right || v.va_left ? `R ${v.va_right || "—"} · L ${v.va_left || "—"}` : "Not measured"],
    ["Reports", reports === 1 ? "1 file" : `${reports} files`],
  ];
  $("preview").innerHTML = rows.map(([k, val]) => `<dt>${k}</dt><dd>${esc(val)}</dd>`).join("");
}

$("pForm").addEventListener("input", (e) => {
  if (e.target.id !== "f-files") { renderPreview(); clearError(e.target.name); }
});

// ---------------- report files ----------------
function addFiles(list) {
  const problems = [];
  for (const file of list) {
    const ext = file.name.slice(file.name.lastIndexOf(".")).toLowerCase();
    if (!TYPES.includes(ext)) problems.push(`${file.name} isn't a PDF, PNG or JPG`);
    else if (file.size > MAX_BYTES) problems.push(`${file.name} is over 15 MB`);
    else if (!newFiles.some((f) => f.name === file.name && f.size === file.size)) newFiles.push(file);
  }
  $("e-files").textContent = problems.join(". ");
  renderNewFiles();
  renderPreview();
}

function renderNewFiles() {
  $("newFiles").innerHTML = newFiles.map((f, i) => `
    <li><span class="who">${esc(f.name)}</span><span class="note num">${fmtBytes(f.size)}</span>
      <button class="link-btn neg" type="button" data-remove="${i}" aria-label="Remove ${esc(f.name)}">Remove</button></li>`).join("");
}

function renderExisting(reports) {
  $("existingFiles").hidden = !reports.length;
  $("existingFiles").innerHTML = reports.map((r) => `
    <li><a class="who" href="/api/participants/${esc(editing.id)}/reports/${encodeURIComponent(r.name)}" target="_blank" rel="noopener">${esc(r.name)}</a>
      <span class="note num">${fmtBytes(r.bytes)}</span>
      <button class="link-btn neg" type="button" data-delete="${esc(r.name)}" aria-label="Delete ${esc(r.name)}">Delete</button></li>`).join("");
}

$("f-files").addEventListener("change", () => { addFiles($("f-files").files); $("f-files").value = ""; });
$("newFiles").addEventListener("click", (e) => {
  const i = e.target.dataset.remove;
  if (i !== undefined) { newFiles.splice(Number(i), 1); renderNewFiles(); renderPreview(); }
});
$("existingFiles").addEventListener("click", async (e) => {
  const name = e.target.dataset.delete;
  if (!name || !await ask(`Delete ${name}?`, `It is removed from ${editing.name}'s reports. This can't be undone.`, "Delete", "Keep it")) return;
  const data = await api("DELETE", `/api/participants/${editing.id}/reports/${encodeURIComponent(name)}`);
  if (data) { renderExisting(data.reports); renderPreview(); toast(`${name} deleted`); }
});

const drop = $("drop");
for (const type of ["dragenter", "dragover"]) drop.addEventListener(type, (e) => { e.preventDefault(); drop.classList.add("over"); });
for (const type of ["dragleave", "drop"]) drop.addEventListener(type, () => drop.classList.remove("over"));
drop.addEventListener("drop", (e) => { e.preventDefault(); addFiles(e.dataTransfer.files); });

// ---------------- errors next to their fields ----------------
function clearError(field) {
  if (!field) return;
  const el = $(`e-${field}`);
  if (el) el.textContent = "";
  const input = field === "gender" ? $("f-gender") : $(`f-${field}`);
  input?.removeAttribute("aria-invalid");
}
function clearErrors() { for (const f of [...FIELDS, "files"]) clearError(f); }

function showErrors(errors) {
  for (const [field, message] of Object.entries(errors)) {
    const el = $(`e-${field}`);
    if (el) el.textContent = message;
    (field === "gender" ? $("f-gender") : $(`f-${field}`))?.setAttribute("aria-invalid", "true");
  }
  const first = FIELDS.find((f) => errors[f]);
  if (first) (first === "gender" ? document.querySelector("#f-gender input") : $(`f-${first}`)).focus();
}

/** The same checks the server makes, so mistakes show before anything is sent. */
function check(v) {
  const errors = {};
  if (!v.name.trim()) errors.name = "Enter the participant's name";
  if (!v.gender) errors.gender = "Choose one";
  if (!/^\d+$/.test(v.age) || +v.age < 1 || +v.age > 120) errors.age = "Enter an age from 1 to 120";
  return errors;
}

// ---------------- saving ----------------
$("pForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  clearErrors();
  const v = values(), local = check(v);
  if (Object.keys(local).length) return showErrors(local);

  const button = $("saveBtn");
  button.setAttribute("aria-busy", "true");
  $("saveStatus").textContent = "Saving…";
  const data = editing
    ? await api("PUT", `/api/participants/${editing.id}`, v)
    : await api("POST", "/api/participants", v);
  if (!data) { button.removeAttribute("aria-busy"); $("saveStatus").textContent = ""; return; }
  if (Object.keys(data.errors).length) {
    button.removeAttribute("aria-busy"); $("saveStatus").textContent = "";
    return showErrors(data.errors);
  }

  const p = data.participant, failed = [];
  for (const [i, file] of newFiles.entries()) {
    $("saveStatus").textContent = `Uploading report ${i + 1} of ${newFiles.length}…`;
    const res = await api("PUT", `/api/participants/${p.id}/reports/${encodeURIComponent(file.name)}`, file, { raw: true });
    if (!res || res.error) failed.push(res?.error || file.name);
  }
  button.removeAttribute("aria-busy");
  $("saveStatus").textContent = "";
  markClean();

  const warning = failed.length ? ` ${failed.length} report${failed.length > 1 ? "s" : ""} didn't upload: ${failed.join("; ")}.` : "";
  if (editing) {
    toast(`Changes saved.${warning}`, { bad: !!failed.length });
    location.hash = `#/p/${p.id}`;
  } else {
    toast(`${p.name} added as ${p.id}.${warning}`, { bad: !!failed.length, action: { label: "Open profile", href: `#/p/${p.id}` } });
    location.hash = "#/";
  }
});
