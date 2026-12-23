// The Admin page (decision 0041): people and their roles, live sessions, the audit log. It
// explains config.yaml and never edits it; its one write is ending a session. Loaded after
// app.js, on this page only. What it fetches stays in memory: never in the tab's saved view.
"use strict";

// The open tab and the audit log's filters live in the address, so a view can be linked to
const SINCE = [["24h", "Last 24 hours"], ["7d", "Last 7 days"], ["30d", "Last 30 days"], ["", "All of it"]];
const ABOUT = [["", "Everything"], ["auth.*", "Logins and sessions"], ["run.*", "Runs"], ["station.*", "Stations"], ["equipment.*", "Equipment"],
  ["lease.*", "Leases"], ["secret.*", "Secrets"], ["token.*", "Tokens"], ["agent.*", "Agents"], ["report.*", "Report"],
  ["config.*", "Config"], ["home.*", "Restores"], ["audit.*", "The log itself"]];
const OUTCOMES = [["", "Any"], ["ok", "ok"], ["refused", "refused"], ["error", "error"]];
// Each audit kind as the action it is (a refused one is the same action, refused)
const ACTIONS = {
  "run.approved": "Approve a commit", "run.overridden": "Publish a run as passed", "run.cancelled": "Cancel a run",
  "run.submitted": "Start a run", "run.untrusted_refused": "Refuse an untrusted run",
  "station.drained": "Drain a station", "station.returned": "Undrain a station", "station.forgotten": "Forget a station",
  "station.added": "Add a station", "station.quarantined": "Quarantine a station", "station.requalified": "Requalify a station",
  "equipment.drained": "Drain equipment", "equipment.returned": "Undrain equipment",
  "equipment.quarantined": "Quarantine equipment", "equipment.requalified": "Requalify equipment",
  "lease.granted": "Lease a station", "lease.released": "Release a station",
  "token.created": "Create a token", "token.revoked": "Revoke a token",
  "secret.set": "Set a secret", "secret.removed": "Remove a secret", "secret.delivered": "Give a job a secret",
  "secret.refused": "Refuse a job a secret", "secret.redacted": "Redact a secret",
  "agent.adopted": "Adopt an agent", "agent.disowned": "Disown an agent",
  "auth.login": "Log in", "auth.logout": "Log out", "auth.login_failed": "Fail to log in",
  "auth.device_approved": "Approve a command line's login", "auth.session_revoked": "End a session",
  "auth.pin_mismatch": "Use a name pinned to another id", "report.cookie_issued": "Open the report with a token",
  "config.changed": "Change the config", "home.restored": "Restore a backup",
  "audit.started": "Start the coordinator", "audit.pruned": "Delete old months of the log",
  "audit.suppressed": "Leave out repeated events", "audit.chain_broken": "Find the log cut or changed",
};
const TABS = { people: "People", sessions: "Sessions", audit: "Audit log" };
const CLIENT = { web: "browser", cli: "command line" };

function adminTabs() {
  return [LOGIN && may("sessions.manage", {}) ? "people" : null, LOGIN && may("sessions.manage", {}) ? "sessions" : null,
    may("audit.read", {}) ? "audit" : null].filter(Boolean);
}
function adminAddress() {
  const p = new URLSearchParams(location.hash.slice(1));
  const tabs = adminTabs();
  const pick = (key, options, other) => (options.some(([v]) => v === p.get(key)) ? p.get(key) : other);
  return { tab: tabs.includes(p.get("tab")) ? p.get("tab") : tabs[0] || null,
    since: pick("since", SINCE, "7d"), kind: pick("kind", ABOUT, ""), outcome: pick("outcome", OUTCOMES, ""), actor: (p.get("actor") || "").trim() };
}
function adminHash(at) {
  const p = new URLSearchParams({ tab: at.tab });
  if (at.tab === "audit") {
    if (at.since !== "7d") p.set("since", at.since);
    for (const k of ["kind", "outcome", "actor"]) if (at[k]) p.set(k, at[k]);
  }
  return "#" + p;
}
// app.js drops state.admin on logging out
const adminState = () => state.admin || (state.admin = { data: {}, error: {}, asked: {}, seq: {}, open: new Set() });

