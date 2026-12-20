// Quick date chips: <button data-date-chip="0|3|7|clear" data-date-target="<input id>"> (rendered by the field() macro with chips=True).
// One delegated listener, so it keeps working after htmx swaps. Call initDateChips() once from main.js.
const pad = (n) => String(n).padStart(2, "0");
const iso = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`; // local date, not UTC

export function dateOffset(days, from = new Date()) {
  const d = new Date(from.getFullYear(), from.getMonth(), from.getDate() + Number(days));
  return iso(d);
}

let bound = false;
export function initDateChips(root = document) {
  if (bound) return;
  bound = true;
  root.addEventListener("click", (ev) => {
    const btn = ev.target instanceof Element ? ev.target.closest("[data-date-chip]") : null;
    if (!btn) return;
    const input = document.getElementById(btn.dataset.dateTarget || "");
    if (!(input instanceof HTMLInputElement)) return;
    const v = btn.dataset.dateChip;
    input.value = v === "clear" ? "" : dateOffset(v);
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.dispatchEvent(new Event("change", { bubbles: true }));
    input.focus();
  });
}
