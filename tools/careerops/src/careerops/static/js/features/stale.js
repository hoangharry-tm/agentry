// Stale-data banner: <div data-stale-since="ISO" data-stale-after="300" hidden> ... <span class="stale-age">
function check() {
  document.querySelectorAll("[data-stale-since]").forEach((b) => {
    const t = Date.parse(b.getAttribute("data-stale-since"));
    const after = parseInt(b.getAttribute("data-stale-after") || "300", 10);
    if (isNaN(t)) return;
    const age = Math.floor((Date.now() - t) / 1000);
    b.hidden = age <= after;
    const n = b.querySelector(".stale-age");
    if (n) n.textContent = Math.floor(age / 60) + "m";
  });
}
document.addEventListener("htmx:afterSettle", check);
setInterval(check, 15000);
check();
