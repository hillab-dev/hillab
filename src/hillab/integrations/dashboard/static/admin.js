// The Admin page (decisions 0041, 0043): its tabs, what each one fetches, the sessions and the
// audit log. The other tabs' views are in access.js (people, projects and labs), invites.js and
// tokens.js, loaded before this. /ui/tokens, "Your tokens", is the same page with one tab of its
// own and no others. All on these two pages only. What they fetch stays in memory: never in the tab's saved view.
"use strict";

// The open tab and the audit log's filters live in the address, so a view can be linked to
const SINCE = [["24h", "Last 24 hours"], ["7d", "Last 7 days"], ["30d", "Last 30 days"], ["", "All of it"]];
const ABOUT = [["", "Everything"], ["auth.*", "Logins and sessions"], ["run.*", "Runs"], ["station.*", "Stations"], ["equipment.*", "Equipment"],
  ["lease.*", "Leases"], ["secret.*", "Secrets"], ["access.*", "People's access"], ["invite.*", "Invitations"], ["token.*", "Tokens"], ["agent.*", "Agents"], ["report.*", "Report"],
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
  "lease.granted": "Lease a station", "lease.released": "Release a station", "lease.used": "Drive a leased station",
  "access.granted": "Give someone a role", "access.removed": "Take a role away",
  "access.suspended": "Suspend someone", "access.restored": "Restore someone", "access.imported": "Import roles from config.yaml",
  "access.applied": "Change roles to match a file",
  "invite.created": "Make an invitation", "invite.cancelled": "Cancel an invitation", "invite.accepted": "Accept an invitation",
  "token.created": "Make a token", "token.revoked": "Revoke a token",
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
const CLIENT = { web: "browser", cli: "command line" };

// The tabs, in order. A new one is an entry here and a script loaded
// before this one with its view; nothing else on the page needs to know about it.
//   may      whether the caller sees the tab
//   needs    what it fetches first (names in SOURCES); the first one's error is the tab's error
//   also     what its view can do without at first, and draws when it comes
//   keep     what in its address is only a filter over what's loaded: changing it fetches nothing
//   filters, view   its elements, from the address (at) and the data by name (d)
//   off      what a 404 means
const MINE = PAGE === "tokens";
// Someone who may give roles, in every project or (a maintainer) in theirs
const givesRoles = () => !!LOGIN && (may("access.manage", {}) || may("access.project", {}));
const ADMIN_TABS = {
  mine: { label: "Your tokens", may: () => !!LOGIN && !!auth.person && may("tokens.own", {}), keep: ["q", "exp"],
    needs: () => ["mine"], filters: (at) => tokenFilters(at), view: (d, at) => tokensView(d, at),
    off: "This coordinator doesn't have personal tokens." },
  people: { label: "People", may: () => !!LOGIN && may("sessions.manage", {}), keep: ["q", "in", "role", "state"],
    needs: () => ["people", "access"], also: (at) => (at.person ? ["sessions", "tokens", "events", "changes"] : []),
    filters: (at) => (at.person ? null : peopleFilters(at)), view: (d, at) => (at.person ? personView(d, at) : peopleView(d, at)),
    off: "This coordinator doesn't list people." },
  access: { label: "Projects and labs", may: givesRoles, keep: ["q"], filters: (at) => (at.in ? null : placeFilters(at)),
    needs: () => ["access", ...(may("sessions.manage", {}) ? ["people"] : [])], view: (d, at) => (at.in ? placeView(d, at) : placesView(d, at)),
    off: "This coordinator doesn't manage access." },
  invites: { label: "Invitations", may: givesRoles, keep: [],
    needs: () => ["invites", "access"], view: (d, at) => invitesView(d, at), off: "This coordinator doesn't make invitations." },
  tokens: { label: "Tokens", may: () => may("tokens.manage", {}), keep: ["q", "exp", "by", "in"],
    needs: () => ["tokens", ...(LOGIN ? ["access"] : [])], filters: (at) => tokenFilters(at), view: (d, at) => tokensView(d, at),
    off: "This coordinator doesn't manage tokens here. Use hil token on it." },
  sessions: { label: "Sessions", may: () => !!LOGIN && may("sessions.manage", {}), keep: [],
    needs: () => ["sessions"], view: (d) => sessionsView(d.sessions), off: "This coordinator has no sessions." },
  audit: { label: "Audit log", may: () => may("audit.read", {}), keep: [],
    needs: () => ["audit"], filters: () => auditFilters(), view: (d) => auditView(d.audit),
    off: "The audit log is off, or kept somewhere this page can't read (audit: in config.yaml)." },
};
// What a tab fetches: each name's address in the API, from the page's address
const SOURCES = {
  people: () => "/auth/people",
  access: () => "/access",
  sessions: () => "/auth/sessions",
  invites: () => "/access/invites",
  tokens: () => "/tokens",
  mine: () => "/auth/tokens",
  audit: (at) => {
    const q = new URLSearchParams({ order: "desc", limit: "100" });
    for (const k of ["since", "kind", "outcome", "actor"]) if (at[k]) q.set(k, at[k]);
    return "/audit?" + q;
  },
  // on a person's page: what they did, and (the API can't filter by subject) every change of access
  events: (at) => "/audit?" + new URLSearchParams({ order: "desc", limit: "10", since: "30d", actor: at.person }),
  changes: () => "/audit?" + new URLSearchParams({ order: "desc", limit: "200", since: "30d", kind: "access.*" }),
};
const adminTabs = () => Object.keys(ADMIN_TABS).filter((t) => (t === "mine") === MINE && ADMIN_TABS[t].may());
function adminAddress() {
  const p = new URLSearchParams(location.hash.slice(1));
  const tabs = adminTabs();
  const pick = (key, options, other) => (options.some(([v]) => v === p.get(key)) ? p.get(key) : other);
  const text = (key) => (p.get(key) || "").trim();
  return { tab: tabs.includes(p.get("tab")) ? p.get("tab") : tabs[0] || null,
    since: pick("since", SINCE, "7d"), kind: pick("kind", ABOUT, ""), outcome: pick("outcome", OUTCOMES, ""), actor: text("actor"),
    person: text("person"), q: p.get("q") || "", in: text("in"), role: pick("role", ROLE_FILTER, ""), state: pick("state", STATE_FILTER, ""),
    exp: pick("exp", EXPIRY_FILTER, ""), by: text("by"), new: p.get("new") ? "1" : "", from: text("from") };
}
const TAB_KEYS = { people: ["person", "q", "in", "role", "state"], access: ["in", "q"], invites: ["in"], tokens: ["q", "in", "exp", "by", "new", "from"], mine: ["q", "exp", "new", "from"], audit: ["since", "kind", "outcome", "actor"] };
function adminHash(at) {
  const p = new URLSearchParams({ tab: at.tab });
  for (const k of TAB_KEYS[at.tab] || []) if (k === "since" ? at.since !== undefined && at.since !== "7d" : at[k]) p.set(k, at[k]);
  return "#" + p;
}
// app.js drops state.admin on logging out
const adminState = () => state.admin || (state.admin = { data: {}, error: {}, asked: {}, seq: {}, open: new Set(), problem: null, focus: null, shown: {} });

// ------------------------------------------------------------------ loading
async function fetchSource(name, more) {
  const a = adminState(), path = SOURCES[name](adminAddress());
  const n = a.seq[name] = (a.seq[name] || 0) + 1;
  if (a.asked[name] !== path && ["audit", "events"].includes(name)) delete a.data[name];  // someone else's, or another filter's
  a.asked[name] = path;
  let data = null, error = null;
  try {
    data = await api("GET", path + (more ? "&after=" + encodeURIComponent(more) : ""));
    if (more) data.events = [...((a.data[name] || {}).events || []), ...data.events];
  } catch (e) {
    if (e.status === 401 && !e.stale) return;  // logged out
    error = e;
  }
  if (state.admin !== a || a.seq[name] !== n) return;  // logged out, or asked again since
  if (data) a.data[name] = data;
  a.error[name] = error;
}
const redrawAdmin = () => render(new Set(["admin"]));
const loadAdmin = (names) => Promise.all(names.map((n) => fetchSource(n))).then(redrawAdmin);
// What the open tab needs and wasn't asked for yet
function askFor(at) {
  const a = adminState(), t = ADMIN_TABS[at.tab];
  const missing = (names) => names.filter((n) => a.asked[n] !== SOURCES[n](at));
  const first = missing(t.needs(at));
  if (first.length) loadAdmin(first);
  for (const n of missing(t.also ? t.also(at) : [])) loadAdmin([n]);
}

// ------------------------------------------------------------------ small parts
const exactly = (when) => (when ? new Date(when).toLocaleString("sv-SE") : "");  // 2026-12-23 14:05:09, local
function adminProblem(e, off) {
  if (e.stale) return h("div", { class: "panel", role: "alert" }, h("p", {}, "This needs a recent login, and yours is older."), h("a", { class: "btn", href: loginAgain() }, "Log in again"));
  if (e.code === "access_unreadable") return unreadable();
  return h("p", { class: "empty" }, e.status === 404 ? off : e.message);
}

// ------------------------------------------------------------------ sessions
// person: only theirs, on their own page
function sessionsView(data, person) {
  const [rows, more] = firstRows("sessions", data.filter((s) => !person || s.person_id === person), (s) => {
    const own = s.id === auth.session;
    const cell = h("td", { class: "actions" });
    const b = h("button", { class: "btn btn-small btn-secondary", type: "button", id: "end-" + s.id, title: "It stops working on its next request." }, "End session");
    const end = async () => {
      const a = adminState(), next = [b.id, ...besideRow(b), "h-sessions"];
      await act(b, "DELETE", "/auth/sessions/" + encodeURIComponent(s.id), undefined, () => "Ended a session of " + s.person);
      a.focus = next;
      // read again whatever the answer: a session can end and only its audit event fail
      await loadAdmin(["sessions", "people"].filter((n) => a.asked[n]));
    };
    b.addEventListener("click", () => confirmInline(cell, own ? "End your own session? You'll be logged out here." : "End this session of " + s.person + "?", "End session", false, false, end, "Keep it"));
    cell.append(b);
    return h("tr", {},
      person ? null : h("td", {}, personLink(s.person_id, s.person), own ? h("span", { class: "small muted" }, " this session") : null),
      h("td", { class: "small" }, CLIENT[s.kind] || s.kind, person && own ? h("span", { class: "muted" }, ", this session") : null),
      h("td", { class: "small", title: s.client_agent || null }, h("span", { class: "mono" }, s.client_addr || "")),
      h("td", { class: "small", title: exactly(s.authenticated_at) }, ago(s.authenticated_at)),
      h("td", { class: "small", title: exactly(s.last_seen_at) }, ago(s.last_seen_at)),
      h("td", { class: "small" }, exactly(s.expires_at)), cell);
  }, (s) => "end-" + s.id);
  const head = ["Client", "Address", "Logged in", "Last seen", "Ends", ""];
  return [stacked(table(person ? head : ["Person", ...head], rows, person ? "Not logged in anywhere." : "Nobody is logged in.")), more];
}

// ------------------------------------------------------------------ the audit log
function subjectOf(e) {
  const s = e.subject || {};
  if (!s.id) return "";
  if (s.kind === "station") return h("a", { class: "mono", href: "/ui/stations/" + sid(s.id), onclick: (ev) => ev.stopPropagation() }, s.id);
  if (s.kind === "equipment") return h("a", { class: "mono", href: pieceHref(s.id), onclick: (ev) => ev.stopPropagation() }, s.id);
  if (s.kind === "person" && may("sessions.manage", {})) return personLink(s.id, s.id);
  return h("span", { class: "mono any" }, s.id);
}
function auditView(data) {
  const rows = eventRows(data.events);
  const more = data.next ? h("button", { class: "btn btn-secondary", type: "button", id: "audit-more" }, "Load more") : null;
  if (more) more.addEventListener("click", () => { more.disabled = true; fetchSource("audit", data.next).then(redrawAdmin); });
  return [stacked(table(EVENT_HEAD, rows, "No events match. Try a longer time or fewer filters.")), more];
}
const EVENT_HEAD = ["When|Your local time.", "Who", "Action", "On", "Project, lab", "Outcome|ok: it was done. refused: they weren't allowed to. error: it went wrong.", ""];
function eventRows(events) {
  const a = adminState(), rows = [];
  for (const e of events) {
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
  return rows;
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
    scoped ? h("p", { class: "muted" }, "You see the events of the projects you maintain and the labs where you're lab-admin.") : null,
    h("div", { class: "filterbar", role: "search" }, choose("Time", "since", SINCE), choose("About", "kind", ABOUT), h("label", { class: "field" }, "Who (exact name or id)", who), choose("Outcome", "outcome", OUTCOMES)),
  ];
}

// ------------------------------------------------------------------ the page
function adminShell(tab, tabs, at) {
  const t = ADMIN_TABS[tab];
  return h("div", { id: "admin-shell" },
    h("div", { class: "title-row" }, h("h1", { id: "admin-title", tabindex: -1 }, MINE ? "Your tokens" : "Admin")),
    tabs.length && !MINE ? h("nav", { class: "tabs", "aria-label": "Admin" }, tabs.map((k) => h("a", { id: "tab-" + k,
      href: k === tab && !at.person && !at.new && !(k === "access" && at.in) ? adminHash(at) : adminHash({ tab: k }), "aria-current": k === tab ? "page" : null }, ADMIN_TABS[k].label))) : null,
    !LOGIN && !MINE && may("sessions.manage", {}) ? h("p", { class: "muted" }, "Login isn't set up on this coordinator, so there are no people or sessions to show. To let people log in, add auth: to config.yaml.") : null,
    t && t.filters ? t.filters(at) : null,
    h("div", { id: "admin-body" }));
}
// The focus, by id: on the first of these that's on the page and can take it
function focusOn(ids) {
  for (const id of ids) {
    const el = id && document.getElementById(id);
    if (!el || el.disabled || el.closest("[hidden]")) continue;
    if (document.activeElement !== el) el.focus({ preventScroll: true });
    el.scrollIntoView({ block: "nearest" });  // moves nothing if it's in sight
    return true;
  }
  return false;
}
// Typed, picked or ticked since it was drawn
function isDraft(el) {
  if (el.type === "checkbox") return el.checked !== el.defaultChecked;
  if (el.options) return el.selectedIndex !== Math.max(0, [...el.options].findIndex((o) => o.defaultSelected));
  return el.value !== el.defaultValue;
}
function renderAdmin(changed) {
  const tabs = adminTabs(), at = adminAddress(), tab = at.tab, t = ADMIN_TABS[tab];
  const key = JSON.stringify([tabs, tab, t && Object.entries(at).filter(([k]) => !t.keep.includes(k))]);
  const shell = document.getElementById("admin-shell");
  const rebuilt = !shell || shell.dataset.key !== key || adminState().moved;
  // the live stream's snapshots change nothing here: leave what's being read or typed alone. But
  // a view restored from this tab was drawn before /me answered, and has asked for nothing yet.
  if (!rebuilt && !changed.has("admin")) {
    if (t && auth.ready) askFor(at);
    return;
  }
  const a = adminState();
  // someone is reading what a change would do: draw what came in once they've decided
  if (!rebuilt && document.querySelector("#admin-body .confirming")) { a.held = true; return; }
  a.held = false;
  const focus = document.activeElement && document.activeElement.id;
  if (rebuilt) {
    const next = adminShell(tab, tabs, at);
    next.dataset.key = key;
    fill(view(), next);
  }
  const out = document.getElementById("admin-body");
  if (!tab) {
    fill(out, h("p", { class: "empty" }, MINE ? "Personal tokens belong to a person. Log in with your account to make one." : "Nothing here for you: this page is for admins, maintainers and lab-admins."));
    return;
  }
  if (auth.ready) askFor(at);
  const needs = t.needs(at), error = a.error[needs[0]];
  const waiting = needs.some((n) => !a.data[n] && !a.error[n]);
  const y = window.scrollY, dropped = a.dropped || new Set();  // what was just saved
  const old = [...out.querySelectorAll("[data-draft]")].filter((el) => isDraft(el) && !dropped.has(el.id)).map((el) => [el.id, el.type === "checkbox" ? el.checked : el.value]);  // typed or picked, not saved
  // a secret shown once is drawn whatever happens to the rest
  fill(out, madeView(at), error ? adminProblem(error, t.off) : waiting ? h("p", { class: "empty", role: "status" }, "Loading…") : t.view(a.data, at));
  for (const [id, value] of old) {
    const el = document.getElementById(id);
    const what = el && el.type === "checkbox" ? "checked" : "value";
    if (el && el[what] !== value) { el[what] = value; el.dispatchEvent(new Event("change", { bubbles: true })); }
  }
  const title = document.querySelector("#admin-body h2.page-name");
  document.title = (title ? title.textContent + " · " : "") + (MINE ? "Your tokens" : "Admin") + " · HIL Lab";
  if (waiting) return;
  a.dropped = null;
  if (a.moved) {  // a link was followed: the place they came from, or the top of the new page
    const land = a.land && a.land.at === location.hash ? a.land.ids : [], back = a.moved.from;
    a.moved = a.land = null;
    if (!focusOn([...land, back, focus])) { window.scrollTo(0, 0); focusOn([title && title.id, "admin-title"]); }
    return;
  }
  if (window.scrollY !== y) window.scrollTo(0, y);  // the page was shorter for a moment
  if (a.focus) { focusOn([focus && focus.startsWith("made-") ? focus : null, ...a.focus, "admin-title"]); a.focus = null; }
  else if (focus) focusOn([focus]);
}
let adminWas = null;  // the address before this one
window.addEventListener("hashchange", () => {
  const at = adminAddress(), was = adminWas;
  adminWas = at;
  const a = adminState();
  a.asked = {};  // opening a tab reads it again
  a.problem = null;
  a.moved = { from: !was || was.tab !== at.tab ? null : was.person && !at.person ? "who-" + was.person : was.new && !at.new ? (was.from ? "replace-" + was.from : "token-new") : was.tab === "access" && was.in && !at.in ? "place-" + was.in : null };
  redrawAdmin();
});

RENDER[PAGE] = renderAdmin;
SHOWS[PAGE] = (c) => c === "admin";
adminWas = adminAddress();
render(new Set(["all"]));
