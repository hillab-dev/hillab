// API tokens (decision 0043, sections 4 and 11): the list, a new one, a revocation. The Admin
// page's Tokens tab has everyone's; /ui/tokens ("mine") the caller's own personal ones, with the
// same views. Loaded before admin.js, whose tabs name tokensView and tokenFilters. A new token's secret is in the
// coordinator's answer and nowhere else: it stays in this page's memory (adminState().made),
// drawn above whatever its tab shows, until the person says they have it. Never in storage.
"use strict";

// What each scope lets a token do. The list says it in a few words, the form in full.
const SCOPES = [
  ["read", "See runs and stations", "Runs, records, console logs, the queue and stations. Changes nothing."],
  ["submit", "Start and cancel runs", "For CI. It also needs to see runs, to wait for a result."],
  ["lab", "Operate stations", "Lease, drain and requalify them. Also approve forks' commits, run a job again and publish a run as passed."],
  ["agent", "Connect an agent or worker", "For the machine that runs hil agent or hil worker. It needs nothing else ticked."],
  ["admin", "Do everything", "All of the above, and people's access, secrets, other tokens and shutting the coordinator down. It can't be restricted to some projects or labs."],
];
// A personal token never does more than its owner may, nor what needs a recent login
const PERSONAL_SCOPES = [SCOPES[0], ["submit", "Start and cancel runs", "In the projects you're a developer or maintainer of."],
  ["lab", "Operate stations", "Lease stations and run jobs again. In labs where you're lab-admin, drain and requalify them too."]];
const isMine = (at) => at.tab === "mine";
const EXPIRES = [["30", "30 days"], ["90", "90 days"], ["365", "1 year"], ["other", "Another number of days"], ["never", "Never"]];
const EXPIRY_FILTER = [["", "Any"], ["soon", "Within 14 days"], ["expired", "Expired"], ["never", "Never"]];
const SOON_MS = 14 * 864e5;  // as the coordinator's own warning at start
const MAX_DAYS = 3650;
// How long invitations and personal tokens last on this coordinator (its config.yaml)
const lastDays = () => (auth.me && auth.me.days) || { invite: 7, personal_token: 90, personal_token_max: 365 };

// ------------------------------------------------------------------ in words
const onDay = (when) => new Date(when).toLocaleDateString("sv-SE");  // 2026-12-23, local
function expiryOf(t) {
  if (t.expired) return "expired";
  if (!t.expires_at) return "never";
  return Date.parse(t.expires_at) - Date.now() <= SOON_MS ? "soon" : "later";
}
function inDays(when) {
  const days = (Date.parse(when) - Date.now()) / 864e5;
  return days < 1 ? "in less than a day" : "in " + plural(Math.round(days), "day");
}
function expiryCell(t) {
  const how = expiryOf(t), day = t.expires_at && h("span", { class: "day", title: exactly(t.expires_at) }, onDay(t.expires_at));
  if (how === "never") return "Never expires";
  if (how === "later") return day;
  return [h("b", {}, how === "expired" ? "Expired" : "Expires " + inDays(t.expires_at)), h("div", { class: "small muted" }, day)];
}
const canDo = (t) => SCOPES.filter(([s]) => t.scopes.includes(s)).map(([, words], i) => (i ? words.toLowerCase() : words)).join(", ");
const some = (one, names) => (names.length === 1 ? one + " " : one + "s ") + names.join(", ");
// The same in sentences, for the token just made
function inWords(t) {
  const what = SCOPES.filter(([s]) => t.scopes.includes(s)).map(([, words]) => words.toLowerCase());
  const may = "It may " + (what.length > 1 ? what.slice(0, -1).join(", ") + " and " + what[what.length - 1] : what[0]);
  if (t.scopes.includes("admin")) return may + ".";
  if (!t.labs && !t.projects) return may + (t.owner ? ", in every project and lab you have a role in." : ", in every project and lab.");
  const labs = t.labs ? some("lab", t.labs) : t.owner ? null : "every lab";
  return may + ", in " + [t.projects ? some("project", t.projects) : null, labs].filter(Boolean).join(" and ") + (t.projects ? "." : ", for no project.");
}
// May it be used there? One without limits may anywhere; one restricted to labs acts for no project.
function worksIn(t, key) {
  if (!t.labs && !t.projects) return true;
  return placeKind(key) === "lab" ? !t.labs || t.labs.includes(placeName(key)) : !!t.projects && t.projects.includes(placeName(key));
}
// Where a token's limits leave it. One limited to labs acts for no project it isn't given.
function limitsOf(t) {
  if (!t.labs && !t.projects) return null;
  if (t.owner && !t.labs) return [(t.projects.length === 1 ? "Project " : "Projects ") + t.projects.join(", ")];
  return [t.projects ? some("Project", t.projects) : "No project", t.labs ? some("Lab", t.labs) : "Every lab"];
}
function makerCell(by) {
  if (!by) return h("span", { class: "muted", title: "It was made before the coordinator kept this." }, "Not known");
  if (by.id.startsWith("token:")) return ["The token ", h("span", { class: "mono any" }, by.name)];
  if (by.id.startsWith("local:")) return [h("span", { class: "mono any" }, by.name), h("div", { class: "small muted" }, "on the coordinator")];
  return may("sessions.manage", {}) && LOGIN ? personLink(by.id, by.name) : h("span", { class: "mono any" }, by.name);
}
// Every token this one made, and those they made: they're revoked with it
function madeBy(t, all) {
  const out = [], from = [t.id];
  for (const id of from) for (const x of all) if (x.created_by && x.created_by.id === "token:" + id && x.id !== t.id && !out.includes(x)) { out.push(x); from.push(x.id); }
  return out;
}

