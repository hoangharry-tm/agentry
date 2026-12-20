// Career Ops perf harness (dev only). Usage:
//   PATH=/opt/homebrew/bin:$PATH node devtools/perf.mjs --base http://127.0.0.1:8790 --out perf.json [--runs 5] [--only loads,nav,writes,live] [--pages /,/contacts]
// Needs a dev server (careerops-dev, ideally with CAREEROPS_DEV_SCALE=2600). Chromium headless, loopback, so RTT ~ 0:
// request counts matter more than raw ms (each request costs one tailnet RTT in production).
// Anything whose selector is missing yields null ("n/a") instead of crashing.
import { chromium } from "playwright";
import { writeFileSync } from "node:fs";

const arg = (k, d) => { const i = process.argv.indexOf(`--${k}`); return i > 0 ? process.argv[i + 1] : d; };
const BASE = arg("base", "http://127.0.0.1:8790").replace(/\/$/, "");
const OUT = arg("out", "perf.json");
const RUNS = +arg("runs", 5);
const ONLY = new Set(arg("only", "loads,nav,writes,live").split(","));
const PAGES = arg("pages", "/,/contacts,/jobs,/companies,/contacts/1,/ops,/activity").split(",");

const sorted = (a) => a.filter((x) => x != null && !Number.isNaN(x)).sort((x, y) => x - y);
const pick = (a, q) => { const s = sorted(a); return s.length ? s[Math.min(s.length - 1, Math.floor(q * s.length))] : null; };
const stat = (a) => ({ median: pick(a, 0.5), p90: pick(a, 0.9), n: sorted(a).length });
const r1 = (x) => (x == null ? null : Math.round(x * 10) / 10);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/** Track requests on a page; "quiet" = no new request for `ms` (SSE never finishes, so networkidle is unusable). */
function track(page) {
  const t = { reqs: [], bytes: 0, last: Date.now() };
  page.on("request", (r) => { t.reqs.push(r.url()); t.last = Date.now(); });
  page.on("requestfinished", async (r) => {
    try { const s = await r.sizes(); t.bytes += s.responseBodySize + s.responseHeadersSize; } catch {}
    t.last = Date.now();
  });
  t.reset = () => { t.reqs = []; t.bytes = 0; t.last = Date.now(); };
  t.quiet = async (ms = 400, cap = 8000) => {
    const start = Date.now();
    while (Date.now() - t.last < ms && Date.now() - start < cap) await sleep(50);
  };
  return t;
}
const nonSse = (t) => t.reqs.filter((u) => !/\/(events|stream|sse)\b/.test(u)).length;

async function navTimings(page) {
  return page.evaluate(() => {
    const n = performance.getEntriesByType("navigation")[0];
    return n ? { ttfb: n.responseStart, dcl: n.domContentLoadedEventEnd, load: n.loadEventEnd } : null;
  });
}

async function loads(browser) {
  const res = {};
  for (const path of PAGES) {
    const cold = { ttfb: [], dcl: [], load: [], reqs: [], bytes: [] };
    const warm = { ttfb: [], dcl: [], load: [], reqs: [], bytes: [] };
    for (let i = 0; i < RUNS; i++) {
      const ctx = await browser.newContext();
      const page = await ctx.newPage();
      const t = track(page);
      try {
        for (const [bucket, label] of [[cold, "cold"], [warm, "warm"]]) {
          t.reset();
          const resp = await page.goto(BASE + path, { waitUntil: "load" });
          if (!resp || resp.status() >= 400) throw new Error(`${path} -> ${resp?.status()}`);
          await t.quiet();
          const m = await navTimings(page);
          if (m) { bucket.ttfb.push(m.ttfb); bucket.dcl.push(m.dcl); bucket.load.push(m.load); }
          bucket.reqs.push(t.reqs.length); bucket.bytes.push(t.bytes);
          bucket.net = bucket.net || []; bucket.net.push(await page.evaluate(() => performance.getEntriesByType("resource").filter((e) => !/\/(events|stream|sse)\b/.test(e.name) && e.transferSize > 0).length + 1));
        }
      } catch (e) { console.error("load", path, String(e).slice(0, 120)); }
      await ctx.close();
    }
    const sum = (b) => ({ ttfb: stat(b.ttfb), dcl: stat(b.dcl), load: stat(b.load), requests: stat(b.reqs), network_requests: stat(b.net || []), bytes: stat(b.bytes) });
    res[path] = { cold: sum(cold), warm: sum(warm) };
    console.error("loads", path, "cold load", r1(pick(cold.load, 0.5)), "reqs", pick(cold.reqs, 0.5), "warm reqs", pick(warm.reqs, 0.5));
  }
  return res;
}

