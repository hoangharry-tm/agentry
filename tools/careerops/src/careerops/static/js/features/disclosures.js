// Disclosures: native <details>; on desktop they are plain, always-open regions where ::details-content is supported.
import { $$ } from "../core/dom.js";
import { mqTabletUp } from "../core/bp.js";

const desk = mqTabletUp();
const forceOpen = !!(window.CSS && CSS.supports && CSS.supports("selector(::details-content)"));
const SUMMARY = "details.filterbar > summary, details.disclosure > summary";
const plain = () => desk.matches && forceOpen;

function sync() { $$(SUMMARY).forEach((s) => { s.tabIndex = plain() ? -1 : 0; }); }

desk.addEventListener("change", sync);
document.addEventListener("htmx:afterSettle", sync);
document.addEventListener("click", (e) => {
  const s = e.target.closest && e.target.closest(SUMMARY);
  if (s && plain()) e.preventDefault();
});
sync();
