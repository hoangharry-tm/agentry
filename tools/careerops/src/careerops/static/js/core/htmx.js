// Small helpers around htmx events.
export const csrfToken = () => document.querySelector('meta[name="csrf-token"]')?.content || "";

/** True when the event's request element is inside `selector` (e.g. a dialog or popover). */
export function requestIn(e, selector) {
  const el = e.detail && e.detail.elt;
  return el && el.closest ? el.closest(selector) : null;
}

export function ok2xx(e) {
  const xhr = e.detail && e.detail.xhr;
  return !!xhr && xhr.status >= 200 && xhr.status < 300;
}

/** The server-rendered .flash in an htmx response body (flash.html, also out-of-band), or null: {err, text}. */
export function flashOf(e) {
  const text = e.detail && e.detail.xhr && e.detail.xhr.responseText;
  if (!text || text.indexOf("flash") < 0) return null;
  const f = new DOMParser().parseFromString(text, "text/html").querySelector(".flash");
  return f ? { err: f.classList.contains("err"), text: f.textContent.trim() } : null;
}
