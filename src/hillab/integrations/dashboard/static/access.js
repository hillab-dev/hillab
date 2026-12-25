// People and their access on the Admin page (decision 0043): the list, a person, and who has
// access to each project and lab. Loaded before admin.js, whose tabs name peopleView, personView,
// placesView and placeView. Every change goes through /access and is shown first, in its row,
// from /access/preview. Nothing here decides anything: the coordinator does, and says why not.
"use strict";

const PROJECT_ROLES = ["viewer", "developer", "maintainer"];
const ROLE_FILTER = [["", "Any"], ["admin", "admin"], ["maintainer", "maintainer"], ["developer", "developer"], ["viewer", "viewer"], ["lab-admin", "lab-admin"]];
const STATE_FILTER = [["", "Any"], ["active", "Has access"], ["waiting", "Waiting for access"], ["suspended", "Suspended"], ["out", "Can't log in"]];
const ROLE_HELP = "viewer: sees the project's runs. developer: also starts and cancels runs, and leases stations. maintainer: also approves forks' commits, sets secrets and gives people the viewer and developer roles. lab-admin: leases, drains and requalifies one lab's stations. admin: everything.";
const EVERYONE = "Everyone who can log in";
const WAITING_SHOWN = 10;  // the rest behind a button: the people below stay in reach
const PLACES_SHOWN = 8;
const ROWS_SHOWN = 50, NAMES_SHOWN = 10;

// ------------------------------------------------------------------ places and subjects
// A place a role applies in, as one string: "project:<id>", "lab:<id>", or "all" (admin)
const placeOf = (r) => (r.project ? "project:" + r.project : r.lab ? "lab:" + r.lab : "all");
const placeName = (key) => (key === "all" ? "everything" : key.slice(key.indexOf(":") + 1));
const placeKind = (key) => (key === "all" ? "all" : key.slice(0, key.indexOf(":")));
const inPlace = (key) => (placeKind(key) === "project" ? { project: placeName(key) } : placeKind(key) === "lab" ? { lab: placeName(key) } : {});
const placeHref = (key) => adminHash({ tab: "access", in: key });
function placeLink(key, attrs) {
  return h("a", { class: "mono any", ...(attrs || {}), href: placeHref(key) }, key === "all" ? "Admins" : placeName(key));
}
// A maintainer sees only their projects, and no list of people (/access says all: false)
const peopleOf = (d) => (d.people ? d.people.people : []);
const rolesToGive = (access, key) => (placeKind(key) === "project" ? PROJECT_ROLES : placeKind(key) === "lab" ? ["lab-admin"] : ["admin"]).filter((r) => access.roles.includes(r));
const isTeam = (subject) => subject.includes(":@");
const rank = (role) => ["viewer", "developer", "maintainer", "lab-admin", "admin"].indexOf(role);
const an = (role) => (role === "admin" ? "an admin" : "a " + role);
const roleIn = (role, key) => (key === "all" ? an(role) : an(role) + " of " + placeName(key));
function roleWords(r) {
  return r.role === "admin" ? "admin, everywhere" : r.role + " of " + (r.lab || r.project);
}
const FORGOTTEN = "The coordinator no longer keeps when they logged in.";
const lastLogin = (when) => h("span", { title: when ? exactly(when) : FORGOTTEN }, when ? ago(when) : "forgotten");
// Does this grant name this person themselves (not a team, not everyone)? A name pinned to
// another account's id isn't them, whatever it says.
function namesPerson(subject, p) {
  if (subject === p.id) return true;
  return subject.toLowerCase() === p.person.toLowerCase() && !(p.pinned_to_another || []).some((s) => s.toLowerCase() === subject.toLowerCase());
}
const personOf = (subject, people) => people.find((p) => namesPerson(subject, p)) || null;
// Their own grants in a place, highest first. Usually one: two when an old one names their login
function ownGrants(p, grants, key) {
  return grants.filter((g) => placeOf(g) === key && namesPerson(g.subject, p)).sort((a, b) => rank(b.role) - rank(a.role));
}
// Has access to a place (null: any), with a role (null: any). An admin has access to all of them.
function hasRole(p, key, role) {
  return p.roles.some((r) => (!role || r.role === role) && (!key || placeOf(r) === key || r.role === "admin"));
}
function stateOf(p) {
  if (p.state === "suspended") return "suspended";
  if (!p.may_log_in) return "out";
  return p.state === "waiting" ? "waiting" : "active";
}
const stateWords = (p) => STATE_FILTER.find(([k]) => k === stateOf(p))[1];
function peopleMatch(p, at) {
  if (at.state && stateOf(p) !== at.state) return false;
  if ((at.in || at.role) && !hasRole(p, at.in, at.role)) return false;
  const hay = [p.person, p.name || "", p.id].join(" ").toLowerCase();
  return at.q.toLowerCase().split(/\s+/).filter(Boolean).every((w) => hay.includes(w));
}
// What was typed or picked in "Person or team", as the subject to send: someone who has logged
// in goes by their id, which a rename doesn't change
function readSubject(text, people, provider = ((people[0] || {}).person || "github:x").split(":")[0]) {
  const t = text.trim(), low = t.toLowerCase();
  if (!t) return { error: "Write a login or a team." };
  const known = people.filter((p) => p.person.toLowerCase() === low || p.id === t || (!t.includes(":") && p.person.toLowerCase().endsWith(":" + low)));
  if (known.length === 1) return { subject: known[0].id, who: known[0].person, person: known[0] };
  if (!t.includes(":")) return { error: "Say which provider it's from, such as " + provider + ":" + t + "." };
  return { subject: t, who: t, person: null };
}

