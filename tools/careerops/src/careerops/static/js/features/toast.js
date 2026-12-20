// Toasts: toast(text, kind) where kind is "" | "agent" | "err". textContent only, never HTML.
const SVGNS = "http://www.w3.org/2000/svg";
const ICONS = {
  bot: "M7 8h10v9H7zM12 4v4M9 12v1M15 12v1M5 12v3M19 12v3",
  alert: "M12 4l9 16H3zM12 10v4M12 17v.5",
  info: "M12 4a8 8 0 1 0 0 16 8 8 0 0 0 0-16zM12 11v5M12 8v.5",
  x: "M6 6l12 12M18 6 6 18",
};

export function icon(name) {
  const s = document.createElementNS(SVGNS, "svg");
  const attrs = { class: "ico", viewBox: "0 0 24 24", width: "16", height: "16", fill: "none", stroke: "currentColor",
    "stroke-width": "1.75", "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true", focusable: "false" };
  for (const k in attrs) s.setAttribute(k, attrs[k]);
  const p = document.createElementNS(SVGNS, "path");
  p.setAttribute("d", ICONS[name] || ICONS.info);
  s.appendChild(p);
  return s;
}

// action (optional): { label, run } renders a real <button class="btn tertiary sm"> (e.g. Retry); the toast stays 12 s.
export function toast(text, kind = "", action = null) {
  const box = document.getElementById("toasts");
  if (!box) return;
  while (box.children.length >= 3) box.removeChild(box.firstChild);
  const el = document.createElement("div");
  el.className = "toast " + kind;
  el.setAttribute("role", kind === "err" ? "alert" : "status");
  const msg = document.createElement("span");
  msg.className = "toast-text";
  msg.textContent = text;
  const x = document.createElement("button");
  x.type = "button"; x.className = "toast-x"; x.setAttribute("aria-label", "Dismiss");
  x.appendChild(icon("x"));
  x.addEventListener("click", () => el.remove());
  el.append(icon(kind === "err" ? "alert" : kind === "agent" ? "bot" : "info"), msg);
  if (action && action.label && typeof action.run === "function") {
    const b = document.createElement("button");
    b.type = "button"; b.className = "btn tertiary sm"; b.textContent = action.label;
    b.addEventListener("click", () => { el.remove(); action.run(); });
    el.appendChild(b);
  }
  el.appendChild(x);
  box.appendChild(el);
  setTimeout(() => el.remove(), action ? 12000 : 6000);
}
