// An invitation's page (/auth/invite#<secret>). Browsers don't send what's after the "#", so
// this posts it, to the coordinator only, and shows the page that comes back. It stays in the
// address, so a reload works; once the invitation is used it opens nothing.
(function () {
  "use strict";
  var main = document.querySelector("main");
  var wait = document.getElementById("invite-status");
  var busy = false;

  function show(text) {
    var doc = new DOMParser().parseFromString(text, "text/html");
    var next = doc.querySelector("main");
    if (!next) return failed();
    main.replaceWith(next);
    main = next;
    document.title = doc.title;
    var h1 = main.querySelector("h1");
    h1.tabIndex = -1; // so a screen reader starts at the new page's heading
    h1.focus({ preventScroll: true });
  }

  function failed(why) {
    var p = document.getElementById("invite-error") || document.createElement("p");
    p.id = "invite-error";
    p.setAttribute("role", "alert");
    p.textContent = why
      ? "The coordinator refused: " + why + ". Reload this page to try again."
      : "That didn't work. Check your connection, then reload this page.";
    if (wait && wait.isConnected) wait.remove();
    main.querySelector(".panel").append(p);
  }

  function post(url, fields) {
    if (busy) return;
    busy = true;
    fields.set("secret", location.hash.slice(1));
    var buttons = main.querySelectorAll("button");
    buttons.forEach(function (b) { b.disabled = true; });
    fetch(url, { method: "POST", body: fields, credentials: "same-origin" })
      .then(function (r) {
        var json = (r.headers.get("content-type") || "").indexOf("application/json") === 0;
        return json ? r.json().then(function (d) {
          if (!d.url) { // it answered, so the connection is fine
            again();
            return failed(typeof d.error === "string" ? d.error.replace(/\.$/, "") : "it gave no reason");
          }
          location.assign(d.url); // the login provider; the buttons stay off until it opens
        }) : r.text().then(function (t) { busy = false; show(t); });
      })
      .catch(function () { again(); failed(); });
    function again() {
      busy = false;
      buttons.forEach(function (b) { b.disabled = false; });
    }
  }

  document.addEventListener("submit", function (e) {
    e.preventDefault();
    var fields = new URLSearchParams(new FormData(e.target));
    if (e.submitter && e.submitter.name) fields.set(e.submitter.name, e.submitter.value);
    post(e.target.getAttribute("action"), fields);
  });
  // back from the provider to a page the browser kept, or another invitation pasted here
  window.addEventListener("pageshow", function (e) { if (e.persisted) location.reload(); });
  window.addEventListener("hashchange", function () { location.reload(); });

  wait.textContent = "Opening your invitation.";
  post("/auth/invite", new URLSearchParams());
})();
