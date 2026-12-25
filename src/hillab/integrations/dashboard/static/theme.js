// Before first paint: a colour theme the person chose over the system's (the user menu's control).
(function () {
  var t = null;
  try { t = localStorage.getItem("hillab-theme"); } catch (e) { /* storage off */ }
  if (t === "light" || t === "dark") document.documentElement.setAttribute("data-theme", t);
})();
// ... and whether this tab has shown the lab: without it there are no tabs to flash before the login
(function () {
  var known = null;
  try { known = sessionStorage.getItem("hillab-view"); } catch (e) { /* storage off */ }
  if (!known) document.documentElement.setAttribute("data-out", "");
})();
