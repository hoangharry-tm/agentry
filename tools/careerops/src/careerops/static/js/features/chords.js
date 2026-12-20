// Global shortcuts that need no focus context: g-chords (go to), "/" (command bar), "?" (help).
// Also owns the modifier/typing guard: nothing below priority 55 fires while typing or with a modifier held.
import { onKey } from "../core/keys.js";
import { openCmd } from "./cmdk.js";
import { openHelp } from "./overlay.js";
import { navigate } from "./nav.js";

const GO = { o: "/", c: "/contacts", j: "/jobs", p: "/ops", a: "/activity", m: "/companies", g: "/graph" };
let pendingG = false, timer = null;

onKey(55, (e, ctx) => {
  if (ctx.mod) return true;
  if (ctx.typing) { if (ctx.key === "Escape") e.target.blur(); return true; }
  return false;
});

onKey(70, (e, ctx) => {
  const k = ctx.key;
  if (pendingG) {
    pendingG = false; clearTimeout(timer);
    if (GO[k]) { e.preventDefault(); navigate(GO[k]); }
    return true;
  }
  if (k === "/") { e.preventDefault(); openCmd(); return true; }
  if (k === "?") { e.preventDefault(); openHelp(); return true; }
  if (k === "g") { pendingG = true; timer = setTimeout(() => { pendingG = false; }, 1000); return true; }
  return false;
});
