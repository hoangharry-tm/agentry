// <co-graph>: interactive connection graph (SVG + d3-force). Progressive enhancement over the server-rendered
// list in graph.html: until this element is ready the page shows only the list. Data comes from /api/graph and
// /api/graph/path. All text goes through textContent; no innerHTML, no inline styles on HTML (SVG attributes only).
// Keyboard: one onKey handler (core/keys.js). See KEYS below.
import { onKey } from "../core/keys.js";
import { mqPhone } from "../core/bp.js";

const NS = "http://www.w3.org/2000/svg";
const KEYS = "j/k/Down/Up cycle neighbours, Right/Left walk out/back, Enter focus here, Esc clear, p warm path, l list, + - 0 zoom";
const LABEL_CH = 6.4; // avg glyph advance at the label size (fit-to-view estimate only)
const RADIUS = { 0: 15, 1: 10, 2: 7, 3: 7 };
const RING = { 0: 0, 1: 190, 2: 350, 3: 450 };
const reduced = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;
const sid = (x) => (typeof x === "object" ? x.id : x);
const cls = (s) => String(s).replace(/[^a-z0-9_-]/gi, "_");
const human = (s) => String(s).replace(/_/g, " ");
const short = (s) => (s.length > 24 ? s.slice(0, 23) + "…" : s);

function svg(name, attrs = {}, klass = "") {
  const n = document.createElementNS(NS, name);
  for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
  if (klass) n.setAttribute("class", klass);
  return n;
}
function h(tag, klass, text) {
  const n = document.createElement(tag);
  if (klass) n.className = klass;
  if (text != null) n.textContent = text;
  return n;
}
function safeHref(href) { return typeof href === "string" && href.startsWith("/") && !href.startsWith("//") ? href : "#"; }
function describe(n) {
  return `${n.type}: ${n.label}` + (n.sub ? `, ${n.sub}` : "") + (n.stage ? `, stage ${human(n.stage)}` : "") + (n.warmth ? `, ${n.warmth}` : "");
}

let current = null; // the single live instance (one graph per page)

class CoGraph extends HTMLElement {
  connectedCallback() {
    if (this._init) return;
    if (!window.d3 || !window.d3.forceSimulation) return; // vendored d3 missing: the list stays
    this._init = true;
    current = this;
    this.page = this.closest(".graph-page");
    this.stage = this.querySelector("[data-ref=stage]");
    this.insp = this.querySelector("[data-ref=inspector]");
    this.status = this.querySelector("[data-ref=status]");
    this.form = document.getElementById(this.dataset.form || "");
    this.focusId = this.dataset.focus || "me";
    this.base = { nodes: [], edges: [] };
    this.extra = { nodes: [], edges: [] };
    this.pos = new Map();
    this.view = { k: 1, tx: 0, ty: 0 };
    this.sel = null; this.anchor = null; this.back = []; this.path = null; this.hover = null;
    this.token = 0; this.loaded = false; this.needFit = true;
    this.buildSvg();
    this.bind();
    this.initFilters();
    const phone = mqPhone().matches;
    this.setView(phone ? "list" : "graph");
    this.page && this.page.classList.add("is-ready");
    if (!phone) this.ensureLoaded();
  }
  disconnectedCallback() { if (current === this) current = null; this.sim && this.sim.stop(); this.ro && this.ro.disconnect(); }

  // ---------------------------------------------------------------- setup
  buildSvg() {
    this.svg = svg("svg", { role: "group", focusable: "false", "aria-label": "Connection graph" }, "graph-ego graph-live");
    this.vp = svg("g", {}, "g-viewport");
    this.edgeLayer = svg("g", {}, "g-edges");
    this.nodeLayer = svg("g", {}, "g-nodes");
    this.vp.append(this.edgeLayer, this.nodeLayer);
    this.svg.append(this.vp);
    this.empty = h("div", "graph-empty");
    this.empty.hidden = true;
    this.stage.append(this.svg, this.empty);
    this.ro = new ResizeObserver(() => { this.size(); if (this.needFit && this.w > 0 && this.loaded) this.fit(); else this.applyView(); });
    this.ro.observe(this.stage);
    this.size();
  }
  size() {
    this.w = this.stage.clientWidth; this.h = this.stage.clientHeight;
    // portrait stage (phone): stretch the layout vertically so the graph fills the height instead of floating in a band
    this.sy = this.w > 0 && this.h > this.w * 1.15 ? Math.min(1.8, (this.h / this.w) * 0.95) : 1;
  }

