// idiomorph (htmx "morph" extension) defaults for live refreshes of #live: keep client-side state while the
// server HTML is merged in place, and flash rows whose content changed.
// Callbacks are installed here (not via inline `morph:{...}` configs, which would need Function()).
const I = window.Idiomorph;

if (I && I.defaults) {
  I.defaults.ignoreActiveValue = true; // never overwrite what the user is typing
  const changed = new WeakSet();
  I.defaults.callbacks.beforeAttributeUpdated = (name, el) => {
    if (name === "open" && el.tagName === "DETAILS") return false;            // user-toggled disclosures stay as they are
    if (name === "aria-selected" && el.hasAttribute("data-row")) return false; // j/k selection is client state
    if (name === "tabindex" && el.tagName === "SUMMARY") return false;          // owned by disclosures.js
    return true;
  };
  I.defaults.callbacks.beforeNodeMorphed = (oldNode, newNode) => {
    if (oldNode.nodeType === 1 && newNode.nodeType === 1 && !document.documentElement.hasAttribute("data-navigating") && oldNode.matches(".num, .tnum, .needs-n") && !oldNode.closest("[data-row]") && oldNode.textContent !== newNode.textContent) ticks.add(oldNode);
    if (oldNode.nodeType === 1 && !document.documentElement.hasAttribute("data-navigating") && oldNode.hasAttribute("data-row") && oldNode.innerHTML !== newNode.innerHTML) changed.add(oldNode);
    return true;
  };
  const navigating = () => document.documentElement.hasAttribute("data-navigating");
  const ticks = new WeakSet();
  const TICK = ".num, .tnum, .needs-n";
  I.defaults.callbacks.afterNodeAdded = (node) => {
    // a row/card that appears in a live refresh fades in; not during navigation (the whole page is new then)
    if (node.nodeType !== 1 || navigating() || !node.matches("[data-row], .kcard")) return;
    node.classList.add("row-enter");
    node.addEventListener("animationend", () => node.classList.remove("row-enter"), { once: true });
  };
  I.defaults.callbacks.afterNodeMorphed = (node) => {
    if (ticks.delete(node)) {
      node.classList.remove("num-tick");
      void node.offsetWidth;
      node.classList.add("num-tick");
      node.addEventListener("animationend", () => node.classList.remove("num-tick"), { once: true });
    }
    if (!changed.has(node)) return;
    changed.delete(node);
    node.classList.remove("row-flash");
    void node.offsetWidth; // restart the animation
    node.classList.add("row-flash");
    node.addEventListener("animationend", () => node.classList.remove("row-flash"), { once: true });
  };
}

// Stable identity for rows: idiomorph matches nodes by id, so rows get ids derived from their link
// (<tr data-row data-href="/contacts/7"> -> id="row:/contacts/7"). A reorder then moves the row (keeping focus,
// selection and flash state) instead of rewriting whichever row sits at that position.
function keyRows(scope) {
  const seen = new Map();
  scope.querySelectorAll("[data-row]").forEach((r) => {
    const href = r.getAttribute("data-href") || r.querySelector("a[href]")?.getAttribute("href");
    if (!href) return;
    const n = (seen.get(href) || 0) + 1;
    seen.set(href, n);
    if (!r.id || r.id.startsWith("row:")) r.id = "row:" + href + (n > 1 ? "#" + n : "");
  });
}
document.addEventListener("htmx:afterSettle", () => keyRows(document));
document.addEventListener("htmx:beforeSwap", (e) => {
  const d = e.detail;
  if (!d || !d.target || d.target.id !== "live" || typeof d.serverResponse !== "string") return;
  const doc = new DOMParser().parseFromString(d.serverResponse, "text/html");
  keyRows(doc);
  d.serverResponse = doc.documentElement.outerHTML;
});
keyRows(document);

// Shared-element transition: the clicked list row's name link gets .vt-src for the boosted request, so the browser pairs it with the
// detail page's h1.vt-title (both carry view-transition-name: entity-title in motion.css; only one element may hold a name at a time).
const DETAIL = /^\/(?:contacts|jobs|companies)\/[^/.?#]+\/?$/;
const clearSrc = () => document.querySelectorAll(".vt-src").forEach((el) => el.classList.remove("vt-src"));
document.addEventListener("htmx:beforeRequest", (e) => {
  const cfg = e.detail && e.detail.requestConfig;
  if (!cfg || !cfg.boosted || cfg.verb !== "get") return;
  clearSrc();
  const path = String(cfg.path || "").split(/[?#]/)[0];
  if (!DETAIL.test(path) || matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  const link = Array.from(document.querySelectorAll('[data-row] .cell-primary a, .kcard[href] .kcard-title, a.kcard[href]'))
    .map((a) => (a.matches("a.kcard") ? a.querySelector(".kcard-title") || a : a.matches(".kcard-title") ? a : a))
    .find((a) => { const h = a.closest("a[href]") || a; return h.getAttribute("href") === path; });
  if (link) link.classList.add("vt-src");
});
document.addEventListener("htmx:afterSettle", clearSrc);
document.addEventListener("htmx:afterRequest", (e) => { if (e.detail && e.detail.requestConfig && e.detail.requestConfig.boosted && !e.detail.successful) clearSrc(); });
