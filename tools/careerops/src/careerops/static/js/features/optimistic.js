// Optimistic writes (declarative, delegated on document, textContent only, classes only, no inline styles).
//
//   <form hx-post=... data-opt="set"    data-opt-target="<sel>[, <sel>]" [data-opt-field="name"]>   target text = selected option text
//   <form hx-post=... data-opt="remove" data-opt-target="closest:<sel>|<sel>" [data-opt-when="op:done"]>   hide target (.opt-removing, then .opt-gone)
//   <form hx-post=... data-opt="insert" data-opt-template="#tpl-x" data-opt-into="<sel>">      clone <template>, fill [data-slot], prepend
//
// A form inside a [popover] closes on submit; a failure reopens it. On failure (>=400, network error, timeout) the snapshot is restored
// and an error toast with Retry (re-submits the same form) appears. 422 with inline errors (the form re-rendered in place) just rolls back.
// On success the co-refresh morph reconciles; .is-pending is removed after settle.
import { flashOf } from "../core/htmx.js";
import { toast } from "./toast.js";

const states = new WeakMap(); // form -> { undo: [fn], added: [node], timers: [id], submitter, reopen: [fn] }

const optForm = (e) => {
  const d = e.detail || {};
  const el = (d.requestConfig && d.requestConfig.elt) || d.elt; // beforeSwap: detail.elt is the swap target, the request element is in requestConfig
  return el && el.tagName === "FORM" && el.getAttribute("data-opt") ? el : null;
};

function formValue(e, form, name) {
  const cfg = e.detail.requestConfig || {};
  if (cfg.formData && typeof cfg.formData.get === "function" && cfg.formData.has(name)) return cfg.formData.get(name);
  if (cfg.parameters && cfg.parameters[name] !== undefined) return cfg.parameters[name];
  const c = form.elements[name];
  if (!c) return null;
  if (c instanceof RadioNodeList) return c.value;
  return c.value;
}

function targets(form, attr = "data-opt-target", fallback = "[data-row], .card") {
  const spec = (form.getAttribute(attr) || "").trim();
  if (!spec) { const t = form.closest(fallback); return t ? [t] : []; }
  if (spec.startsWith("closest:")) { const t = form.closest(spec.slice(8)); return t ? [t] : []; }
  try { return Array.from(document.querySelectorAll(spec)); } catch { return []; }
}

function labelOf(form, field, value) {
  const c = form.elements[field];
  if (c && c.tagName === "SELECT") {
    const o = c.selectedOptions[0];
    if (o) return (o.getAttribute("data-opt-label") || o.textContent).trim();
  }
  return String(value);
}

function applySet(e, form, st) {
  const field = form.getAttribute("data-opt-field") || Array.from(form.elements).find((c) => c.name && c.type !== "hidden" && c.tagName !== "BUTTON")?.name;
  if (!field) return;
  const value = formValue(e, form, field);
  if (value === null || value === "") return;
  const label = labelOf(form, field, value);
  for (const node of targets(form)) {
    const snap = node.cloneNode(true);
    st.undo.push(() => { if (node.isConnected) node.replaceWith(snap); });
    node.textContent = label;
    node.classList.forEach((c) => { if (c.startsWith("b-")) node.classList.replace(c, "b-" + value); });
    node.classList.add("is-pending");
    node.setAttribute("data-opt-pending", "");
  }
}

function applyRemove(form, st) {
  for (const node of targets(form)) {
    const had = node.className;
    node.classList.add("opt-removing");
    const id = setTimeout(() => node.classList.add("opt-gone"), 180);
    st.gone.push(id);
    st.undo.push(() => { clearTimeout(id); node.className = had; });
  }
}

function applyInsert(e, form, st) {
  const tpl = document.querySelector(form.getAttribute("data-opt-template") || "");
  const into = document.querySelector(form.getAttribute("data-opt-into") || "");
  if (!tpl || !tpl.content || !into) return;
  const frag = tpl.content.cloneNode(true);
  const root = frag.firstElementChild;
  if (!root) return;
  frag.querySelectorAll("[data-slot]").forEach((slot) => {
    const v = formValue(e, form, slot.getAttribute("data-slot"));
    const raw = v === null ? "" : String(v);
    const mapped = slot.getAttribute("data-map-" + raw);
    slot.textContent = mapped !== null ? mapped : raw.replace(/_/g, " ").replace(/^./, (ch) => ch.toUpperCase());
  });
  frag.querySelectorAll("[data-slot-attr]").forEach((n) => {
    const [attr, field] = n.getAttribute("data-slot-attr").split(":");
    const v = formValue(e, form, field);
    if (attr && /^data-[a-z-]+$/.test(attr) && v !== null) n.setAttribute(attr, String(v));
    n.removeAttribute("data-slot-attr");
  });
  root.classList.add("is-pending");
  into.prepend(frag);
  st.added.push(root);
  st.undo.push(() => root.remove());
  const det = form.closest("details");
  if (det && det.open) { det.open = false; st.undo.push(() => { det.open = true; }); }
}