  bind() {
    const s = this.svg;
    let drag = null;
    const ptrs = new Map();
    let pinch = null;
    s.addEventListener("pointerdown", (e) => {
      if (e.pointerType === "mouse" && e.button !== 0) return;
      ptrs.set(e.pointerId, { x: e.clientX, y: e.clientY });
      if (ptrs.size === 2) {
        const [a, b] = [...ptrs.values()];
        pinch = { d: Math.hypot(a.x - b.x, a.y - b.y) || 1 };
        drag = null; this._suppress = true;
        return;
      }
      drag = { x: e.clientX, y: e.clientY, tx: this.view.tx, ty: this.view.ty, moved: false };
    });
    s.addEventListener("pointermove", (e) => {
      if (ptrs.has(e.pointerId)) ptrs.set(e.pointerId, { x: e.clientX, y: e.clientY });
      if (pinch && ptrs.size >= 2) {
        const [a, b] = [...ptrs.values()], d = Math.hypot(a.x - b.x, a.y - b.y) || 1, r = s.getBoundingClientRect();
        this.zoomAt(d / pinch.d, (a.x + b.x) / 2 - r.left, (a.y + b.y) / 2 - r.top);
        pinch.d = d; return;
      }
      if (!drag) return;
      const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
      if (!drag.moved && Math.hypot(dx, dy) < 4) return;
      drag.moved = true; this.stage.classList.add("is-panning");
      if (!s.hasPointerCapture(e.pointerId)) s.setPointerCapture(e.pointerId); // capture only once panning, so plain clicks keep their node target
      this.view.tx = drag.tx + dx; this.view.ty = drag.ty + dy; this.needFit = false; this.applyView();
    });
    const end = (e) => {
      ptrs.delete(e.pointerId);
      if (ptrs.size < 2) pinch = null;
      if (!drag) return;
      this._suppress = drag.moved; // swallow the click that follows a pan
      drag = null; this.stage.classList.remove("is-panning");
      if (s.hasPointerCapture(e.pointerId)) s.releasePointerCapture(e.pointerId);
    };
    s.addEventListener("pointerup", end); s.addEventListener("pointercancel", end);
    s.addEventListener("click", (e) => {
      if (this._suppress) { this._suppress = false; return; }
      const g = e.target.closest(".g-node");
      if (g) this.select(g.dataset.id); else this.select(null);
    });
    s.addEventListener("dblclick", (e) => { const g = e.target.closest(".g-node"); if (g) this.focusHere(g.dataset.id); });
    s.addEventListener("wheel", (e) => {
      e.preventDefault();
      const r = s.getBoundingClientRect();
      this.zoomAt(Math.exp(-e.deltaY * (e.ctrlKey ? 0.01 : 0.0015)), e.clientX - r.left, e.clientY - r.top);
    }, { passive: false });
    s.addEventListener("pointerover", (e) => { const g = e.target.closest(".g-node"); this.setHover(g ? g.dataset.id : null); if (e.target.closest(".g-edge-wrap")) this.declutter(); });
    s.addEventListener("pointerleave", () => this.setHover(null));
    s.addEventListener("focusin", (e) => { const g = e.target.closest && e.target.closest(".g-node"); if (g) this.setHover(g.dataset.id); });
    s.addEventListener("focusout", () => this.setHover(null));

    this.addEventListener("click", (e) => {
      const b = e.target.closest("[data-view-btn]"); if (b) { this.setView(b.dataset.viewBtn); return; }
      const z = e.target.closest("[data-zoom]");
      if (z) this.zoomKey(z.dataset.zoom);
    });
    if (this.form) {
      this.form.addEventListener("change", () => this.reload());
      this.form.addEventListener("submit", (e) => { e.preventDefault(); this.reload(); });
    }
  }

  initFilters() {
    this.det = this.page && this.page.querySelector("details.graph-details");
    if (!this.det) return;
    const mq = mqPhone();
    const sync = () => { this.det.open = !mq.matches; };
    sync(); mq.addEventListener("change", sync);
    if (this.form) this.form.addEventListener("change", () => this.filterCount());
  }
  filterCount() {
    const fd = new FormData(this.form), n = (fd.getAll("types").length < 3 ? 1 : 0) + ["stage", "warmth", "since"].filter((k) => fd.get(k)).length + (fd.get("hops") !== "2" ? 1 : 0);
    const c = this.det && this.det.querySelector("[data-count]"); if (c) c.textContent = n ? ` (${n} active)` : "";
  }

  // ---------------------------------------------------------------- data
  query(focus) {
    const q = new URLSearchParams();
    q.set("focus", focus);
    if (this.form) {
      const fd = new FormData(this.form);
      const types = fd.getAll("types");
      if (types.length && types.length < 3) q.set("types", types.join(","));
      for (const k of ["hops", "since", "stage", "warmth"]) if (fd.get(k)) q.set(k, fd.get(k));
    } else q.set("hops", this.dataset.hops || "2");
    return q;
  }
  ensureLoaded() { if (!this.loaded) this.load(this.focusId, { first: true }); }
  reload() { this.load(this.focusId, {}); }
  focusHere(id) { if (id) this.load(id, { select: true }); }

