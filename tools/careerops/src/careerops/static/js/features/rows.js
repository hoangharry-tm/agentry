// j / k row navigation (rows: <tr data-row tabindex="-1" data-href="...">; Enter or o opens) and row click-through.
import { sameOrigin } from "../core/dom.js";
import { onKey } from "../core/keys.js";
import { drawerOpen } from "./drawer.js";
import { navigate } from "./nav.js";

const visibleRows = () => Array.from(document.querySelectorAll("[data-row]")).filter((r) => r.offsetParent !== null);

function selectRow(row) {
  const scope = row.closest("table, [data-rows]") || document;
  scope.querySelectorAll("[data-row][aria-selected='true']").forEach((r) => { if (r !== row) r.removeAttribute("aria-selected"); });
  row.setAttribute("aria-selected", "true");
}

function openRow(row) {
  const href = row.getAttribute("data-href");
  const a = href ? null : row.querySelector("a[href]");
  const target = href || (a && a.getAttribute("href"));
  if (target && sameOrigin(target)) navigate(target);
}

document.addEventListener("focusin", (e) => {
  const row = e.target && e.target.closest && e.target.closest("[data-row]");
  if (row) selectRow(row);
});
document.addEventListener("click", (e) => {
  const row = e.target.closest && e.target.closest("tr[data-row][data-href]");
  if (!row || e.target.closest("a, button, input, select, textarea, label")) return;
  if (window.getSelection && String(window.getSelection())) return; // user is selecting text
  openRow(row);
});

onKey(80, (e, ctx) => {
  if (drawerOpen()) return false;
  const k = ctx.key;
  if (k === "j" || k === "k") {
    const rows = visibleRows();
    if (!rows.length) return false;
    const cur = rows.indexOf(e.target.closest ? e.target.closest("[data-row]") : null);
    const next = cur < 0 ? (k === "j" ? 0 : rows.length - 1) : Math.max(0, Math.min(rows.length - 1, cur + (k === "j" ? 1 : -1)));
    e.preventDefault();
    rows[next].focus();
    rows[next].scrollIntoView({ block: "nearest" });
    return true;
  }
  if ((k === "Enter" || k === "o") && e.target.matches && e.target.matches("[data-row]")) { e.preventDefault(); openRow(e.target); return true; }
  return false;
});
