// <co-multiselect>: progressive enhancement of the server-rendered multiselect_field macro.
// Markup (works without JS): trigger button + native [popover] panel holding real checkboxes (radios when `single`) named like the field.
// This element adds: the panel stays open while picking, type-to-filter, arrow / Space / Enter / Esc, a live summary on the trigger,
// Clear / Done, and ONE `co-apply` event when the panel closes with a changed selection (the filter form listens for it, so a
// pick-three-values session sends a single request). Events from inside the panel never reach the form's own change/input triggers.
const NOT_LABEL = { none: "not " };

class CoMultiselect extends HTMLElement {
  connectedCallback() {
    if (this._ready) return;
    this._ready = true;
    this.single = this.hasAttribute("single");
    this._snap = null;
    // capture phase: swallow change/input so htmx's per-input triggers on the form never see intermediate picks
    this.addEventListener("input", (e) => {
      if (e.target.matches?.(".ms-search")) this._filter(e.target.value);
      e.stopPropagation();
    }, true);
    this.addEventListener("change", (e) => {
      e.stopPropagation();
      this._summary();
      if (this.single && e.target.type === "radio") this.panel?.hidePopover?.();
    }, true);
    this.addEventListener("toggle", (e) => {   // non-bubbling: capture still sees it
      if (e.target !== this.panel) return;
      if (e.newState === "open") this._opened(); else this._closed();
    }, true);
    this.addEventListener("click", (e) => {
      if (e.target.closest("[data-ms-clear]")) { this._clear(); }
      else if (e.target.closest("[data-ms-done]")) { this.panel?.hidePopover?.(); }
    });
    this.addEventListener("keydown", (e) => this._keys(e));
    this.addEventListener("co-sync", () => this._summary());
  }

  get panel() { return this.querySelector(".ms-panel"); }
  get trigger() { return this.querySelector(".ms-trigger"); }
  get inputs() { return Array.from(this.querySelectorAll(".ms-list input")); }
  get opSelect() { return this.querySelector(".ms-op, .op-select"); }
  get search() { return this.querySelector(".ms-search"); }

  _state() { return JSON.stringify([this.opSelect?.value || "", this.inputs.filter((i) => i.checked).map((i) => i.value)]); }

  _opened() {
    this._snap = this._state();
    this.trigger?.setAttribute("aria-expanded", "true");
    const s = this.search;
    if (s) { s.value = ""; this._filter(""); s.focus(); }
    else (this.inputs.find((i) => i.checked) || this.inputs[0])?.focus();
  }

  _closed() {
    this.trigger?.setAttribute("aria-expanded", "false");
    const a = document.activeElement;
    if (!a || a === document.body || this.panel?.contains(a)) this.trigger?.focus();
    if (this._snap !== null && this._state() !== this._snap) this.dispatchEvent(new CustomEvent("co-apply", { bubbles: true }));
    this._snap = null;
  }

  _clear() {
    this.inputs.forEach((i) => { i.checked = false; });
    this._summary();
    (this.search || this.trigger)?.focus();
  }

  _filter(text) {
    const t = text.trim().toLowerCase();
    let shown = 0;
    this.querySelectorAll(".ms-list li").forEach((li) => {
      const hit = !t || li.textContent.toLowerCase().includes(t);
      li.hidden = !hit;
      if (hit) shown++;
    });
    const none = this.querySelector(".ms-none");
    if (none) none.hidden = shown > 0;
  }

  _summary() {
    const picked = this.inputs.filter((i) => i.checked).map((i) => i.closest("label")?.querySelector(".ms-opt-label")?.textContent.trim() || i.value);
    const op = this.opSelect?.value || "any";
    const el = this.querySelector(".ms-value");
    if (!el) return;
    this.closest(".ms-field")?.toggleAttribute("data-set", picked.length > 0 || op === "empty" || op === "not_empty");   // CSS: set = strong border + primary text
    const pre = NOT_LABEL[op] || "";
    el.textContent = op === "empty" ? "empty" : op === "not_empty" ? "any value"
      : !picked.length ? "Any" : picked.length > 2 ? `${pre}${picked.length} selected` : pre + picked.join(", ");
  }

  _visible() { return this.inputs.filter((i) => !i.closest("li")?.hidden); }

  _keys(e) {
    if (!this.panel?.matches(":popover-open")) return;
    const t = e.target, k = e.key;
    const isOpt = t.matches?.(".ms-list input");
    if (k === "Enter" && !t.matches?.("button, select")) {
      e.preventDefault();                       // Enter must never submit the surrounding filter form
      if (isOpt) t.click();
      else if (t.matches(".ms-search")) { const first = this._visible()[0]; if (first && t.value.trim()) first.click(); else this.panel.hidePopover?.(); }
      return;
    }
    if (k !== "ArrowDown" && k !== "ArrowUp" && k !== "Home" && k !== "End") return;
    const vis = this._visible();
    if (!vis.length) return;
    const i = vis.indexOf(t);
    let next;
    if (k === "ArrowDown") next = i < 0 ? vis[0] : vis[Math.min(vis.length - 1, i + 1)];
    else if (k === "ArrowUp") { if (i <= 0 && this.search) { e.preventDefault(); this.search.focus(); return; } next = vis[Math.max(0, i - 1)]; }
    else if (k === "Home" && isOpt) next = vis[0];
    else if (k === "End" && isOpt) next = vis[vis.length - 1];
    if (next) { e.preventDefault(); next.focus(); next.scrollIntoView({ block: "nearest" }); }
  }
}

if (!customElements.get("co-multiselect")) customElements.define("co-multiselect", CoMultiselect);
