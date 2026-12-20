// Filter engine front end (wave 8, W2). Delegated listeners only, so everything survives htmx swaps and idiomorph morphs.
//  - configRequest: drop `<key>.op` / `<key>.to` params that carry no value, or the default operator (short, shareable URLs)
//  - operator select -> data-op on the control (CSS shows/hides the value inputs; date <-> days input type)
//  - chips: the x clears the matching control(s) and re-submits the filter form (one pipeline: form -> URL -> chips)
//  - "+ Filter" menu, `f` (open filters) and `/` (focus search) keys
//  - facet counts from #view-bar[data-counts] -> the option counts in each multiselect
//  - saved views of this page -> command bar
import { onKey } from "../core/keys.js";
import { navigate } from "./nav.js";

const NO_VALUE = new Set(["overdue", "empty", "not_empty"]);
const mainForm = () => document.querySelector("form.filters:not(.sort-ctl)");

// ---- URLs stay short ---------------------------------------------------------------------------------------------------------------
document.addEventListener("htmx:configRequest", (e) => {
  const d = e.detail;
  if (d.verb !== "get" || !d.formData || !d.elt?.matches?.("form.filters")) return;
  const fd = d.formData;
  const keys = new Set(Array.from(fd.keys()));
  for (const k of keys) {
    if (!k.endsWith(".op")) continue;
    const base = k.slice(0, -3), op = fd.get(k);
    const sel = d.elt.querySelector(`select[name="${CSS.escape(k)}"]`);
    const hasValue = Array.from(fd.getAll(base)).some((v) => v !== "");
    if ((!hasValue && !NO_VALUE.has(op)) || (sel && sel.dataset.default === op && hasValue)) fd.delete(k);
    if (op !== "between" || !hasValue) fd.delete(base + ".to");
  }
});

// ---- apply: one pipeline for every control (htmx `from:find` binds only the first match, so the form listens for co-apply) ----------
const timers = new WeakMap();
const applyForm = (f) => f.dispatchEvent(new CustomEvent("co-apply"));
document.addEventListener("change", (e) => {
  const f = e.target.closest?.("form.filters");
  if (!f || e.target.matches("input[type=search], input[type=text], input[type=number], input[type=hidden]")) return;
  applyForm(f);
});
document.addEventListener("input", (e) => {
  const f = e.target.closest?.("form.filters");
  if (!f || !e.target.matches("input[type=search], input[type=text], input[type=number]")) return;
  clearTimeout(timers.get(f));
  timers.set(f, setTimeout(() => applyForm(f), 300));
});

// ---- operator select -> data-op ----------------------------------------------------------------------------------------------------
function syncOp(sel) {
  const wrap = sel.closest(".cond");
  if (!wrap) return;
  wrap.dataset.op = sel.value;
  const val = wrap.querySelector(".cond-val");
  if (val && wrap.classList.contains("cond--date")) {
    const days = sel.value === "last" || sel.value === "next";
    const want = days ? "number" : "date";
    if (val.type !== want) {
      val.value = "";
      val.type = want;
      if (days) { val.min = "1"; val.max = "3650"; val.placeholder = "days"; } else { val.removeAttribute("min"); val.removeAttribute("max"); val.removeAttribute("placeholder"); }
    }
  }
}
document.addEventListener("change", (e) => { if (e.target.matches?.(".cond .op-select")) syncOp(e.target); });

// ---- chips ------------------------------------------------------------------------------------------------------------------------
function clearControls(form, key) {
  let found = false;
  for (const el of Array.from(form.elements)) {
    if (!el.name || (el.name !== key && el.name !== key + ".op" && el.name !== key + ".to")) continue;
    if (el.type === "hidden") continue;
    found = true;
    if (el.tagName === "SELECT") { el.value = el.dataset.default || el.options[0]?.value || ""; }
    else if (el.type === "checkbox" || el.type === "radio") el.checked = false;
    else el.value = "";
    if (el.closest(".cond")) syncOp(el.closest(".cond").querySelector(".op-select") || el);
  }
  form.querySelectorAll(`[data-field="${CSS.escape(key)}"] co-multiselect`).forEach((m) => m.dispatchEvent(new CustomEvent("co-sync")));
  return found;
}