// The name/value pairs a clicked submit button contributed (e.g. Done / Snooze send `op`), kept so a Retry can send the same request
// even when that button was swapped away meanwhile. A pair counts when it comes from the button, or no real form control owns the name.
function submitterFields(e, form, sub) {
  const out = [];
  if (sub && sub.name) out.push([sub.name, sub.value]);
  const fd = e.detail.requestConfig && e.detail.requestConfig.formData;
  if (fd && typeof fd.entries === "function") {
    for (const [k, v] of fd.entries()) {
      const c = form.elements[k];
      const real = c && (c instanceof RadioNodeList ? Array.from(c).some((x) => x.tagName !== "BUTTON") : c.tagName !== "BUTTON");
      if (!real && typeof v === "string" && !out.some(([n]) => n === k)) out.push([k, v]);
    }
  }
  return out;
}

document.addEventListener("htmx:beforeRequest", (e) => {
  const form = optForm(e);
  if (!form) return;
  const prev = states.get(form);
  if (prev) { prev.timers.forEach(clearTimeout); prev.gone.forEach(clearTimeout); }
  const st = { undo: [], added: [], timers: [], gone: [], submitter: null };
  const trig = e.detail.requestConfig && e.detail.requestConfig.triggeringEvent;
  st.submitter = trig && trig.submitter ? trig.submitter : null;
  st.extra = submitterFields(e, form, st.submitter);
  states.set(form, st);
  const when = form.getAttribute("data-opt-when");
  if (when) {
    const [k, v] = when.split(":");
    if (formValue(e, form, k) !== v) return; // this submit button is not an optimistic one
  }
  const mode = form.getAttribute("data-opt");
  if (mode === "set") applySet(e, form, st);
  else if (mode === "remove") applyRemove(form, st);
  else if (mode === "insert") applyInsert(e, form, st);
  const pop = form.closest("[popover]");
  if (pop && typeof pop.hidePopover === "function" && !form.hasAttribute("data-opt-keep-open")) {
    try { pop.hidePopover(); st.undo.push(() => { try { pop.showPopover(); } catch { /* gone */ } }); } catch { /* not showing */ }
  }
});

function rollback(form, st) {
  st.timers.forEach(clearTimeout);
  st.gone.forEach(clearTimeout);
  st.undo.reverse().forEach((f) => f());
  st.undo = [];
}

function fail(form, message, replaced) {
  const st = states.get(form);
  if (!st) return;
  rollback(form, st);
  states.delete(form);
  if (!message) return; // inline validation re-rendered the form: nothing to retry
  const sub = st.submitter;
  const action = replaced ? null : {
    label: "Retry",
    run: () => {
      if (!form.isConnected) return;
      // htmx reads the clicked button from its own click tracking, not from requestSubmit(submitter), so the button's name/value
      // (e.g. op=done) goes in as hidden inputs for this one submit.
      const added = (st.extra || []).map(([n, v]) => {
        const i = document.createElement("input");
        i.type = "hidden"; i.name = n; i.value = v; i.setAttribute("data-retry-field", "");
        form.append(i);
        return i;
      });
      try { form.requestSubmit(); } catch { form.requestSubmit(sub && sub.isConnected ? sub : undefined); }
      setTimeout(() => added.forEach((i) => i.remove()), 0);
    },
  };
  toast(message, "err", action);
}

document.addEventListener("htmx:beforeSwap", (e) => {
  const form = optForm(e);
  const xhr = e.detail && e.detail.xhr;
  if (!form || !xhr) return;
  const st = states.get(form);
  if (!st) return;
  if (xhr.status < 400) { // success: the co-refresh morph reconciles; drop the pending marker once settled
    st.gone.forEach(clearTimeout); // a morph may reuse the node for the next state: never hide it late
    const id = setTimeout(() => {
      st.added.forEach((n) => n.classList.remove("is-pending"));
      document.querySelectorAll("[data-opt-pending]").forEach((n) => { n.classList.remove("is-pending"); n.removeAttribute("data-opt-pending"); });
      states.delete(form);
    }, 1500);
    st.timers.push(id);
    return;
  }
  const flash = flashOf(e);
  const t = e.detail.target;
  let replaced = !!t && (t === form || t.contains(form)); // the form node itself is swapped away: nothing left to retry
  if (replaced && t.id && flash) { // a bare flash would replace the whole target (e.g. #connections): keep the rolled-back DOM instead
    const doc = new DOMParser().parseFromString(xhr.responseText || "", "text/html");
    if (!doc.getElementById(t.id)) { e.detail.shouldSwap = false; replaced = false; }
  }
  const message = flash ? flash.text : (xhr.status === 422 ? "" : `Request failed (${xhr.status}).`);
  fail(form, message, replaced);
});
document.addEventListener("htmx:sendError", (e) => { const f = optForm(e); if (f) fail(f, "Network error. Nothing was saved.", false); });
document.addEventListener("htmx:timeout", (e) => { const f = optForm(e); if (f) fail(f, "The request timed out. Nothing was saved.", false); });