// ------------------------------------------------------------------ loading
async function loadAdmin(tab, more) {
  const a = adminState();
  const n = a.seq[tab] = (a.seq[tab] || 0) + 1;
  const current = () => state.admin === a && a.seq[tab] === n;  // not logged out, nor asked again since
  let data = null, error = null;
  try {
    if (tab === "audit") {
      const at = adminAddress(), q = new URLSearchParams({ order: "desc", limit: "100" });
      for (const k of ["since", "kind", "outcome", "actor"]) if (at[k]) q.set(k, at[k]);
      if (more) q.set("after", more);
      data = await api("GET", "/audit?" + q);
      if (more) data.events = [...((a.data.audit || {}).events || []), ...data.events];
    } else {
      data = await api("GET", "/auth/" + tab);
    }
  } catch (e) {
    if (e.status === 401 && !e.stale) return;  // logged out
    error = e;
  }
  if (!current()) return;
  if (data) a.data[tab] = data;
  a.error[tab] = error;
  render(new Set(["admin"]));
}

// ------------------------------------------------------------------ small parts
const exactly = (when) => (when ? new Date(when).toLocaleString("sv-SE") : "");  // 2026-12-23 14:05:09, local
const eventsOf = (id, text) => h("a", { class: "mono", href: adminHash({ tab: "audit", since: "30d", actor: id }), title: "What they did in the last 30 days" }, text);
function adminProblem(e, off) {
  if (e.stale) return h("div", { class: "panel" }, h("p", {}, "This needs a recent login, and yours is older."), h("a", { class: "btn", href: loginAgain() }, "Log in again"));
  return h("p", { class: "empty" }, e.status === 404 ? off : e.message);
}
function roleWords(r) {
  if (r.role === "admin") return "admin, everywhere";
  return r.role + " of " + (r.lab || r.project);
}

// ------------------------------------------------------------------ people
function peopleView(data) {
  const rows = data.people.map((p) => h("tr", {},
    h("td", {}, eventsOf(p.id, p.person), p.name ? h("div", { class: "small muted" }, p.name) : null),
    h("td", {},
      p.may_log_in ? null : h("p", { class: "small note" }, h("b", {}, "Can't log in"), ": the allow-list doesn't let them in, so the roles below give them nothing."),
      p.roles.length ? h("ul", { class: "roles" }, p.roles.map((r) => h("li", {}, h("b", {}, roleWords(r)),
        r.from.map((f) => h("div", { class: "small muted" }, h("span", { class: "mono" }, f.path), " ", h("span", { class: "mono" }, f.subject), f.group ? ", as of their last login" : null)))))
        : h("span", { class: "muted" }, "No role: may do nothing"),
      p.pinned_to_another.length ? h("p", { class: "small note" }, h("span", { class: "mono" }, p.pinned_to_another.join(", ")),
        " gives them no role: it's pinned to another account's id.") : null),
    h("td", { class: "small", title: exactly(p.last_login_at) }, ago(p.last_login_at)),
    h("td", { class: "small", title: exactly(p.first_login_at) }, ago(p.first_login_at)),
    h("td", { class: "num" }, p.sessions)));
  const unmatched = data.unmatched.map((u) => h("tr", {}, h("td", { class: "mono" }, u.subject), h("td", { class: "mono" }, u.path)));
  return [
    h("p", { class: "muted" }, "Everyone who has logged in, and the entries in config.yaml that give them their roles. To change a role, edit that file."),
    table(["Person", "Roles", "Last login", "First login", "#Live sessions"], rows, "Nobody has logged in yet."),
    h("h2", {}, "In the config, but matching nobody"),
    h("p", { class: "muted" }, "Either they haven't logged in yet, or the name is misspelled."),
    table(["Subject", "Where in config.yaml"], unmatched, "Every name in the config matches someone who has logged in."),
  ];
}