// ------------------------------------------------------------------ something shown once
// A secret the coordinator answered with, until they say they've kept it. One at a time in
// each tab: the form is out of the way while it's here.
//   m: {title, label, value, copy, about, uses, kept, back}
function madeView(at) {
  const m = (adminState().made || {})[at.tab];
  if (!m) return null;
  const field = h("input", { class: "input mono", id: "made-value", readonly: true, value: m.value, spellcheck: "false", autocomplete: "off", "aria-describedby": "made-once", onfocus: () => field.select() });
  const said = h("p", { class: "small", id: "made-said", role: "status" }, m.said || "");
  const copy = h("button", { class: "btn", type: "button", id: "made-copy" }, m.copy);
  copy.addEventListener("click", async () => {
    const copied = await copyText(m.value);
    if (copied) m.copied = true;
    m.said = copied ? "Copied." : "The browser didn't allow copying. It's selected: copy it with the keyboard or the browser's menu.";
    const now = document.getElementById("made-said"), box = document.getElementById("made-value");
    if (now) now.textContent = m.said;  // drawn again meanwhile, perhaps
    if (!copied && box) { box.focus(); box.select(); }
  });
  const kept = h("button", { class: "btn btn-secondary", type: "button", id: "made-kept" }, m.kept);
  kept.addEventListener("click", () => {
    delete adminState().made[at.tab];
    if (at.new) {
      const next = adminHash({ tab: at.tab });
      adminState().land = { at: next, ids: m.land || [] };
      location.hash = next;
    }
    else { adminState().focus = [m.back]; redrawAdmin(); }
  });
  return h("section", { class: "zone once", "aria-labelledby": "made-title" },
    h("h2", { id: "made-title", tabindex: -1 }, m.title),
    h("p", { id: "made-once" }, h("b", {}, "This is the only time it's shown."), " ", m.lost),
    h("div", { class: "row linkrow" }, h("label", { class: "field" }, m.label, field), copy), said,
    m.about, m.uses, kept);
}
function keepMade(tab, m) {
  const a = adminState();
  a.made = { ...(a.made || {}), [tab]: m };
  redrawAdmin();  // at once: reading the list again may take a while, or fail
}
// Leaving the page would lose it for good
window.addEventListener("beforeunload", (e) => {
  const made = Object.values((state.admin && state.admin.made) || {});
  if (made.some((m) => !m.copied)) e.preventDefault();
});

