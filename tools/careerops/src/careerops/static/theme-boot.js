/* Blocking, tiny, same-origin (allowed by script-src 'self'): applies the stored theme/density before first paint so a
   stored non-default theme never flashes. Everything else lives in the deferred app.js. */
(function () {
  try {
    var r = document.documentElement, t = localStorage.getItem("careerops-theme"), d = localStorage.getItem("careerops-density");
    if (t === "light" || t === "dark") r.setAttribute("data-theme", t);
    if (d === "compact" || d === "comfortable") r.setAttribute("data-density", d);
  } catch (e) { /* storage may be blocked */ }
})();