  async load(focus, opts) {
    const my = ++this.token;
    this.say("Loading graph…");
    let data;
    try {
      const q = this.query(focus);
      const r = await fetch("/api/graph?" + q + "&limit=" + (this.dataset.limit || 80), { headers: { Accept: "application/json" }, credentials: "same-origin" });
      if (!r.ok) throw new Error(String(r.status));
      data = await r.json();
      if (my !== this.token) return;
      this.focusId = data.focus;
      this.dataset.focus = data.focus;
      const u = new URL(location.href);
      u.search = ""; q.delete("limit"); q.set("focus", data.focus);
      for (const [k, v] of q) u.searchParams.set(k, v);
      try { history.replaceState(null, "", u); } catch { /* ignore */ }
      if (this.form) { const f = this.form.elements.focus; if (f) f.value = data.focus; }
    } catch (err) {
      if (my === this.token) this.say("Could not load the graph (" + err.message + ").");
      return;
    }
    this.loaded = true;
    this.base = { nodes: data.nodes, edges: data.edges };
    this.extra = { nodes: [], edges: [] };
    this.path = null;
    this.back = [];
    this.truncated = !!data.truncated;
    this.rebuild({ animate: !opts.first && !reduced() });
    this.renderList();
    this.sub();
    const note = this.page.querySelector("[data-ref=note]"); if (note) note.hidden = !this.truncated;
    this.say(this.truncated ? "Showing the strongest connections only." : "");
    this.select(opts.select ? data.focus : null);
  }

  say(t) { if (this.status) this.status.textContent = t; }
  sub() {
    const sub = document.getElementById("page-sub"), f = this.byId.get(this.focusId);
    if (sub && f) sub.textContent = `Around ${f.label} · ${this.nodes.length} node${this.nodes.length === 1 ? "" : "s"}, ${this.edges.length} connection${this.edges.length === 1 ? "" : "s"}`;
  }

  // ---------------------------------------------------------------- layout + render
  rebuild({ animate = false } = {}) {
    if (this.sim) this.sim.stop();
    clearTimeout(this._fitT); this.needFit = true;
    for (const n of this.nodes || []) this.pos.set(n.id, { x: n.x, y: n.y });
    const all = [...this.base.nodes, ...this.extra.nodes];
    const seen = new Set();
    const edgesIn = [...this.base.edges, ...this.extra.edges];
    this.nodes = [];
    for (const d of all) {
      if (seen.has(d.id)) continue; seen.add(d.id);
      const n = { ...d, hop: d.hop ?? 3 };
      n.r = RADIUS[n.id === this.focusId ? 0 : Math.min(n.hop, 3)] ?? 7;
      if (n.id === this.focusId) { n.hop = 0; n.fx = 0; n.fy = 0; }
      const p = this.pos.get(n.id);
      if (p && Number.isFinite(p.x)) { n.x = p.x; n.y = p.y; }
      this.nodes.push(n);
    }
    this.byId = new Map(this.nodes.map((n) => [n.id, n]));
    // newcomers start next to a neighbour (or on their ring), so refocus animates instead of exploding
    let i = 0;
    for (const n of this.nodes) if (n.x == null) {
      const nb = edgesIn.map((e) => (e.source === n.id ? e.target : e.target === n.id ? e.source : null)).map((x) => x && this.byId.get(x)).find((x) => x && x.x != null);
      const a = (i++ * 2.399963) % (Math.PI * 2), rr = nb ? 24 : (RING[Math.min(n.hop, 3)] || 100);
      n.x = (nb ? nb.x : 0) + Math.cos(a) * rr; n.y = (nb ? nb.y : 0) + Math.sin(a) * rr;
    }
    this.edges = edgesIn.filter((e) => this.byId.has(e.source) && this.byId.has(e.target)).map((e) => ({ ...e }));
    this.adj = new Map(this.nodes.map((n) => [n.id, []]));
    for (const e of this.edges) { this.adj.get(sid(e.source)).push(e); this.adj.get(sid(e.target)).push(e); }
    this.draw();

    const d3 = window.d3;
    this.sim = d3.forceSimulation(this.nodes)
      .force("link", d3.forceLink(this.edges).id((d) => d.id).distance((e) => { const hi = Math.max(this.byId.get(sid(e.source))?.hop ?? 0, this.byId.get(sid(e.target))?.hop ?? 0); return 70 + (1 - e.strength) * 50 + (hi >= 2 ? 50 : 0); }).strength((e) => 0.1 + e.strength * 0.5))
      .force("charge", d3.forceManyBody().strength((d) => (d.hop === 0 ? -380 : d.hop === 1 ? -200 : -110)))
      .force("collide", d3.forceCollide((d) => d.r + 8 + this.labelW(d) * 0.45))
      .force("x", d3.forceX(0).strength(0.04)).force("y", d3.forceY(0).strength(0.07))
      .force("radial", d3.forceRadial((d) => RING[Math.min(d.hop, 3)] ?? 250, 0, 0).strength(0.35))
      .alpha(1).stop();
    const settle = () => { let k = 0; while (this.sim.alpha() > this.sim.alphaMin() && k++ < 400) this.sim.tick(); };
    if (animate) {
      for (let k = 0; k < 20; k++) this.sim.tick();
      this.sim.on("tick", () => this.place()).on("end", () => { this.place(); if (this.needFit) this.fit(); });
      this._fitT = setTimeout(() => { if (this.needFit) this.fit(); }, 350);
      this.sim.alpha(0.8).restart();
    } else {
      settle(); this.place();
      if (this.w > 0) this.fit(); else this.needFit = true;
    }
    this.place();
    const dense = this.nodes.length > 30;
    this.svg.classList.toggle("is-dense", dense);
    this.empty.hidden = this.nodes.length > 1;
    this.empty.textContent = this.nodes.length > 1 ? "" : "No connections match these filters.";
    const f = this.byId.get(this.focusId);
    this.svg.setAttribute("aria-label", `Connection graph${f ? " around " + f.label : ""}: ${this.nodes.length} nodes, ${this.edges.length} connections`);
    this.paint();
    this.paintList();
  }

