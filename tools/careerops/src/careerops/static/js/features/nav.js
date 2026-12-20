// Instant navigation (wave 9, phase 2). The whole app is boosted (<body hx-boost="true">): an in-app link swaps #main in place
// (idiomorph + view transition), pushes the URL, keeps the one SSE connection and the page chrome alive.
//
// Why the swap target is chosen here and not with hx-target/hx-select/hx-swap attributes: those are inherited by every htmx element
// below them (live refreshes, posts, filters) and would change what they do. `htmx:beforeSwap` only sees boosted requests
// (detail.boosted), so the override cannot leak.
//
// Never boosted (full page load, on purpose): /graph (its page_scripts load d3), /_design (page-only stylesheet), *.csv and every
// other non-page path, external links, target/download links, modified clicks. Elements driven by their own JS (data-drawer-close,
// data-open-details, data-copy, data-ask-intro, data-chip-remove) keep their handlers: the boosted request is cancelled.
import { closeOverlay, currentOverlay } from "./overlay.js";
import { closeMore } from "./more-sheet.js";

// Morph (idiomorph) only pays off when staying on the same path (filter/sort/page changes keep focus and state). A different path
// is a new page: diffing ~7k nodes of one list against another cost 225 ms, a plain swap is a few ms.
const MAIN_SWAP_SAME = "morph:outerHTML transition:true show:window:top";
const MAIN_SWAP_NEW = "outerHTML transition:true show:window:top";
const PAGE = /^\/(?:(?:contacts|jobs|companies)(?:\/[^/.]+)?|ops(?:\/task\/[^/]+)?|activity|search)?\/?$/;
const JS_OWNED = "[data-drawer-close], [data-open-details], [data-copy], [data-ask-intro], [data-chip-remove], [data-no-boost]";
const CHROME = [".nav-top", ".nav-bottom", "#more-sheet nav", "#counters"];

/** The same-origin URL when `href` is an app page that can be swapped into #main, else null (full load). */
export function pageUrl(href) {
  try {
    const u = new URL(href, location.href);
    return u.origin === location.origin && PAGE.test(u.pathname) ? u : null;
  } catch { return null; }
}

/** The boostable URL for an anchor, or null (external, target, download, JS-owned, or not a boosted page). */
export function boostUrl(a) {
  if (!a || a.tagName !== "A" || !a.hasAttribute("href")) return null;
  if ((a.target && a.target !== "_self") || a.hasAttribute("download") || a.matches(JS_OWNED) || a.closest("[hx-boost='false']")) return null;
  return pageUrl(a.href);
}

try { history.scrollRestoration = "manual"; } catch { /* old browsers */ }   // htmx restores scroll itself; the browser must not race it
const here = () => location.pathname + location.search;
const keyOf = (u) => u.pathname + u.search;
let inflight = null;   // the element whose boosted request is running (a newer navigation aborts it)
let pending = null;    // { doc } of the boosted response being swapped
let announced = 0;
const scrolls = new Map();   // "/path?query" -> scrollY when a boosted navigation left it (htmx snapshots scroll after show:window:top has run)

export function announce(text) {
  const el = document.getElementById("nav-announce");
  if (!el) return;
  el.textContent = "";
  cancelAnimationFrame(announced);
  announced = requestAnimationFrame(() => { el.textContent = text; });
}

/** Focus the page heading (or #main) without scrolling: screen-reader users land at the top of the new page. */
export function focusMain() {
  const t = document.querySelector("#main h1") || document.getElementById("main");
  if (!t) return;
  if (!t.hasAttribute("tabindex")) {
    t.setAttribute("tabindex", "-1");
    t.addEventListener("blur", () => t.removeAttribute("tabindex"), { once: true });
  }
  try { t.focus({ preventScroll: true }); } catch { t.focus(); }
}

/** Go to an in-app URL the boosted way (history push, #main swap), or with a full load when the URL cannot be boosted. */
export function navigate(href) {
  const target = new URL(href, location.href);
  const u = pageUrl(target.href);
  if (!u || !window.htmx) { location.assign(target.href); return; }
  if (keyOf(u) === here() && !u.hash) { document.body.dispatchEvent(new CustomEvent("co-refresh")); return; }
  // A throwaway boosted link: htmx runs the exact same path as a real click (HX-Boosted, push, history snapshot).
  const a = document.createElement("a");
  a.href = keyOf(u) + u.hash; a.hidden = true; a.tabIndex = -1; a.setAttribute("aria-hidden", "true");
  document.body.append(a);
  window.htmx.process(a);
  const drop = () => a.remove();
  a.addEventListener("htmx:afterRequest", drop, { once: true });
  setTimeout(drop, 20000);
  a.click();
}

