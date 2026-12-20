// DOM + storage helpers shared by every feature. No globals.
export const root = document.documentElement;
export const $ = (sel, ctx = document) => ctx.querySelector(sel);
export const $$ = (sel, ctx = document) => Array.from(ctx.querySelectorAll(sel));

export const FOCUSABLE = "a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex='-1'])";

export const store = {
  get(k) { try { return localStorage.getItem(k); } catch { return null; } },
  put(k, v) {
    try { if (v === null) localStorage.removeItem(k); else localStorage.setItem(k, v); } catch { /* storage may be blocked */ }
  },
};

/** The single "user is typing" guard: shortcuts must not fire while this is true. */
export function typing(el) {
  if (!el || !el.tagName) return false;
  if (el.isContentEditable) return true;
  return el.tagName === "TEXTAREA" || el.tagName === "SELECT" || el.tagName === "INPUT";
}

export function onReady(fn) {
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", fn, { once: true });
  else fn();
}

/** Same-origin check for hrefs that come from the DOM. */
export function sameOrigin(href) {
  try { return new URL(href, location.href).origin === location.origin; } catch { return false; }
}
