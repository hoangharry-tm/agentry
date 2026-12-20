// Phone "More" sheet. Elements are looked up on use (never cached): a history restore replaces the whole header/nav subtree.
import { onKey } from "../core/keys.js";

const btn = () => document.getElementById("more-open");
const sheet = () => document.getElementById("more-sheet");

export function closeMore() {
  const s = sheet();
  if (!s || s.hidden) return;
  s.hidden = true;
  btn()?.setAttribute("aria-expanded", "false");
}

document.addEventListener("click", (e) => {
  const s = sheet(), b = btn();
  if (!s || !b) return;
  if (e.target.closest("#more-open")) {
    const open = s.hidden;
    s.hidden = !open;
    b.setAttribute("aria-expanded", open ? "true" : "false");
    if (open) s.querySelector("a, button")?.focus();
    return;
  }
  if (!s.hidden && !e.target.closest("#more-sheet")) closeMore();
});
onKey(40, (e, ctx) => {
  const s = sheet();
  if (ctx.key === "Escape" && s && !s.hidden) { closeMore(); btn()?.focus(); return true; }
  return false;
});