// ------------------------------------------------------------------ the list
const makerKey = (t) => (t.created_by ? t.created_by.id : "");
function tokenFilters(at) {
  if (at.new) return null;
  const set = (key, value) => { history.replaceState(null, "", adminHash({ ...adminAddress(), [key]: value })); redrawAdmin(); };
  const q = h("input", { class: "input", id: "tokens-q", type: "search", value: at.q, placeholder: "Token's name or id", autocomplete: "off", spellcheck: "false" });
  q.addEventListener("input", () => set("q", q.value));
  return h("div", { class: "filterbar", role: "search", "aria-label": "Find tokens" },
    h("label", { class: "field q" }, "Search", q),
    h("label", { class: "field" }, "Expires", h("select", { class: "input", id: "tokens-exp", onchange: (e) => set("exp", e.target.value) },
      EXPIRY_FILTER.filter(([v]) => v !== "never" || !isMine(at)).map(([v, text]) => h("option", { value: v, selected: v === at.exp }, text)))),
    isMine(at) ? null : h("label", { class: "field" }, "Made by", h("select", { class: "input", id: "tokens-by", onchange: (e) => set("by", e.target.value) }, h("option", { value: "" }, "Anyone"))),
    isMine(at) ? null : h("label", { class: "field" }, "Project or lab", h("select", { class: "input", id: "tokens-in", onchange: (e) => set("in", e.target.value) }, h("option", { value: "" }, "Any"))),
    h("p", { id: "tokens-shown", class: "shown small", role: "status" }),
    h("a", { class: "btn aside", id: "token-new", href: adminHash({ tab: at.tab, new: "1" }) }, "New token"));
}
function drawTokenFilters(d, all, at, shown) {
  const by = document.getElementById("tokens-by"), note = document.getElementById("tokens-shown"), where = document.getElementById("tokens-in");
  if (where) {  // config's, and any others a token names
    const named = (kind) => [...new Set([...((d.access || {})[kind] || []).map((x) => x.id), ...all.flatMap((t) => t[kind] || [])])].map((id) => ({ id }));
    const places = { projects: named("projects"), labs: named("labs") };
    const known = [...places.projects.map((x) => "project:" + x.id), ...places.labs.map((x) => "lab:" + x.id)];
    fill(where, h("option", { value: "" }, "Any"), placeOptions(places, at.in), at.in && !known.includes(at.in) ? h("option", { value: at.in, selected: true }, placeName(at.in)) : null);
  }
  if (by) {
    const makers = new Map(all.filter((t) => t.created_by).map((t) => [t.created_by.id, (t.created_by.id.startsWith("token:") ? "the token " : "") + t.created_by.name]));
    if (at.by && !makers.has(at.by)) makers.set(at.by, at.by);
    fill(by, h("option", { value: "" }, "Anyone"), [...makers].sort((x, y) => x[1].localeCompare(y[1])).map(([id, name]) => h("option", { value: id, selected: id === at.by }, name)));
  }
  if (!note) return;
  const text = shown + " of " + plural(all.length, "token");
  if (!at.q.trim() && !at.exp && !at.by && !at.in) fill(note);
  else if (note.firstChild?.textContent !== text) fill(note, h("span", {}, text), h("button", { type: "button", class: "linkish", id: "tokens-all", onclick: () => { location.hash = adminHash({ tab: at.tab }); } }, "Show all"));
}
// What needs doing first: about to expire (the soonest first), then the newest, and expired last
function tokenOrder(a, b) {
  const rankOf = (t) => ({ soon: 0, expired: 2 }[expiryOf(t)] ?? 1);
  const r = rankOf(a) - rankOf(b);
  if (r) return r;
  if (rankOf(a) === 1) return a.created_at < b.created_at ? 1 : -1;
  return (a.expires_at < b.expires_at ? -1 : 1) * (rankOf(a) === 2 ? -1 : 1);
}
// A table of tokens, the first rows of it. how: as tokenRow's, and all: every token it knows of
function tokenTable(key, shown, how, empty) {
  const a = adminState(), id = "tokens-" + key;
  // one just replaced is among them, to go back to
  const last = shown.reduce((n, t, i) => ((a.replaced || {})[t.id] ? i : n), -1);
  if (last >= (a.shown[id] || ROWS_SHOWN)) a.shown[id] = last + 1;
  const [rows, more] = firstRows(id, shown, (t) => tokenRow(t, how.all, how), (t) => "revoke-" + t.id);
  const wrap = stacked(table(how.short ? TOKEN_HEAD.filter((x) => x !== "Made") : TOKEN_HEAD, rows, empty));
  wrap.classList.add("tokenrows");
  return [wrap, more];
}
// The one made in its place, and when to revoke this one
function replacedNote(t, all) {
  const by = (adminState().replaced || {})[t.id], now = by && all.find((x) => x.id === by);
  if (!now) return null;
  return h("p", { class: "small" }, h("b", {}, "Replaced by ", h("span", { class: "mono any" }, now.name), "."), now.last_used_at ? " That was last used " + ago(now.last_used_at) + ". " : " That hasn't been used yet. ",
    t.last_used_at ? "This one was last used " + ago(t.last_used_at) + ". " : "This one was never used. ", "Revoke it once the new one is in use.");
}
// Where a token like this one is made. A personal one only by its owner, on their own page.
function replaceHref(t, path) {
  if (t.owner && path !== "/auth/tokens") return t.owner.id === (auth.person || {}).id ? "/ui/tokens" + adminHash({ tab: "mine", new: "1", from: t.id }) : null;
  return adminHash({ tab: MINE ? "mine" : "tokens", new: "1", from: t.id });
}
//   short   without who made it: the page says whose they are
//   path    where to revoke it: /auth/tokens has only the caller's own
function tokenRow(t, all, { short, path } = {}) {
  const limits = limitsOf(t);
  return h("tr", {},
    h("td", {}, h("span", { class: "mono any" }, t.name), h("div", { class: "small muted any" }, t.id), replacedNote(t, all)),
    h("td", { class: "t-can" }, canDo(t), t.owner && path !== "/auth/tokens" ? h("div", { class: "small muted" }, "Personal: never more than its owner may") : null),
    h("td", { class: "small any t-where" }, limits ? limits.map((x) => h("div", {}, x)) : h("span", { class: "muted" }, t.owner ? "Everywhere " + (path === "/auth/tokens" ? "you have" : "its owner has") + " a role" : "Every project and lab")),
    short ? null : h("td", { class: "small made t-made" }, makerCell(t.created_by), h("div", { class: "muted day", title: exactly(t.created_at) }, ago(t.created_at))),
    h("td", { class: "small day t-used", title: t.last_used_at ? exactly(t.last_used_at) : null }, t.last_used_at ? ago(t.last_used_at) : "Never used"),
    h("td", { class: "small day t-exp" }, expiryCell(t)),
    revokeCell(t, all, path || "/tokens"));
}
const TOKEN_HEAD = ["Token", "What it may do", "Where", "Made", "Last used|To the minute.", "Expires", ""];
function tokensView(d, at) {
  if (at.new) return newTokenView(d, at);
  const own = isMine(at), all = own ? d.mine.map((t) => ({ ...t, owner: auth.person })) : d.tokens, words = at.q.toLowerCase().split(/\s+/).filter(Boolean);
  const shown = all.filter((t) => (!at.exp || expiryOf(t) === at.exp) && (!at.by || makerKey(t) === at.by) && (own || !at.in || worksIn(t, at.in))
    && words.every((w) => (t.name + " " + t.id).toLowerCase().includes(w))).sort(tokenOrder);
  drawTokenFilters(d, all, at, shown.length);
  const path = own ? "/auth/tokens" : "/tokens";
  if (own) {
    return [h("p", {}, "Use one where you can't log in, such as a script or a notebook. It does what you may do at that moment, within what you choose for it. For what needs a recent login, such as approving a commit or giving someone a role, log in yourself.", may("access.manage", {}) ? " You're an admin, but your tokens aren't: they act as a maintainer of every project and a lab-admin of every lab." : ""),
      h("p", {}, "Your tokens stop working while you're suspended or have no role, and when you haven't logged in for some time (30 days, unless your admin chose otherwise). Log in again and they work again."),
      expiredPart(shown, path), tokenTable("mine", shown, { all, short: true, path }, all.length ? "No token matches. Try fewer filters." : "You have no tokens.")];
  }
  if (!all.length) return h("p", { class: "empty" }, "No tokens yet. CI, agents and scripts use one to reach this coordinator. People can log in instead.");
  return [expiredPart(shown, path), tokenTable("all", shown, { all }, "No token matches. Try fewer filters.")];
}
// Clear away the expired ones the filters leave. Revoking a token takes along those it made, which
// may still work: ask about each first, and name them.
function expiredPart(shown, path) {
  const old = shown.filter((t) => t.expired), one = old.length === 1;
  if (!old.length) return problemNote("expired");
  const b = h("button", { class: "btn btn-small btn-secondary", type: "button", id: "expired-all" }, one ? "Revoke it" : "Revoke all expired");
  const slot = h("div", { class: "control" }, h("span", { class: "small" }, plural(old.length, "token") + (one ? " has expired. Nothing can use it." : " have expired. Nothing can use them.")), b);
  const at = (t) => path + "/" + encodeURIComponent(t.id);
  b.addEventListener("click", async () => {
    if (isBusy(b)) return;
    const goes = await askFirst({ button: b, key: "expired", call: async () => {
      const also = new Map();
      if (path !== "/tokens") return also;  // a personal one makes none
      for (let i = 0; i < old.length; i += 8) {
        await Promise.all(old.slice(i, i + 8).map(async (t) => {
          try { for (const x of (await api("DELETE", at(t) + "?dry_run=true")).also) also.set(x.id, x); }
          catch (e) { if (e.status !== 404) throw e; }  // revoked meanwhile
        }));
      }
      return also;
    } });
    if (!goes) return;
    const work = [...goes.values()].filter((x) => !isPast(x)), n = new Set([...old.map((t) => t.id), ...goes.keys()]).size;
    confirmInline(slot, h("div", { class: "change-what" }, h("p", {}, h("b", {}, "Revoke " + plural(old.length, "expired token") + "?")),
      longList("They leave the list", old.map((t) => h("span", { class: "mono any" }, t.name))),
      work.length ? [tokenNames(work.length === 1 ? "One of those made this token, which still works. It's revoked too" : "Those made these tokens, which still work. They're revoked too", work),
        h("p", {}, "To keep " + (work.length === 1 ? "it" : "them") + ", revoke the expired ones that made no others, one by one.")] : null,
      h("p", {}, "This can't be undone.")), n === 1 ? "Revoke" : "Revoke all " + n, false, false,
    () => revokeEach(b, old, at), "Keep " + (one ? "it" : "them"), { cancelled: () => { if (adminState().held) redrawAdmin(); } });
  });
  return h("div", { class: "expired" }, slot, problemNote("expired"));
}
// One request each: one that fails doesn't stop the rest, and the page says which
async function revokeEach(button, tokens, at) {
  const a = adminState(), gone = new Set(), failed = [];
  let unrecorded = false;
  await busy(button, async () => {
    for (const [i, t] of tokens.entries()) {
      if (gone.has(t.id)) continue;  // went with one before it
      try {
        const did = await change("DELETE", at(t));
        unrecorded = unrecorded || !!did.unrecorded;
        for (const id of [t.id, ...((did.res && did.res.also_revoked) || [])]) gone.add(id);
      } catch (e) {
        if (e.status === 401 && !e.stale) return;  // logged out
        if (e.status === 404) gone.add(t.id);
        else failed.push([t, e]);
        if (e.stale) { failed.push(...tokens.slice(i + 1).filter((x) => !gone.has(x.id)).map((x) => [x, e])); break; }
      }
    }
  });
  if (!auth.me) return;
  if (gone.size) toast(plural(gone.size, "token") + " revoked" + (unrecorded ? UNRECORDED : ""), unrecorded);
  if (failed.length) a.problem = { key: "expired", what: () => [h("span", {}, "Not revoked: ", failed.map(([t], i) => [i ? ", " : null, h("span", { class: "mono any" }, t.name)]), ". "), problemWords(failed[0][1])()] };
  a.focus = [button.id, "tokens-q"];
  await loadAdmin(Object.keys(a.asked).filter((n) => n !== "audit"));
}
function revokeCell(t, all, path) {
  const cell = h("td", { class: "actions" }), key = "revoke " + t.id, heading = ["h-tokens", "tokens-q"];
  const b = h("button", { class: "btn btn-small btn-secondary", type: "button", id: "revoke-" + t.id, "aria-label": "Revoke " + t.name }, "Revoke");
  const again = replaceHref(t, path);
  const slot = h("div", { class: "control" }, again ? h("a", { class: "btn btn-small btn-secondary", id: "replace-" + t.id, href: again, "aria-label": "Replace " + t.name }, "Replace") : null, b);
  b.addEventListener("click", async () => {
    if (isBusy(b)) return;
    const yours = auth.token && auth.me.name === t.name;
    adminState().problem = null;
    document.querySelector(".problem")?.remove();
    let too = [];
    if (path === "/tokens") {  // what goes with it now: the list may be old. A personal one makes none.
      const would = await askFirst({ button: b, key, heading, call: () => api("DELETE", path + "/" + encodeURIComponent(t.id) + "?dry_run=true") });
      if (!would) return;
      too = would.also;
    }
    confirmInline(slot, h("div", { class: "change-what" },
      h("p", {}, h("b", {}, "Revoke ", h("span", { class: "mono any" }, t.name), "?")),
      h("p", {}, t.expired ? "It has expired, so nothing can be using it." : ["Whatever uses it is refused at once. ", t.last_used_at ? "It was last used " + ago(t.last_used_at) + "." : "It has never been used.", " This can't be undone."].join("")),
      yours ? h("p", {}, "You may be using this token here now. If so, this page logs you out.") : null,
      too.length ? tokenNames("It made " + plural(too.length, "other token") + ". " + (too.length === 1 ? "That is revoked too" : "Those are revoked too"), too) : null),
    too.length ? "Revoke all " + (too.length + 1) : "Revoke", false, false,
    () => save({ button: b, key, heading, call: ["DELETE", path + "/" + encodeURIComponent(t.id)],
      done: (r) => { const n = r ? (r.also_revoked || []).length : too.length; return t.name + " is revoked" + (n ? ", and " + plural(n, "token") + " it made" : ""); } }),
    "Keep it", { cancelled: () => { if (adminState().held) redrawAdmin(); } });
  });
  cell.append(slot);
  const note = problemNote(key);
  if (note) cell.append(note);
  return cell;
}

