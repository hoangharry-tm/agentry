// htmx request plumbing: CSRF header, error toasts, agent toasts from SSE, busy buttons, inline validation reset.
import { csrfToken, flashOf } from "../core/htmx.js";
import { toast } from "./toast.js";

document.addEventListener("htmx:configRequest", (e) => {
  e.detail.headers["X-CSRF-Token"] = csrfToken();
  // Filter GETs: drop empty params so pushed URLs stay short (?stage=hot, not ?q=&stage=hot&...).
  if (e.detail.verb === "get" && e.detail.formData) {
    for (const [k, v] of Array.from(e.detail.formData.entries())) if (v === "") e.detail.formData.delete(k);
  }
});
// After a 422 re-render (inline errors), move focus to the first invalid field. The swapped target is often the form itself
// (replaced in place, so the old node is detached): look in the live document, preferring the open dialog/popover.
document.addEventListener("htmx:afterSwap", (e) => {
  if (!e.detail.xhr || e.detail.xhr.status !== 422) return;
  const t = e.detail.target;
  const focusBad = () => {
    const roots = [t && t.isConnected ? t : null, document.querySelector("dialog[open]"), document.querySelector("[popover]:popover-open"), document].filter(Boolean);
    for (const r of roots) {
      const bad = r.querySelector("[aria-invalid='true']");
      if (bad) { bad.focus(); if (document.activeElement === bad) return; }
    }
  };
  focusBad();
  setTimeout(focusBad, 0);   // htmx settle can still re-enable/replace controls after afterSwap
});
// data-opt forms report their own failures (with Retry) in optimistic.js.
const isOpt = (e) => !!(e.detail && e.detail.elt && e.detail.elt.hasAttribute && e.detail.elt.hasAttribute("data-opt"));
document.addEventListener("htmx:responseError", (e) => {
  if (isOpt(e)) return;
  const s = e.detail.xhr ? e.detail.xhr.status : 0;
  toast(s === 403 ? "Forbidden (session or CSRF check failed). Reload the page."
    : s === 429 ? "Too many requests, slow down." : `Request failed (${s}).`, "err");
});
document.addEventListener("htmx:sendError", (e) => { if (!isOpt(e)) toast("Network error.", "err"); });
document.addEventListener("htmx:sseMessage", (e) => {
  const ev = e.detail;
  if (!ev || ev.type !== "toast" || typeof ev.data !== "string") return;
  try { const p = JSON.parse(ev.data); if (p.summary) toast(p.summary, "agent"); } catch { /* ignore malformed */ }
});

// One feedback style: every server flash (htmx response, any target) becomes the app toast. Failures whose flash lands inside a
// popover or the edit drawer stay inline there (the surface stays open for the fix); everything else is toasted.
// (beforeSwap, not afterRequest: forms that replace themselves are detached by then and their events no longer reach the document)
document.addEventListener("htmx:beforeSwap", (e) => {
  const elt = e.detail && e.detail.requestConfig && e.detail.requestConfig.elt;
  if (!elt || elt.tagName !== "FORM" || e.detail.requestConfig.verb === "get") return;
  const flash = flashOf(e);
  if (!flash) return;
  const t = e.detail.target;
  if (flash.err && elt.hasAttribute("data-opt")) return; // optimistic.js toasts it (with Retry) and rolls back
  if (flash.err && t && t.closest && t.closest("[popover], dialog")) return; // the error is rendered inline, next to the field being fixed
  toast(flash.text, flash.err ? "err" : "");
});

// Buttons are busy while a request is in flight (CSS spinner keys off .htmx-request).
function submitButtons(el) {
  if (!el || !el.tagName) return [];
  if (el.tagName === "FORM") return Array.from(el.querySelectorAll("button[type='submit'], button:not([type])"));
  return el.tagName === "BUTTON" ? [el] : [];
}
// The sr-only .btn-status is empty while idle (so "Working…" never leaks into the accessible name) and is filled only while busy.
function setBusy(b, on) {
  const st = b.querySelector(".btn-status");
  if (on) { b.setAttribute("aria-busy", "true"); b.disabled = true; if (st) st.textContent = st.dataset.busy || "Working…"; }
  else { b.removeAttribute("aria-busy"); b.disabled = false; if (st) st.textContent = ""; }
}
document.addEventListener("htmx:beforeRequest", (e) => submitButtons(e.detail && e.detail.elt).forEach((b) => setBusy(b, true)));
document.addEventListener("htmx:afterRequest", (e) => submitButtons(e.detail && e.detail.elt).forEach((b) => setBusy(b, false)));

// Typing in an invalid field clears its error state.
document.addEventListener("input", (e) => {
  const t = e.target;
  if (!t || !t.getAttribute || t.getAttribute("aria-invalid") !== "true") return;
  t.removeAttribute("aria-invalid");
  const f = t.closest(".field");
  if (f) { f.removeAttribute("data-invalid"); const m = f.querySelector(".field-error"); if (m) m.hidden = true; }
});