document.addEventListener("click", (e) => {
  const x = e.target.closest?.("[data-chip-remove]");
  if (!x) return;
  const form = mainForm();
  if (!form || e.metaKey || e.ctrlKey || e.shiftKey) return;
  const key = x.dataset.chipRemove, src = x.dataset.chipSrc || "";
  const q = form.querySelector('[name="q"]');
  let did = false;
  if (key === "q") {
    if (q) {  // remove only the free-text words; `key:value` tokens keep their own chips
      let v = q.value, words = [];
      try { words = JSON.parse(x.dataset.chipWords || "[]"); } catch { /* none */ }
      for (const w of words) v = v.replace(w, "");
      q.value = v.replace(/\s{2,}/g, " ").trim();
      did = true;
    }
  }
  else {
    did = clearControls(form, key);
    if (src && q) {  // an inline token (stage:replied): cut it out of the search text
      let v = q.value;
      for (const tok of src.split(/\s(?=-?[A-Za-z_][\w.]*:)/)) v = v.replace(tok, "");
      q.value = v.replace(/\s{2,}/g, " ").trim();
      did = true;
    }
  }
  if (!did) { e.preventDefault(); navigate(x.getAttribute("href") || location.href); return; } // no control for it: follow the link
  e.preventDefault();
  form.requestSubmit();
});

// ---- + Filter menu ----------------------------------------------------------------------------------------------------------------
function openFilters() {
  const bar = document.querySelector("details.filterbar");
  if (bar) bar.open = true;
  return bar;
}
function focusField(key) {
  openFilters();
  const w = document.querySelector(`.filters [data-field="${CSS.escape(key)}"]`);
  if (!w) return false;
  const more = w.closest("details.more-filters");
  if (more) more.open = true;
  const trig = w.querySelector(".ms-trigger");
  if (trig) { trig.focus(); trig.click(); return true; }
  const c = w.querySelector("select, input:not([type=hidden])");
  c?.focus();
  return !!c;
}
document.addEventListener("click", (e) => {
  const b = e.target.closest?.("[data-add-filter]");
  if (!b) return;
  b.closest("[popover]")?.hidePopover?.();
  setTimeout(() => focusField(b.dataset.addFilter), 0);
});

onKey(60, (e, ctx) => {
  if (ctx.mod || ctx.typing) return false;
  if (ctx.key === "/") {
    const q = document.querySelector("[data-filter-q]");
    if (!q) return false;
    e.preventDefault(); openFilters(); q.focus(); q.select?.();
    return true;
  }
  if (ctx.key === "f") {
    const add = document.querySelector(".chip-add");
    if (!add) return false;
    e.preventDefault(); openFilters(); add.focus(); add.click();
    return true;
  }
  return false;
});

// ---- facet counts + saved views in the command bar ---------------------------------------------------------------------------------
function applyCounts() {
  const bar = document.getElementById("view-bar");
  const raw = bar?.getAttribute("data-counts");
  if (!raw) return;
  let counts;
  try { counts = JSON.parse(raw); } catch { return; }
  for (const [key, vals] of Object.entries(counts)) {
    document.querySelectorAll(`.ms-field[data-field="${CSS.escape(key)}"] [data-ms-n]`).forEach((n) => {
      const c = vals[n.dataset.msN] || 0;
      n.textContent = String(c);
      n.classList.toggle("is-zero", !c);
    });
  }
}

function syncCmdk() {
  const list = document.getElementById("cmdk-list");
  if (!list) return;
  list.querySelectorAll("[data-saved-view]").forEach((n) => n.remove());
  const raw = document.getElementById("view-bar")?.getAttribute("data-saved-views");
  if (!raw) return;
  let views;
  try { views = JSON.parse(raw); } catch { return; }
  const anchor = document.getElementById("cmdk-results");
  for (const [name, href] of views) {
    if (typeof href !== "string" || !href.startsWith("/")) continue;
    const a = document.createElement("a");
    a.className = "cmdk-item"; a.setAttribute("role", "option"); a.href = href; a.dataset.savedView = "";
    a.dataset.label = ("view " + name).toLowerCase();
    const s = document.createElement("span");
    s.textContent = "View: " + name;
    a.append(s);
    list.insertBefore(a, anchor);
    window.htmx?.process(a);   // boosted like every other in-app link
  }
}

function refresh() { applyCounts(); syncCmdk(); document.querySelectorAll("co-multiselect").forEach((m) => m._ready && m._summary()); }
document.addEventListener("htmx:afterSettle", refresh);
document.addEventListener("DOMContentLoaded", refresh);
if (document.readyState !== "loading") refresh();