  labelShown(n) { return !(this.nodes.length > 30) || n.hop <= 1 || n.id === this.focusId; }
  labelW(n) { return this.labelShown(n) ? Math.min(short(n.label).length, 24) * LABEL_CH : 0; }

  draw() {
    this._drawing = true; this.hover = null;
    this.edgeLayer.replaceChildren(); this.nodeLayer.replaceChildren();
    for (const e of this.edges) {
      const w = svg("g", {}, "g-edge-wrap");
      e.hit = svg("line", {}, "g-edge-hit");
      e.line = svg("line", {}, `g-edge g-kind-${cls(e.kind)} g-str-${(e.strength || 0) < 0.4 ? 1 : e.strength >= 0.75 ? 3 : 2}` + (e.inferred ? " g-inferred" : ""));
      e.text = svg("text", {}, "g-elabel");
      e.text.textContent = e.label + (e.inferred ? " (inferred)" : "");
      e.wrap = w; w.append(e.hit, e.line, e.text); this.edgeLayer.append(w);
    }
    for (const n of this.nodes) {
      const k = [`g-node g-${cls(n.type)} g-hop${Math.min(n.hop, 3)}`];
      if (n.id === this.focusId) k.push("g-focus");
      if (n.stage) k.push(`g-stage-${cls(n.stage)}`);
      if (n.warmth) k.push(`g-warm-${cls(n.warmth)}`);
      if (n.due) k.push("g-due");
      if (n.hop >= 3) k.push("g-pathonly");
      const g = svg("g", { role: "button", tabindex: "-1", "aria-label": describe(n), "aria-pressed": "false" }, k.join(" "));
      g.dataset.id = n.id;
      const r = n.r;
      let shape;
      if (n.type === "company") shape = svg("rect", { x: -r, y: -r, width: 2 * r, height: 2 * r, rx: 3 }, "g-shape");
      else if (n.type === "job") { const q = r * 1.25; shape = svg("polygon", { points: `0,${-q} ${q},0 0,${q} ${-q},0` }, "g-shape"); }
      else shape = svg("circle", { r }, "g-shape");
      g.append(shape);
      if (n.type === "me") g.append(svg("circle", { r: r * 0.4 }, "g-core"));
      g.append(svg("circle", { r: Math.max(r, 22) }, "g-hit"));
      const t = svg("text", n.id === this.focusId ? { x: 0, y: r + 14, "text-anchor": "middle" } : { x: r + 5, y: 4 }, "g-label");
      t.textContent = short(n.label);
      g.append(t);
      n.g = g; n.t = t; this.nodeLayer.append(g);
    }
    this._drawing = false;
  }

  place() {
    for (const n of this.nodes) {
      n.g.setAttribute("transform", `translate(${n.x.toFixed(1)} ${(n.y * (this.sy || 1)).toFixed(1)})`);
    }
    for (const e of this.edges) {
      const a = e.source, b = e.target, sy = this.sy || 1;
      for (const l of [e.line, e.hit]) { l.setAttribute("x1", a.x.toFixed(1)); l.setAttribute("y1", (a.y * sy).toFixed(1)); l.setAttribute("x2", b.x.toFixed(1)); l.setAttribute("y2", (b.y * sy).toFixed(1)); }
      const f = e.labelT || 0.5; e.text.setAttribute("x", (a.x + (b.x - a.x) * f).toFixed(1)); e.text.setAttribute("y", ((a.y + (b.y - a.y) * f) * sy - 4).toFixed(1));
    }
    this.declutter();
  }

