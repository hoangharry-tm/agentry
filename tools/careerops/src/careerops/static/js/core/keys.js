// ONE keydown listener for the whole app. Features register handlers with a priority (lower runs first);
// a handler returns true when it consumed the event, which stops the chain.
//
//   onKey(priority, (event, ctx) => boolean)
//   ctx = { key, typing, mod }   typing: focus is in a field (single guard); mod: meta/ctrl/alt held
//
// Priority bands: 10 command-bar toggle, 20 modal overlays, 40 more-sheet, 50 ops drawer,
// 55 modifier/typing guard, 70 g-chords + "/" + "?", 80 row navigation.
import { typing } from "./dom.js";

const handlers = [];

export function onKey(priority, fn) {
  handlers.push({ priority, fn });
  handlers.sort((a, b) => a.priority - b.priority);
}

document.addEventListener("keydown", (e) => {
  // A native modal <dialog> (edit drawer) owns the keyboard: Escape/Tab are handled by the browser.
  if (document.querySelector("dialog[open]")) return;
  const ctx = { key: e.key, typing: typing(e.target), mod: e.metaKey || e.ctrlKey || e.altKey };
  for (const h of handlers) if (h.fn(e, ctx) === true) return;
});
