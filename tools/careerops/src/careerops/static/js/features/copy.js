// Copy-to-clipboard buttons: <button type="button" data-copy="text to copy">. One delegated listener, so it keeps
// working after htmx swaps and morphs. Call initCopy() once from main.js.
import { toast } from "./toast.js";

async function write(text) {
  if (navigator.clipboard && window.isSecureContext) {
    await navigator.clipboard.writeText(text);
    return;
  }
  // Fallback for non-secure contexts: a transient selected textarea.
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.setAttribute("readonly", "");
  ta.className = "sr-only";
  document.body.appendChild(ta);
  ta.select();
  try { document.execCommand("copy"); } finally { ta.remove(); }
}

let bound = false;
export function initCopy(root = document) {
  if (bound) return;
  bound = true;
  root.addEventListener("click", async (ev) => {
    const btn = ev.target instanceof Element ? ev.target.closest("[data-copy]") : null;
    if (!btn) return;
    ev.preventDefault();
    const text = btn.getAttribute("data-copy") || "";
    try {
      await write(text);
      const label = btn.textContent;
      btn.textContent = "Copied";
      setTimeout(() => { btn.textContent = label; }, 1500);
      toast("Copied to clipboard");
    } catch {
      toast("Could not copy", "err");
    }
  });
}
