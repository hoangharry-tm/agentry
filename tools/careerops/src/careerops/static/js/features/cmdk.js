// Command bar: static items filtered client-side, htmx /search results, ARIA combobox bookkeeping.
import { $, $$ } from "../core/dom.js";
import { onKey } from "../core/keys.js";
import { closeOverlay, currentOverlay, openHelp, openOverlay, overlayKeys } from "./overlay.js";
import { cycleTheme, toggleDensity } from "./theme.js";
import { navigate } from "./nav.js";

const cmd = document.getElementById("cmdk");
const input = document.getElementById("cmdk-input");
let moved = false, activeOpt = -1;

const OPT = ".cmdk-item, .cmdk-results .result";
const opts = () => $$(OPT, cmd).filter((n) => !n.closest("[hidden]") && !n.hidden);

function prepOpts() {
  let n = 0;
  $$(OPT, cmd).forEach((o) => {
    o.setAttribute("role", "option"); o.tabIndex = -1;
    if (!o.id) o.id = `cmdk-opt-${++n}-${Math.random().toString(36).slice(2, 6)}`;
  });
  $$(".cmdk-results ul, .cmdk-results li, .cmdk-results h2, .cmdk-results .search-groups").forEach((n2) => n2.setAttribute("role", "presentation"));
  $$(".cmdk-results .search-group").forEach((g) => {
    g.setAttribute("role", "group");
    const h = g.querySelector("h2");
    if (h) g.setAttribute("aria-label", h.textContent.replace(/\s+/g, " ").trim());
  });
}

function setActive(i) {
  const o = opts();
  $$(".is-active", cmd).forEach((n) => { n.classList.remove("is-active"); n.removeAttribute("aria-selected"); });
  if (!o.length) { activeOpt = -1; input.removeAttribute("aria-activedescendant"); return; }
  activeOpt = (i + o.length) % o.length;
  const a = o[activeOpt];
  a.classList.add("is-active"); a.setAttribute("aria-selected", "true");
  input.setAttribute("aria-activedescendant", a.id);
  a.scrollIntoView({ block: "nearest" });
}

function filterStatic() {
  const q = input.value.toLowerCase().trim().split(/\s+/).filter(Boolean);
  $$(".cmdk-item", cmd).forEach((n) => {
    const label = n.getAttribute("data-label") || "";
    n.hidden = !q.every((t) => label.includes(t));
  });
  $$("[data-cmd-group]", cmd).forEach((g) => { g.hidden = !$$(".cmdk-item", g).some((n) => !n.hidden); });
}

export function openCmd() {
  if (!cmd || !input) return;
  input.value = "";
  $("#cmdk-results").innerHTML = "";
  filterStatic(); prepOpts(); moved = false;
  openOverlay(cmd, input);
  setActive(0);
}

function runAction(name) {
  if (name === "theme") cycleTheme();
  else if (name === "density") toggleDensity();
  else if (name === "help") { closeOverlay(true); openHelp(); return; }
  closeOverlay();
}

if (cmd && input) {
  input.addEventListener("input", () => {
    moved = false; filterStatic();
    if (!input.value.trim()) $("#cmdk-results").innerHTML = "";
    setActive(0);
  });
  cmd.addEventListener("click", (e) => {
    const a = e.target.closest("[data-cmd-action]");
    if (a) { e.preventDefault(); runAction(a.getAttribute("data-cmd-action")); }
  });
  document.addEventListener("htmx:afterSwap", (e) => {
    if (e.target && e.target.id === "cmdk-results") { prepOpts(); setActive(moved ? activeOpt : 0); }
  });
  overlayKeys.set(cmd, (e) => {
    const k = e.key;
    if (k === "ArrowDown" || (e.ctrlKey && k === "n")) { e.preventDefault(); moved = true; setActive(activeOpt + 1); }
    else if (k === "ArrowUp" || (e.ctrlKey && k === "p")) { e.preventDefault(); moved = true; setActive(activeOpt - 1); }
    else if (k === "Enter") {
      e.preventDefault();
      const o = opts();
      if (activeOpt >= 0 && o[activeOpt]) o[activeOpt].click();
      else if (input.value.trim()) { closeOverlay(true); navigate("/search?q=" + encodeURIComponent(input.value.trim())); }
    }
  });
  document.addEventListener("click", (e) => { if (e.target.closest && e.target.closest("#cmd-open")) openCmd(); });
  // Ctrl/Cmd+K toggles the command bar from anywhere (even while typing).
  onKey(10, (e, ctx) => {
    if ((e.metaKey || e.ctrlKey) && !e.altKey && ctx.key.toLowerCase() === "k") {
      e.preventDefault();
      if (currentOverlay() === cmd) closeOverlay(); else openCmd();
      return true;
    }
    return false;
  });
  prepOpts();
}
