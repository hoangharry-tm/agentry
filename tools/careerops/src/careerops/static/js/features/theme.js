// Theme (system | light | dark) and density (compact | comfortable), persisted per browser.
// The stored values are applied before first paint by /static/theme-boot.js.
import { $$, root, store } from "../core/dom.js";
import { mqWide } from "../core/bp.js";

const wide = mqWide();
export const theme = () => root.getAttribute("data-theme") || "system";
export const density = () => root.getAttribute("data-density") || (wide.matches ? "compact" : "comfortable");

export function syncToggles() {
  const t = theme(), d = density();
  $$('[data-toggle="theme"]').forEach((b) => { b.setAttribute("aria-label", "Theme: " + t); b.title = `Theme: ${t} (click to change)`; });
  $$('[data-toggle="density"]').forEach((b) => {
    b.setAttribute("aria-pressed", d === "compact" ? "true" : "false");
    b.setAttribute("aria-label", "Density: " + d);
    b.title = `Density: ${d} (click to change)`;
  });
  $$("[data-theme-label]").forEach((n) => { n.textContent = "Theme: " + t; });
  $$("[data-density-label]").forEach((n) => { n.textContent = "Density: " + d; });
}

export function cycleTheme() {
  const next = { system: "light", light: "dark", dark: "system" }[theme()];
  if (next === "system") { root.removeAttribute("data-theme"); store.put("careerops-theme", null); }
  else { root.setAttribute("data-theme", next); store.put("careerops-theme", next); }
  syncToggles();
}

export function toggleDensity() {
  const next = density() === "compact" ? "comfortable" : "compact";
  root.setAttribute("data-density", next); store.put("careerops-density", next);
  syncToggles();
}

// dev/review switch: ?theme=light|dark|system  ?density=compact|comfortable
try {
  const qs = new URLSearchParams(location.search);
  const th = qs.get("theme");
  if (th === "light" || th === "dark") { root.setAttribute("data-theme", th); store.put("careerops-theme", th); }
  else if (th === "system") { root.removeAttribute("data-theme"); store.put("careerops-theme", null); }
  const dn = qs.get("density");
  if (dn === "compact" || dn === "comfortable") { root.setAttribute("data-density", dn); store.put("careerops-density", dn); }
} catch { /* ignore */ }

wide.addEventListener("change", syncToggles);
if (/Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent || "")) {
  $$("[data-kbd-mod]").forEach((k) => { k.textContent = k.textContent.replace("Ctrl ", "⌘"); });
}
document.addEventListener("click", (e) => {
  const t = e.target.closest && e.target.closest("[data-toggle]");
  if (t) { if (t.getAttribute("data-toggle") === "theme") cycleTheme(); else toggleDensity(); }
});
syncToggles();
document.addEventListener("htmx:historyRestore", syncToggles);   // the restored header carries the labels it was saved with
