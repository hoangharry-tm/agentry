// Ops drawer: server-rendered [data-drawer] panels (inline or fixed). Focus management, history, focus trap.
// (The global native <dialog> edit drawer is a separate feature: edit-dialog.js.)
import { FOCUSABLE, sameOrigin } from "../core/dom.js";
import { onKey } from "../core/keys.js";

let opener = null;
const panels = () => Array.from(document.querySelectorAll("[data-drawer]"));
const livePanel = () => panels().find((p) => !p.classList.contains("is-inline"));
export const drawerOpen = () => !!livePanel();

function remember(el) { if (el && el !== document.body) opener = el; }
document.addEventListener("click", (e) => { remember(e.target.closest && e.target.closest("[data-drawer-open]")); });
document.addEventListener("htmx:beforeRequest", (e) => {
  const el = e.detail && e.detail.elt;
  if (el && el.hasAttribute && el.hasAttribute("data-drawer-open")) remember(el);
});

function initDrawer(panel) {
  if (panel.getAttribute("data-ready")) return;
  panel.setAttribute("data-ready", "1");
  if (panel.parentElement && panel.parentElement.classList.contains("drawer")) panel.parentElement.classList.add("open");
  if (!opener) { // server-rendered open (?task=...): the opener is the link that points at this exact URL
    const here = location.pathname + location.search;
    const link = Array.from(document.querySelectorAll("a[href]")).find((a) => a.getAttribute("href").split("#")[0] === here && !panel.contains(a));
    if (link) opener = link;
  }
  const title = panel.querySelector(".drawer-title");
  if (title) {
    const focusTitle = () => {
      if (!panel.contains(document.activeElement)) { try { title.focus({ preventScroll: true }); } catch { title.focus(); } }
    };
    focusTitle();
    // a "#drawer" fragment navigation blurs focus after DOMContentLoaded: take it back once the page has settled
    setTimeout(focusTitle, 80);
    addEventListener("load", focusTitle, { once: true });
  }
}

function closeDrawer(panel) {
  const host = panel.closest("[data-drawer-host], .drawer") || panel.parentElement;
  const href = panel.getAttribute("data-close-href");
  if (host.hasAttribute("data-drawer-host")) host.remove();
  else { host.classList.remove("open"); while (host.firstChild) host.removeChild(host.firstChild); }
  try { if (href && sameOrigin(href)) history.replaceState(null, "", href); } catch { /* ignore */ }
  const back = opener && document.contains(opener) ? opener : document.querySelector("main h1, main");
  opener = null;
  if (back) {
    if (!back.matches("a, button, input, select, textarea, [tabindex]")) back.setAttribute("tabindex", "-1");
    back.focus();
  }
}

document.addEventListener("click", (e) => {
  const c = e.target.closest && e.target.closest("[data-drawer-close]");
  const panel = panels()[0];
  if (!c || !panel) return;
  e.preventDefault();
  closeDrawer(panel);
});

onKey(50, (e, ctx) => {
  const panel = livePanel();
  if (!panel) return false;
  if (ctx.key === "Escape" && !ctx.typing) { e.preventDefault(); closeDrawer(panel); return true; }
  if (ctx.key === "Tab") { // trap focus inside the panel
    const f = Array.from(panel.querySelectorAll(FOCUSABLE)).filter((n) => n.offsetParent !== null);
    if (!f.length) return false;
    const first = f[0], last = f[f.length - 1], a = document.activeElement;
    if (!panel.contains(a)) { e.preventDefault(); first.focus(); }
    else if (e.shiftKey && (a === first || a.classList.contains("drawer-title"))) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && a === last) { e.preventDefault(); first.focus(); }
  }
  return false;
});

function initAll() { panels().forEach((p) => { if (!p.classList.contains("is-inline")) initDrawer(p); }); }
document.addEventListener("htmx:afterSettle", initAll);
initAll();