  // Labels keep a constant ON-SCREEN size (see graph.css --gk), so collisions are resolved in screen space: every label is tried
  // on its preferred side, then the other side, and is hidden when both would overlap a higher-priority label / another node or leave
  // the stage. Priority: focus, selected, neighbours/path, hop 1, the rest. Hot edge labels rank with the selected node's neighbours.
  declutter() {
    if (!this.nodes || this._drawing || !(this.w > 0)) return;
    const k = this.view.k, ox = this.w / 2 + this.view.tx, oy = this.h / 2 + this.view.ty, sy = this.sy || 1, W = this.w, H = this.h;
    const items = [], circles = [];
    for (const n of this.nodes) {
      const sx = ox + n.x * k, syy = oy + n.y * sy * k, r = n.r * k + 2;
      circles.push({ id: n.id, x0: sx - r, x1: sx + r, y0: syy - r, y1: syy + r });
      const c = n.g.classList;
      if (!n.tw && n.t.getClientRects().length) n.tw = n.t.getComputedTextLength() * k; // screen width is zoom-independent
      if (!n.tw) continue;
      const rank = n.id === this.focusId ? 0 : c.contains("is-selected") ? 1 : c.contains("is-nb") || c.contains("is-path") ? 2 : n.hop <= 1 ? 3 : 4;
      items.push({ n, rank, sx, syy });
    }
    for (const e of this.edges) {
      const hot = e.wrap.classList.contains("is-hot") || e.wrap.matches(":hover"); // :hover shows the label via CSS too
      e.text.classList.remove("is-clipped");
      if (!hot) continue;
      const w = e.text.getComputedTextLength() * k;
      const a = e.source, b = e.target, f = e.labelT || 0.5;
      items.push({ e, rank: 2.5, w, sx: ox + (a.x + (b.x - a.x) * f) * k, syy: oy + ((a.y + (b.y - a.y) * f) * sy) * k - 4 * k });
    }
    items.sort((p, q) => p.rank - q.rank);
    const placed = [];
    const free = (b, own) => b.x0 >= 2 && b.x1 <= W - 2 && b.y0 >= 2 && b.y1 <= H - 2
      && !placed.some((q) => b.x0 < q.x1 && b.x1 > q.x0 && b.y0 < q.y1 && b.y1 > q.y0)
      && !circles.some((q) => q.id !== own && b.x0 < q.x1 && b.x1 > q.x0 && b.y0 < q.y1 && b.y1 > q.y0);
    for (const it of items) {
      if (it.e) {
        const b = { x0: it.sx - it.w / 2, x1: it.sx + it.w / 2, y0: it.syy - 8, y1: it.syy + 8 };
        if (free(b, null)) placed.push(b); else it.e.text.classList.add("is-clipped");
        continue;
      }
      const { n } = it, w = n.tw, t = n.t;
      let box = null, side = null;
      if (n.id === this.focusId) {
        const base = it.syy + (n.r + 14) * k;
        const b = { x0: it.sx - w / 2, x1: it.sx + w / 2, y0: base - 12, y1: base + 4 };
        if (free(b, n.id)) { box = b; side = "mid"; }
      } else {
        const off = (n.r + 5) * k, y0 = it.syy + 4 * k - 12, y1 = it.syy + 4 * k + 4;
        const R = { x0: it.sx + off, x1: it.sx + off + w, y0, y1 }, L = { x0: it.sx - off - w, x1: it.sx - off, y0, y1 };
        for (const b of n.x < 0 ? [L, R] : [R, L]) if (free(b, n.id)) { box = b; side = b === R ? "right" : "left"; break; }
      }
      t.classList.toggle("is-clipped", !box);
      if (!box) continue;
      placed.push(box);
      if (side !== "mid" && side !== n.side) {
        n.side = side;
        t.setAttribute("x", side === "left" ? -(n.r + 5) : n.r + 5);
        t.setAttribute("text-anchor", side === "left" ? "end" : "start");
      }
    }
  }

  // ---------------------------------------------------------------- pan / zoom
  applyView() {
    this.vp.setAttribute("transform", `translate(${(this.w / 2 + this.view.tx).toFixed(1)} ${(this.h / 2 + this.view.ty).toFixed(1)}) scale(${this.view.k.toFixed(3)})`);
    const root = this.vp.ownerSVGElement; // CSSOM custom property (CSP-safe): labels counter-scale with zoom
    if (root) root.style.setProperty("--gk", this.view.k.toFixed(3));
    this.declutter();
  }
  fit() {
    this.size();
    if (!this.nodes.length || this.w <= 0) { this.needFit = true; return; }
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    for (const n of this.nodes) {
      const lw = this.labelW(n) + 8, l = n.id === this.focusId ? lw / 2 : n.left || n.x < 0 ? lw : 0, r = n.id === this.focusId ? lw / 2 : n.left || n.x < 0 ? 0 : lw;
      x0 = Math.min(x0, n.x - n.r - 6 - l); x1 = Math.max(x1, n.x + n.r + 6 + r); y0 = Math.min(y0, n.y * (this.sy || 1) - n.r - 6); y1 = Math.max(y1, n.y * (this.sy || 1) + n.r + (n.id === this.focusId ? 22 : 6));
    }
    const pad = 24, k = Math.max(0.25, Math.min(1.6, Math.min((this.w - 2 * pad) / (x1 - x0), (this.h - 2 * pad) / (y1 - y0))));
    this.view = { k, tx: -((x0 + x1) / 2) * k, ty: -((y0 + y1) / 2) * k };
    this.needFit = true; this.applyView();
  }
  zoomAt(f, px, py) {
    const k = Math.max(0.25, Math.min(4, this.view.k * f)), v = this.view;
    const wx = (px - this.w / 2 - v.tx) / v.k, wy = (py - this.h / 2 - v.ty) / v.k;
    this.view = { k, tx: px - this.w / 2 - wx * k, ty: py - this.h / 2 - wy * k };
    this.needFit = false; this.applyView();
  }
  zoomKey(w) { if (w === "fit") this.fit(); else this.zoomAt(w === "in" ? 1.25 : 0.8, this.w / 2, this.h / 2); }

