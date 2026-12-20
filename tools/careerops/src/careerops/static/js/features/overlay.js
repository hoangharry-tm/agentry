// Modal overlays (command bar, help): inert app, focus trap, Escape, focus restore.
import { $, $$, root } from "../core/dom.js";
import { onKey } from "../core/keys.js";
import { closeMore } from "./more-sheet.js";

const app = document.getElementById("app");
let current = null;
let lastFocus = null;
/** Per-overlay extra key handler: overlayKeys.set(el, (event) => void). */
export const overlayKeys = new Map();

export const currentOverlay = () => current;

export function openOverlay(el, focusEl) {
  if (!el) return;
  if (current) closeOverlay(true);
  lastFocus = document.activeElement;
  closeMore();
  el.hidden = false; current = el;
  root.classList.add("is-modal");
  if (app) app.inert = true;
  (focusEl || el.querySelector("button, input"))?.focus();
}

export function closeOverlay(keepFocus) {
  if (!current) return;
  current.hidden = true; current = null;
  root.classList.remove("is-modal");
  if (app) app.inert = false;
  if (!keepFocus && lastFocus && lastFocus.focus) lastFocus.focus();
}

export function openHelp() {
  const help = document.getElementById("help");
  openOverlay(help, help && $("button", help));
}

function trapTab(e) {
  const f = $$("button, [href], input, select, textarea, [tabindex]", current).filter((n) => n.tabIndex >= 0 && !n.disabled && !n.closest("[hidden]"));
  if (!f.length) { e.preventDefault(); return; }
  const first = f[0], last = f[f.length - 1];
  if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
  else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
  else if (!f.includes(document.activeElement)) { e.preventDefault(); first.focus(); }
}

onKey(20, (e, ctx) => {
  if (!current) return false;
  if (ctx.key === "Escape") { e.preventDefault(); closeOverlay(); }
  else if (ctx.key === "Tab") trapTab(e);
  else { const h = overlayKeys.get(current); if (h) h(e); }
  return true;
});

document.addEventListener("click", (e) => {
  if (current && e.target.closest && e.target.closest("[data-overlay-close]")) closeOverlay();
});
