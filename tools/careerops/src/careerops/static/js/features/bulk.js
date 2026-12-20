// Bulk selection + actions (wave 8, W2). Markup: bulk_check / bulk_bar macros; server: routes/bulk.py.
// Selection lives here (a Set of ids), is re-applied after every swap/morph, and is sent as repeated `ids`, or as
// `all_matching=1` + the page's canonical filter query (the server resolves the ids itself, cap 500).
// Keys: x / Space toggle the focused row, Shift-click selects a range, Mod+A selects the page (table focused only), Esc clears.
import { typing } from "../core/dom.js";
import { csrfToken } from "../core/htmx.js";
import { onKey } from "../core/keys.js";
import { icon, toast } from "./toast.js";

const sel = new Set();
let allMatching = false;
let last = -1;
const UNDO_MS = 30000;

const bar = () => document.querySelector("[data-bulk-bar]");
const boxes = () => Array.from(document.querySelectorAll("[data-bulk-check]")).filter((b) => b.offsetParent !== null);
const total = () => Number(bar()?.dataset.total || 0);
const count = () => (allMatching ? total() : sel.size);
const noun = () => bar()?.dataset.noun || "rows";

function render() {
  const b = bar();
  const all = boxes();
  for (const cb of document.querySelectorAll("[data-bulk-check]")) {
    cb.checked = allMatching || sel.has(cb.value);
    cb.closest("[data-row]")?.classList.toggle("is-selected", cb.checked);
  }
  const head = document.querySelector("[data-bulk-all]");
  if (head) {
    const n = all.filter((c) => c.checked).length;
    head.checked = all.length > 0 && n === all.length;
    head.indeterminate = n > 0 && n < all.length;
  }
  if (!b) return;
  const n = count();
  b.hidden = n === 0;
  b.querySelector("[data-bulk-n]").textContent = String(n);
  const allBtn = b.querySelector("[data-bulk-all-matching]");
  if (allBtn) allBtn.hidden = allMatching || !all.length || !all.every((c) => c.checked) || total() <= all.length;
  const action = b.querySelector("[data-bulk-action]").value;
  b.querySelectorAll("[data-bulk-for]").forEach((v) => {
    const on = v.dataset.bulkFor === action;
    v.hidden = !on;
    v.querySelectorAll("input, select").forEach((c) => { c.disabled = !on; });
  });
  const apply = b.querySelector("[data-bulk-apply]");
  apply.disabled = !action || n === 0;
  const lab = apply.querySelector(".btn-label");
  if (lab) lab.textContent = n ? `Apply to ${n}` : "Apply";
}

function clearSel() { sel.clear(); allMatching = false; last = -1; render(); }

function setRange(from, to, on) {
  const all = boxes();
  for (let i = Math.min(from, to); i <= Math.max(from, to); i++) { if (on) sel.add(all[i].value); else sel.delete(all[i].value); }
}

document.addEventListener("click", (e) => {
  const cb = e.target.closest?.("[data-bulk-check]");
  if (cb) {
    const all = boxes(), i = all.indexOf(cb), on = cb.checked;
    if (allMatching && !on) { allMatching = false; all.forEach((c) => sel.add(c.value)); }
    if (e.shiftKey && last >= 0 && i >= 0) setRange(last, i, on); else if (on) sel.add(cb.value); else sel.delete(cb.value);
    last = i;
    render();
    return;
  }
  if (e.target.closest?.("[data-bulk-all]")) {
    const on = e.target.closest("[data-bulk-all]").checked;
    boxes().forEach((c) => { if (on) sel.add(c.value); else sel.delete(c.value); });
    if (!on) allMatching = false;
    render();
    return;
  }
  if (e.target.closest?.("[data-bulk-all-matching]")) { allMatching = true; render(); return; }
  if (e.target.closest?.("[data-bulk-clear]")) clearSel();
});
document.addEventListener("change", (e) => { if (e.target.matches?.("[data-bulk-action]")) render(); });

// ---- keys --------------------------------------------------------------------------------------------------------------------------
function toggleRow(row) {
  const cb = row?.querySelector("[data-bulk-check]");
  if (!cb) return false;
  cb.checked = !cb.checked;
  last = boxes().indexOf(cb);
  if (allMatching && !cb.checked) { allMatching = false; boxes().forEach((c) => sel.add(c.value)); }
  if (cb.checked) sel.add(cb.value); else sel.delete(cb.value);
  render();
  return true;
}
onKey(52, (e, ctx) => {   // before the modifier guard (55), which treats a focused checkbox as "typing"
  const cur = document.activeElement;
  if (!e.metaKey && !e.ctrlKey && !e.altKey && cur?.matches?.("[data-bulk-check], [data-bulk-all]")) {
    // focus sits in a bulk checkbox (just clicked it): Esc must still clear the selection, x still toggles the row
    if (ctx.key === "Escape" && count()) { clearSel(); return true; }
    if (ctx.key === "x" && cur.matches("[data-bulk-check]") && toggleRow(cur.closest("[data-row]"))) { e.preventDefault(); return true; }
  }
  if (!(e.metaKey || e.ctrlKey) || e.altKey || ctx.key.toLowerCase() !== "a") return false;
  const t = document.activeElement;
  if (!t || !t.closest?.(".dt-wrap, [data-rows]") || (typing(t) && t.type !== "checkbox")) return false;
  if (!boxes().length) return false;
  e.preventDefault();
  boxes().forEach((c) => sel.add(c.value));
  render();
  return true;
});
onKey(75, (e, ctx) => {
  if (ctx.mod) return false;
  const k = ctx.key;
  if (k === "Escape" && count()) { clearSel(); return true; }
  if ((k === "x" || k === " ") && e.target.matches?.("[data-row]") && toggleRow(e.target)) { e.preventDefault(); return true; }
  return false;
});