  // ---------------------------------------------------------------- selection, highlight
  neighbours(id) { return (this.adj.get(id) || []).map((e) => ({ e, n: this.byId.get(sid(e.source) === id ? sid(e.target) : sid(e.source)) })).filter((x) => x.n); }
  setHover(id) { if (id === this.hover) return; this.hover = id; this.paint(); }
  select(id, { keepAnchor = false } = {}) {
    if (id && !this.byId.has(id)) id = null;
    if (this.path && id !== this.path.to) { this.path = null; this.clearExtra(); }
    this.sel = id;
    if (!keepAnchor) { this.anchor = id; }
    this.insp.toggleAttribute("data-open", !!id);
    this.paint(); this.place(); this.renderInspector();
    if (id) { const n = this.byId.get(id); if (n && this.view_ === "graph") n.g.focus({ preventScroll: true }); }
  }
  paint() {
    if (!this.nodes || this._drawing) return;
    const active = this.hover || this.sel;
    const nb = new Set();
    if (active) { nb.add(active); for (const x of this.neighbours(active)) nb.add(x.n.id); }
    const pn = new Set(), pe = new Set();
    if (this.path) {
      const p = this.path.paths[this.path.idx];
      if (p) { p.nodes.forEach((n) => pn.add(n.id)); for (let i = 0; i + 1 < p.nodes.length; i++) pe.add(this.pairKey(p.nodes[i].id, p.nodes[i + 1].id)); }
    }
    const tab = this.sel || this.focusId;
    for (const n of this.nodes) {
      const g = n.g;
      g.classList.toggle("is-selected", n.id === this.sel);
      g.classList.toggle("is-nb", nb.has(n.id));
      g.classList.toggle("is-path", pn.has(n.id));
      g.classList.toggle("is-dim", active ? !nb.has(n.id) : pn.size ? !pn.has(n.id) : false);
      g.setAttribute("aria-pressed", n.id === this.sel ? "true" : "false");
      g.setAttribute("tabindex", n.id === tab ? "0" : "-1");
    }
    let selIdx = 0;
    for (const e of this.edges) {
      const a = sid(e.source), b = sid(e.target), inc = active && (a === active || b === active);
      const selEdge = !!this.sel && (a === this.sel || b === this.sel);
      e.wrap.classList.toggle("is-hot", selEdge);
      e.wrap.classList.toggle("is-hover", !!inc && !selEdge);
      if (selEdge) e.labelT = 0.28 + 0.44 * ((selIdx++ * 0.618) % 1); else e.labelT = 0.5;
      e.wrap.classList.toggle("is-dim", active ? !inc : pn.size ? !pe.has(this.pairKey(a, b)) : false);
      e.wrap.classList.toggle("is-path", pe.has(this.pairKey(a, b)));
    }
    this.declutter();
  }
  pairKey(a, b) { return a < b ? a + "|" + b : b + "|" + a; }