// ------------------------------------------------------------------ sessions
function sessionsView(data) {
  const rows = data.map((s) => {
    const own = s.id === auth.session;
    const cell = h("td", { class: "actions" });
    const b = h("button", { class: "btn btn-small btn-secondary", type: "button", title: "It stops working on its next request." }, "End session");
    b.addEventListener("click", () => confirmInline(cell, own ? "End your own session? You'll be logged out here." : "End this session of " + s.person + "?", "End session", false, false,
      // read again whatever the answer: a session can end and only its audit event fail
      () => act(b, "DELETE", "/auth/sessions/" + encodeURIComponent(s.id), undefined, () => "Ended a session of " + s.person).then(() => loadAdmin("sessions")), "Keep it"));
    cell.append(b);
    return h("tr", {},
      h("td", {}, eventsOf(s.person_id, s.person), own ? h("span", { class: "small muted" }, " this session") : null),
      h("td", { class: "small" }, CLIENT[s.kind] || s.kind),
      h("td", { class: "small", title: s.client_agent || null }, h("span", { class: "mono" }, s.client_addr || "")),
      h("td", { class: "small", title: exactly(s.authenticated_at) }, ago(s.authenticated_at)),
      h("td", { class: "small", title: exactly(s.last_seen_at) }, ago(s.last_seen_at)),
      h("td", { class: "small" }, exactly(s.expires_at)), cell);
  });
  return [table(["Person", "Client", "Address", "Logged in", "Last seen", "Ends", ""], rows, "Nobody is logged in.")];
}

// ------------------------------------------------------------------ the audit log
function subjectOf(e) {
  const s = e.subject || {};
  if (!s.id) return "";
  if (s.kind === "station") return h("a", { class: "mono", href: "/ui/stations/" + sid(s.id), onclick: (ev) => ev.stopPropagation() }, s.id);
  if (s.kind === "equipment") return h("a", { class: "mono", href: pieceHref(s.id), onclick: (ev) => ev.stopPropagation() }, s.id);
  return h("span", { class: "mono" }, s.id);
}
function auditView(data) {
  const a = adminState(), rows = [];
  for (const e of data.events) {
    const open = a.open.has(e.id);
    const toggle = () => { if (open) a.open.delete(e.id); else a.open.add(e.id); render(new Set(["admin"])); };
    const reason = e.details && typeof e.details.reason === "string" ? e.details.reason : "";
    rows.push(h("tr", { class: open ? "sel" : null },
      h("td", { class: "mono small" }, exactly(e.at)),
      h("td", { class: "mono" }, (e.actor || {}).name || ""),
      h("td", { title: e.kind }, ACTIONS[e.kind] || e.kind),
      h("td", { class: "small" }, subjectOf(e), reason ? h("div", { class: "muted" }, reason) : null),
      h("td", { class: "small" }, [e.project, e.lab].filter(Boolean).join(", ")),
      h("td", { class: "small" }, e.outcome === "ok" ? "ok" : h("b", {}, e.outcome)),
      h("td", { class: "actions" }, h("button", { class: "linkish small", type: "button", id: "ev-" + e.id, "aria-expanded": open ? "true" : "false", onclick: toggle }, open ? "Hide event" : "Show event"))));
    if (open) rows.push(h("tr", { class: "detail" }, h("td", { colspan: 7 }, h("pre", { class: "evidence" }, JSON.stringify(e, null, 2)))));
  }
  const more = data.next ? h("button", { class: "btn btn-secondary", type: "button", id: "audit-more" }, "Load more") : null;
  if (more) more.addEventListener("click", () => { more.disabled = true; loadAdmin("audit", data.next); });
  return [table(["When|Your local time.", "Who", "Action", "On", "Project, lab", "Outcome|ok: it was done. refused: they weren't allowed to. error: it went wrong.", ""], rows,
    "No events match. Try a longer time or fewer filters."), more];
}
function auditFilters() {
  const at = adminAddress();
  const go = (key, value) => { location.hash = adminHash({ ...adminAddress(), tab: "audit", [key]: value }); };
  const choose = (label, key, options) => h("label", { class: "field" }, label, h("select", { class: "input", id: "audit-" + key, onchange: (e) => go(key, e.target.value) },
    options.map(([v, text]) => h("option", { value: v, selected: v === at[key] }, text))));
  const who = h("input", { class: "input", id: "audit-actor", type: "search", value: at.actor, placeholder: "github:alice or a token's name", autocomplete: "off", spellcheck: "false" });
  // a box taken off the page with text typed in it fires this too: don't come back from another tab
  who.addEventListener("change", () => { if (adminAddress().tab === "audit") go("actor", who.value.trim()); });
  const scoped = (auth.me.may["audit.read"] || {}).projects;
  return [
    scoped ? h("p", { class: "muted" }, "You see the events of the projects you maintain and the labs you're an admin of.") : null,
    h("div", { class: "filterbar", role: "search" }, choose("Time", "since", SINCE), choose("About", "kind", ABOUT), h("label", { class: "field" }, "Who (exact name or id)", who), choose("Outcome", "outcome", OUTCOMES)),
  ];
}

