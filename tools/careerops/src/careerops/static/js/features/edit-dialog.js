// Global edit drawer (native <dialog id="edit-drawer">) and auto-hiding popovers. Contract: design/WAVE6.md "A contracts".
//
//   <button data-edit="/contacts/7/edit" data-edit-title="Edit contact">  GET the URL (htmx) into the dialog body, showModal()
//   <button data-close-dialog>                                             closes the dialog
//   any htmx form inside the dialog or inside a [popover] that gets a 2xx response -> dialog closes / popover hides.
import { requestIn, ok2xx, flashOf } from "../core/htmx.js";
import { onKey } from "../core/keys.js";
import { toast } from "./toast.js";

const dlg = document.getElementById("edit-drawer");
const body = document.getElementById("edit-drawer-body");
const titleEl = document.getElementById("edit-drawer-title");
let opener = null;

function openEdit(btn) {
  if (!dlg || !body || typeof dlg.showModal !== "function") return;
  const url = btn.getAttribute("data-edit");
  if (!url || !url.startsWith("/") || url.startsWith("//")) return; // same-origin paths only
  opener = btn;
  if (titleEl) titleEl.textContent = btn.getAttribute("data-edit-title") || "Edit";
  body.replaceChildren();
  const loading = document.createElement("p");
  loading.className = "muted"; loading.textContent = "Loading…";
  body.appendChild(loading);
  if (!dlg.open) dlg.showModal();
  window.htmx.ajax("GET", url, { target: body, swap: "innerHTML" }).then(() => {
    (body.querySelector("[autofocus], input:not([type=hidden]), textarea, select") || titleEl)?.focus?.();
  }, () => {});
}

function closeEdit() { if (dlg && dlg.open) dlg.close(); }

if (dlg) {
  document.addEventListener("click", (e) => {
    const t = e.target.closest && e.target.closest("[data-edit]");
    if (t) { e.preventDefault(); openEdit(t); return; }
    if (e.target.closest && e.target.closest("[data-close-dialog]") && dlg.contains(e.target)) { e.preventDefault(); closeEdit(); return; }
    if (e.target === dlg) closeEdit(); // click on the backdrop
  });
  dlg.addEventListener("close", () => {
    body.replaceChildren(); // never keep stale form values around
    const o = opener; opener = null;
    if (o && document.contains(o)) o.focus();
  });
  // load failure of the form fetch
  document.addEventListener("htmx:responseError", (e) => {
    if (e.detail.target === body) {
      body.replaceChildren();
      const p = document.createElement("p");
      p.className = "drawer-fail"; p.setAttribute("role", "alert");
      p.textContent = `Could not load the form (${e.detail.xhr.status}).`;
      body.appendChild(p);
    }
  });
}

// `e` opens the page's edit drawer (the first visible [data-edit] button); the key guards (typing, modifiers, open dialog) run before us.
onKey(78, (e, ctx) => {
  if (ctx.mod || ctx.key !== "e" || !dlg || dlg.open) return false;
  const btn = Array.from(document.querySelectorAll("[data-edit]")).find((b) => b.offsetParent !== null && !b.closest("[popover], dialog, tr"));
  if (!btn) return false;
  e.preventDefault(); openEdit(btn);
  return true;
});

document.addEventListener("htmx:afterRequest", (e) => {
  if (!ok2xx(e)) return;
  const elt = e.detail.elt;
  if (!elt || elt.tagName !== "FORM") return; // only form submissions, not the GET that loads the body
  const flash = flashOf(e);
  if (flash && flash.err) return; // validation/server message in a 2xx body: leave the surface open
  if (dlg && dlg.open && dlg.contains(elt)) {
    closeEdit();
    if (!flash) toast("Saved"); // a flash in the body is toasted by requests.js (one toast style everywhere)
    return;
  }
  const pop = requestIn(e, "[popover]");
  if (pop && typeof pop.hidePopover === "function") { try { pop.hidePopover(); } catch { /* not showing */ } }
});