  // ---------------------------------------------------------------- inspector
  renderInspector() {
    const box = this.insp, n = this.sel && this.byId.get(this.sel);
    box.replaceChildren();
    if (!n) {
      const p = h("p", "graph-hint"); p.append("Select a node to see its connections. ");
      for (const [i, k] of [["j", " / "], ["k", " move between neighbours, "], ["Enter", " re-centres, "], ["p", " finds a warm path, "], ["l", " toggles the list."]]) { const b = h("kbd", "", i); p.append(b, k); }
      box.append(p); return;
    }
    const close = h("button", "btn ghost sm gi-close", "Close"); close.type = "button"; close.addEventListener("click", () => this.select(null)); box.append(close);
    const head = h("div", "gi-head");
    head.append(h("span", "gi-type", n.type === "me" ? "You" : n.type), h("h2", "gi-title", n.label));
    if (n.sub) head.append(h("span", "gi-sub", n.sub));
    box.append(head);
    const facts = h("dl", "gi-facts");
    const add = (k, v) => { if (v) { facts.append(h("dt", "", k), h("dd", "", v)); } };
    add("Stage", n.stage && human(n.stage)); add("Warmth", n.warmth); add("Last touch", n.last_touch);
    add("Next action", n.due ? "Due" : null); add("Distance", n.id === this.focusId ? "Focus" : `${n.hop} hop${n.hop === 1 ? "" : "s"}`);
    if (facts.children.length) box.append(facts);

    const acts = h("div", "gi-actions");
    const open = h("a", "btn sm", "Open"); open.href = safeHref(n.href); acts.append(open);
    const fb = h("button", "btn ghost sm", "Focus here"); fb.type = "button"; fb.disabled = n.id === this.focusId;
    fb.addEventListener("click", () => this.focusHere(n.id)); acts.append(fb);
    if (n.id !== "me") {
      const pb = h("button", "btn ghost sm", "Who can get me here?"); pb.type = "button";
      pb.addEventListener("click", () => this.findPath(n.id)); acts.append(pb);
    }
    box.append(acts);

    if (this.path && this.path.to === n.id) box.append(this.pathSection());

    const nbs = this.neighbours(n.id);
    box.append(h("h3", "gi-h", `Connections (${nbs.length})`));
    if (!nbs.length) box.append(h("p", "graph-hint", "No connections in this view."));
    const groups = new Map();
    for (const x of nbs) { const k = x.e.label + (x.e.inferred ? " (inferred)" : ""); if (!groups.has(k)) groups.set(k, []); groups.get(k).push(x.n); }
    for (const [k, list] of groups) {
      box.append(h("h4", "gi-h", k));
      const ul = h("ul", "gi-list");
      for (const m of list) {
        const li = h("li"), b = h("button", "gi-link", m.label); b.type = "button";
        if (m.sub) { b.append(" ", h("small", "", m.sub)); }
        b.addEventListener("click", () => this.select(m.id));
        li.append(b); ul.append(li);
      }
      box.append(ul);
    }
  }
  pathSection() {
    const sec = h("div"), p = this.path;
    sec.append(h("h3", "gi-h", "Ways to get here"));
    if (this.path.loading) { sec.append(h("p", "graph-hint", "Searching…")); return sec; }
    if (!p.paths.length) { sec.append(h("p", "graph-hint", "No warm path from you within 4 hops.")); return sec; }
    const ol = h("ol", "gi-paths");
    p.paths.forEach((x, i) => {
      const li = h("li"), b = h("button", "gi-path"); b.type = "button"; b.setAttribute("aria-pressed", String(i === p.idx));
      b.append(x.nodes.map((n) => n.label).join(" → "), h("span", "gi-score", `${x.hops} hop${x.hops === 1 ? "" : "s"} · score ${x.score}`));
      b.addEventListener("click", () => { p.idx = i; this.applyPath(); });
      li.append(b); ol.append(li);
    });
    sec.append(ol); return sec;
  }

  // ---------------------------------------------------------------- paths
  async findPath(id) {
    if (!id || id === "me") return;
    this.path = { to: id, paths: [], idx: 0, loading: true };
    this.renderInspector();
    try {
      const r = await fetch("/api/graph/path?to=" + encodeURIComponent(id), { headers: { Accept: "application/json" }, credentials: "same-origin" });
      if (!r.ok) throw new Error(String(r.status));
      const j = await r.json();
      if (!this.path || this.path.to !== id) return;
      this.path = { to: id, paths: j.paths || [], idx: 0 };
    } catch (err) { this.path = null; this.say("Could not find a path (" + err.message + ")."); this.renderInspector(); return; }
    this.say(this.path.paths.length ? `${this.path.paths.length} path${this.path.paths.length === 1 ? "" : "s"} found.` : "No warm path found.");
    this.applyPath();
  }
  clearExtra() { if (this.extra.nodes.length || this.extra.edges.length) { this.extra = { nodes: [], edges: [] }; this.rebuild({ animate: false }); } }
  applyPath() {
    // bring the highlighted path's missing nodes and edges into the picture (as faded "hop 3" extras)
    const p = this.path.paths[this.path.idx], extra = { nodes: [], edges: [] };
    if (p) {
      const have = new Set(this.base.nodes.map((n) => n.id));
      for (const n of p.nodes) if (!have.has(n.id)) extra.nodes.push({ ...n, hop: 3, last_touch: null, due: false });
      const keys = new Set(this.base.edges.map((e) => this.pairKey(sid(e.source), sid(e.target)) + "|" + e.kind));
      p.edges.forEach((e, i) => {
        const a = p.nodes[i].id, b = p.nodes[i + 1].id, k = this.pairKey(a, b) + "|" + e.kind;
        if (!keys.has(k)) { keys.add(k); extra.edges.push({ id: `x${i}`, source: a, target: b, kind: e.kind, label: e.label, inferred: e.inferred, strength: e.strength }); }
      });
    }
    const same = extra.nodes.length === this.extra.nodes.length && extra.edges.length === this.extra.edges.length
      && extra.nodes.every((n, i) => n.id === this.extra.nodes[i].id) && extra.edges.every((e, i) => e.id === this.extra.edges[i].id && e.source === this.extra.edges[i].source);
    this.extra = extra;
    if (!same) this.rebuild({ animate: !reduced() });
    this.paint(); this.renderInspector();
  }

