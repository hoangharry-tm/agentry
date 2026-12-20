// Nav progress bar: a thin amber bar that appears only when a boosted navigation takes longer than SHOW_AFTER ms (fast navs never
// flicker), creeps forward in phases, completes on settle and hides on error. States are classes/attributes (no inline style);
// reduced motion zeroes the --dur-* tokens, so the bar then simply appears and disappears.
const SHOW_AFTER = 120;
const bar = () => document.getElementById("nav-progress");
let showT = 0, phaseT = 0, safetyT = 0, active = false;

function clearTimers() { clearTimeout(showT); clearTimeout(phaseT); clearTimeout(safetyT); showT = phaseT = safetyT = 0; }

function phase(n) {
  const b = bar();
  if (b) b.setAttribute("data-phase", String(n));
  if (n < 3 && active) phaseT = setTimeout(() => phase(n + 1), n === 1 ? 350 : 1000);
}

function start() {
  clearTimers();
  active = true;
  showT = setTimeout(() => {
    const b = bar();
    if (!b || !active) return;
    b.classList.add("is-on");
    phase(1);
  }, SHOW_AFTER);
}

function stop(ok) {
  clearTimers();
  active = false;
  const b = bar();
  if (!b || !b.classList.contains("is-on")) return;
  if (ok) b.setAttribute("data-phase", "done");
  setTimeout(() => { if (!active) { b.classList.remove("is-on"); b.removeAttribute("data-phase"); } }, ok ? 220 : 0);
}

const boosted = (e) => !!(e.detail && ((e.detail.requestConfig && e.detail.requestConfig.boosted) || e.detail.boosted));

document.addEventListener("htmx:beforeRequest", (e) => { if (boosted(e)) start(); });
document.addEventListener("htmx:afterRequest", (e) => {
  if (!boosted(e) || !active) return;
  if (!e.detail.successful) stop(false);
  else safetyT = setTimeout(() => stop(true), 1500);   // success but nothing settled (cancelled swap / full-load fallback)
});
document.addEventListener("htmx:afterSettle", () => { if (active) stop(true); });
document.addEventListener("htmx:historyRestore", () => { if (active) stop(true); });
for (const t of ["htmx:responseError", "htmx:sendError", "htmx:timeout", "htmx:swapError"]) document.addEventListener(t, () => { if (active) stop(false); });