// ---- submit ------------------------------------------------------------------------------------------------------------------------
document.addEventListener("htmx:configRequest", (e) => {
  const f = e.detail.elt;
  if (!f?.matches?.("[data-bulk-bar]")) return;
  const fd = e.detail.formData;
  fd.delete("ids");
  if (allMatching) fd.set("all_matching", "1");
  else { fd.delete("all_matching"); fd.delete("expect"); sel.forEach((id) => fd.append("ids", id)); }
});

function undoToast(message, token) {
  const box = document.getElementById("toasts");
  if (!box) return;
  while (box.children.length >= 3) box.removeChild(box.firstChild);
  const el = document.createElement("div");
  el.className = "toast";
  el.setAttribute("role", "status");
  const msg = document.createElement("span");
  msg.className = "toast-text"; msg.textContent = message;
  const undo = document.createElement("button");
  undo.type = "button"; undo.className = "btn tertiary sm"; undo.textContent = "Undo";
  const x = document.createElement("button");
  x.type = "button"; x.className = "toast-x"; x.setAttribute("aria-label", "Dismiss"); x.appendChild(icon("x"));
  x.addEventListener("click", () => el.remove());
  undo.addEventListener("click", async () => {
    undo.disabled = true;
    try {
      const r = await fetch("/bulk/undo/" + encodeURIComponent(token), { method: "POST", headers: { "X-CSRF-Token": csrfToken() }, credentials: "same-origin" });
      const text = await r.text();
      let out = null;
      try { out = JSON.parse(text); } catch { /* an error flash */ }
      if (r.ok && out) toast(out.message || "Undone"); else toast(new DOMParser().parseFromString(text, "text/html").querySelector(".flash")?.textContent.trim() || "Undo failed", "err");
    } catch { toast("Network error.", "err"); }
    el.remove();
    refreshList();
  });
  el.append(icon("info"), msg, undo, x);
  box.appendChild(el);
  setTimeout(() => el.remove(), UNDO_MS);
}

function refreshList() {
  const form = document.querySelector("form.filters:not(.sort-ctl)");   // same pipeline as a filter change: #live + subtitle + chips
  if (form) { form.dispatchEvent(new CustomEvent("co-apply")); return; }
  if (window.htmx) window.htmx.ajax("GET", location.pathname + location.search, { target: "#live", select: "#live", swap: "morph:outerHTML" });
}

document.addEventListener("htmx:afterRequest", (e) => {
  const f = e.detail.elt;
  if (!f?.matches?.("[data-bulk-bar]") || !e.detail.successful) return;
  let out = null;
  try { out = JSON.parse(e.detail.xhr.responseText); } catch { return; }
  if (!out || out.ok !== true) return;
  if (out.undo) undoToast(out.message, out.undo); else toast(out.message);
  clearSel();
  refreshList();
});

document.addEventListener("co-navigated", () => { sel.clear(); allMatching = false; last = -1; render(); });   // boosted navigation: a new page, a new selection

// ---- survive swaps / morphs --------------------------------------------------------------------------------------------------------
document.addEventListener("htmx:afterSettle", () => {
  const present = new Set(Array.from(document.querySelectorAll("[data-bulk-check]")).map((c) => c.value));
  for (const id of Array.from(sel)) if (!present.has(id)) sel.delete(id);
  if (!present.size) allMatching = false;
  render();
});
const I = window.Idiomorph;
if (I?.defaults?.callbacks) {  // keep the open bar (chosen action, typed value) while live morphs refresh the list under it
  const prev = I.defaults.callbacks.beforeNodeMorphed;
  I.defaults.callbacks.beforeNodeMorphed = (oldNode, newNode) => {
    if (oldNode.nodeType === 1 && oldNode.matches?.("[data-bulk-bar]") && !oldNode.hidden && newNode.nodeType === 1) {
      for (const n of ["query", "expect"]) { const a = oldNode.querySelector(`[name="${n}"]`), b = newNode.querySelector(`[name="${n}"]`); if (a && b) a.value = b.value; }
      oldNode.dataset.total = newNode.dataset.total;
      return false;
    }
    return prev ? prev(oldNode, newNode) : true;
  };
}
render();