  // ---------------------------------------------------------------- list + view
  renderList() {
    const body = this.page.querySelector("#graph-rows");
    if (!body) return;
    body.replaceChildren();
    const rows = [...this.nodes].filter((n) => n.hop < 3).sort((a, b) => a.hop - b.hop || a.type.localeCompare(b.type) || a.label.localeCompare(b.label));
    for (const n of rows) {
      const tr = document.createElement("tr"), th = h("td", "cell-primary"), a = h("a", "", n.label);
      a.href = safeHref(n.href); th.append(a); if (n.sub) th.append(h("span", "muted small", " · " + n.sub));
      const via = this.neighbours(n.id).map((x) => `${x.e.label} ${x.n.label}`).join("; ");
      const act = h("td");
      if (n.id !== "me" && n.id !== this.focusId) {
        const f = h("button", "linkbtn small", "Focus"); f.type = "button"; f.addEventListener("click", () => this.focusHere(n.id)); act.append(f);
      }
      const cell = (c, label, text) => { const t = h("td", c, text); t.dataset.label = label; return t; };
      tr.append(th, cell("", "Type", n.type), cell("num", "Hop", String(n.hop)), cell("", "Stage", n.stage ? human(n.stage) : "—"), cell("", "Warmth", n.warmth || "—"), cell("small", "Via", via || "—"), act);
      body.append(tr);
    }
    const empty = this.page.querySelector("[data-empty]"); if (empty) empty.hidden = rows.length > 1;
  }
  paintList() {}
  setView(v) {
    this.view_ = v;
    if (this.page) this.page.dataset.view = v;
    for (const b of this.querySelectorAll("[data-view-btn]")) {
      const on = b.dataset.viewBtn === v; b.classList.toggle("on", on); b.setAttribute("aria-pressed", String(on));
    }
    if (v === "graph") { this.ensureLoaded(); requestAnimationFrame(() => { this.size(); if (this.needFit && this.loaded) this.fit(); else this.applyView(); }); }
  }

  // ---------------------------------------------------------------- keyboard
  ring(id) {
    const a = this.byId.get(id);
    const ns = this.neighbours(id).map((x) => x.n).filter((n, i, arr) => arr.indexOf(n) === i);
    ns.sort((p, q) => Math.atan2(p.y - a.y, p.x - a.x) - Math.atan2(q.y - a.y, q.x - a.x));
    return [a, ...ns];
  }
  cycle(dir) {
    if (!this.nodes.length) return;
    if (!this.sel) { this.select(this.byId.has(this.focusId) ? this.focusId : this.nodes[0].id); return; }
    if (!this.anchor || !this.byId.has(this.anchor)) this.anchor = this.sel;
    let ring = this.ring(this.anchor), i = ring.findIndex((n) => n.id === this.sel);
    if (i < 0) { this.anchor = this.sel; ring = this.ring(this.anchor); i = 0; }
    this.select(ring[(i + dir + ring.length) % ring.length].id, { keepAnchor: true });
  }
  key(e, ctx) {
    const t = e.target, k = ctx.key;
    if (ctx.typing || ctx.mod) return false;
    const mine = t === document.body || t === document.documentElement || this.stage.contains(t) || (this.contains(t) && !/^(INPUT|SELECT|TEXTAREA)$/.test(t.tagName) && !t.closest("a, button"));
    if (!mine) return false;
    if (k === "l") { this.setView(this.view_ === "graph" ? "list" : "graph"); e.preventDefault(); return true; }
    if (this.view_ !== "graph" || !this.loaded) return false;
    const go = (fn) => { e.preventDefault(); fn(); return true; };
    switch (k) {
      case "j": case "ArrowDown": return go(() => this.cycle(1));
      case "k": case "ArrowUp": return go(() => this.cycle(-1));
      case "ArrowRight": return go(() => { if (!this.sel) return this.cycle(1); if (this.anchor !== this.sel) { this.back.push(this.anchor); this.anchor = this.sel; this.say(`Neighbours of ${this.byId.get(this.sel).label}`); } else this.cycle(1); });
      case "ArrowLeft": return go(() => { if (this.back.length) { this.anchor = this.back.pop(); this.select(this.anchor, { keepAnchor: true }); } else this.cycle(-1); });
      case "Enter": if (!this.sel || !this.stage.contains(t) && t !== document.body) return false; return go(() => { if (this.sel !== this.focusId) this.focusHere(this.sel); });
      case "Escape": if (!this.sel && !this.path) return false; return go(() => { this.select(null); });
      case "p": if (!this.sel || this.sel === "me") return false; return go(() => this.findPath(this.sel));
      case "+": case "=": return go(() => this.zoomKey("in"));
      case "-": case "_": return go(() => this.zoomKey("out"));
      case "0": return go(() => this.zoomKey("fit"));
      default: return false;
    }
  }
}

onKey(75, (e, ctx) => (current ? current.key(e, ctx) : false));
if (!customElements.get("co-graph")) customElements.define("co-graph", CoGraph);
