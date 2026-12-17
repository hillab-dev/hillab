// Before first paint: a colour theme the person chose over the system's (the header's control).
(function () {
  var t = null;
  try { t = localStorage.getItem("hillab-theme"); } catch (e) { /* storage off */ }
  if (t === "light" || t === "dark") document.documentElement.setAttribute("data-theme", t);
})();
