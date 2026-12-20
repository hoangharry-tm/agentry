// Topbar live indicator (#live-dot): data-state = connecting | live | offline, plus "updated Ns ago".
// Driven by the htmx SSE extension events. While the stream is open the data is current (the server pushes every
// change), so a quiet stream is still "live"; the title shows when content last changed.
const getDot = () => document.getElementById("live-dot");   // looked up each time: a history restore replaces the header
let state = "connecting";
let lastAt = 0;      // ms timestamp of the last SSE open/message or #live refresh
let connected = false;

function ago(s) {
  if (s < 5) return "just now";
  if (s < 60) return `${s}s ago`;
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  return `${Math.floor(s / 3600)}h ago`;
}

function render() {
  const dot = getDot();
  if (!dot) return;
  const secs = lastAt ? Math.max(0, Math.floor((Date.now() - lastAt) / 1000)) : null;
  let next = !navigator.onLine ? "offline" : connected ? "live" : state === "offline" ? "offline" : "connecting";
  state = next;
  dot.setAttribute("data-state", state);
  const age = secs === null ? "" : `updated ${ago(secs)}`;
  const label = { live: "live", offline: "offline", connecting: "connecting" }[state];
  const l = dot.querySelector(".live-label");
  if (l) l.textContent = label;
  dot.title = ({ live: "Live updates", offline: "Offline: reconnecting", connecting: "Connecting" }[state]) + (age ? " · " + age : "");
}

function touch() { lastAt = Date.now(); render(); }

document.addEventListener("htmx:sseOpen", () => { connected = true; state = "live"; touch(); });
document.addEventListener("htmx:sseError", () => { connected = false; state = "offline"; render(); });
document.addEventListener("htmx:sseMessage", touch);
document.addEventListener("htmx:afterSwap", (e) => { if (e.target && e.target.id === "live") touch(); });
document.addEventListener("htmx:historyRestore", render);
addEventListener("online", render);
addEventListener("offline", render);
document.addEventListener("visibilitychange", () => { if (!document.hidden) render(); });
setInterval(render, 5000);
render();

// One write must cost one #live fetch. Our own write already triggers a co-refresh; the server's SSE echo of that same write would fetch
// the identical page again. Drop an sse-triggered refresh of #live while a co-refresh is running or finished less than ECHO_MS ago.
// Agent changes arriving later (or on another tab, which has no co-refresh) still refresh.
const ECHO_MS = 1500;
let coStart = 0, coBusy = false, coDone = 0;
document.addEventListener("htmx:confirm", (e) => {
  const d = e.detail, elt = d && d.elt;
  if (!elt || elt.id !== "live" || !d.triggeringEvent) return;
  const type = d.triggeringEvent.type || "", now = Date.now();
  if (type === "co-refresh") { coStart = now; coBusy = true; return; }
  if (type.startsWith("sse:") && ((coBusy && now - coStart < 4000) || now - coDone < ECHO_MS)) e.preventDefault();
});
document.addEventListener("htmx:afterRequest", (e) => {
  const elt = e.detail && e.detail.elt;
  if (coBusy && elt && elt.id === "live") { coBusy = false; coDone = Date.now(); }
});