// ------------------------------------------------------------------ small parts
const personLink = (id, text) => h("a", { class: "mono any", href: adminHash({ tab: "people", person: id }) }, text);
// Under 760px a row stacks, each cell under its column's name; the roles keep it a table to a
// screen reader whatever its CSS says
function stacked(wrap) {
  const t = wrap.querySelector("table");
  if (!t) return wrap;
  const heads = [...t.tHead.rows[0].cells].map((c) => c.textContent);
  wrap.classList.add("rows");
  t.setAttribute("role", "table");
  for (const row of t.rows) {
    row.setAttribute("role", "row");
    [...row.cells].forEach((c, i) => {
      c.setAttribute("role", c.tagName === "TH" ? "columnheader" : "cell");
      if (c.tagName === "TH" && !c.textContent) c.append(h("span", { class: "unseen" }, "Actions"));  // for a screen reader
      if (c.tagName === "TD" && c.colSpan === 1 && heads[i]) c.dataset.label = heads[i];
      if (c.tagName === "TD" && !c.textContent && !c.firstElementChild) c.replaceChildren();
      else if (c.tagName === "TD") c.append(h("div", {}, [...c.childNodes]));  // one box beside its label
    });
  }
  return wrap;
}
// The first rows of a long list, and a button for the next ones. Filters look at all of them
// before this. Gives [rows, button].
function firstRows(key, all, draw, idOf) {
  const a = adminState(), n = a.shown[key] || ROWS_SHOWN;
  const more = all.length > n ? h("div", { class: "row more" }, h("button", { class: "btn btn-secondary", type: "button", id: "more-" + key,
    onclick: () => { a.shown[key] = n + ROWS_SHOWN; a.focus = [idOf(all[n])]; redrawAdmin(); } }, "Show " + Math.min(ROWS_SHOWN, all.length - n) + " more"),
  h("span", { class: "small muted" }, n + " of " + all.length + " shown")) : null;
  return [all.slice(0, n).map((x) => draw(x)), more];
}
// Where the focus goes if an action takes its row away: the same control in the next row that's
// still there, or in the one before. start: how that control's id begins, if not as the button's.
function besideRow(button, start = button.id.split("-")[0] + "-") {
  const row = button.closest("tr");
  if (!row) return [];
  const rows = [...row.parentNode.rows], i = rows.indexOf(row);
  return [...rows.slice(i + 1), ...rows.slice(0, i).reverse()].map((r) => [...r.querySelectorAll("[id]")].find((el) => el.id.startsWith(start))).filter(Boolean).map((el) => el.id);
}
const plural = (n, one, many) => n + " " + (n === 1 ? one : many || one + "s");
// Where a team is managed: its page on GitHub. Others (an OIDC provider's groups) have no
// address we know.
function teamHref(subject, access) {
  const [provider, group] = [subject.slice(0, subject.indexOf(":")), subject.slice(subject.indexOf(":@") + 2)];
  const known = ((access && access.providers) || []).find((x) => x.name === provider);
  if (known ? known.kind !== "github" : provider !== "github") return null;
  const web = ((known && known.web) || "https://github.com").replace(/\/+$/, "");
  if (!/^https?:\/\//.test(web)) return null;
  const [org, team] = group.split("/");
  return web + "/orgs/" + encodeURIComponent(org) + (team ? "/teams/" + encodeURIComponent(team) : "/people");
}
function teamLink(subject, access) {
  const href = teamHref(subject, access);
  return href ? h("a", { class: "mono any", href, rel: "noopener noreferrer", title: "Its members are managed there, not here." }, subject)
    : h("span", { class: "mono any", title: "Its members are managed at the provider, not here." }, subject);
}
const VIA = { import: "Imported from config.yaml by ", apply: "From a file applied by ", invite: "By invitation from " };
function givenBy(g) {
  const via = VIA[(g.via || "").split(":")[0]] || "Given by ";
  return [via, h("span", { class: "mono any" }, g.by || "someone"), g.at ? [", ", h("span", { title: exactly(g.at) }, ago(g.at))] : null].flat();
}
// One reason someone has a role: config, a team, everyone, or a grant of their own
//   key   the place it gives the role in
const teamRole = (id, key) => h("a", { href: placeHref(key), onclick: () => { adminState().land = { at: placeHref(key), ids: ["role-" + id, "remove-" + id] }; } },
  key === "all" ? "the team's admin role" : "the team's role in " + placeName(key));
function sourceLine(f, access, key) {
  const g = (access ? access.grants.find((x) => x.id === f.grant) : null) || f;
  if (f.path) return h("div", {}, "Set in config.yaml (", h("span", { class: "mono any" }, f.path), "). Change it there.");
  if (f.subject === "*") return h("div", {}, EVERYONE + " may view. ", givenBy(g));
  if (f.group) return h("div", {}, "In the team ", teamLink(f.subject, access), ", as of their last login. ", givenBy(g), ".", key && access ? h("div", {}, "To lower or stop it, change ", teamRole(f.grant, key), ".") : null);
  return h("div", {}, givenBy(g));
}

// ------------------------------------------------------------------ making a change
// What went wrong with the last change, shown in the row it was made in
function problemNote(key) {
  const p = adminState().problem;
  return p && p.key === key ? h("p", { class: "problem", role: "alert" }, p.what()) : null;
}
function problemWords(e) {
  if (!e.status) return () => "The coordinator didn't answer, so this may or may not have been done. Reload the page and check before you try again.";
  if (e.stale) return () => h("span", {}, "This needs a recent login, and yours is older. ", h("a", { href: loginAgain() }, "Log in again"));
  if (e.code === "last_admin") return () => "Nobody would be left to manage access. Make someone else an admin first.";
  if (e.code === "config_admin") return () => "They're an admin in config.yaml, so this can't be done here. Take them out of auth.admins there first.";
  if (e.code === "audit_unavailable") return () => "Nothing changed. The coordinator can't write to its audit log now, and it doesn't make this change without recording it.";
  if (e.code === "access_unreadable") return () => "Nothing changed. The coordinator can't read or write one of its files, auth/access.json or tokens.json. Its log says why.";
  if (e.code === "unstable_login") return () => (may("access.manage", {}) ? "People can change their login at that provider, so a login there can't be given a role. Ask them to log in once, then pick them here."
    : "People can change their login at that provider, so a login there can't be given a role. Invite them instead: the role then goes to the account that accepts.");
  return () => e.message.charAt(0).toUpperCase() + e.message.slice(1) + (/[.!?]$/.test(e.message) ? "" : ".");
}
const unreadable = () => h("div", { class: "panel", role: "alert" }, h("p", {}, h("b", {}, "Nobody's access can be shown or changed now")),
  h("p", {}, "The coordinator can't read or write one of its files, auth/access.json or tokens.json. Its log says why. Reload this page once that's fixed."));
async function busy(button, run) {
  const label = button.textContent;
  button.setAttribute("aria-busy", "true");
  button.textContent = label + "…";
  try { return await run(); } finally { button.removeAttribute("aria-busy"); button.textContent = label; }
}
const isBusy = (button) => button.getAttribute("aria-busy") === "true";
// One change. "not_recorded" means it was done and only its audit event failed.
async function change(method, path, body) {
  try { return { res: await api(method, path, body) }; }
  catch (e) {
    // /tokens has one code for both: refused when making one, done when revoking
    if (e.code === "tokens_unreadable") return { res: e.answer, unread: true };
    if (e.code === "not_recorded" || (e.code === "audit_unavailable" && method === "DELETE")) return { res: e.answer, unrecorded: true };
    throw e;
  }
}
const UNRECORDED = ". But the audit log couldn't record it: the coordinator's log says why";
// Make one change, say how it went, and read everything again whatever the answer.
//   call      [method, path, body]
//   focus     what to focus once it's done (ids, or a function of the answer), before the button
//   beside    see besideRow: then the next row's control
//   heading   and if no row is left, the section's heading
async function save({ button, key, call, done, focus, beside, heading }) {
  const a = adminState(), next = [button.id, ...besideRow(button, beside), ...(heading || [])];
  const drafts = [...(button.closest("tr, form") || button.closest(".control") || button).querySelectorAll("[data-draft]")].map((el) => el.id);
  let first = [];
  let error = null;
  await busy(button, async () => {
    try {
      const { res, unrecorded, unread } = await change(...call);
      first = typeof focus === "function" ? focus(res) : focus || [];
      toast(done(res) + (unrecorded ? UNRECORDED : "")
        + (unread ? ". But the coordinator couldn't read its tokens, so any they made may still work: its log says why" : ""), unrecorded || unread);
    } catch (e) { error = e; }
  });
  if (error && error.status === 401 && !error.stale) return;  // logged out
  if (error && error.status === 404 && call[0] === "DELETE") {
    toast("That had already changed. The page now shows how it is.", true);
  } else if (error) a.problem = { key, what: problemWords(error) };
  a.focus = [...first, ...next];
  if (!error) a.dropped = new Set(drafts);  // refused: what they typed or picked stays
  await loadAdmin(Object.keys(a.asked).filter((n) => n !== "audit"));
  if (a.problem && a.problem.key === key && !document.querySelector(".problem")) toast(a.problem.what(), true);  // its row is gone
}
// What the coordinator says a change would do, asked before its confirmation is shown. null: it
// refused, and the page says so, or the button has gone.
async function askFirst({ button, key, heading, call }) {
  const a = adminState(), next = [button.id, ...besideRow(button), ...(heading || [])];
  a.problem = null;
  document.querySelector(".problem")?.remove();
  try {
    const would = await busy(button, call);
    if (!document.contains(button)) return null;
    button.focus();
    return would;
  } catch (e) {
    if (e.status === 401 && !e.stale) return null;  // logged out
    a.focus = next;
    if (e.status === 404) {
      toast("That had already changed. The page now shows how it is.", true);
      await loadAdmin(Object.keys(a.asked).filter((n) => n !== "audit"));
    } else {
      a.problem = { key, what: problemWords(e) };
      redrawAdmin();
    }
    return null;
  }
}
const list = (label, items) => (items && items.length ? [h("p", { class: "label" }, label), h("ul", {}, items.map((x) => h("li", {}, x)))] : null);
// A list whose rest opens in place
function longList(label, items) {
  if (items.length <= NAMES_SHOWN + 1) return list(label, items);
  const [name, ul] = list(label, items.slice(0, NAMES_SHOWN));
  const last = h("li", {}, h("button", { type: "button", class: "linkish", onclick: () => {
    const rest = items.slice(NAMES_SHOWN).map((x) => h("li", { tabindex: -1 }, x));
    last.replaceWith(...rest);
    rest[0].focus();
  } }, "and " + (items.length - NAMES_SHOWN) + " more"));
  ul.append(last);
  return [name, ul];
}
// Show what giving a role would do, then give it.
//   subject, who   as sent, and as people read it
//   seen           the grants of theirs this page shows there, to notice newer ones
//   from           what gives them a role there now, to link to when one of their own does nothing
// It replaces every grant that names them there, by login or by id: the coordinator sees to that.
async function giveRole({ cell, button, key, subject, who, role, place, seen, from, focus, beside, heading, reset }) {
  if (isBusy(button)) return;
  const a = adminState();
  const body = { subject, role, ...inPlace(place) };
  a.problem = null;
  document.querySelector(".problem")?.remove();
  let pre = null;
  try { pre = await busy(button, () => api("POST", "/access/preview", body)); }
  catch (e) {
    if (e.status === 401 && !e.stale) return;
    a.problem = { key, what: problemWords(e) };
    a.focus = [button.id];
    redrawAdmin();
    return;
  }
  if (!document.contains(button)) return;  // they've moved on
  const olds = pre.replaces_all || (pre.replaces ? [pre.replaces] : []);
  const old = olds[0], all = place === "all", star = subject === "*";
  const ids = (grants) => grants.map((g) => g.id).sort().join();
  const changed = ids(olds) !== ids(seen);
  const same = !(pre.gains || []).length && !(pre.loses || []).length;
  const two = olds.length > 1;  // one by their login, one by their id: every one goes
  const kept = pre.still && pre.still.length, quiet = same && !!kept;  // a team's role stays: theirs would do nothing
  const teams = (from || []).filter((f) => f.group);
  const what = h("div", { class: "change-what" },
    h("p", {}, h("b", {}, star ? "Let everyone who can log in view " + placeName(place) + "?" : ["Make ", h("span", { class: "mono any" }, who), " " + roleIn(role, place) + "?"])),
    changed ? h("p", {}, h("b", {}, "This changed after you opened the page. "), !old ? "They have no role of their own here now." : two ? null : ["Now: " + old.role + ". ", givenBy(old), "."])
      : old && !two ? h("p", {}, "Now: " + old.role + ". ", givenBy(old), ".") : null,
    pre.suspended ? h("p", {}, h("b", {}, "They're suspended"), ", so none of this applies until they're restored.") : null,
    two ? list("This replaces", olds.map((g) => [g.role + ". ", givenBy(g)])) : null,
    list("They could then", pre.gains), list("They could no longer", pre.loses),
    kept ? [list("What this doesn't change", pre.still), teams.length ? teams.map((f) => h("p", {}, "To lower that, change ", teamRole(f.grant, place), ", or take them out of ", teamLink(f.subject, a.data.access), "."))
      : h("p", {}, "To lower that, change it where it comes from.")] : null,
    same ? h("p", {}, isTeam(subject) ? "Nobody's access changes today." : "Nothing changes for them today.") : null,
    all ? h("p", {}, "An admin can give and take away anyone's roles, yours included.") : null);
  button.focus();
  confirmInline(cell, what, star ? "Let everyone view" : "Make " + role, false, false,
    () => save({ button, key, focus, beside, heading, call: ["POST", "/access/grants", body],
      done: () => (star ? EVERYONE + " may now view " + placeName(place) : who + " is now " + roleIn(role, place)) }),
    "Keep as it is", { word: all ? "admin" : null, quiet, cancelled: () => { if (reset) reset(); if (a.held) redrawAdmin(); } });
}
// Take a role away: grants are all of theirs in the place, taken in one change
async function takeRole({ cell, button, key, grants, who, me, place, left, focus, heading }) {
  if (isBusy(button)) return;
  const a = adminState(), star = grants[0].subject === "*";
  a.problem = null;
  document.querySelector(".problem")?.remove();
  const [path, ...also] = grants.map((g) => encodeURIComponent(g.id));
  const url = "/access/grants/" + path + "?" + also.map((id) => "also=" + id + "&").join(""), team = isTeam(grants[0].subject);
  let tokens = [], people = null;
  // an admin can make tokens: which of theirs would keep working? And whose role is a team's?
  if (place === "all" || team) {
    const would = await askFirst({ button, key, heading, call: () => api("DELETE", url + "dry_run=true") });
    if (!would) return;
    tokens = would.tokens || [];
    people = team ? would.people : null;
  }
  const invited = grants.some((g) => (g.via || "").startsWith("invite:"));
  const what = h("div", { class: "change-what" },
    h("p", {}, h("b", {}, star ? "Stop letting everyone view " + placeName(place) + "?" : ["Take " + grants[0].role + (place === "all" ? "" : " of " + placeName(place)) + " away from ", h("span", { class: "mono any" }, who), "?"])),
    people ? wouldLose(people, place) : left ? h("p", {}, left) : null,
    invited ? h("p", {}, "An invitation gave them this role. If it also let them past the allow-list, that ends with their last role.") : null,
    tokens.length ? [tokenNames("Tokens " + (me ? "you" : "they") + " made that keep working", tokens), h("p", {}, "To stop those, revoke them under ", h("a", { href: adminHash({ tab: "tokens" }) }, "Tokens"), ".")] : null);
  confirmInline(cell, what, star ? "Stop" : "Take away", false, false,
    () => save({ button, key, focus, heading, call: ["DELETE", url.replace(/[?&]$/, "")],
      done: (r) => (star ? "Only people with a role may view " + placeName(place) + " now" : [who + " is no longer " + roleIn(grants[0].role, place), ...((r && r.still) || []).map((x) => x.replace(/\.$/, ""))].join(". ")) }),
    "Keep as it is", { cancelled: () => { if (a.held) redrawAdmin(); } });
}
// The people seen here who have a team's role, once it's gone. Someone suspended or shut out has
// no access to lose.
function wouldLose(people, place) {
  const seen = peopleOf(adminState().data);
  const now = people.filter((x) => { const p = seen.find((y) => y.id === x.id); return !p || stateOf(p) === "active"; });
  const name = (x) => h("span", { class: "mono any" }, x.person);
  const out = now.filter((x) => !x.now), lower = now.filter((x) => x.now);
  return [longList(place === "all" ? "They'd no longer be admins" : "They'd lose access to " + placeName(place), out.map(name)),
    longList("They'd have a lower role", lower.map((x) => [name(x), ", " + x.now])),
    h("p", {}, now.length ? "That's as of their last login. Anyone who joined the team since isn't listed, and anyone who left it may be."
      : "Nobody seen here so far would lose access. Anyone who joined the team since their last login isn't counted.")];
}
// What someone is left with once their own role in a place is gone
function whatsLeft(p, mine, place, access) {
  const ids = mine.map((g) => g.id), me = p.id === (auth.person || {}).id;
  const role = p.roles.find((r) => placeOf(r) === place);
  const rest = role ? role.from.filter((f) => !ids.includes(f.grant)) : [];
  const you = me ? "This is you. " : "", stay = you + (me ? "You stay " : "They stay ");
  const other = ownGrants(p, access.grants, place).find((g) => !ids.includes(g.id));  // one by their login, one by their id
  if (other && !(role && rank(role.role) > rank(other.role) && rest.length)) return stay + other.role + ": " + (me ? "you have another role of your own" : "they have another role of their own") + " here. Take both away to end it.";
  if (rest.some((f) => f.path)) return stay + role.role + ": config.yaml says so too.";
  if (rest.length) return stay + role.role + " through " + rest.map((f) => (f.subject === "*" ? "“everyone who can log in”" : f.subject)).join(", ") + ".";
  if (p.roles.length <= 1 && role) return you + (me ? "It's the only role that gives you access, unless a team of yours has a lower one. With none, you can log in and see nothing." : "It's the only role that gives them access, unless a team of theirs has a lower one. With none, they can log in and see nothing.");
  return you + "A lower role through a team stays, if " + (me ? "you" : "they") + " have one.";
}

// A select for a role in one place, and the button that appears once it says something new
function roleControl({ id, access, label, place, value, none, apply, take }) {
  const cell = h("div", { class: "control" });
  const roles = rolesToGive(access, place);
  const select = h("select", { class: "input input-small", id: "role-" + id, "aria-label": label, "data-draft": "" },
    none ? h("option", { value: "" }, none) : null, roles.map((r) => h("option", { value: r, selected: r === value }, r)));
  const button = h("button", { class: "btn btn-small", type: "button", id: "change-" + id, hidden: true }, "Change");
  const sync = () => { button.hidden = select.value === (value || ""); };
  const reset = () => { select.value = value || ""; sync(); select.focus(); };
  select.addEventListener("change", sync);
  button.addEventListener("click", () => (select.value ? apply : take)({ cell, button, role: select.value, reset }));
  cell.append(select, button);
  return cell;
}
// Pick a place and a role in it, for someone with none
function newRoleControl(p, access) {
  const cell = h("div", { class: "control" }), id = p.id;
  if (!access.projects.length && !access.labs.length) return h("span", { class: "muted small" }, "config.yaml has no projects or labs yet.");
  const place = h("select", { class: "input input-small", id: "newplace-" + id, "aria-label": "Project or lab for " + p.person, "data-draft": "" }, h("option", { value: "" }, "Choose…"), placeOptions(access, ""));
  const wrong = h("p", { class: "err", role: "alert", id: "give-error-" + id, hidden: true });
  const role = h("select", { class: "input input-small", id: "newrole-" + id, "aria-label": "Role for " + p.person, "data-draft": "" });
  const button = h("button", { class: "btn btn-small", type: "button", id: "give-" + id }, "Give role");
  const roles = () => role.replaceChildren(...(placeKind(place.value) === "lab" ? ["lab-admin"] : PROJECT_ROLES).map((r) => h("option", { value: r }, r)));
  roles();
  place.addEventListener("change", () => { roles(); wrong.hidden = true; place.removeAttribute("aria-invalid"); place.removeAttribute("aria-describedby"); });
  button.addEventListener("click", () => {
    if (!place.value) {
      fill(wrong, glyph("failed"), "Choose a project or lab first.");
      wrong.hidden = false;
      place.setAttribute("aria-invalid", "true");
      place.setAttribute("aria-describedby", wrong.id);
      place.focus();
      return;
    }
    giveRole({ cell, button, key: "new " + id, subject: id, who: p.person, role: role.value, place: place.value, seen: [], beside: "newplace-", heading: ["h-waiting", "h-people"] });
  });
  cell.append(place, role, button);
  return h("div", {}, cell, wrong);
}
function placeOptions(access, chosen) {
  const option = (key) => h("option", { value: key, selected: key === chosen }, placeName(key));
  return [access.projects.length ? h("optgroup", { label: "Projects" }, access.projects.map((x) => option("project:" + x.id))) : null,
    access.labs.length ? h("optgroup", { label: "Labs" }, access.labs.map((x) => option("lab:" + x.id))) : null];
}

// ------------------------------------------------------------------ people
function peopleFilters(at) {
  // a filter over what's loaded: the address follows it, without a new entry in the history
  const set = (key, value) => { history.replaceState(null, "", adminHash({ ...adminAddress(), [key]: value })); redrawAdmin(); };
  const q = h("input", { class: "input", id: "people-q", type: "search", value: at.q, placeholder: "Name or login", autocomplete: "off", spellcheck: "false" });
  q.addEventListener("input", () => set("q", q.value));
  const choose = (label, key, options) => h("label", { class: "field" }, label,
    h("select", { class: "input", id: "people-" + key, onchange: (e) => set(key, e.target.value) }, options));
  const plain = (options, chosen) => options.map(([v, text]) => h("option", { value: v, selected: v === chosen }, text));
  return h("div", { class: "filterbar", role: "search", "aria-label": "Find people" },
    h("label", { class: "field q" }, "Search", q),
    choose("Project or lab", "in", h("option", { value: "" }, "Any")),
    choose("Role", "role", plain(ROLE_FILTER, at.role)), choose("State", "state", plain(STATE_FILTER, at.state)),
    h("p", { id: "people-shown", class: "shown small", role: "status" }),
    may("access.manage", {}) ? inviteLink("", "Invite someone", { class: "btn btn-secondary aside", id: "people-invite" }) : null);
}
function drawPeopleFilters(d, at, shown) {
  const select = document.getElementById("people-in"), note = document.getElementById("people-shown");
  if (select && d.access) fill(select, h("option", { value: "" }, "Any"), placeOptions(d.access, at.in),
    at.in && ![...d.access.projects.map((x) => "project:" + x.id), ...d.access.labs.map((x) => "lab:" + x.id)].includes(at.in) ? h("option", { value: at.in, selected: true }, placeName(at.in)) : null);
  if (!note) return;
  const on = at.q.trim() || at.in || at.role || at.state;
  const text = shown + " of " + plural(d.people.people.length, "person", "people");
  if (!on) fill(note);
  else if (note.firstChild?.textContent !== text) fill(note, h("span", {}, text), h("button", { type: "button", class: "linkish", id: "people-all", onclick: () => { location.hash = adminHash({ tab: "people" }); } }, "Show all"));
}
function rolesCell(p) {
  if (!p.roles.length) return h("span", { class: "muted" }, "No role");
  const first = [...p.roles].sort((a, b) => rank(b.role) - rank(a.role)).slice(0, 3);
  return h("ul", { class: "plain" }, first.map((r) => h("li", {}, roleWords(r))),
    p.roles.length > 3 ? h("li", { class: "muted small" }, "and " + (p.roles.length - 3) + " more") : null);
}
const whoCell = (p) => h("td", {}, h("a", { class: "mono any", id: "who-" + p.id, href: adminHash({ tab: "people", person: p.id }) }, p.person), p.name ? h("div", { class: "small muted any" }, p.name) : null);
function peopleView(d, at) {
  const a = adminState(), everyone = d.people.people;
  const shown = everyone.filter((p) => peopleMatch(p, at));
  drawPeopleFilters(d, at, shown.length);
  if (!everyone.length) {
    return [h("p", { class: "empty" }, "Nobody has logged in yet. When someone does and has no role, they wait here for you to give them one. To bring in someone the allow-list wouldn't let in, invite them."), notSeenView(d, at)];
  }
  const waiting = shown.filter((p) => stateOf(p) === "waiting"), rest = shown.filter((p) => stateOf(p) !== "waiting");
  const few = a.shown.waiting ? waiting : waiting.slice(0, WAITING_SHOWN);
  const [rows, more] = firstRows("people", rest, (p) => h("tr", {}, whoCell(p),
    h("td", {}, stateOf(p) === "active" ? stateWords(p) : h("b", {}, stateWords(p))), h("td", {}, rolesCell(p)),
    h("td", { class: "small" }, lastLogin(p.last_login_at)), h("td", { class: "num" }, p.sessions)), (p) => "who-" + p.id);
  return [
    accessNote(d),
    waiting.length ? h("section", { class: "zone waiting", "aria-labelledby": "h-waiting" },
      h("h2", { id: "h-waiting", tabindex: -1 }, "Waiting for access", h("small", {}, plural(waiting.length, "person", "people"))),
      h("p", {}, "They can log in, and see nothing until they have a role."),
      stacked(table(["Person", "Last login", d.access ? "Role to give" : ""], few.map((p) => h("tr", {}, whoCell(p),
        h("td", { class: "small" }, lastLogin(p.last_login_at)),
        h("td", {}, d.access ? newRoleControl(p, d.access) : null, problemNote("new " + p.id)))), "")),
      waiting.length > few.length ? h("button", { class: "btn btn-secondary", type: "button", id: "waiting-all",
        onclick: () => { a.shown.waiting = true; a.focus = ["who-" + waiting[WAITING_SHOWN].id]; redrawAdmin(); } }, "Show all " + waiting.length) : null) : null,
    waiting.length && rest.length ? h("h2", { id: "h-people", tabindex: -1 }, "Everyone else") : null,
    rest.length || !waiting.length ? stacked(table(["Person", "State", "Roles|" + ROLE_HELP, "Last login", "#Live sessions"], rows, "Nobody matches. Try fewer filters.")) : null, more,
    notSeenView(d, at),
  ];
}
// People can be listed when who gave what can't be read: say why nothing can be changed
function accessNote(d) {
  const e = adminState().error.access;
  return d.access || !e ? null : e.code === "access_unreadable" ? unreadable() : h("p", {}, h("b", {}, "Nothing can be changed here now: "), e.stale ? "that needs a recent login. " : e.message, e.stale ? h("a", { href: loginAgain() }, "Log in again") : null);
}
// Roles that nobody who has logged in matches: they haven't come yet, or the name is misspelled
function notSeen(d) {
  const grants = d.access ? d.access.grants : [], out = new Map();
  for (const u of d.people.unmatched || []) {
    if (personOf(u.subject, d.people.people)) continue;  // suspended, and their login forgotten: they're in the list
    out.set(u.subject, { subject: u.subject, path: u.path || (out.get(u.subject) || {}).path || null, grants: [] });
  }
  for (const g of grants) {
    const known = g.subject === "*" || isTeam(g.subject) || d.people.people.some((p) => namesPerson(g.subject, p));
    if (!known && !out.has(g.subject)) out.set(g.subject, { subject: g.subject, path: null, grants: [] });
    if (out.has(g.subject)) out.get(g.subject).grants.push(g);
  }
  return [...out.values()];
}
// at: the list's filters, which hold here too (they have no state yet, so any state hides them)
function notSeenView(d, at) {
  const rows = [], words = at.q.toLowerCase().split(/\s+/).filter(Boolean);
  if (at.state) return null;
  const all = notSeen(d).filter((u) => words.every((w) => u.subject.toLowerCase().includes(w)));
  for (const u of all) {
    if (at.in || at.role) u.grants = u.grants.filter((g) => (!at.in || placeOf(g) === at.in) && (!at.role || g.role === at.role));
    if ((at.in || at.role) && !u.grants.length) continue;
    const who = u.grants.find((g) => g.label)?.label || u.subject;
    const name = h("td", {}, isTeam(u.subject) ? teamLink(u.subject, d.access) : h("span", { class: "mono any" }, who));
    if (!u.grants.length) rows.push(h("tr", {}, name, h("td", {}, u.path ? "admin, everywhere" : ""), h("td", { class: "small" }, u.path ? ["Set in config.yaml (", h("span", { class: "mono any" }, u.path), ")"] : ""), h("td", {})));
    for (const g of u.grants) rows.push(h("tr", {}, name.cloneNode(true), h("td", {}, roleWords(g)), h("td", { class: "small" }, givenBy(g)), removeCell(g, d, who, ["h-unseen"])));
  }
  if (!rows.length) return null;
  return [h("h2", { id: "h-unseen", tabindex: -1 }, "Given a role, but not seen yet"),
    h("p", { class: "muted" }, "Nobody who has logged in matches these. Either they haven't logged in yet, or the name is misspelled."),
    stacked(table(["Person or team", "Role", "Where it comes from", ""], rows, ""))];
}
function removeCell(g, d, who, heading) {
  const cell = h("td", { class: "actions" }), place = placeOf(g), p = personOf(g.subject, peopleOf(d));
  const b = h("button", { class: "btn btn-small btn-secondary", type: "button", id: "remove-" + g.id, "aria-label": "Take away the role of " + who + ", " + roleWords(g) }, "Take away");
  const left = p ? whatsLeft(p, [g], place, d.access) : isTeam(g.subject) ? "Its members keep any other roles they have." : d.people ? null : "They keep any role a team gives them.";
  b.addEventListener("click", () => takeRole({ cell: slot, button: b, key: g.id, grants: [g], who, place, left, heading }));
  const slot = h("div", { class: "control" }, b);
  cell.append(slot);
  const note = problemNote(g.id);
  if (note) cell.append(note);
  return cell;
}

// ------------------------------------------------------------------ one person
// Where a page sits: its list, then the page itself
function crumbTo(tab, text, here) {
  return h("nav", { class: "crumb any", "aria-label": "Breadcrumb" }, h("a", { href: adminHash({ tab }) }, text), " / ", h("span", { "aria-current": "page" }, here));
}
function personView(d, at) {
  const p = d.people.people.find((x) => x.id === at.person);
  if (!p) return [crumbTo("people", "People", at.person), h("h2", { class: "page-name any", id: "page-name", tabindex: -1 }, "No such person"),
    h("p", { class: "empty" }, "Nobody with the id ", h("span", { class: "mono any" }, at.person), " has logged in here, or it was so long ago that they were forgotten.")];
  const me = p.id === (auth.person || {}).id, login = p.person.slice(p.person.indexOf(":") + 1);
  const suspend = suspendControl(p, me, d);
  return [crumbTo("people", "People", p.person),
    h("div", { class: "title-row" }, h("h2", { class: "page-name any", id: "page-name", tabindex: -1 }, p.name || login), me ? h("span", {}, "This is you") : null, suspend.control),
    problemNote("person"),
    h("div", { class: "plate person", role: "group", "aria-label": "Login, id and state" }, h("span", {}, p.person), h("span", {}, p.id.slice(p.id.indexOf(":") + 1)), h("span", {}, h("b", {}, stateWords(p)))),
    suspend.box,
    p.suspension ? h("div", { class: "panel" }, h("p", {}, h("b", {}, "Suspended"), " by ", h("span", { class: "mono any" }, p.suspension.by), ", ", h("span", { title: exactly(p.suspension.at) }, ago(p.suspension.at)), p.suspension.reason ? ": " + p.suspension.reason : ""),
      h("p", {}, "They can't log in. The roles below count again when you restore them. ", tokensStay(p, d))) : null,
    !p.may_log_in && p.last_login_at ? h("p", {}, h("b", {}, "Can't log in"), ": the allow-list in config.yaml doesn't let them in, so the roles below give them nothing.") : null,
    (p.pinned_to_another || []).length ? h("p", {}, h("span", { class: "mono any" }, p.pinned_to_another.join(", ")), " gives them no role: that name was first seen here with another id.") : null,
    p.groups_missing ? h("p", { class: "small muted", id: "groups-missing" }, p.groups_missing) : null,
    h("div", { class: "facts" }, h("div", {}, h("b", {}, "Last login"), lastLogin(p.last_login_at)),
      h("div", {}, h("b", {}, "First login"), lastLogin(p.first_login_at))),
    h("h3", { id: "h-roles", tabindex: -1 }, "Roles"),
    accessNote(d), rolesTable(p, d), adminPart(p, d),
    ...tokensPart(p, d),
    h("h3", { id: "h-sessions", tabindex: -1 }, "Sessions"), sectionOf(d, "sessions", (s) => sessionsView(s, p.id)),
    h("h3", {}, "Recent events"),
    h("p", { class: "muted" }, "What they did, and changes to their access, in the last 30 days. ", h("a", { href: adminHash({ tab: "audit", since: "30d", actor: p.id }) }, "Everything they did")),
    sectionOf(d, "events", (own) => stacked(table(EVENT_HEAD, eventRows(personEvents(p, own.events, d.changes ? d.changes.events : [])), "Nothing in the last 30 days."))),
  ];
}
function sectionOf(d, name, draw) {
  const e = adminState().error[name];
  if (e) return adminProblem(e, ADMIN_TABS[name === "events" ? "audit" : name].off);
  return d[name] ? draw(d[name]) : h("p", { class: "empty" }, "Loading…");
}
// Theirs, and the changes of access that are about them, newest first
function personEvents(p, own, changes) {
  const names = [p.id.toLowerCase(), p.person.toLowerCase()];
  const about = changes.filter((e) => [(e.subject || {}).id, (e.details || {}).subject, (e.details || {}).person].some((x) => typeof x === "string" && names.includes(x.toLowerCase())));
  const all = new Map([...own, ...about].map((e) => [e.id, e]));
  return [...all.values()].sort((a, b) => (a.at < b.at ? 1 : -1)).slice(0, 10);
}
// The tokens someone made, those made with one of theirs too. Their personal ones have an owner.
function tokensOf(p, d) {
  const mine = (d.tokens || []).filter((t) => t.created_by && t.created_by.id === p.id);
  return [...new Set([...mine, ...mine.flatMap((t) => madeBy(t, d.tokens))])].sort(tokenOrder);
}
const stillWork = (p, d) => tokensOf(p, d).filter((t) => !t.expired && !t.owner);
function tokensStay(p, d) {
  if (!d.tokens) return "The tokens they made keep working, except their personal ones.";
  const n = stillWork(p, d).length;
  return n ? [h("b", {}, plural(n, "token") + " they made still " + (n === 1 ? "works" : "work")), ". Revoke any that should stop, under ", h("button", { type: "button", class: "linkish", onclick: () => { const t = document.getElementById("h-tokens"); t.focus(); t.scrollIntoView(); } }, "Tokens"), " on this page."]
    : "No token they made works now.";
}
function tokensPart(p, d) {
  if (!may("tokens.manage", {})) return [];
  const all = tokensOf(p, d);
  return [h("h3", { id: "h-tokens", tabindex: -1 }, "Tokens"),
    h("p", { class: "muted" }, "Those they made, and any made with one of those. A personal token does what they may do, and stops while they're suspended. The others keep working until they expire or someone revokes them."),
    sectionOf(d, "tokens", () => tokenTable("person", all, { all: d.tokens, short: true }, "No tokens now."))];
}
const isPast = (t) => !!t.expires_at && Date.parse(t.expires_at) <= Date.now();
const tokenNames = (label, tokens) => (tokens.length ? longList(label, tokens.map((t) => [h("span", { class: "mono any" }, t.name), isPast(t) ? ", expired" : t.last_used_at ? ", last used " + ago(t.last_used_at) : ", never used"])) : null);
// A decision about a whole person, in a panel of its own under their plate. The button that opened
// it stays where it was. left, right: its two sides (right: null for one)
function decide({ box, button, title, left, right, yes, no, run }) {
  const close = () => { box.replaceChildren(); button.setAttribute("aria-expanded", "false"); button.focus(); };
  const keep = () => { close(); if (adminState().held) redrawAdmin(); };
  button.setAttribute("aria-expanded", "true");
  box.replaceChildren(h("section", { class: "change wide confirming", "aria-labelledby": "decide-title",
    onkeydown: (e) => { if (e.key === "Escape") { e.stopPropagation(); hideTip(); keep(); } } },
  h("h3", { id: "decide-title", tabindex: -1 }, title),
  h("div", { class: "sides" }, h("div", {}, left), right ? h("div", {}, right) : null),
  h("div", { class: "row" }, h("button", { class: "btn", type: "button", id: "decide-yes", onclick: () => { close(); run(); } }, yes),
    h("button", { class: "btn btn-secondary", type: "button", id: "decide-no", onclick: keep }, no))));
  document.getElementById("decide-title").focus();
}
// {control, box}: what goes in the title row, and where its panel opens
function suspendControl(p, me, d) {
  if (p.config_admin) return { control: h("p", { class: "small muted aside" }, "An admin in config.yaml can't be suspended here."), box: null };
  const box = h("div", { id: "suspend-box" }), path = "/access/people/" + encodeURIComponent(sid(p.id));
  const out = !!p.suspension, heading = ["page-name"], forgotten = !p.last_login_at;
  const roles = p.roles.length || (d.access && d.access.grants.some((g) => namesPerson(g.subject, p)));
  const b = h("button", { class: "btn aside" + (out ? "" : " btn-secondary"), type: "button", id: "suspend", "aria-expanded": "false", "aria-controls": "suspend-box" }, out ? "Restore" : "Suspend");
  const whom = h("span", { class: "mono any" }, p.person);
  const restore = () => decide({ box, button: b, title: ["Restore ", whom, "?"], yes: "Restore", no: "Keep suspended",
    left: h("p", {}, roles ? "They can log in again, with the roles below." : "They can log in again. They have no role, so they'd see nothing yet."),
    run: () => save({ button: b, key: "person", heading, call: ["POST", path + "/restore", {}], done: () => {
      if (forgotten) location.hash = adminHash({ tab: "people" });  // only the suspension kept them in the list
      return p.person + " is restored";
    } }) });
  const suspend = async () => {
    const would = await askFirst({ button: b, key: "person", heading, call: () => api("POST", path + "/suspend", { dry_run: true }) });
    if (!would) return;
    const { tokens, paused_tokens: paused, expired_tokens: expired } = would, every = tokens.length + paused.length + expired.length;
    const why = h("input", { class: "input", id: "suspend-why", maxlength: 500, autocomplete: "off", "aria-describedby": "suspend-why-hint" });
    const all = tick("suspend-tokens", "1", h("b", {}, "Also revoke " + (every === 1 ? "this token" : "all " + every + " tokens")),
      h("span", { class: "small muted" }, [expired.length ? expired.length + " of them " + (expired.length === 1 ? "has" : "have") + " expired already. " : "",
        paused.length ? "Otherwise the personal " + (paused.length === 1 ? "one works" : "ones work") + " again once " + (me ? "you're" : "they're") + " restored. " : "", "This can't be undone."].join("")));
    decide({ box, button: b, yes: "Suspend", no: "Don't suspend",
      title: me ? "Suspend yourself?" : ["Suspend ", whom, "?"],
      left: [h("p", {}, me ? "You'd be logged out everywhere at once, and only another admin could restore you. Your roles are kept."
        : "They're logged out everywhere at once and can't log in until someone restores them. Their roles are kept."),
      h("label", { class: "field" }, "Reason (optional)", why), h("p", { class: "small muted", id: "suspend-why-hint" }, "Admins see it here and in the audit log.")],
      right: tokens.length || paused.length ? [tokenNames(me ? "Tokens you made that keep working" : "Tokens they made that keep working", tokens),
        tokenNames(me ? "Your personal tokens, which stop until you're restored" : "Their personal tokens, which stop until they're restored", paused), all.row] : null,
      run: () => {
        const reason = why.value.trim();
        save({ button: b, key: "person", heading, call: ["POST", path + "/suspend", { ...(reason ? { reason } : {}), ...(all.box.checked ? { revoke_tokens: true } : {}) }],
          done: (r) => {
            const gone = (r && r.tokens_revoked) || [], old = gone.filter(isPast).length;
            return [p.person + " is suspended", r && r.sessions_ended ? plural(r.sessions_ended, "session") + " ended" : null,
              gone.length ? plural(gone.length, "token") + " revoked" + (old ? ", " + old + " of them expired already" : "") : null].filter(Boolean).join(". ");
          } });
      } });
  };
  b.addEventListener("click", () => {
    if (isBusy(b)) return;
    if (box.firstChild) { document.getElementById("decide-no").click(); return; }
    adminState().problem = null;
    document.querySelector(".problem")?.remove();
    if (out) restore(); else suspend();
  });
  return { control: b, box };
}
function rolesTable(p, d) {
  const a = adminState(), access = d.access;
  const admin = p.roles.some((r) => r.role === "admin");
  const known = access ? [...access.projects.map((x) => "project:" + x.id), ...access.labs.map((x) => "lab:" + x.id)] : [];
  const theirs = [...p.roles.map(placeOf), ...(access ? access.grants.filter((g) => namesPerson(g.subject, p)).map(placeOf) : [])].filter((k) => k !== "all");
  const has = [...new Set(theirs)], none = known.filter((k) => !has.includes(k));
  const order = (key) => (known.includes(key) ? known.indexOf(key) : known.length);  // one that's gone comes last
  const fold = none.length > PLACES_SHOWN && !a.shown.places;
  const rows = [...has.sort((x, y) => order(x) - order(y)), ...(fold ? none.slice(0, has.length ? 0 : PLACES_SHOWN) : none)].map((key) => {
    const role = p.roles.find((r) => placeOf(r) === key), mine = access ? ownGrants(p, access.grants, key) : [];
    const gone = access && !known.includes(key), own = mine[0] || null, id = key + "-" + p.id;
    const focus = ["role-" + id], heading = ["h-roles"];
    const elsewhere = role && role.from.some((f) => !mine.some((g) => g.id === f.grant));
    const control = !access ? null : gone ? (mine.length ? (() => {
      const cell = h("div", { class: "control" }), b = h("button", { class: "btn btn-small btn-secondary", type: "button", id: "change-" + id }, "Take away");
      b.addEventListener("click", () => takeRole({ cell, button: b, key: id, grants: mine, who: p.person, place: key, left: "It gives them nothing now. If config.yaml gets " + placeName(key) + " back, it would again.", heading }));
      cell.append(b);
      return cell;
    })() : null) : roleControl({ id, access, label: "Role in " + placeName(key), place: key, value: own && own.role, none: elsewhere ? "None of their own" : "No role",
      apply: ({ cell, button, role: r, reset }) => giveRole({ cell, button, key: id, subject: p.id, who: p.person, role: r, place: key, seen: mine, from: role ? role.from : [], focus, heading, reset }),
      take: ({ cell, button }) => takeRole({ cell, button, key: id, grants: mine, who: p.person, place: key, left: whatsLeft(p, mine, key, access), focus, heading }) });
    return h("tr", {},
      h("td", {}, access ? placeLink(key) : h("span", { class: "mono any" }, placeName(key)), h("div", { class: "small muted" }, placeKind(key))),
      h("td", {}, role ? h("b", {}, role.role) : gone ? "nothing" : h("span", { class: "muted" }, admin ? "admin" : "none")),
      h("td", { class: "small" }, gone ? h("div", {}, "config.yaml no longer has this " + placeKind(key) + ". ", own ? givenBy(own) : null) : role ? [role.from.map((f) => sourceLine(f, access, key)),
        mine.filter((g) => !role.from.some((f) => f.grant === g.id)).map((g) => h("div", { class: "muted" }, "Also " + g.role + ", which adds nothing. ", givenBy(g)))] : mine.map((g) => h("div", {}, givenBy(g)))),
      h("td", {}, control, problemNote(id)));
  });
  return [admin ? h("p", {}, "They're an admin, so they may do everything in all of these. The roles here count again if that ends.") : null,
    stacked(table(["Project or lab", "Role|" + ROLE_HELP, "Where it comes from", access ? "Their own role" : ""], rows, "config.yaml has no projects or labs yet.")),
    fold && none.length > (has.length ? 0 : PLACES_SHOWN) ? h("button", { class: "btn btn-secondary", type: "button", id: "places-all",
      onclick: () => { const next = none[has.length ? 0 : PLACES_SHOWN]; a.shown.places = true; a.focus = ["role-" + next + "-" + p.id]; redrawAdmin(); } }, "Show " + (none.length - (has.length ? 0 : PLACES_SHOWN)) + " more they have no role in") : null];
}
// Admin is apart from the roles above: it's everywhere, and giving it takes one more step
function adminPart(p, d) {
  const role = p.roles.find((r) => r.role === "admin"), access = d.access, id = "all-" + p.id;
  if (!access && !role) return null;
  const mine = access ? ownGrants(p, access.grants, "all") : [];
  const cell = h("div", { class: "control" }), heading = ["h-roles"], me = p.id === (auth.person || {}).id;
  const b = h("button", { class: "btn btn-small btn-secondary", type: "button", id: "change-" + id }, mine.length ? "Take away admin" : "Make admin");
  b.addEventListener("click", () => (mine.length
    ? takeRole({ cell, button: b, key: id, grants: mine, who: p.person, me, place: "all", heading,
      left: role && role.from.length > mine.length ? (me ? "This is you. You stay" : "They stay") + " an admin: config.yaml or a team says so too."
        : (me ? "This is you: you'd lose this page. You" : "They") + (access.grants.some((g) => g.known && placeOf(g) !== "all" && namesPerson(g.subject, p)) ? " keep the roles above." : "'d have no role of " + (me ? "your" : "their") + " own left.") })
    : giveRole({ cell, button: b, key: id, subject: p.id, who: p.person, role: "admin", place: "all", seen: [], heading })));
  if (access && (mine.length || !role)) cell.append(b);
  return [h("h3", {}, "Admin role"),
    h("p", {}, role ? "They may do everything, in every project and lab, and manage everyone's access." : "An admin may do everything, in every project and lab, and manage everyone's access."),
    role ? h("div", { class: "small sources" }, role.from.map((f) => sourceLine(f, access, "all"))) : null, cell, problemNote(id)];
}

// ------------------------------------------------------------------ projects and labs
const PROJECT_IS = "Each repo in config.yaml is a project.";
const repoUrl = (x) => (x.url ? h("div", { class: "small muted any" }, x.url) : null);
const reach = (d, key) => d.people.people.filter((p) => stateOf(p) === "active" && hasRole(p, key, key === "all" ? "admin" : null));
function placeFilters(at) {
  const q = h("input", { class: "input", id: "places-q", type: "search", value: at.q, placeholder: "Project or lab", autocomplete: "off", spellcheck: "false" });
  q.addEventListener("input", () => { history.replaceState(null, "", adminHash({ ...adminAddress(), q: q.value })); redrawAdmin(); });
  return h("div", { class: "filterbar", role: "search", "aria-label": "Find a project or lab" }, h("label", { class: "field q" }, "Search", q),
    h("p", { id: "places-shown", class: "shown small", role: "status" }));
}
function drawPlaceFilters(at, shown, all) {
  const note = document.getElementById("places-shown"), text = shown + " of " + all;
  if (!note) return;
  if (!at.q.trim()) fill(note);
  else if (note.firstChild?.textContent !== text) fill(note, h("span", {}, text), h("button", { type: "button", class: "linkish", id: "places-clear", onclick: () => { location.hash = adminHash({ tab: "access" }); } }, "Show all"));
}
function placesView(d, at) {
  const { access } = d, words = at.q.toLowerCase().split(/\s+/).filter(Boolean);
  const match = (name) => words.every((w) => name.toLowerCase().includes(w));
  const projects = access.projects.filter((x) => match(x.id + " " + (x.url || ""))), labs = access.labs.filter((x) => match(x.id));
  if (!access.all) { drawPlaceFilters(at, projects.length, access.projects.length); return yourProjects(access, projects); }
  if (!d.people) return adminProblem(adminState().error.people, ADMIN_TABS.people.off);
  const given = (key) => access.grants.filter((g) => placeOf(g) === key);
  const teams = (key) => given(key).filter((g) => isTeam(g.subject)).length || "none";
  const row = (key, below, ...cells) => h("tr", {}, h("td", {}, placeLink(key, { id: "place-" + key }), below), h("td", {}, plural(reach(d, key).length, "person", "people")), h("td", {}, teams(key)), cells);
  const lost = [...new Set(access.grants.filter((g) => !g.known).map(placeOf))], gone = lost.filter((key) => match(placeName(key)));
  const admins = match("admins"), all = !words.length, shown = projects.length + labs.length + gone.length + (admins ? 1 : 0);
  drawPlaceFilters(at, shown, access.projects.length + access.labs.length + lost.length + 1);
  if (!shown) return h("p", { class: "empty" }, "No project or lab matches.");
  // while searching, a table with no match isn't there
  return h("div", { class: "places" },
    admins ? [h("h2", {}, "Admins"),
      stacked(table(["Role", "Who has it", "Teams"], [row("all", null)], ""))] : null,
    all || projects.length ? [h("h2", {}, "Projects"), h("p", { class: "muted" }, PROJECT_IS),
    stacked(table(["Project", "Who has access|People who have logged in, admins included.", "Teams", "Everyone can view|Everyone who can log in, without a role of their own."],
      projects.map((x) => row("project:" + x.id, repoUrl(x), h("td", {}, given("project:" + x.id).some((g) => g.subject === "*") ? h("b", {}, "yes") : "no"))), "config.yaml has no projects yet. Add one under repos:."))] : null,
    all || labs.length ? [h("h2", {}, "Labs"),
    stacked(table(["Lab", "Who runs it|Its lab-admins, and the admins.", "Teams", "Projects that may use it"],
      labs.map((x) => row("lab:" + x.id, null, h("td", { class: "any" }, labProjects(x)))), "config.yaml lists no labs. A lab that isn't listed is open to every project."))] : null,
    gone.length ? [h("h2", {}, "No longer in the config"),
      h("p", { class: "muted" }, "Roles in projects and labs that config.yaml doesn't have now. They give nothing, unless the name comes back."),
      stacked(table(["Project or lab", "Roles given"], gone.map((key) => h("tr", {}, h("td", {}, placeLink(key, { id: "place-" + key }), h("div", { class: "small muted" }, placeKind(key))), h("td", {}, given(key).length))), ""))] : null);
}
// A maintainer's: the projects they maintain, and what the roles given there say
function yourProjects(access, projects) {
  const at = (x) => access.grants.filter((g) => g.project === x.id && g.subject !== "*");
  const star = (x) => access.grants.some((g) => g.project === x.id && g.subject === "*");
  return h("div", { class: "places" }, h("h2", {}, "Projects you maintain"), h("p", { class: "muted" }, PROJECT_IS),
    stacked(table(["Project", "Roles given|To people and teams. Admins have access as well.", "Teams", "Everyone can view|Everyone who can log in, without a role of their own."],
      projects.map((x) => h("tr", {}, h("td", {}, placeLink("project:" + x.id, { id: "place-project:" + x.id }), repoUrl(x)), h("td", {}, at(x).length || "none"),
        h("td", {}, at(x).filter((g) => isTeam(g.subject)).length || "none"), h("td", {}, star(x) ? h("b", {}, "yes") : "no"))), access.projects.length ? "No project matches." : "You don't maintain any project now.")));
}
const labProjects = (x) => (Array.isArray(x.projects) ? x.projects.join(", ") || "none" : "every project");
function placeView(d, at) {
  const { access } = d, key = at.in, kind = placeKind(key), people = peopleOf(d);
  if (access.all && !d.people) return adminProblem(adminState().error.people, ADMIN_TABS.people.off);
  const conf = kind === "project" ? access.projects.find((x) => x.id === placeName(key)) : kind === "lab" ? access.labs.find((x) => x.id === placeName(key)) : kind === "all" ? {} : null;
  const grants = access.grants.filter((g) => placeOf(g) === key).sort((a, b) => rank(b.role) - rank(a.role) || (a.label || a.subject).localeCompare(b.label || b.subject));
  const head = [crumbTo("access", "Projects and labs", kind === "all" ? "Admins" : placeName(key)), h("h2", { class: "page-name any", id: "page-name", tabindex: -1 }, kind === "all" ? "Admins" : placeName(key))];
  if (!conf && !grants.length) return [...head, h("p", { class: "empty" }, access.all ? "config.yaml has no such project or lab, and nobody has a role in it." : "You don't maintain a project with this name. An admin can manage the others.")];
  const star = grants.find((g) => g.subject === "*"), named = grants.filter((g) => g !== star);
  const rows = named.map((g) => grantRow(g, d, key, !!conf));
  if (kind === "all") rows.push(...access.config_admins.map((c) => {
    const p = personOf(c.subject, people);
    return h("tr", {}, h("td", {}, p ? personLink(p.id, p.person) : h("span", { class: "mono any" }, c.subject), p && p.name ? h("div", { class: "small muted any" }, p.name) : null),
      h("td", {}, "admin"), h("td", { class: "small" }, sourceLine(c, access)), h("td", {}));
  }));
  const through = conf ? people.filter((p) => stateOf(p) === "active" && !named.some((g) => namesPerson(g.subject, p)) && p.roles.some((r) => placeOf(r) === key && !r.from.some((f) => f.path))) : [];
  return [...head,
    !conf ? h("p", {}, h("b", {}, "config.yaml no longer has this " + kind + "."), " These roles give nothing, unless the name comes back.") : null,
    kind === "project" && conf ? h("div", { class: "facts" }, h("div", {}, h("b", {}, "Repository"), h("span", { class: "mono any" }, conf.url)),
      conf.policy && conf.policy.approve ? h("div", {}, h("b", {}, "May approve forks' commits"), conf.policy.approve.map((r) => r + "s").join(", ")) : null) : null,
    kind === "lab" && conf ? h("div", { class: "facts" }, h("div", {}, h("b", {}, "Projects that may use it"), labProjects(conf))) : null,
    kind === "all" ? h("p", {}, "They may do everything, in every project and lab, and manage everyone's access.") : null,
    h("h3", { id: "h-who", tabindex: -1 }, "Who has a role"),
    !access.all ? h("p", { class: "muted" }, "You can make people and teams viewers or developers here, and take those roles away. Only an admin can change a maintainer. Admins have access to every project.") : null,
    stacked(table(["Person or team", "Role|" + ROLE_HELP, "Where it comes from", ""], rows, "Nobody has a role of their own here.")),
    conf ? addForm(d, key) : null,
    kind === "project" && (conf || star) ? starPart(star, key, !!conf) : null,
    through.length ? [h("h3", {}, "Others with access"),
      h("p", { class: "muted" }, "They have no role of their own here. A team lets them in, or everyone who can log in may view."),
      stacked(table(["Person", "Role", "Through"], through.map((p) => { const r = p.roles.find((x) => placeOf(x) === key);
        return h("tr", {}, whoCell(p), h("td", {}, r.role), h("td", { class: "small" }, r.from.map((f) => h("div", {}, f.subject === "*" ? EVERYONE.toLowerCase() : teamLink(f.subject, access))))); }), ""))] : null,
    kind !== "all" && conf && access.all ? h("p", { class: "muted" }, "Admins have access too: ", h("a", { href: placeHref("all") }, "see who they are"), ".") : null];
}
function grantRow(g, d, key, known) {
  const people = peopleOf(d), p = personOf(g.subject, people), team = isTeam(g.subject), who = p ? p.person : g.label || g.subject;
  const seen = team ? people.filter((x) => x.roles.some((r) => r.from.some((f) => f.grant === g.id))).length : 0;
  const note = team ? (seen ? plural(seen, "person", "people") + " so far" : "A team") : p ? [p.name, stateOf(p) === "active" ? null : stateWords(p)].filter(Boolean).join(" · ") : d.people ? "Hasn't logged in yet" : null;
  return h("tr", {}, h("td", {}, p ? personLink(p.id, who) : team ? teamLink(g.subject, d.access) : h("span", { class: "mono any" }, who), note ? h("div", { class: "small muted any" }, note) : null),
    h("td", {}, known && g.changeable && placeKind(key) === "project" ? roleControl({ id: g.id, access: d.access, label: "Role of " + who, place: key, value: g.role, none: null,
      apply: ({ cell, button, role, reset }) => giveRole({ cell, button, key: g.id + " role", subject: p ? p.id : g.subject, who, role, place: key, seen: p ? ownGrants(p, d.access.grants, key) : [g], focus: (r) => ["role-" + r.id], heading: ["h-who"], reset }) }) : g.role, problemNote(g.id + " role")),
    h("td", { class: "small" }, givenBy(g)), g.changeable ? removeCell(g, d, who, ["h-who"]) : h("td", { class: "actions small muted" }, "Only an admin can change it"));
}
// Give a person or a team a role here
function addForm(d, key) {
  const { access } = d, kind = placeKind(key), roles = rolesToGive(access, key), people = peopleOf(d), first = access.groups.find(isTeam);
  const provider = ((people[0] || {}).person || (access.grants.find((g) => g.subject.includes(":")) || {}).subject || "github:").split(":")[0];
  const input = h("input", { class: "input", id: "add-who", list: "add-list", autocomplete: "off", autocapitalize: "off", spellcheck: "false", "data-draft": "", "aria-describedby": "add-hint" });
  const role = h("select", { class: "input", id: "add-role", "data-draft": "" }, roles.map((r) => h("option", { value: r }, r)));
  const button = h("button", { class: "btn", type: "submit", id: "add-go" }, kind === "all" ? "Make admin" : "Give role");
  const wrong = h("p", { class: "err", id: "add-error", role: "alert", hidden: true });
  const cell = h("div", { class: "row" }, h("label", { class: "field" }, "Person or team", input), kind === "all" ? null : h("label", { class: "field" }, "Role", role), button);
  const form = h("form", { class: "addform", novalidate: true }, h("h3", {}, kind === "all" ? "Add an admin" : "Give someone a role"), cell, wrong, problemNote("add"),
    h("p", { class: "small muted", id: "add-hint" }, access.all ? "Pick someone who has logged in, or type a login or a team, such as " : "Type a login or a team, such as ", h("span", { class: "mono" }, provider + ":alice"),
      " or ", h("span", { class: "mono any" }, first || "github:@acme/firmware"), ".",
      kind === "all" ? null : [" For someone who can't log in yet, ", inviteLink(key, "make an invitation"), "."]),
    h("datalist", { id: "add-list" }, people.map((p) => h("option", { value: p.person }, p.name || "")), access.groups.map((g) => h("option", { value: g }, "team"))));
  input.addEventListener("input", () => { wrong.hidden = true; input.removeAttribute("aria-invalid"); });
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    const got = readSubject(input.value, people, provider);
    if (got.error) {
      fill(wrong, glyph("failed"), got.error);
      wrong.hidden = false;
      input.setAttribute("aria-invalid", "true");
      input.focus();
      return;
    }
    const mine = got.person ? ownGrants(got.person, access.grants, key) : access.grants.filter((g) => placeOf(g) === key && [g.subject, g.label || ""].some((x) => x.toLowerCase() === got.subject.toLowerCase()));
    giveRole({ cell, button, key: "add", subject: got.subject, who: got.who, role: role.value, place: key, seen: mine, focus: ["add-who"] });
  });
  return form;
}
function starPart(star, key, known) {
  const cell = h("div", { class: "control" });
  const b = h("button", { class: "btn btn-small btn-secondary", type: "button", id: "everyone" }, star ? "Stop" : "Let everyone view");
  b.addEventListener("click", () => (star ? takeRole({ cell, button: b, key: "star", grants: [star], who: EVERYONE, place: key, left: "People with a role here, their own or a team's, keep it." })
    : giveRole({ cell, button: b, key: "star", subject: "*", who: EVERYONE, role: "viewer", place: key, seen: [] })));
  if (star || known) cell.append(b);
  return h("section", { class: "everyone" }, h("h3", {}, EVERYONE), h("p", {}, star ? [h("b", {}, "May view this project"), ", with no role of their own. ", givenBy(star), "."] : "May not see this project, unless they have a role in it."), cell, problemNote("star"));
}