// ---- every boosted request -------------------------------------------------------------------------------------------------
document.addEventListener("htmx:beforeRequest", (e) => {
  const d = e.detail, cfg = d.requestConfig;
  if (!cfg || !cfg.boosted || cfg.verb !== "get") return;
  const elt = d.elt, path = cfg.path || (d.pathInfo && d.pathInfo.requestPath) || "";
  const ev = cfg.triggeringEvent;
  if (elt && elt.matches && elt.matches(JS_OWNED)) { e.preventDefault(); return; }       // its own handler does the work
  if (ev && ev.shiftKey && elt && elt.tagName === "A") { e.preventDefault(); window.open(path, "_blank", "noopener"); return; }
  if (!pageUrl(path) || (elt && elt.hasAttribute && elt.hasAttribute("download"))) { e.preventDefault(); location.assign(path); return; }
  if (inflight && inflight !== elt) window.htmx.trigger(inflight, "htmx:abort");
  inflight = elt;
  if (currentOverlay()) closeOverlay(true);
  closeMore();
  document.documentElement.setAttribute("data-navigating", "");
});

document.addEventListener("htmx:afterRequest", (e) => {
  if (e.detail.elt === inflight) inflight = null;
  if (e.detail.requestConfig && e.detail.requestConfig.boosted && !pending) document.documentElement.removeAttribute("data-navigating");
});

document.addEventListener("htmx:beforeSwap", (e) => {
  const d = e.detail;
  if (!d.boosted) return;
  inflight = null;
  if (!d.shouldSwap) return;
  const main = document.getElementById("main");
  const body = d.serverResponse;
  if (!main || typeof body !== "string" || !/\sid=["']main["']/.test(body)) {   // not a full app page: show it for real
    d.shouldSwap = false;
    document.documentElement.removeAttribute("data-navigating");
    location.assign((d.pathInfo && d.pathInfo.requestPath) || location.href);
    return;
  }
  scrolls.set(here(), window.scrollY);
  d.target = main;
  d.selectOverride = "#main";
  const to = String((d.pathInfo && (d.pathInfo.finalRequestPath || d.pathInfo.requestPath)) || "").split(/[?#]/)[0].replace(/\/$/, "");
  d.swapOverride = to === location.pathname.replace(/\/$/, "") ? MAIN_SWAP_SAME : MAIN_SWAP_NEW;
  pending = { doc: new DOMParser().parseFromString(body, "text/html") };
});

/** Page chrome outside #main (both navs, the counters) comes from the same response, so aria-current and counts stay right. */
function syncChrome(doc) {
  const I = window.Idiomorph;
  if (!I) return;
  for (const sel of CHROME) {
    const cur = document.querySelector(sel), next = doc.querySelector(sel);
    if (cur && next) I.morph(cur, document.importNode(next, true), { morphStyle: "outerHTML" });
  }
}

document.addEventListener("htmx:afterSwap", (e) => {
  if (!pending || !e.detail.boosted) return;
  syncChrome(pending.doc);
});

document.addEventListener("htmx:afterSettle", () => {
  if (!pending) return;
  pending = null;
  document.documentElement.removeAttribute("data-navigating");
  document.dispatchEvent(new CustomEvent("co-navigated"));
  focusMain();
  announce(document.title);
});

// ---- history -----------------------------------------------------------------------------------------------------------------
// The snapshot is #app (hx-history-elt); overlays, dialogs and toasts live outside it. Clean transient UI state first so a
// restored page never shows an open popover, the open More sheet, a j/k selection or a mid-flash row.
document.addEventListener("htmx:beforeHistorySave", (e) => {
  const saved = e.detail && e.detail.path;
  if (!document.documentElement.hasAttribute("data-navigating") && saved) scrolls.set(saved, window.scrollY);   // leaving by back/forward: scroll is still ours
  if (!pageUrl(saved || location.href)) { e.preventDefault(); return; }   // /graph & co: a restored snapshot would lack their scripts
  closeMore();
  document.querySelectorAll("[popover]:popover-open").forEach((p) => { try { p.hidePopover(); } catch { /* gone */ } });
  document.querySelectorAll("#app [data-row][aria-selected]").forEach((r) => r.removeAttribute("aria-selected"));
  document.querySelectorAll("#app .row-flash").forEach((r) => r.classList.remove("row-flash"));
});

// Stale-while-revalidate: the cached page shows at once, then #live and the counters re-fetch in the background.
document.addEventListener("htmx:historyRestore", () => {
  document.dispatchEvent(new CustomEvent("co-navigated"));
  closeMore();
  focusMain();
  announce(document.title);
  const y = scrolls.get(here()) ?? 0;
  for (const ms of [0, 60, 200]) setTimeout(() => window.scrollTo({ top: y, behavior: "instant" }), ms);   // htmx restores its own (0) value last
  setTimeout(() => {
    document.body.dispatchEvent(new CustomEvent("co-refresh"));
    if (window.htmx && document.getElementById("counters")) window.htmx.ajax("GET", "/counters", { target: "#counters", swap: "morph:innerHTML" });
  }, 0);
});
