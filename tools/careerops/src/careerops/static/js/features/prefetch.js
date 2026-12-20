// Link prefetch for boosted navigation (wave 9). Own implementation instead of htmx-ext-preload: that extension reuses the browser HTTP
// cache, which needs Cache-Control on the pages, and our pages are `no-store` on purpose (they are live data, and a cached page
// cannot be invalidated after a write). Here a hovered/pressed link's page is fetched into a small in-memory map and handed to
// htmx's own XHR when the click arrives, so the swap is instant. Entries are single-use, expire after TTL, and the whole map is
// dropped on every SSE message, co-refresh and non-GET request. Only boostable GET pages are prefetched (nav.js boostUrl): never POST,
// CSV, /graph or external links.
import { boostUrl, pageUrl } from "./nav.js";

const TTL = 10000, MAX = 6, HOVER_MS = 65;
const cache = new Map();   // "/path?query" -> { t, epoch, promise }
let epoch = 0;
const drop = () => { epoch++; cache.clear(); };
const here = () => location.pathname + location.search;

document.addEventListener("htmx:sseMessage", drop);
document.addEventListener("co-refresh", drop);
document.addEventListener("htmx:afterRequest", (e) => { const c = e.detail && e.detail.requestConfig; if (c && c.verb && c.verb !== "get") drop(); });

function prefetch(a) {
  if (navigator.connection && navigator.connection.saveData) return;
  const u = boostUrl(a);
  if (!u) return;
  const key = u.pathname + u.search;
  const old = cache.get(key);
  if (key === here() || (old && Date.now() - old.t < TTL && old.epoch === epoch)) return;
  const entry = { t: Date.now(), epoch };
  entry.promise = fetch(key, { credentials: "same-origin", headers: { "HX-Request": "true", "HX-Boosted": "true", "HX-Current-URL": location.href, Accept: "text/html" } })
    .then(async (r) => {
      const hx = Array.from(r.headers.keys()).some((k) => k.startsWith("hx-"));
      if (!r.ok || r.redirected || hx || entry.epoch !== epoch) throw new Error("skip");
      const text = await r.text();
      if (entry.epoch !== epoch) throw new Error("stale");
      return { status: r.status, text, headers: r.headers, url: new URL(key, location.origin).href };
    })
    .catch(() => { if (cache.get(key) === entry) cache.delete(key); return null; });
  cache.set(key, entry);
  while (cache.size > MAX) cache.delete(cache.keys().next().value);
}

// ---- triggers: hover (pointer devices, short delay) and press ---------------------------------------------------------------
const linkOf = (e) => (e.target instanceof Element ? e.target.closest("a[href]") : null);
let hoverT = 0;
document.addEventListener("mouseover", (e) => {
  const a = linkOf(e);
  clearTimeout(hoverT);
  if (a && matchMedia("(hover: hover)").matches) hoverT = setTimeout(() => prefetch(a), HOVER_MS);
}, { passive: true });
document.addEventListener("mouseout", () => clearTimeout(hoverT), { passive: true });
for (const t of ["mousedown", "touchstart"]) document.addEventListener(t, (e) => { clearTimeout(hoverT); const a = linkOf(e); if (a) prefetch(a); }, { passive: true });
document.addEventListener("htmx:beforeRequest", () => clearTimeout(hoverT));   // a pending hover must not re-fetch the page being opened

// ---- hand a fresh entry to htmx's XHR ---------------------------------------------------------------------------------------
const X = XMLHttpRequest.prototype;
const nativeOpen = X.open, nativeSend = X.send, nativeSet = X.setRequestHeader, nativeAbort = X.abort;
X.open = function (method, url, ...rest) {
  this._co = { m: String(method).toUpperCase(), u: String(url), h: {}, aborted: false };
  return nativeOpen.call(this, method, url, ...rest);
};
X.setRequestHeader = function (k, v) { if (this._co) this._co.h[String(k).toLowerCase()] = v; return nativeSet.call(this, k, v); };
X.abort = function () { if (this._co) this._co.aborted = true; return nativeAbort.call(this); };

function deliver(xhr, res) {
  const def = (k, v) => Object.defineProperty(xhr, k, { configurable: true, value: v });
  def("readyState", 4); def("status", res.status); def("statusText", "OK");
  def("responseText", res.text); def("response", res.text); def("responseURL", res.url);
  xhr.getResponseHeader = (n) => res.headers.get(n);
  xhr.getAllResponseHeaders = () => Array.from(res.headers).map(([k, v]) => `${k}: ${v}`).join("\r\n");
  for (const t of ["loadstart", "load", "loadend"]) xhr.dispatchEvent(new ProgressEvent(t));
}

X.send = function (body) {
  const c = this._co;
  if (c && c.m === "GET" && c.h["hx-boosted"] === "true" && !c.h["hx-history-restore-request"]) {
    const u = pageUrl(c.u), key = u && u.pathname + u.search, entry = key && cache.get(key);
    if (entry && entry.epoch === epoch && Date.now() - entry.t < TTL) {
      cache.delete(key);   // single use
      entry.promise.then((res) => {
        if (c.aborted) return;
        if (res && entry.epoch === epoch) deliver(this, res); else nativeSend.call(this, body);
      });
      return;
    }
  }
  return nativeSend.call(this, body);
};