async function nav(browser) {
  const ms = [], reqs = [], bytes = [];
  let na = 0;
  for (let i = 0; i < RUNS; i++) {
    const ctx = await browser.newContext();
    const page = await ctx.newPage();
    const t = track(page);
    try {
      await page.goto(BASE + "/contacts", { waitUntil: "load" });
      await t.quiet();
      const link = page.locator('nav a[href="/jobs"]').first();
      if (!(await link.count())) { na++; await ctx.close(); continue; }
      const before = await page.locator("h1").first().innerText().catch(() => "");
      t.reset();
      const t0 = Date.now();
      await link.click();
      await page.waitForFunction(
        (b) => location.pathname === "/jobs" && document.querySelector("h1") && document.querySelector("h1").innerText !== b,
        before, { timeout: 8000, polling: "raf" });
      ms.push(Date.now() - t0);
      await t.quiet();
      reqs.push(t.reqs.length); bytes.push(t.bytes);
    } catch (e) { na++; console.error("nav", String(e).slice(0, 120)); }
    await ctx.close();
  }
  const out = { contacts_to_jobs: { ms: stat(ms), requests: stat(reqs), bytes: stat(bytes), na } };
  // lighter pages and detail pages, measured in-page: click -> first #main mutation (the morph), so the headless raf wait is not in it
  for (const [from, sel, label] of [["/", 'nav a[href="/ops"]', "overview_to_ops"], ["/ops", 'nav a[href="/activity"]', "ops_to_activity"], ["/contacts", "#live tr[data-row] a", "contacts_to_detail"], ["/jobs", 'nav a[href="/contacts"]', "jobs_to_contacts"]]) {
    const v = [];
    for (let i = 0; i < RUNS; i++) {
      const ctx = await browser.newContext(); const page = await ctx.newPage();
      try {
        await page.goto(BASE + from, { waitUntil: "load" }); await sleep(600);
        await page.evaluate(() => { window.__c = 0; document.addEventListener("click", () => (window.__c = performance.now()), { capture: true, once: true }); new MutationObserver((l, o) => { window.__d = performance.now(); o.disconnect(); }).observe(document.getElementById("main").parentElement, { subtree: true, childList: true }); });
        await page.locator(sel).first().click(); await sleep(800);
        v.push(await page.evaluate(() => window.__d - window.__c));
      } catch (e) { console.error("nav", label, String(e).slice(0, 80)); }
      await ctx.close();
    }
    out[label] = { click_to_main_mutation_ms: stat(v) };
  }
  return out;
}

// In-page probe: armed right before submit. Records first DOM mutation anywhere in #live/#main (excluding flash boxes
// and popovers' own forms), first mutation anywhere, and the htmx POST response time. All relative to the submit event.
const PROBE = () => {
  const p = (window.__perf = { what: null, t0: null, post: null, any: null, target: null, mode: "?" });
  const root = document.querySelector("#live") || document.querySelector("#main") || document.body;
  const isFlash = (n) => { const e = n.nodeType === 1 ? n : n.parentElement; return !!(e && e.closest && e.closest(".flashbox, #flash, .toast, [role=status], [popover], button")); };
  new MutationObserver((list) => {
    if (p.t0 == null) return;
    const now = performance.now();
    for (const m of list) {
      if (p.any == null) p.any = now - p.t0;
      // visible change = content (text/nodes) changed outside flash boxes, toasts, popovers and buttons
      if (p.target == null && !isFlash(m.target) && (m.target.closest ? m.target : m.target.parentElement)?.closest("#live, #main")) { p.target = now - p.t0; p.what = (m.target.id || m.target.className || m.target.nodeName) + ""; }
    }
  }).observe(document.body, { subtree: true, childList: true, characterData: true });
  // optimistic marker: first node that gains .is-pending / .opt-removing (wave 9 optimistic.js); the childList probe above ignores
  // badges inside buttons, so it times the later server morph for popover edits.
  new MutationObserver((list) => { if (p.t0 == null || p.opt != null) return; for (const m of list) { const e = m.target; if (e.classList && (e.classList.contains("is-pending") || e.classList.contains("opt-removing"))) { p.opt = performance.now() - p.t0; break; } if (m.type === "childList") for (const n of m.addedNodes) if (n.nodeType === 1 && n.classList.contains("is-pending")) { p.opt = performance.now() - p.t0; break; } } }).observe(document.body, { subtree: true, attributes: true, attributeFilter: ["class"], childList: true });
  document.addEventListener("submit", () => { if (p.t0 == null) p.t0 = performance.now(); }, true);
  document.addEventListener("htmx:afterRequest", (e) => { if (p.t0 != null && p.post == null && /POST/i.test(e.detail?.requestConfig?.verb || "post")) p.post = performance.now() - p.t0; });
  void root;
};