// ------------------------------------------------------------------ a new one
// A field's error, under it. say(null) takes it away.
function errorLine(id) {
  const line = h("p", { class: "err", id, role: "alert", hidden: true });
  return { line, say(text, control) {
    line.hidden = !text;
    fill(line, text ? [glyph("failed"), text] : null);
    if (!control) return;
    if (text) { control.setAttribute("aria-invalid", "true"); control.setAttribute("aria-errormessage", id); control.focus(); } else control.removeAttribute("aria-invalid");
  } };
}
function tick(id, value, ...text) {
  const box = h("input", { type: "checkbox", id, value, "data-draft": "" });
  return { box, row: h("label", { class: "check" }, box, h("span", {}, text)) };
}
// Every project, or only some: known by name, or typed when this page can't list them
//   chosen   ticked already: a replaced token's. One this page doesn't know is listed too.
function limitPart(kind, known, every, chosen) {
  const what = kind + "s", wrong = errorLine("token-" + what + "-error");
  const mode = h("select", { class: "input", id: "token-" + what, "data-draft": "" }, h("option", { value: "" }, every), h("option", { value: "some", selected: !!chosen }, "Only some " + what));
  const names = known && known.length ? [...new Set([...known, ...(chosen || [])])] : null;
  const boxes = (names || []).map((n) => tick("token-" + kind + "-" + n, n, h("span", { class: "mono any" }, n)));
  for (const b of boxes) b.box.defaultChecked = !!chosen && chosen.includes(b.box.value);
  const typed = boxes.length ? null : h("input", { class: "input", id: "token-" + what + "-names", value: (chosen || []).join(", "), "data-draft": "", autocomplete: "off", autocapitalize: "off", spellcheck: "false" });
  const some = h("div", { hidden: !chosen }, typed ? h("label", { class: "field" }, "Their names, with commas between", typed)
    : h("div", { class: "checks", role: "group", "aria-label": "Only these " + what }, boxes.map((b) => b.row)));
  mode.addEventListener("change", () => { some.hidden = !mode.value; wrong.say(null, mode); });
  some.addEventListener("change", () => wrong.say(null, mode));
  return { part: h("div", { class: "limit" }, h("label", { class: "field" }, kind === "project" ? "Projects" : "Labs", mode), some, wrong.line), mode, wrong,
    // null: every one
    get: () => (!mode.value ? null : typed ? typed.value.split(",").map((x) => x.trim()).filter(Boolean) : boxes.filter((b) => b.box.checked).map((b) => b.box.value)) };
}
// A name for the one that takes its place: hil token revoke <name> would take both
function nextName(name, all) {
  const [, base, n] = /^(.*?)(?:-(\d{1,3}))?$/.exec(name);
  for (let i = Number(n || 1) + 1; ; i++) {
    const next = base.slice(0, 95) + "-" + i;
    if (!all.some((t) => t.name === next)) return next;
  }
}
// How many days it was made to work. null: no end
const lastedDays = (t) => (t.expires_at ? Math.max(1, Math.round((Date.parse(t.expires_at) - Date.parse(t.created_at)) / 864e5)) : null);
function newTokenView(d, at) {
  const all = isMine(at) ? d.mine : d.tokens, old = (at.from && all.find((t) => t.id === at.from)) || null;
  const title = old ? "Replace " + old.name : "New token";
  const head = [crumbTo(at.tab, ADMIN_TABS[at.tab].label, title), h("h2", { class: "page-name any", id: "page-name", tabindex: -1 }, title),
    old ? h("p", {}, "This makes a new token that may do the same. The old one keeps " + (old.expired ? "its place in the list" : "working") + " until you revoke it. ", h("b", {}, old.last_used_at ? "It was last used " + ago(old.last_used_at) + "." : "It was never used."), old.expires_at ? null : " It never expires, but the new one does unless you choose otherwise.")
      : at.from ? h("p", {}, "The token to replace isn't in the list any more, so this form starts empty.") : null];
  if ((adminState().made || {})[at.tab]) return null;  // the one just made is above
  const own = isMine(at), most = own ? lastDays().personal_token_max : MAX_DAYS;
  const name = h("input", { class: "input", id: "token-name", maxlength: 100, value: old ? nextName(old.name, all) : "", autocomplete: "off", autocapitalize: "off", spellcheck: "false", "data-draft": "", "aria-describedby": "token-name-hint" });
  const nameWrong = errorLine("token-name-error"), scopeWrong = errorLine("token-scope-error"), daysWrong = errorLine("token-days-error");
  name.addEventListener("input", () => nameWrong.say(null, name));

  // of a personal token's, those its owner can use somewhere
  const usable = { read: true, submit: may("submit", {}), lab: may("rerun", {}) || may("station.operate", {}) };
  const scopes = (own ? PERSONAL_SCOPES.filter(([s]) => usable[s]) : SCOPES).map(([s, words, more]) => tick("token-scope-" + s, s, h("b", {}, words), h("span", { class: "small muted" }, more)));
  for (const { box } of scopes) box.defaultChecked = old ? old.scopes.includes(box.value) : box.value === "read";
  const admin = (scopes.find((x) => x.box.value === "admin") || { box: { checked: false } }).box;  // not for a personal one

  // what this page knows of: config's, or for a personal token those the caller has a role in
  const where = own ? auth.me.may["tokens.own"] : { projects: ((d.access || {}).projects || []).map((x) => x.id), labs: ((d.access || {}).labs || []).map((x) => x.id) };
  const labs = [...new Set([...(where.labs || []), ...Object.keys(state.status.stations || {}).map(lab)])].filter(Boolean).sort();
  const parts = { projects: limitPart("project", where.projects, own ? "Every project you may use" : "Every project", old && old.projects), labs: limitPart("lab", labs, own ? "Every lab you may use" : "Every lab", old && old.labs) };
  const effect = h("p", { class: "small", id: "token-effect", role: "status" });
  const limits = h("fieldset", { class: "choices" }, h("legend", {}, "Where may it do that?"), h("div", { class: "limits" }, parts.projects.part, parts.labs.part), effect);

  const lasted = Math.min((old && lastedDays(old)) || (own ? lastDays().personal_token : 90), most), presets = EXPIRES.filter(([v]) => !own || v === "other" || Number(v) <= most), preset = presets.some(([v]) => v === String(lasted));
  const expires = h("select", { class: "input", id: "token-expires", "data-draft": "", "aria-describedby": "token-until" }, presets.map(([v, text]) => h("option", { value: v, selected: v === (preset ? String(lasted) : "other") }, text)));
  const days = h("input", { class: "input", id: "token-days", type: "number", min: 1, max: most, step: 1, value: preset ? String(Math.min(180, most)) : String(lasted), inputmode: "numeric", "data-draft": "" });
  const daysField = h("label", { class: "field" }, "Days", days), until = h("p", { class: "small", id: "token-until", role: "status" });
  const button = h("button", { class: "btn", type: "submit", id: "token-go" }, "Make token");
  const lasts = () => (expires.value === "never" ? null : Number(expires.value === "other" ? days.value : expires.value));
  const daysOk = () => lasts() === null || (Number.isInteger(lasts()) && lasts() >= 1 && lasts() <= most);
  const sync = () => {
    for (const x of scopes) if (x.box !== admin) x.box.disabled = admin.checked;  // it includes them
    limits.disabled = admin.checked;
    fill(effect, admin.checked ? "A token that may do everything can't be restricted."
      : parts.labs.mode.value && !parts.projects.mode.value ? "Restricted to labs, it acts for no project, so it can't start runs. To let it, choose its projects too."
      : own && may("station.operate", {}) && parts.projects.mode.value && !parts.labs.mode.value ? "Restricted to projects, it can't drain or requalify stations in the labs where you're lab-admin. To let it, choose those labs too." : null);
    daysField.hidden = expires.value !== "other";
    fill(until, expires.value === "never" ? [h("b", {}, "It works until someone revokes it"), ", even after it leaks, or its maker leaves. Pick a date unless whatever uses it can't be given a new one."]
      : daysOk() ? "It stops working on " + onDay(Date.now() + lasts() * 864e5) + ". The list of tokens says so in bold in its last 14 days." : null);
    button.textContent = expires.value === "never" ? "Make token that never expires" : "Make token";
  };
  const cell = h("div", { class: "control" }, button);
  const form = h("form", { class: "tokenform", novalidate: true },
    h("div", {}, h("label", { class: "field" }, "Name", name), h("p", { class: "small muted", id: "token-name-hint" }, own ? "What will use it, such as laptop or notebook." : "Who or what will use it, such as ci or bench-pi."), nameWrong.line),
    h("fieldset", { class: "choices" }, h("legend", {}, "What may it do?"),
      own && may("access.manage", {}) ? h("p", { class: "small" }, "A personal token is never an admin. It acts as a maintainer of every project and a lab-admin of every lab.") : null, scopes.map((x) => x.row), scopeWrong.line),
    limits,
    h("fieldset", { class: "choices" }, h("legend", {}, "How long should it work?"), h("div", { class: "row" }, h("label", { class: "field" }, "Stops working after", expires), daysField), until, daysWrong.line),
    cell, problemNote("token"));
  form.addEventListener("change", () => { scopeWrong.say(null); sync(); });
  days.addEventListener("input", () => { daysWrong.say(null, days); sync(); });
  sync();
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    if (isBusy(button) || cell.querySelector(".confirming")) return;
    const called = name.value.trim(), chosen = scopes.filter((x) => x.box.checked).map((x) => x.box.value);
    if (!called) { nameWrong.say("Give it a name, so that people can tell what it's for.", name); return; }
    if (!chosen.length) { scopeWrong.say("Choose at least one."); scopes[0].box.focus(); return; }
    const body = { name: called, scopes: admin.checked ? ["admin"] : chosen };
    if (!admin.checked) for (const [what, part] of Object.entries(parts)) {
      const only = part.get();
      if (only && !only.length) { part.wrong.say("Choose at least one, or “Every " + what.slice(0, -1) + "”.", part.mode); return; }
      if (only) body[what] = only;
    }
    if (!daysOk()) { daysWrong.say("Write a whole number of days from 1 to " + most + ".", days); return; }
    if (lasts() !== null) body.expires_in_days = lasts();
    adminState().problem = null;
    document.querySelector(".problem")?.remove();
    const make = () => save({ button, key: "token", focus: ["made-title"], call: ["POST", own ? "/auth/tokens" : "/tokens", body], done: (r) => {
      if (old) adminState().replaced = { ...(adminState().replaced || {}), [old.id]: r.id };
      keepMade(at.tab, madeToken(own ? { ...r, owner: auth.person } : r, old));
      return "Made the token " + r.name;
    } });
    if (!admin.checked) { make(); return; }
    button.focus();
    confirmInline(cell, h("div", { class: "change-what" }, h("p", {}, h("b", {}, "Make a token that may do everything?")),
      h("p", {}, "Whoever has it can change anyone's access, set secrets and make more tokens. Most uses need less.")),
    "Make token", false, false, make, "Go back", { word: "admin" });
  });
  return [head, form];
}
function madeToken(t, old) {
  const agent = t.scopes.includes("agent"), others = t.scopes.some((s) => s !== "agent");
  const env = (name) => h("code", { class: "mono" }, name);
  return { title: "Copy this token now", label: "The token " + t.name, value: t.secret, copy: "Copy token", kept: "I've saved it", back: "token-new", land: old ? ["revoke-" + old.id] : null,
    lost: "HIL Lab keeps no copy that can be read. If you lose it, revoke it and make another.",
    about: h("p", {}, inWords(t) + " ", t.expires_at ? "It works until " + onDay(t.expires_at) + "." : "It never expires."),
    uses: h("p", {}, "Put it straight where it's used. ", t.owner ? [h("code", { class: "mono" }, "hil"), " reads it from ", env("HILLAB_TOKEN"), ". "] : others ? ["For CI, add it to your CI's secrets as ", env("HILLAB_TOKEN"), ". "] : null,
      agent ? ["For an agent or worker, set ", env("HILLAB_AGENT_TOKEN"), " on its machine. "] : null, "Don't put it in a chat, an email or a repository.",
      old ? [" Once it's in use, revoke the old one, ", h("span", { class: "mono any" }, old.name), "."] : null) };
}