// ------------------------------------------------------------------ the page
const ADMIN_VIEW = { people: peopleView, sessions: sessionsView, audit: auditView };
const ADMIN_OFF = {
  people: "This coordinator doesn't list people.", sessions: "This coordinator has no sessions.",
  audit: "The audit log is off, or kept somewhere this page can't read (audit: in config.yaml).",
};
function adminShell(tab, tabs, key) {
  const at = adminAddress();
  return h("div", { id: "admin-shell", "data-key": key },
    h("div", { class: "title-row" }, h("h1", {}, "Admin")),
    tabs.length ? h("nav", { class: "tabs", "aria-label": "Admin" }, tabs.map((t) => h("a", { href: t === tab ? adminHash(at) : adminHash({ ...at, tab: t }), "aria-current": t === tab ? "page" : null }, TABS[t]))) : null,
    !LOGIN && may("sessions.manage", {}) ? h("p", { class: "muted" }, "Login isn't set up on this coordinator, so there are no people or sessions to show. To let people log in, add auth: to config.yaml.") : null,
    tab === "audit" ? auditFilters() : null,
    h("div", { id: "admin-body", "aria-live": "polite" }));
}
function renderAdmin(changed) {
  const tabs = adminTabs(), at = adminAddress(), tab = at.tab;
  const key = JSON.stringify([tabs, at]);
  const shell = document.getElementById("admin-shell");
  const rebuilt = !shell || shell.dataset.key !== key;
  // the live stream's snapshots change nothing here: leave what's being read or typed alone
  if (!rebuilt && !changed.has("admin") && adminState().asked[tab] === key) return;
  const focus = document.activeElement && document.activeElement.id;
  if (rebuilt) fill(view(), adminShell(tab, tabs, key));
  const out = document.getElementById("admin-body");
  if (!tab) {
    fill(out, h("p", { class: "empty" }, "Nothing here for you: this page is for admins, maintainers and lab-admins."));
    return;
  }
  const a = adminState();
  if (auth.ready && a.asked[tab] !== key) {  // this tab, with these filters, wasn't asked for yet
    a.asked[tab] = key;
    if (tab === "audit") delete a.data.audit;  // other filters: not these events
    a.error[tab] = null;
    loadAdmin(tab);
  }
  const data = a.data[tab], error = a.error[tab];
  fill(out, error ? adminProblem(error, ADMIN_OFF[tab]) : data ? ADMIN_VIEW[tab](data) : h("p", { class: "empty" }, "Loading…"));
  if (focus && document.activeElement !== document.getElementById(focus)) document.getElementById(focus)?.focus();
}
window.addEventListener("hashchange", () => {
  if (state.admin) state.admin.asked = {};  // opening a tab reads it again
  render(new Set(["admin"]));
});

RENDER.admin = renderAdmin;
SHOWS.admin = (c) => c === "admin";
render(new Set(["all"]));