async function runWrite(browser, name, path, act) {
  const out = { post: [], target: [], any: [], opt: [], reqs: [], na: 0, why: null };
  for (let i = 0; i < RUNS; i++) {
    const ctx = await browser.newContext();
    const page = await ctx.newPage();
    const t = track(page);
    try {
      await page.goto(BASE + path, { waitUntil: "load" });
      await t.quiet();
      await page.evaluate(PROBE);
      t.reset();
      const ok = await act(page, i);
      if (!ok) { out.na++; out.why = "selector missing"; await ctx.close(); continue; }
      await page.waitForFunction(() => window.__perf && window.__perf.target != null, null, { timeout: 6000, polling: 25 }).catch(() => {});
      await t.quiet(600, 3000);
      const p = await page.evaluate(() => window.__perf);
      out.post.push(p.post); out.opt.push(p.opt); out.target.push(p.target); out.any.push(p.any); out.reqs.push(t.reqs.length); out.what = p.what;
    } catch (e) { out.na++; out.why = String(e).slice(0, 100); }
    await ctx.close();
  }
  return { post_ms: stat(out.post), first_visible_change_ms: stat(out.target), first_any_mutation_ms: stat(out.any), optimistic_marker_ms: stat(out.opt), requests: stat(out.reqs), na: out.na, note: out.why, first_change_node: out.what };
}

async function writes(browser) {
  const res = {};
  const stages = ["contacted", "replied", "call_booked", "dormant", "identified"];
  res.contact_stage_popover = await runWrite(browser, "stage", "/contacts/1", async (page, i) => {
    const btn = page.locator('button[popovertarget="pop-stage"]').first();
    if (!(await btn.count())) return false;
    await btn.click();
    const sel = page.locator("#pop-stage select[name=stage]");
    const cur = await sel.inputValue();
    const want = stages.find((s) => s !== cur);
    await sel.selectOption(want);
    await page.locator('#pop-stage button[type=submit]').click();
    return true;
  });
  res.job_status_popover = await runWrite(browser, "job", "/jobs/1", async (page, i) => {
    const btn = page.locator('button[popovertarget="job-status-pop"]').first();
    if (!(await btn.count())) return false;
    await btn.click();
    const sel = page.locator('#job-status-pop select[name=status]');
    const opts = (await sel.locator("option").evaluateAll((o) => o.map((x) => x.value))).filter(Boolean);
    const cur = await page.locator('button[popovertarget="job-status-pop"]').innerText();
    // jobs/1 is "new": shortlisted is a forward step the CLI accepts
    const want = opts.includes("shortlisted") && !/shortlisted/i.test(cur) ? "shortlisted" : opts.find((o) => o !== "shortlisted") || opts[0];
    await sel.selectOption(want);
    await page.locator('#job-status-pop button[type=submit]').click();
    return true;
  });
  res.contact_composer_log = await runWrite(browser, "composer", "/contacts/1", async (page, i) => {
    const sum = page.locator("#log summary").first();
    if (!(await sum.count())) return false;
    await sum.click();
    await page.locator('#log textarea[name=summary]').fill(`perf run ${Date.now()}-${i}`);
    await page.locator('#log form button[type=submit]').first().click();
    return true;
  });
  return res;
}

async function live() {
  const url = BASE + "/contacts";
  const ms = [], bytes = [], wire = [], statuses = [];
  for (let i = 0; i < 21; i++) {
    const t0 = performance.now();
    const r = await fetch(url, { headers: { "HX-Request": "true", "HX-Target": "live", "HX-Current-URL": url, "Accept-Encoding": "gzip" } });
    const buf = await r.arrayBuffer();
    const dt = performance.now() - t0;
    if (i === 0) continue; // discard warmup
    ms.push(dt); bytes.push(buf.byteLength); statuses.push(r.status);
    wire.push(+(r.headers.get("content-length") || buf.byteLength));
  }
  return { get_contacts_hx_live: { server_ms: stat(ms), body_bytes: stat(bytes), wire_bytes: stat(wire), statuses: [...new Set(statuses)] } };
}

const browser = await chromium.launch({ headless: true });
const result = { base: BASE, runs: RUNS, at: new Date().toISOString(), browser: browser.version() };
try {
  if (ONLY.has("loads")) result.loads = await loads(browser);
  if (ONLY.has("nav")) result.nav = await nav(browser);
  if (ONLY.has("writes")) result.writes = await writes(browser);
  if (ONLY.has("live")) result.live = await live();
} finally { await browser.close(); }
const round = (o) => JSON.parse(JSON.stringify(o, (k, v) => (typeof v === "number" && !Number.isInteger(v) ? r1(v) : v)));
writeFileSync(OUT, JSON.stringify(round(result), null, 2));
console.error("wrote", OUT);
void nonSse;
