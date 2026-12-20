// Contact page helpers: [data-open-details="<id>"] opens a <details> composer and focuses its first field;
// a #log hash on load does the same. Call initContact() once from main.js (delegated, safe after swaps).
function openLog(id) {
  const d = document.getElementById(id);
  if (!(d instanceof HTMLDetailsElement)) return;
  d.open = true;
  const field = d.querySelector("textarea, input:not([type=hidden]):not([type=radio])");
  if (field instanceof HTMLElement) field.focus({ preventScroll: true });
  d.scrollIntoView({ block: "nearest" });
}

let bound = false;
export function initContact(root = document) {
  if (bound) return;
  bound = true;
  root.addEventListener("click", (ev) => {
    const a = ev.target instanceof Element ? ev.target.closest("[data-open-details]") : null;
    if (!a) return;
    ev.preventDefault();
    openLog(a.getAttribute("data-open-details") || "");
  });
  if (location.hash === "#log") openLog("log");
  initComposerHelpers(root);
}

// ---- composer helpers (wave 8) --------------------------------------------------------------------------------
// 1. "Ask for intro" ([data-ask-intro] with data-via / data-target / data-intro): opens the composer, picks LinkedIn + outbound,
//    pre-fills the summary and shows the drafted intro text with a Copy button.
// 2. An outbound interaction with no next date pre-fills +7 business days (form[data-next-default]); switching to inbound clears it
//    again unless the user touched the date.
function setRadio(form, name, value) {
  const r = form.querySelector(`input[type=radio][name="${name}"][value="${value}"]`);
  if (r instanceof HTMLInputElement) { r.checked = true; r.dispatchEvent(new Event("change", { bubbles: true })); }
}

function syncNext(form) {
  const input = form.querySelector("#cp-next-date");
  if (!(input instanceof HTMLInputElement) || input.dataset.touched) return;
  const dir = form.querySelector("input[name=direction]:checked");
  input.value = dir && dir.value === "out" ? form.dataset.nextDefault || "" : "";
  syncHint(form);
}

function syncHint(form) {
  const input = form.querySelector("#cp-next-date");
  const hint = form.querySelector("[data-next-hint]");
  if (!(input instanceof HTMLInputElement) || !hint) return;
  hint.hidden = !input.value;
  const d = hint.querySelector("[data-next-hint-date]");
  if (d) d.textContent = input.value;
}

let boundComposer = false;
export function initComposerHelpers(root = document) {
  if (boundComposer) return;
  boundComposer = true;
  root.addEventListener("click", (ev) => {
    const t = ev.target instanceof Element ? ev.target : null;
    const ask = t && t.closest("[data-ask-intro]");
    if (ask instanceof HTMLElement) {
      ev.preventDefault();
      openLog("log");
      const form = document.querySelector("#log form");
      if (!(form instanceof HTMLFormElement)) return;
      setRadio(form, "channel", "linkedin");
      setRadio(form, "direction", "out");
      const sum = form.querySelector("textarea[name=summary]");
      if (sum instanceof HTMLTextAreaElement) sum.value = `Asked ${ask.dataset.via || ""} for an intro to ${ask.dataset.target || ""}`;
      const box = form.querySelector("[data-intro]");
      const text = form.querySelector("[data-intro-text]");
      if (box instanceof HTMLElement && text instanceof HTMLTextAreaElement) {
        text.value = ask.dataset.intro || "";
        box.hidden = false;
        const copy = box.querySelector("[data-intro-copy]");
        if (copy) copy.setAttribute("data-copy", text.value);
      }
      return;
    }
    if (t && t.closest("#cp-next-date, .field:has(#cp-next-date)")) {
      const input = document.getElementById("cp-next-date");
      if (input instanceof HTMLInputElement) setTimeout(() => { input.dataset.touched = "1"; syncHint(input.form); }, 0);
    }
  });
  root.addEventListener("change", (ev) => {
    const t = ev.target;
    if (!(t instanceof HTMLInputElement) || !t.form || !t.form.matches("form[data-next-default]")) return;
    if (t.name === "direction") syncNext(t.form);
    else if (t.id === "cp-next-date") { t.dataset.touched = "1"; syncHint(t.form); }
  });
  root.addEventListener("input", (ev) => {
    const t = ev.target;
    if (t instanceof HTMLInputElement && t.id === "cp-next-date" && t.form) { t.dataset.touched = "1"; syncHint(t.form); }
  });
}
