// The live dashboard (decision 0023). Everything comes from the public HTTP API with the
// caller's own credential; GET /events keeps it current. Data is never put in innerHTML.
"use strict";

const body = document.body;
const PAGE = body.dataset.page;
const STATION = body.dataset.station || null;
const EQUIPMENT = body.dataset.equipment || null;
const REPORT = body.dataset.report || "";
const LOGIN = body.dataset.login || null;
const TOKEN_KEY = "hillab-token";

// ready: /me answered with this page's own credential (a restored view's `me` is only drawn)
// person: who /auth/session says is logged in ({kind, id, name, roles}); null with a token
const auth = { token: null, csrf: null, session: null, display: null, person: null, me: null, ready: false };
const state = { status: null, runs: [], jobs: {}, labels: {}, last: {}, open: new Set(), runJobs: {}, openJob: new Set(), evidence: {}, pieceEvents: null, admin: null };
let stream = null;
let everLive = false;  // this page has had the live stream: a drop is a reconnect

// ------------------------------------------------------------------ small helpers
// replaceChildren with h()'s rule for children: null, undefined and false add nothing
// (replaceChildren itself would print "null")
const fill = (el, ...kids) => el.replaceChildren(...kids.flat(Infinity).filter((k) => k !== null && k !== undefined && k !== false));
function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "title") el.dataset.tip = v;  // our tooltip, not the browser's (see tips below)
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat(Infinity)) {
    if (kid === null || kid === undefined || kid === false) continue;
    el.append(kid instanceof Node ? kid : String(kid));
  }
  return el;
}
function glyph(name) {
  const NS = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(NS, "svg");
  svg.setAttribute("class", "g");
  svg.setAttribute("aria-hidden", "true");
  const use = document.createElementNS(NS, "use");
  use.setAttribute("href", "#g-" + name);
  svg.append(use);
  return svg;
}
const sid = (id) => id.replace(/\//g, "~");
const lab = (id) => (id.includes("/") ? id.split("/")[0] : "");
const short = (id) => (id.includes("/") ? id.slice(id.indexOf("/") + 1) : id);

function ago(when) {
  if (when === null || when === undefined || when === "") return "";
  const t = typeof when === "number" ? when * 1000 : Date.parse(when);
  if (Number.isNaN(t)) return String(when);
  const s = Math.max(0, (Date.now() - t) / 1000);
  if (s < 60) return Math.round(s) + " s ago";
  if (s < 3600) return Math.round(s / 60) + " min ago";
  if (s < 86400) return Math.round(s / 3600) + " h ago";
  return new Date(t).toISOString().slice(0, 10);
}
function ms(v) { return v === null || v === undefined ? "" : (v < 10 ? v.toFixed(1) : Math.round(v)) + " ms"; }

// A status, as tape with its glyph and its word (DESIGN.md: never colour alone)
const TAGS = {
  passed: ["t-passed", "passed"], failed: ["t-failed", "failed"], broken: ["t-broken", "broken"],
  incomplete: ["t-incomplete", "incomplete"], skipped: ["t-skipped", "skipped"],
  queued: ["t-queued", "queued"], running: ["t-running", "running"], waiting: ["t-queued", "queued"],
  error: ["t-error", "error"], awaiting_approval: ["t-held", "held"], unknown: ["t-unknown", "unknown"],
  // stations
  leased: ["t-held", "held"], resetting: ["t-restoring", "restoring"], suspect: ["t-suspect", "suspect"],
};
// One line on what a state or outcome means, shown on hover; nothing more
const HELP = {
  ready: "Free for the next job.",
  leased: "Held by a job, a check or a person.",
  resetting: "Putting its known-good image back after a job.",
  suspect: "Something went wrong on it once. Its canary runs before it takes another job.",
  quarantined: "Failed its checks repeatedly. Out of use until it is requalified.",
  drained: "Taken out of use by an operator.",
  passed: "Every gate passed.",
  failed: "A test failed because of the code under test.",
  broken: "The lab failed (a station, tool or link), not the code under test.",
  incomplete: "Stopped before every job ran: cancelled, or the lab couldn't finish it.",
  error: "HIL Lab couldn't run it, e.g. its plan didn't load.",
  awaiting_approval: "Waiting for a maintainer to approve it (a fork's pull request).",
  skipped: "Not run.",
  queued: "Waiting for its turn.",
  waiting: "Waiting for a free station.",
  running: "Running now.",
  unknown: "No result recorded.",
  lost: "The coordinator can't reach this agent. Its stations are suspect until it is back.",
};
// The same states on shared equipment (a hub, port or plug) mean something else: it takes no
// jobs, its stations do
const EQUIPMENT_HELP = {
  suspect: "Faulted once. Its stations still take jobs; a second fault quarantines it.",
  quarantined: "Faulted repeatedly. Its stations are on hold until it is requalified.",
  drained: "Taken out of use by an operator. Its stations are on hold until it is undrained.",
  ready: "Working.",
};
// A piece's page: /ui/equipment/<agent>~<kind>:<address>
const pieceHref = (id) => "/ui/equipment/" + encodeURIComponent(id.replace("/", "~")).replace(/%3A/g, ":");
// A piece's id as typed in commands: its agent (local: the coordinator's own stations) muted
function pieceId(id, withAgent) {
  const i = id.indexOf("/");
  const rest = i < 0 ? id : id.slice(i + 1);
  return h("span", { class: "mono piece" }, withAgent && i >= 0 ? h("span", { class: "muted" }, id.slice(0, i + 1)) : null, rest);
}
// The piece a held station waits on, from its reason ("behind local/hub:1-1.2, quarantined")
const heldBy = (s) => (s.held || "").replace(/^behind /, "").split(", ")[0];
function tag(status, word, help) {
  const title = help || HELP[status] || null;
  if (status === "quarantined" || status === "drained") {
    return h("span", { class: "tag t-" + status, title }, h("span", {}, glyph(status), word || status));
  }
  if (status === "ready") return h("span", { class: "tag t-plain", title }, word || "ready");
  const [cls, g] = TAGS[status] || ["t-plain", null];
  return h("span", { class: "tag " + cls, title }, g ? glyph(g) : null, word || status.replace("_", " "));
}
const pct = (x) => Math.round(x * 100) + "%";
// The book keeps each station's rate of station faults (0 best); people read health (100% best)
const stationHealth = (s) => pct(1 - (s.health ?? 0));
const STATION_HEALTH_HELP = "Recent jobs with no fault of the station's own, the latest weighing most. Below 50% (by default) it is quarantined.";

// An agent's link in one word: lost, or good, fair or poor from its round trips, jitter and loss
function agentHealth(a) {
  if (a.link === "reconnecting") return { word: "reconnecting", bars: null }; // the coordinator restarted
  if (a.link !== "ok") return { word: "lost", bars: 0 };
  const q = a.quality || {};
  if (!q.measured) return { word: "measuring", bars: null };
  const rtt = q.rtt_ewma_ms ?? q.rtt_ms ?? 0, jit = q.jitter_ms ?? 0, loss = q.loss ?? 0;
  if (loss >= 0.05 || rtt >= 300 || jit >= 150) return { word: "poor", bars: 1 };
  if (loss >= 0.01 || rtt >= 100 || jit >= 50) return { word: "fair", bars: 2 };
  return { word: "good", bars: 3 };
}
function linkNumbers(a) {
  const q = a.quality || {};
  return q.measured ? "round trip " + ms(q.rtt_ewma_ms) + ", jitter " + ms(q.jitter_ms) + ", loss " + pct(q.loss || 0) : "not measured yet";
}
const AGENT_HEALTH_HELP = "The link from the coordinator to the agent. Good: round trip under 100 ms, jitter under 50 ms, no loss. Poor: 300 ms, 150 ms or 5% loss and worse.";
function agentHealthCell(a) {
  const hlth = agentHealth(a);
  if (hlth.word === "lost") return tag("broken", "lost");
  const meter = hlth.bars === null ? null
    : h("span", { class: "meter", "aria-hidden": "true" }, [1, 2, 3].map((i) => h("i", { class: i <= hlth.bars ? "on" : null })));
  return h("span", { class: "health", title: linkNumbers(a) }, meter, hlth.word);
}

function toast(text, bad) {
  const el = document.getElementById("toast");
  el.replaceChildren(text);  // text, or an element h() made
  el.className = "toast" + (bad ? " bad" : "");
  el.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { el.hidden = true; }, bad ? 8000 : 4000);
}

// The page's view was shown or taken away: the tour (tour.js) starts, resumes or stops
const viewChanged = () => document.dispatchEvent(new Event("hillab:view"));

// ------------------------------------------------------------------ the API
class ApiError extends Error {
  constructor(status, message, stale, code, answer) { super(message); this.status = status; this.stale = !!stale; this.code = code || null; this.answer = answer || null; }
}
function headers(json) {
  const out = {};
  if (json) out["Content-Type"] = "application/json";
  if (auth.token) out.Authorization = "Bearer " + auth.token;
  if (auth.csrf) out["X-Hillab-CSRF"] = auth.csrf;
  return out;
}
async function api(method, path, data) {
  const res = await fetch(path, {
    method,
    headers: headers(data !== undefined),
    body: data !== undefined ? JSON.stringify(data) : undefined,
    credentials: "same-origin",
    cache: "no-store",
  });
  let payload = null;
  try { payload = await res.json(); } catch (e) { payload = null; }
  if (res.status === 401) {
    // still logged in, but too long ago for this action (auth.fresh): say so, and stay
    const why = payload && payload.error;
    if (typeof why === "string" && why.startsWith("log in again")) throw new ApiError(401, why, true);
    signOut(notLoggedIn());
    throw new ApiError(401, "not signed in");
  }
  if (!res.ok) {
    const err = payload && payload.error;
    throw new ApiError(res.status, (err && (err.message || err)) || payload?.detail || "HTTP " + res.status, false, payload && payload.code, payload);
  }
  return payload;
}

// A login that comes back to this page
const loginAgain = () => LOGIN + "?next=" + encodeURIComponent(location.pathname + location.search + location.hash);
// Why the coordinator doesn't know the caller. A token may never have been any good, so
// "no longer" would be wrong. Read it before signOut(), which forgets which one was used.
const badToken = () => h("span", {}, "The coordinator didn't accept that token. Check that you pasted all of it. If it was revoked, make a new one on the coordinator with ", h("code", { class: "mono" }, "hil token create"), ".");
const notLoggedIn = () => (auth.token ? badToken() : "You're no longer logged in.");

// ------------------------------------------------------------------ this tab's last view
// Moving between pages loads a new page; drawing the last view at once, then the live one,
// keeps the page from flashing empty. Kept in this tab only, and dropped on signing out.
const VIEW_KEY = "hillab-view";
let saveTimer = null;
function saveView() {
  if (saveTimer) return;
  saveTimer = setTimeout(() => {
    saveTimer = null;
    if (!auth.me || !state.status) return;
    try {
      sessionStorage.setItem(VIEW_KEY, JSON.stringify({ me: auth.me, display: auth.display, status: state.status, runs: state.runs,
        jobs: state.jobs, labels: state.labels, last: state.last }));
    } catch (e) { /* full: the next page waits for the stream */ }
  }, 500);
}
function restoreView() {
  let v = null;
  try { v = JSON.parse(sessionStorage.getItem(VIEW_KEY) || "null"); } catch (e) { v = null; }
  if (!v || !v.status) return;
  auth.me = v.me;
  auth.display = v.display || null;
  Object.assign(state, { status: v.status, runs: v.runs || [], jobs: v.jobs || {}, labels: v.labels || {}, last: v.last || {} });
  showView();
  render(new Set(["all"]));
}

// ------------------------------------------------------------------ the colour theme
function themeControl() {
  const choices = [...document.querySelectorAll("#account-panel [data-choice]")];
  const mark = (v) => {
    for (const b of choices) {
      const on = b.dataset.choice === v;
      b.setAttribute("aria-pressed", on ? "true" : "false");
      b.classList.toggle("btn-secondary", !on);
    }
  };
  let t = null;
  try { t = localStorage.getItem("hillab-theme"); } catch (e) { t = null; }
  mark(t === "light" || t === "dark" ? t : "auto");
  for (const b of choices) b.addEventListener("click", () => {
    const v = b.dataset.choice;
    mark(v);
    try { if (v === "auto") localStorage.removeItem("hillab-theme"); else localStorage.setItem("hillab-theme", v); } catch (e) { /* this page only */ }
    if (v === "auto") document.documentElement.removeAttribute("data-theme");
    else document.documentElement.setAttribute("data-theme", v);
  });
}

// ------------------------------------------------------------------ the user menu
// A button that shows a panel of ordinary links and buttons, not an ARIA menu: Tab goes
// through it. Escape, a press outside it or leaving it with Tab closes it.
function showAccount(open) {
  document.getElementById("account-panel").hidden = !open;
  document.getElementById("account-button").setAttribute("aria-expanded", open ? "true" : "false");
}
function accountMenu() {
  const box = document.getElementById("account"), panel = document.getElementById("account-panel");
  const button = document.getElementById("account-button");
  button.addEventListener("click", () => showAccount(panel.hidden));
  document.addEventListener("pointerdown", (e) => { if (!panel.hidden && !box.contains(e.target)) showAccount(false); });
  // no relatedTarget: the window lost focus, or the press was on the panel's own text
  box.addEventListener("focusout", (e) => { if (e.relatedTarget && !box.contains(e.relatedTarget)) showAccount(false); });
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape" || panel.hidden) return;
    showAccount(false);
    button.focus();
  });
}
function drawAccount() {
  const { kind, name } = auth.me, person = kind === "person";
  const full = (person && auth.display) || name;
  const login = name.slice(name.indexOf(":") + 1);  // "<provider>:<login>"
  document.getElementById("who").textContent = name;
  document.getElementById("account-button").setAttribute("aria-label", "Account: " + name);
  document.getElementById("account-initial").textContent = person ? ([...(auth.display || login)][0] || "").toUpperCase() : "";
  document.getElementById("account-key").toggleAttribute("hidden", person);
  document.getElementById("account-name").textContent = full;
  const id = document.getElementById("account-login");
  id.textContent = name;
  id.hidden = full === name;
  document.getElementById("account-note").hidden = kind !== "token";
  document.getElementById("signout").textContent = kind === "token" ? "Forget token" : "Log out";
  document.getElementById("account").hidden = false;
}

// ------------------------------------------------------------------ signing in
async function start() {
  themeControl();
  accountMenu();
  restoreView();
  document.getElementById("token-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const input = document.getElementById("token");
    const token = input.value.trim();
    input.value = "";
    // a header can't carry these (a token copied with its "…"): fetch would throw, not get a 401
    if (/[^\x21-\x7e]/.test(token)) { showSignIn(badToken()); return; }
    auth.token = token;
    sessionStorage.setItem(TOKEN_KEY, auth.token);
    begin();
  });
  window.addEventListener("hashchange", aimLogin);
  document.getElementById("signout").addEventListener("click", logOut);
  document.getElementById("noaccess-again").addEventListener("click", checkAgain);
  document.getElementById("noaccess-copy").addEventListener("click", async () => {
    const link = document.getElementById("noaccess-link").value;
    toast(await copyText(link) ? "Copied the link." : "Couldn't copy. Select the link and copy it.", false);
  });
  // the address's hash is what a page shows (a filter, a tab): skip without touching it
  document.getElementById("skip").addEventListener("click", (e) => { e.preventDefault(); document.getElementById("main").focus(); });
  document.getElementById("build").addEventListener("click", copyBuild);
  const reportLink = document.getElementById("report-link");
  if (reportLink) {
    reportLink.addEventListener("click", openReport);
    reportLink.addEventListener("auxclick", (e) => { if (e.button === 1) openReport(e); });
  }
  // a person's browser login (the auth plug-in), else a token kept in this tab only
  if (LOGIN) {
    try {
      const res = await fetch("/auth/session", { credentials: "same-origin", cache: "no-store" });
      if (res.ok) {
        const s = await res.json();
        if (s.session_kind || s.csrf) { loggedIn(s); return begin(); }
      }
    } catch (e) { /* no session */ }
  }
  auth.token = sessionStorage.getItem(TOKEN_KEY);
  if (auth.token) return begin();
  showSignIn(null);
}
function loggedIn(s) {
  auth.csrf = s.csrf;
  auth.session = s.session_id;
  auth.display = s.display_name || null;
  auth.person = s.kind === "person" ? { kind: s.kind, id: s.id, name: s.name, roles: s.roles || [] } : null;
}
// The login button comes back to the page and tab that were opened, not always to the lab
function aimLogin() {
  const link = document.getElementById("login");
  if (link) link.href = loginAgain();
}
function showSignIn(message) {
  aimLogin();
  document.documentElement.toggleAttribute("data-out", true);  // no tabs: they lead nowhere yet
  document.getElementById("view").hidden = true;
  document.getElementById("noaccess").hidden = true;
  document.getElementById("signin").hidden = false;
  const err = document.getElementById("signin-error");
  err.hidden = !message;
  err.replaceChildren(message || "");
  setLive(null);
  viewChanged();
}
// The Log out button. A login's session is ended on the coordinator first: its cookie is
// HttpOnly, so clearing this page alone would leave it logged in. A token is only forgotten.
async function logOut() {
  if (auth.session && !auth.token) {
    const button = document.getElementById("signout");
    button.disabled = true;
    try {
      await api("POST", "/auth/logout");
    } catch (e) {
      // 401: it had ended already, and api() has cleared the page
      if (e.status !== 401) toast("You're still logged in here: " + e.message, true);
      return;
    } finally {
      button.disabled = false;
    }
  }
  signOut(null);
}
function signOut(message) {
  dropView();
  auth.token = null;
  auth.csrf = null;
  auth.session = null;
  auth.display = null;
  auth.person = null;
  auth.me = null;
  document.getElementById("account").hidden = true;
  showSignIn(message);
  // what had the focus is gone: go on from the page's heading, which says where they are now
  document.getElementById("signin-title").focus();
}
// Forget what this page showed, and stop following the lab
function dropView() {
  sessionStorage.removeItem(TOKEN_KEY);
  sessionStorage.removeItem(VIEW_KEY);
  clearTimeout(saveTimer);
  saveTimer = null;
  state.status = null;
  auth.ready = false;
  state.admin = null;
  if (stream) stream.abort();
  stream = null;
  showAccount(false);
  document.getElementById("view").replaceChildren();
  document.getElementById("footer").hidden = true;
  document.getElementById("admin-link").hidden = true;
  document.getElementById("tokens-link").hidden = true;
  const report = document.getElementById("report-link");
  if (report) report.hidden = true;
}
// Someone who has logged in and may do nothing: an empty lab would be a lie, so say it and what
// to do. Only a login gets here; a token that may not read is refused with the reason.
function showNoAccess() {
  dropView();
  auth.me = { kind: "person", name: auth.person.name, may: {} };
  document.documentElement.toggleAttribute("data-out", true);
  document.getElementById("view").hidden = true;
  document.getElementById("signin").hidden = true;
  document.getElementById("noaccess-login").textContent = auth.person.name;
  document.getElementById("noaccess-link").value = location.origin + personHref(auth.person.id);
  document.getElementById("noaccess").hidden = false;
  drawAccount();
  setLive(null);
  viewChanged();
}
// Ask again who is logged in and with which roles. False: nobody is, any more.
async function askSession() {
  const res = await fetch("/auth/session", { credentials: "same-origin", cache: "no-store" });
  if (res.status === 401) { signOut(notLoggedIn()); return false; }
  if (!res.ok) throw new Error("HTTP " + res.status);
  loggedIn(await res.json());
  return true;
}
// The coordinator knows the caller but won't let it read: is that because they have no role?
async function refused(message) {
  if (auth.person) {
    try {
      if (!await askSession()) return;
    } catch (e) { /* go by what the last answer said */ }
    if (auth.person && !auth.person.roles.length) { showNoAccess(); return; }
  }
  dropView();
  auth.token = null;
  showSignIn("The coordinator refused: " + message);
}
async function checkAgain() {
  const button = document.getElementById("noaccess-again"), said = document.getElementById("noaccess-said");
  button.disabled = true;
  said.textContent = "";
  try {
    if (!await askSession()) return;
    if (auth.person && auth.person.roles.length) { await begin(); document.getElementById("main").focus(); return; }
    said.textContent = "Still no role, checked at " + new Date().toLocaleTimeString("sv-SE") + ".";
  } catch (e) {
    said.textContent = "Couldn't ask the coordinator: " + e.message;
  } finally {
    button.disabled = false;
  }
  button.focus();
}
// A person's page in Admin (the hash: the Admin page keeps what it shows in its address)
const personHref = (id) => "/ui/admin#" + new URLSearchParams({ tab: "people", person: id });
async function begin() {
  const from = document.activeElement && document.getElementById("signin").contains(document.activeElement);
  if (auth.person && !auth.person.roles.length) { showNoAccess(); return; }
  try {
    auth.me = await api("GET", "/me");
  } catch (e) {
    if (e.status === 403) await refused(e.message);
    else if (e.status !== 401) showSignIn("The coordinator refused: " + e.message);
    return;
  }
  auth.ready = true;
  showView();
  if (from) document.getElementById("main").focus();  // the form they were in is gone
  follow();
  try {
    for (const s of await api("GET", "/stations")) state.labels[s.id] = s.labels || {};
    render(new Set(["all"]));
  } catch (e) { /* labels are a nicety */ }
}
function showView() {
  document.documentElement.toggleAttribute("data-out", false);
  document.getElementById("signin").hidden = true;
  document.getElementById("noaccess").hidden = true;
  document.getElementById("view").hidden = false;
  drawAccount();
  document.getElementById("admin-link").hidden = !["sessions.manage", "access.manage", "access.project", "tokens.manage", "audit.read"].some((x) => may(x, {}));
  document.getElementById("tokens-link").hidden = !(LOGIN && auth.person && may("tokens.own", {}));
  // The whole report shows every project and lab: offered only to a caller that may open it.
  const report = document.getElementById("report-link");
  if (report) report.hidden = !auth.me.report;
  // the coordinator's build, shown only to a caller with a credential (the API says it no other way)
  const footer = document.getElementById("footer");
  footer.hidden = !auth.me.version;
  if (auth.me.version) document.getElementById("build").textContent = "HIL Lab " + buildLabel(auth.me.version);
  viewChanged();
}

// A link sends a login's cookie but never a pasted token: with a token, the coordinator's own
// /report is opened by first trading the token for a short-lived cookie that opens it.
async function openReport(e) {
  const link = e.currentTarget;
  const url = new URL(link.href);
  // a login sends its own cookie; report.url elsewhere is that server's to open
  const root = /^(.*?\/report)(\/|$)/.exec(url.pathname);
  if (!auth.token || url.origin !== location.origin || !root) return;
  e.preventDefault();
  try {
    await api("POST", root[1] + "/session");
  } catch (err) {
    if (err.status !== 401) toast("Couldn't open the report: " + err.message, true);
    return;
  }
  // a middle or modified click asked for another tab; a browser that blocks it, this one
  const another = e.button === 1 || e.metaKey || e.ctrlKey || e.shiftKey;
  if (!another || !window.open(link.href, "_blank")) location.assign(link.href);
}

// "0.18.2.dev102+gca2e90364" reads as "0.18.2.dev102 · ca2e903": the release, then the commit
function buildLabel(v) {
  const m = /^(.*?)\+g([0-9a-f]{7,})/.exec(v || "");
  return m ? m[1] + " · " + m[2].slice(0, 7) : v;
}

async function copyText(text) {
  try {
    if (navigator.clipboard && window.isSecureContext) { await navigator.clipboard.writeText(text); return true; }
  } catch (e) { /* the old way, below */ }
  // plain http: the clipboard API is off, so copy from a selected field
  const area = h("textarea", { class: "offscreen", readonly: "" }, text), focused = document.activeElement;
  let copied = false;
  document.body.append(area);
  area.select();
  try { copied = document.execCommand("copy"); } catch (e) { copied = false; }
  area.remove();
  focused?.focus();
  return copied;
}
// What a bug report needs: the build, the page, the browser, the time. No name and no token.
async function copyBuild() {
  const text = [
    "HIL Lab coordinator: hillab " + auth.me.version,
    "Page: " + location.pathname,
    "Browser: " + navigator.userAgent,
    "Time: " + new Date().toISOString(),
  ].join("\n");
  const copied = await copyText(text);
  toast(copied ? "Copied the build, this page and your browser, for a bug report." : "Couldn't copy. The build is " + auth.me.version + ".", !copied);
}

// What the caller may do here: the API refuses anyway; this only draws the control disabled
function may(action, where) {
  const m = auth.me && auth.me.may[action];
  if (!m || !m.any) return false;
  if (where.lab !== undefined && m.labs !== null && !m.labs.includes(where.lab)) return false;
  if (where.project !== undefined && m.projects !== null && where.project && !m.projects.includes(where.project)) return false;
  return true;
}

// ------------------------------------------------------------------ the event stream
const LIVE = {
  live: ["Live", "Updates as the lab changes: no need to reload."],
  connecting: ["Connecting…", "Connecting to the coordinator."],
  reconnecting: ["Reconnecting…", "Lost the connection to the coordinator. What you see may be out of date."],
};
function setLive(which) {
  const el = document.getElementById("live");  // a button, so that the keyboard reaches its tip
  const [text, title] = LIVE[which] || ["", ""];
  document.getElementById("live-word").textContent = text;
  if (title) el.dataset.tip = title; else delete el.dataset.tip;
  el.dataset.state = which === "live" ? "live" : text ? "off" : "none";
  body.classList.toggle("stale", which === "reconnecting");
}
async function follow() {
  let wait = 1000;
  for (;;) {
    const ctl = new AbortController();
    stream = ctl;
    try {
      setLive(everLive ? "reconnecting" : "connecting");
      const res = await fetch("/events", { headers: headers(false), credentials: "same-origin", signal: ctl.signal, cache: "no-store" });
      if (res.status === 401) { signOut(notLoggedIn()); return; }
      if (res.status === 403) {  // their last role was taken away while the page was open
        const why = await res.json().catch(() => null);
        await refused((why && why.error) || "HTTP 403");
        return;
      }
      if (!res.ok) throw new Error("HTTP " + res.status);
      const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
      let buf = "";
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += value;
        let cut;
        while ((cut = buf.indexOf("\n\n")) >= 0) {
          const block = buf.slice(0, cut);
          buf = buf.slice(cut + 2);
          let kind = "message";
          const data = [];
          for (const line of block.split("\n")) {
            if (line.startsWith("event:")) kind = line.slice(6).trim();
            else if (line.startsWith("data:")) data.push(line.slice(5).trimStart());
          }
          if (data.length) { apply(kind, JSON.parse(data.join("\n"))); wait = 1000; }
        }
      }
    } catch (e) {
      if (ctl.signal.aborted || stream !== ctl) return;  // signed out
    }
    if (stream !== ctl) return;
    setLive("reconnecting");
    await new Promise((r) => setTimeout(r, wait));
    wait = Math.min(wait * 2, 15000);
  }
}

function apply(kind, data) {
  const changed = new Set();
  if (kind === "snapshot") {
    state.status = data.status;
    state.runs = data.runs;
    state.jobs = data.jobs;
    setLive("live");
    everLive = true;
    changed.add("all");
    if (PAGE === "lab") for (const id of Object.keys(data.status.stations)) lastEvent(id);
  } else if (!state.status) {
    return;
  } else if (kind === "station") {
    if (data.station === null) delete state.status.stations[data.id];
    else state.status.stations[data.id] = data.station;
    changed.add("station:" + data.id);
    lastEvent(data.id);
  } else if (kind === "agent") {
    if (data.agent === null) delete state.status.agents[data.name];
    else state.status.agents[data.name] = data.agent;
    changed.add("agent");
  } else if (kind === "equipment") {
    state.status.equipment = data.equipment;
    changed.add("equipment");
    if (PAGE === "equipment") loadPieceEvents();  // a change of state is a line in its history
  } else if (kind === "queue") {
    Object.assign(state.status, data);
    changed.add("queue");
  } else if (kind === "run") {
    const i = state.runs.findIndex((r) => r.id === data.run.id);
    if (i >= 0) state.runs[i] = data.run; else state.runs.unshift(data.run);
    state.runs = state.runs.slice(0, 50);
    if (state.open.has(data.run.id)) loadRunJobs(data.run.id);
    changed.add("run");
  } else if (kind === "job") {
    const list = state.jobs[data.run_id] || (state.jobs[data.run_id] = []);
    const i = list.findIndex((j) => j.id === data.job.id);
    if (i >= 0) list[i] = data.job; else list.push(data.job);
    changed.add("job");
  }
  render(changed);
}

async function lastEvent(id) {
  try {
    const ev = await api("GET", "/stations/" + sid(id) + "/events?limit=" + (PAGE === "station" ? 100 : 1));
    state.last[id] = ev;
    render(new Set(["station:" + id]));
  } catch (e) { /* shown without it */ }
}
async function loadRunJobs(runId) {
  try {
    state.runJobs[runId] = await api("GET", "/runs/" + encodeURIComponent(runId) + "/jobs");
  } catch (e) {
    state.runJobs[runId] = { error: e.message };
  }
  render(new Set(["run"]));
}

// ------------------------------------------------------------------ actions
async function act(button, method, path, data, done) {
  button.disabled = true;
  const label = button.textContent;
  button.textContent = label + "…";
  try {
    const res = await api(method, path, data);
    toast(done(res));
  } catch (e) {
    if (e.stale) toast(h("span", {}, "This needs a recent login, and yours is older. ", h("a", { href: loginAgain() }, "Log in again")), true);
    else if (e.status !== 401) toast(e.message, true);
  } finally {
    button.disabled = false;
    button.textContent = label;
  }
}
// An inline confirmation in place of the control (no browser dialogs)
const DO = {
  drain: "Take it out of use. A job running on it finishes first.",
  undrain: "Put it back in use.",
  requalify: "Run its canary several times in a row. If every run passes it goes back into use; if one fails it is quarantined.",
  cancel: "Stop this run. Queued: it leaves the queue. Running: its jobs stop and their stations run their canaries.",
  override: "Publish this run as passed, with your name and reason on it. Only when every failure was the lab's: the coordinator refuses it otherwise.",
  repro: "Rebuild this commit and run the job again on the same station, then compare the outcome, toolchain and environment with this one.",
  approve: "Let this commit's hardware jobs run. It comes from a fork's pull request: approve it only after you've read the change.",
};
// more: {word: type this word first, why: what to say in the reason box, cancelled: called when they keep things as they are}
function confirmInline(cell, question, yes, danger, withReason, run, no, more) {
  const { word, why, cancelled, quiet } = more || {};  // quiet: it would change nothing, so keeping things as they are is the main button
  const keep = Array.from(cell.childNodes);
  const opener = document.activeElement, qid = "confirm-" + (confirmInline.n = (confirmInline.n || 0) + 1);
  const reason = withReason ? h("input", { class: "input", placeholder: why || "why (shown in its history)", maxlength: 500, "aria-label": "Reason" }) : null;
  const typed = word ? h("input", { class: "input", autocomplete: "off", autocapitalize: "off", spellcheck: "false" }) : null;
  const back = () => { cell.replaceChildren(...keep); if (cell.contains(opener)) opener.focus(); };
  const ok = h("button", { class: "btn btn-small" + (danger ? " btn-danger" : quiet ? " btn-secondary" : ""), type: "button", disabled: !!word, "aria-describedby": qid }, yes);
  if (typed) typed.addEventListener("input", () => { ok.disabled = typed.value.trim().toLowerCase() !== word; });
  ok.addEventListener("click", () => { back(); run(reason ? reason.value.trim() : ""); });
  const stop = () => { back(); if (cancelled) cancelled(); };
  const block = question instanceof Node && question.matches(".change-what");  // a change summary: a box of its own
  // in a run's row, a click here is the confirmation's, not the row's (which opens its jobs)
  const keepButton = h("button", { class: "btn btn-small" + (quiet ? "" : " btn-secondary"), type: "button", onclick: stop }, no || "Back");
  cell.replaceChildren(h(block ? "div" : "span", { class: (block ? "change" : "row") + " confirming", onclick: (e) => e.stopPropagation(),
    onkeydown: (e) => { if (e.key === "Escape") { e.stopPropagation(); hideTip(); stop(); } } },
    h(block ? "div" : "span", { id: qid, class: block ? null : "small" }, question),
    typed ? h("label", { class: "field" }, h("span", {}, "Type ", h("b", {}, word), " to go on"), typed) : null, reason,
    block ? h("div", { class: "row" }, ok, keepButton) : [ok, keepButton]));
  (typed || reason || (quiet ? keepButton : ok)).focus();
}
function stationActions(id, st, wrapper) {
  const cell = wrapper || h("td", { class: "actions" });
  const allowed = may("station.operate", { lab: lab(id) });
  const path = "/stations/" + sid(id);
  if (st.state === "drained") {
    const b = h("button", { class: "btn btn-small btn-secondary", type: "button", disabled: !allowed }, "Undrain");
    b.dataset.tip = DO.undrain;
    b.addEventListener("click", () => act(b, "POST", path + "/undrain", {}, (r) => short(id) + ": " + (r.state || "back")));
    cell.append(b);
  } else {
    const b = h("button", { class: "btn btn-small btn-danger", type: "button", disabled: !allowed, title: DO.drain }, "Drain");
    b.addEventListener("click", () => confirmInline(cell, "Drain " + short(id) + "?", "Drain", true, true,
      (why) => act(b, "POST", path + "/drain", { reason: why }, (r) => short(id) + ": " + (r.state === "drained" ? "drained" : "drains after its job")), "Keep in use"));
    cell.append(b);
  }
  if (["suspect", "quarantined", "drained", "ready"].includes(st.state)) {
    const q = h("button", { class: "btn btn-small btn-secondary", type: "button", disabled: !allowed || !!st.held }, "Requalify");
    q.dataset.tip = st.held ? "On hold " + st.held + ": requalify " + heldBy(st) + " instead, under Equipment." : DO.requalify;
    q.addEventListener("click", () => act(q, "POST", path + "/requalify", undefined,
      (r) => short(id) + ": " + (r.ok === false ? "requalify failed: " + (r.message || "") : "requalified, " + (r.state || "ready"))));
    cell.append(q);
  }
  return cell;
}
// Shared equipment: drain or undrain it, and requalify it (its check, then a canary per port)
function equipmentActions(p, wrapper) {
  const cell = wrapper || h("td", { class: "actions" });
  const allowed = (p.stations || []).every((s) => may("station.operate", { lab: lab(s) }));
  const path = "/equipment/" + encodeURIComponent(p.id.replace("/", "~"));
  const name = p.id;
  if (p.state === "drained") {
    const b = h("button", { class: "btn btn-small btn-secondary", type: "button", disabled: !allowed }, "Undrain");
    b.dataset.tip = "Put it back in use. Its stations come off hold.";
    b.addEventListener("click", () => act(b, "POST", path + "/undrain", {}, (r) => name + ": " + (r.state || "back")));
    cell.append(b);
  } else {
    const b = h("button", { class: "btn btn-small btn-danger", type: "button", disabled: !allowed }, "Drain");
    b.dataset.tip = "Take it out of use. Its stations go on hold.";
    b.addEventListener("click", () => confirmInline(cell, "Drain " + name + "? Its stations go on hold.", "Drain", true, true,
      (why) => act(b, "POST", path + "/drain", { reason: why }, (r) => name + ": " + (r.state || "drained")), "Keep in use"));
    cell.append(b);
    const q = h("button", { class: "btn btn-small btn-secondary", type: "button", disabled: !allowed }, "Requalify");
    q.dataset.tip = "Check it without switching anything, then run a canary on each station behind it. If all pass, it and its stations are back in use.";
    q.addEventListener("click", () => act(q, "POST", path + "/requalify", undefined,
      (r) => name + ": " + (r.ok === false ? "requalify failed: " + ((r.steps || []).filter((x) => !x.ok).map((x) => x.message).join("; ") || r.message || "") : "requalified, " + (r.state || "ready"))));
    cell.append(q);
  }
  return cell;
}
// A run's actions, in one cell: Approve while a fork's commit waits, Cancel while it's live
const LIVE_OUTCOMES = new Set(["running", "queued", "awaiting_approval"]);
function runActions(runId, project) {
  const cell = h("td", { class: "actions" });
  const run = (state.runs || []).find((r) => r.id === runId);
  if (run && run.outcome === "awaiting_approval" && run.commit && may("approve", {})) cell.append(approveButton(cell, run));
  if (!run || LIVE_OUTCOMES.has(run.outcome)) cell.append(cancelButton(cell, runId, project));
  if (run && (run.outcome === "incomplete" || run.outcome === "failed") && !overrideOf(run) && may("override", {})) cell.append(overrideButton(cell, run));
  return cell;
}
// The index keeps a run's override as JSON text; a record has it as an object
function overrideOf(run) {
  if (!run.override) return null;
  if (typeof run.override !== "string") return run.override;
  try { return JSON.parse(run.override); } catch (e) { return { reason: run.override }; }
}
// A run the lab blocked (decision 0040, section 6): published as passed, with who and why
function overrideButton(cell, run) {
  const b = h("button", { class: "btn btn-small btn-secondary", type: "button" }, "Publish as passed");
  b.dataset.tip = DO.override;
  b.addEventListener("click", (e) => {
    e.stopPropagation();
    confirmInline(cell, "Publish this run as passed? Only if every failure was the lab's.", "Publish", false, true, (why) => {
      if (!why) { toast("Say why: the reason goes on the run.", true); return; }
      act(b, "POST", "/runs/" + encodeURIComponent(run.id) + "/override", { reason: why }, () => run.id + ": published as passed");
    }, "Keep it blocked");
  });
  return b;
}
// Run a job again (decision 0040, section 7): the same station, as hil repro does
const REPRO_FOR = new Set(["failed", "broken"]);
function reproCell(j) {
  const cell = h("td", { class: "actions" });
  if (!j.run_id || !(REPRO_FOR.has(j.status) || j.flaky) || !may("rerun", {})) return cell;
  const b = h("button", { class: "btn btn-small btn-secondary", type: "button" }, "Run again");
  b.dataset.tip = DO.repro;
  b.addEventListener("click", (e) => {
    e.stopPropagation();
    const where = j.station_id ? h("span", {}, " on ", h("span", { class: "mono" }, short(j.station_id))) : null;
    confirmInline(cell, h("span", {}, "Rebuild this commit and run the job again", where, "? The result is compared with this one."), "Run again", false, false,
      () => act(b, "POST", "/jobs/" + encodeURIComponent(j.id) + "/repro", {}, (r) => (j.key || j.id) + ": running again as " + r.run_id), "Back");
  });
  cell.append(b);
  return cell;
}
function cancelButton(cell, runId, project) {
  const b = h("button", { class: "btn btn-small btn-secondary", type: "button", disabled: !may("submit", { project }) }, "Cancel");
  b.dataset.tip = DO.cancel;
  b.addEventListener("click", (e) => {
    e.stopPropagation();
    confirmInline(cell, "Cancel " + runId + "? Running jobs stop.", "Cancel run", false, false,
      () => act(b, "POST", "/runs/" + encodeURIComponent(runId) + "/cancel", {}, (r) => runId + ": " + (r.result === "dequeued" ? "taken out of the queue" : "stopping")), "Keep running");
  });
  return b;
}
// A fork's commit (decision 0040, section 4): its hardware jobs wait for a maintainer
function approveButton(cell, run) {
  const sha = run.commit.slice(0, 10);
  const b = h("button", { class: "btn btn-small", type: "button" }, "Approve");
  b.dataset.tip = DO.approve;
  b.addEventListener("click", (e) => {
    e.stopPropagation();
    confirmInline(cell, h("span", {}, "Run the hardware jobs of ", h("span", { class: "mono" }, sha), ", from a fork? Approve it only after you've read the change."), "Approve", false, false,
      () => act(b, "POST", "/approvals", { commit: run.commit, repo: run.repo || null },
        (r) => sha + ": approved" + ((r.approved_runs || []).length > 1 ? ", " + r.approved_runs.length + " runs go ahead" : ", its run goes ahead")), "Not yet");
  });
  return b;
}

// ------------------------------------------------------------------ pages
const view = () => document.getElementById("view");
function table(head, rows, empty) {
  if (!rows.length) return h("p", { class: "empty" }, empty);
  return h("div", { class: "wrap" }, h("table", {},
    h("thead", {}, h("tr", {}, head.map((c) => {
      const [label, hint] = c.replace(/^#/, "").split("|");
      return h("th", { class: c.startsWith("#") ? "num" : null }, hint ? h("span", { class: "hint", title: hint }, label) : label);
    }))),
    h("tbody", {}, rows)));
}
// A finished run's page in the report, opened as the top bar's Report link is
function reportLinkTo(id, attrs, text) {
  const href = runHref(id);
  if (!href) return null;
  return h("a", { ...attrs, href, onclick: (e) => { e.stopPropagation(); openReport(e); }, onkeydown: (e) => e.stopPropagation(),
    onauxclick: (e) => { if (e.button === 1) openReport(e); } }, text);
}
function runLink(id) {
  return reportLinkTo(id, { class: "mono" }, id) || h("span", { class: "mono" }, id);
}
function projectOf(row) {
  if (row.project) return row.project;
  try { return JSON.parse(row.request || "{}").project || null; } catch (e) { return null; }
}

// ------------------------------------------------------------------ the lab page
// Two places, two shapes: stations are boards on benches, drawn as tiles inside their lab's
// zone; workers are machines that run code, drawn as lanes of the jobs on them. A filter (text
// and states, kept in the address) narrows the stations; a lab folds to one line.
const URGENCY = ["quarantined", "suspect", "drained", "resetting", "leased", "ready"];
const ON_HOLD = "on_hold";  // a filter key beside the states: stations behind equipment that's out
const filter = (() => {
  const p = new URLSearchParams(location.hash.slice(1));
  return { states: new Set((p.get("state") || "").split(",").filter((s) => URGENCY.includes(s) || s === ON_HOLD)), q: p.get("q") || "" };
})();
const filtering = () => filter.states.size > 0 || filter.q.trim() !== "";
function writeFilter() {
  const p = new URLSearchParams();
  if (filter.states.size) p.set("state", [...filter.states].join(","));
  if (filter.q.trim()) p.set("q", filter.q.trim());
  const s = p.toString();
  history.replaceState(null, "", s ? "#" + s : location.pathname + location.search);
}
// Which agent serves each station: its bench. A station wired to the coordinator has none.
function benchOf(st) {
  const out = {};
  for (const [name, a] of Object.entries(st.agents || {})) for (const id of a.stations || []) if (st.stations[id]) out[id] = name;
  return out;
}
function matches(id, s, bench) {
  if (filter.states.size && !filter.states.has(s.state) && !(filter.states.has(ON_HOLD) && s.held)) return false;
  const words = filter.q.toLowerCase().split(/\s+/).filter(Boolean);
  if (!words.length) return true;
  const labels = state.labels[id] || {};
  const hay = [id, bench[id] || "coordinator", s.owner || "", s.held ? "on hold " + s.held : "", ...Object.values(labels)].join(" ").toLowerCase();
  return words.every((w) => hay.includes(w));
}
const labName = (name) => name || "Local";
function folded() {
  try { return new Set(JSON.parse(localStorage.getItem("hillab-lab-folded") || "[]")); } catch (e) { return new Set(); }
}
function setFolded(name, fold) {
  const f = folded();
  if (fold) f.add(name); else f.delete(name);
  try { localStorage.setItem("hillab-lab-folded", JSON.stringify([...f])); } catch (e) { /* this page only */ }
}

// /ui?equipment=<id>, from a station on hold: the table, at that piece
const EQUIPMENT_LINK = new URLSearchParams(location.search).get("equipment");
function labMode() {
  if (EQUIPMENT_LINK) return "table";
  try { return localStorage.getItem("hillab-lab-view") === "table" ? "table" : "graph"; } catch (e) { return "graph"; }
}
function renderLab(changed) {
  const st = state.status;
  const mode = labMode();
  let shell = document.getElementById("lab-shell");
  if (!shell || shell.dataset.mode !== mode) {
    shell = labShell(mode);
    fill(view(), shell);
  } else if (mode === "table" && changed && !changed.has("all") && [...changed].every((c) => c === "agent") && document.getElementById("agents")) {
    document.getElementById("agents").replaceChildren(agentsTable(st));
    document.getElementById("workers")?.replaceChildren(workersTable(st));
    return;
  }
  labBody();
}
function labShell(mode) {
  const switcher = h("div", { class: "seg", role: "group", "aria-label": "Show the lab as" },
    ["graph", "table"].map((m) => h("button", { type: "button", class: "btn btn-small" + (m === mode ? "" : " btn-secondary"), "aria-pressed": m === mode ? "true" : "false",
      onclick: () => { try { localStorage.setItem("hillab-lab-view", m); } catch (e) { /* this page only */ } renderLab(new Set(["all"])); } },
      m === "table" ? "Table" : "Graph")));
  const search = h("input", { id: "lab-q", class: "input", type: "search", value: filter.q, placeholder: "Station, board, agent or holder",
    "aria-label": "Filter stations", autocomplete: "off", spellcheck: "false" });
  search.addEventListener("input", () => { filter.q = search.value; writeFilter(); labBody(); });
  search.addEventListener("keydown", (e) => { if (e.key === "Escape" && search.value) { e.stopPropagation(); search.value = ""; filter.q = ""; writeFilter(); labBody(); } });
  return h("div", { id: "lab-shell", "data-mode": mode },
    h("div", { class: "title-row" }, h("h1", {}, "The lab"), h("p", { id: "lab-facts", class: "facts-line" }), switcher),
    h("div", { class: "filterbar", role: "search" },
      h("label", { class: "field q" }, "Filter", search),
      h("div", { class: "field" }, h("span", { id: "lab-key-label" }, "States"),
        h("div", { id: "lab-key", class: "keyrow", role: "group", "aria-labelledby": "lab-key-label" })),
      h("p", { id: "lab-shown", class: "shown small", "aria-live": "polite" })),
    h("div", { id: "lab-body" }));
}
function clearFilter() {
  filter.states.clear();
  filter.q = "";
  const q = document.getElementById("lab-q");
  if (q) q.value = "";
  writeFilter();
  labBody();
}
// "2 stations on 1 agent", "on the coordinator", or both: the coordinator ("") is no agent
function servedBy(n, benches) {
  const agents = [...benches].filter((b) => b !== "").length;
  const where = [agents ? agents + (agents === 1 ? " agent" : " agents") : null, benches.has("") ? "the coordinator" : null].filter(Boolean);
  return n + (n === 1 ? " station on " : " stations on ") + where.join(" and ");
}
function labBody() {
  const st = state.status;
  const bench = benchOf(st);
  const all = Object.entries(st.stations);
  const shown = all.filter(([id, s]) => matches(id, s, bench));
  // facts about the whole lab, then the state toggles with their counts
  const labs = new Set(all.map(([id]) => lab(id)));
  const workers = workerAgents(st).length;
  document.getElementById("lab-facts").replaceChildren(
    labs.size + (labs.size === 1 ? " lab" : " labs"), " · ",
    stationAgents(st).length + (stationAgents(st).length === 1 ? " agent" : " agents"), " · ",
    all.length + " stations", " · ",
    workers + (workers === 1 ? " worker" : " workers"));
  const focused = document.activeElement?.dataset?.key;  // a state toggle keeps the keyboard
  const counts = {};
  for (const [, s] of all) counts[s.state] = (counts[s.state] || 0) + 1;
  document.getElementById("lab-key").replaceChildren(...URGENCY.filter((k) => counts[k] || filter.states.has(k)).map((k) => {
    const on = filter.states.has(k);
    return h("button", { type: "button", class: "keychip", "data-key": k, "aria-pressed": on ? "true" : "false",
      "aria-label": (on ? "Showing " : "Show only ") + k + " stations: " + (counts[k] || 0),
      onclick: () => { if (filter.states.has(k)) filter.states.delete(k); else filter.states.add(k); writeFilter(); labBody(); } },
      tag(k), h("b", {}, counts[k] || 0));
  }), ...(() => {
    // on hold isn't a state: a plain word, no tape, beside the states it cuts across
    const n = all.filter(([, s]) => s.held).length;
    const on = filter.states.has(ON_HOLD);
    if (!n && !on) return [];
    return [h("button", { type: "button", class: "keychip", "data-key": ON_HOLD, "aria-pressed": on ? "true" : "false",
      "aria-label": (on ? "Showing " : "Show only ") + "stations on hold: " + n, title: "Behind equipment that's quarantined or drained: no jobs until it's back.",
      onclick: () => { if (on) filter.states.delete(ON_HOLD); else filter.states.add(ON_HOLD); writeFilter(); labBody(); } },
      h("span", { class: "tag t-plain" }, "on hold"), h("b", {}, n))];
  })());
  if (focused) document.querySelector('#lab-key [data-key="' + focused + '"]')?.focus();
  const note = document.getElementById("lab-shown");
  note.replaceChildren(...(filtering()
    ? [h("span", {}, shown.length + " of " + all.length + " stations"), h("button", { type: "button", class: "linkish", onclick: clearFilter }, "Show all")]
    : []));
  const parts = labMode() === "graph" ? labMap(st, shown, bench) : labTables(st, shown);
  if (!all.length) parts.unshift(h("p", { class: "empty" }, "No stations yet."));
  else if (!shown.length) parts.unshift(h("p", { class: "empty" }, "No station matches the filter. ", h("button", { type: "button", class: "linkish", onclick: clearFilter }, "Show all stations")));
  document.getElementById("lab-body").replaceChildren(...parts);
  drawEdges();
  const row = EQUIPMENT_LINK && document.getElementById("eq-" + sid(EQUIPMENT_LINK));
  if (row) {
    row.classList.add("target");  // on every redraw: live events replace the row
    if (!labBody.scrolled) { labBody.scrolled = true; row.scrollIntoView({ block: "center" }); }  // once
  }
}

// The graph: the coordinator at the root, one trunk down the left, and a branch to every machine
// it reaches: each agent (inside its lab's zone, its stations beside it) and each worker. A
// branch is dashed blue while the link is lost. The trunk grows a row per machine, so it scales
// where a fan of curves from one point did not.
function labMap(st, shown, bench) {
  const byLab = {};
  for (const [id, s] of shown) {
    const l = (byLab[lab(id)] ||= {});
    (l[bench[id] || ""] ||= []).push([id, s]);
  }
  const totals = {};
  for (const [id, s] of Object.entries(st.stations)) {
    const t = (totals[lab(id)] ||= { n: 0, counts: {}, benches: new Set(), held: 0 });
    t.n += 1;
    if (s.held) t.held += 1;
    t.counts[s.state] = (t.counts[s.state] || 0) + 1;
    t.benches.add(bench[id] || "");
  }
  const fold = folded();
  const zones = Object.keys(byLab).sort().map((name) => {
    const t = totals[name];
    const benches = Object.keys(byLab[name]).sort((a, b) => (a === "") - (b === "") || a.localeCompare(b));
    const open = filtering() || !fold.has(name);
    const zone = h("details", { class: "labzone", open, "aria-label": "Lab " + labName(name) });
    const summary = h("summary", { "data-link": "zone" },
      h("h2", {}, labName(name)),
      h("span", { class: "labzone-sum" },
        h("span", { class: "small" }, servedBy(t.n, t.benches)),
        URGENCY.filter((k) => k !== "ready" && t.counts[k]).map((k) => h("span", { class: "count" }, tag(k), h("b", {}, t.counts[k]))),
        // folded, the lab still says its boards are on hold, and behind what
        t.held ? h("span", { class: "count", title: "Behind equipment that's quarantined or drained: no jobs until it's back." },
          h("span", { class: "tag t-plain" }, "on hold"), h("b", {}, t.held)) : null),
      h("span", { class: "fold small", "aria-hidden": "true" }));
    summary.addEventListener("click", () => { if (!filtering()) setFolded(name, zone.open); });
    zone.append(summary, h("div", { class: "benches" }, benches.map((b) => benchBlock(b, st.agents[b], byLab[name][b], st, bench))));
    return zone;
  });
  return [h("div", { class: "lgraph" },
    h("div", { class: "node coord", title: "The coordinator: it schedules every job and reaches each agent and worker." },
      h("span", { class: "kind" }, "Coordinator"), h("span", { class: "mono" }, location.host)),
    h("section", { class: "stations", "aria-labelledby": "h-stations" },
      h("div", { class: "section-head" }, h("h2", { id: "h-stations" }, "Stations"),
        h("p", { class: "small muted" }, "Boards in each lab, beside the agent that serves them.")),
      ...zones),
    computeSection(st))];
}
function benchBlock(name, a, list, st, bench) {
  const lost = a && a.link === "lost";
  const total = name ? (a.stations || []).filter((id) => st.stations[id]).length
    : Object.keys(st.stations).filter((id) => !bench[id] && lab(id) === lab(list[0][0])).length;
  list.sort((x, y) => x[0].localeCompare(y[0]));
  const wired = wiring(list.map(([id]) => id), (st.equipment || []).filter((p) => p.id.startsWith((name || "local") + "/")));
  return h("section", { class: "bench" + (lost ? " lost" : ""), "aria-label": name ? "Agent " + name : "Wired to the coordinator" },
    h("header", { class: "node agent" + (lost ? " lost" : ""), "data-link": lost ? "lost" : "ok",
      title: a ? linkNumbers(a) + (a.version ? ", version " + a.version : "") : "Stations wired to the coordinator's own machine." },
      h("span", { class: "kind" }, name ? "Agent" : "Coordinator"),
      name ? h("span", { class: "mono" }, name) : null,
      h("span", { class: "node-line" }, a ? agentHealthCell(a) : null, h("span", { class: "small muted" }, list.length === total ? total + (total === 1 ? " station" : " stations") : list.length + " of " + total)),
      a ? otherRelease(a) : null,
      equipmentLines(wired.loose)),
    h("div", { class: "wired" }, wiredStations(wired, wired.own, Object.fromEntries(list))));
}
const isOut = (p) => p.state === "quarantined" || p.state === "drained";
// How an agent's stations are wired: a frame for each set of stations that share equipment,
// nested as the hubs are. Every piece is somewhere: in the title of the frame around its
// stations (a hub, its port and the next hub often have the same ones), in "own" under its only
// station, or in "loose" when no frame fits, because it has no station or its stations cross
// another frame's (a plug across two hubs).
function wiring(ids, pieces) {
  const byId = Object.fromEntries(pieces.map((p) => [p.id, p]));
  // from the top piece down to p, so that sorting by it lists each chain in order
  const path = (p) => { const up = [p]; for (let b = byId[p.behind]; b && !up.includes(b); b = byId[b.behind]) up.unshift(b); return up.map((x) => x.id).join("\n"); };
  const sets = new Map();
  const loose = [];
  for (const p of [...pieces].sort((a, b) => (path(a) < path(b) ? -1 : 1))) {
    if (!(p.stations || []).length) { loose.push(p); continue; }
    const key = [...p.stations].sort().join("\n");
    if (!sets.has(key)) sets.set(key, { stations: p.stations, pieces: [] });
    sets.get(key).pieces.push(p);
  }
  const own = {};
  for (const s of sets.values()) if (s.stations.length === 1) own[s.stations[0]] = s.pieces;
  const shared = [...sets.values()].filter((s) => s.stations.length > 1).sort((a, b) => b.stations.length - a.stations.length);
  const drawn = new Set();
  const place = (inside, rest) => {
    const left = new Set(inside);
    const groups = [];
    rest.forEach((s, i) => {
      const mine = ids.filter((id) => s.stations.includes(id));
      if (drawn.has(s) || !mine.length || !mine.every((id) => left.has(id))) return;
      drawn.add(s);
      mine.forEach((id) => left.delete(id));
      groups.push({ pieces: s.pieces, ...place(mine, rest.slice(i + 1)) });
    });
    return { stations: [...left], groups };
  };
  const top = place(ids, shared);
  for (const s of shared) if (!drawn.has(s) && ids.some((id) => s.stations.includes(id))) loose.push(...s.pieces);
  return { ...top, own, loose };
}
function pieceTip(p) {
  const n = (p.stations || []).length;
  return [p.id, p.name, p.detail, n + (n === 1 ? " station" : " stations") + " behind it" + (isOut(p) ? ", on hold" : "")].filter(Boolean).join(" · ");
}
// Pieces in a line, each a link: "hub:1-1 port #2 › hub:1-1.2". A port whose hub is beside it,
// or is the frame it's in, says its number only. A piece that isn't behind the one before it
// starts a new line. A ready piece is plain; any other state carries its tape and its word.
function pieceChain(pieces, outer) {
  const lines = [];
  pieces.forEach((p, i) => {
    const prev = pieces[i - 1];
    const port = /\/hub-port:(.+)#(\w+)$/.exec(p.id);
    const near = p.behind && ((prev && prev.id === p.behind) || outer.some((o) => o.id === p.behind));
    const short = port && near && p.behind.endsWith("/hub:" + port[1]);
    if (!i || p.behind !== prev.id) lines.push(h("span", { class: "chain" }));
    else if (!short) lines[lines.length - 1].append(h("span", { class: "muted", "aria-hidden": "true" }, "›"));
    lines[lines.length - 1].append(h("a", { href: pieceHref(p.id), title: pieceTip(p), "aria-label": p.id },
      short ? h("span", { class: "mono piece" }, "port #" + port[2]) : pieceId(p.id, false)));
    if (p.name) lines[lines.length - 1].append(h("span", { class: "small muted" }, p.name));
    if (p.state !== "ready") lines[lines.length - 1].append(tag(p.state, null, EQUIPMENT_HELP[p.state]));
  });
  return lines;
}
// Stations on their own, then each frame around the stations that share its equipment
function wiredStations({ stations, groups }, own, byId, outer = []) {
  return [stations.length ? h("ul", { class: "tiles" }, stations.map((id) => h("li", {}, stationTile(id, byId[id]),
      own[id] ? h("div", { class: "own" }, pieceChain(own[id], outer)) : null))) : null,
    ...groups.map((g) => h("div", { class: "hub", role: "group", "aria-label": "Behind " + g.pieces.map((p) => p.id).join(", ") },
      h("div", { class: "hub-id" }, pieceChain(g.pieces, outer)),
      wiredStations(g, own, byId, g.pieces)))];
}
// Equipment on this agent that no frame fits and no station has to itself
function equipmentLines(loose) {
  if (!loose.length) return null;
  return h("div", { class: "equipment" }, h("span", { class: "kind" }, "Equipment"),
    h("ul", {}, loose.map((p) => h("li", { title: pieceTip(p) },
      h("a", { href: pieceHref(p.id) }, pieceId(p.id, true)), tag(p.state, null, EQUIPMENT_HELP[p.state])))));
}
function stationTile(id, s) {
  const labels = state.labels[id] || {};
  const last = (state.last[id] || [])[0];
  const tip = [labels.board, "health " + stationHealth(s), s.owner ? "held by " + s.owner : null, s.held, last ? "last: " + last.kind + ", " + ago(last.at) : null]
    .filter(Boolean).join(" · ");
  return h("a", { class: "tile st-" + s.state, href: "/ui/stations/" + sid(id), title: tip },
    h("span", { class: "mono name" }, short(id)),
    h("span", { class: "sub" }, h("span", { class: "small muted board" }, s.owner && s.state === "leased" ? s.owner : labels.board || ""),
      s.state === "ready" ? null : tag(s.state)),
    s.held ? h("span", { class: "hold small" }, h("b", {}, "on hold"), " · ", pieceId(heldBy(s), false)) : null);
}
// Held by its equipment, not its own fault: a plain word, never the equipment's tape
function onHold(s) {
  return h("span", { class: "tag t-plain", title: "On hold " + s.held + ". No jobs until it's back." }, "on hold");
}

// Workers: what each takes, and the builds and tests running on it now. Work an agent with
// stations or the coordinator runs itself gets a lane too, while it runs.
function computeSection(st) {
  const work = runningWork();
  const lanes = [];
  if ((work[""] || []).length) lanes.push(lane("", null, "Builds and tests the coordinator runs itself", work[""]));
  for (const [name, a] of workerAgents(st)) lanes.push(lane(name, a, takes(a), work[name] || []));
  for (const [name, a] of stationAgents(st)) if ((work[name] || []).length) lanes.push(lane(name, a, "Serves stations; running work too", work[name]));
  return h("section", { class: "compute", "aria-labelledby": "h-workers" },
    h("div", { class: "section-head" }, h("h2", { id: "h-workers" }, "Workers"),
      h("p", { class: "small muted" }, "Machines that build and run tests and simulations. They serve no station.")),
    lanes.length ? h("ul", { class: "lanes" }, lanes)
      : h("p", { class: "empty" }, "No workers registered: the coordinator builds and runs tests itself."));
}
function lane(name, a, what, jobs) {
  const lost = a && a.link === "lost";
  return h("li", { class: "lane" + (lost ? " lost" : "") },
    h("div", { class: "lane-id", "data-link": lost ? "lost" : "ok" }, h("span", { class: "kind" }, name ? (a && (a.stations || []).length ? "Agent" : "Worker") : "Coordinator"),
      name ? h("span", { class: "mono" }, name) : null, a ? agentHealthCell(a) : null),
    h("div", { class: "lane-takes small muted" }, what, a ? otherRelease(a) : null),
    h("ul", { class: "lane-jobs" }, jobs.length
      ? jobs.map(([runId, j]) => {
        const { name: n, about } = jobLabel(runId, j);
        return h("li", {}, h("a", { class: "jobchip", href: "/ui/queue", title: j.id + " in run " + runId }, tag("running"), h("span", { class: "mono" }, n), h("span", { class: "small muted" }, about)));
      })
      : h("li", { class: "small muted idle" }, "idle")));
}

function drawEdges() {
  const g = document.querySelector(".lgraph");
  if (!g) return;
  g.querySelector(":scope > svg.edges")?.remove();
  if (getComputedStyle(g).getPropertyValue("--trunk").trim() === "off") return;  // stacked: the order says it
  const box = g.getBoundingClientRect();
  const c = g.querySelector(".node.coord").getBoundingClientRect();
  const x = c.left - box.left + 20;
  const taps = [];
  for (const el of g.querySelectorAll("[data-link]")) {
    const zone = el.matches("summary") ? el.parentElement : null;
    if (zone ? zone.open : el.closest("details:not([open])")) continue;  // open: its agents branch; folded: the lab does
    const r = el.getBoundingClientRect();
    if (!r.width) continue;
    const left = zone ? zone.getBoundingClientRect().left : r.left - (el.classList.contains("lane-id") ? 8 : 0);
    taps.push({ y: Math.round(r.top - box.top + Math.min(r.height / 2, 22)), x2: left - box.left, kind: el.dataset.link });
  }
  if (!taps.length) return;
  const NS = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(NS, "svg");
  svg.setAttribute("class", "edges");
  svg.setAttribute("aria-hidden", "true");
  const line = (d, cls) => { const p = document.createElementNS(NS, "path"); p.setAttribute("d", d); p.setAttribute("class", cls); svg.append(p); };
  line(`M${x},${c.bottom - box.top} V${taps[taps.length - 1].y}`, "trunk");
  for (const t of taps) {
    line(`M${x},${t.y} H${t.x2}`, "branch " + t.kind);
    line(`M${x - 4},${t.y - 4} h8 v8 h-8 z`, "joint " + t.kind);
  }
  g.prepend(svg);
}
if (PAGE === "lab") {
  let queued = false;
  const redraw = () => { if (queued) return; queued = true; requestAnimationFrame(() => { queued = false; drawEdges(); }); };
  new ResizeObserver(redraw).observe(document.getElementById("view"));
  document.fonts?.ready.then(redraw);
}

// The table: each lab's stations, then the agents and the workers
function labTables(st, shown) {
  const byLab = {};
  for (const [id, s] of shown) (byLab[labName(lab(id))] ||= []).push([id, s]);
  const zones = Object.keys(byLab).sort().map((name) => {
    const rows = byLab[name].sort((a, b) => a[0].localeCompare(b[0])).map(([id, s]) => {
      const last = (state.last[id] || [])[0];
      const labels = state.labels[id] || {};
      return h("tr", { id: "st-" + sid(id) },
        h("td", {}, h("a", { href: "/ui/stations/" + sid(id), class: "mono" }, short(id))),
        h("td", {}, tag(s.state), s.held ? [" ", onHold(s)] : null),
        h("td", { class: "small muted" }, labels.board || ""),
        h("td", { class: "num mono" }, stationHealth(s)),
        h("td", { class: "small" }, s.owner || ""),
        h("td", { class: "small muted" }, last ? [last.kind, " · ", ago(last.at)] : ""),
        stationActions(id, s));
    });
    return h("section", { class: "zone", "aria-label": "Lab " + name },
      h("h2", {}, name, h("small", {}, byLab[name].length + (byLab[name].length === 1 ? " station" : " stations"))),
      table(["Station", "State|Point at a state, or tab to it, to see what it means.", "Board", "#Health|" + STATION_HEALTH_HELP, "Held by|The job, check (canary, requalify) or person using it now.", "Last event", ""], rows, "No stations."));
  });
  return [...zones,
    h("div", { class: "section-head" }, h("h2", {}, "Equipment"),
      h("p", { class: "small muted" }, "Hubs, ports and plugs several stations share. While one is quarantined or drained, the stations behind it are on hold.")),
    h("div", { id: "equipment" }, equipmentTable(st)),
    h("div", { class: "title-row h2-row" }, h("h2", {}, "Agents"), detailsToggle()),
    h("div", { id: "agents" }, agentsTable(st)),
    h("h2", {}, "Workers"),
    h("div", { id: "workers" }, workersTable(st))];
}

// Shared equipment: what it is, its state, why, and the stations behind it. What to fix comes
// first; a piece behind one that's out says so, since that one is what to fix.
const EQUIPMENT_ORDER = ["quarantined", "drained", "suspect", "ready"];
function equipmentTable(st) {
  const all = st.equipment || [];
  const byId = Object.fromEntries(all.map((p) => [p.id, p]));
  const cover = (p) => { for (let b = byId[p.behind]; b; b = byId[b.behind]) if (isOut(b)) return b; return null; };
  const rank = (p) => (cover(p) ? EQUIPMENT_ORDER.indexOf("ready") : EQUIPMENT_ORDER.indexOf(p.state));
  const list = [...all].sort((a, b) => rank(a) - rank(b) || a.id.localeCompare(b.id));
  const rows = list.map((p) => h("tr", { id: "eq-" + sid(p.id) },
    h("td", {}, h("a", { href: pieceHref(p.id) }, pieceId(p.id, true)), p.name ? h("div", { class: "small muted" }, p.name) : null),
    h("td", {}, tag(p.state, null, EQUIPMENT_HELP[p.state])),
    h("td", { class: "small" }, (p.stations || []).map(short).join(", ")),
    h("td", { class: "small muted" }, [p.detail, cover(p) ? "behind " + cover(p).id + ", " + cover(p).state : null].filter(Boolean).join(" · ")),
    h("td", { class: "small muted" }, p.since ? ago(p.since) : ""),
    equipmentActions(p)));
  return table(["Equipment|A hub, hub port or power plug several stations share.", "State", "Stations behind it|On hold while it's quarantined or drained.", "Why", "Since", ""], rows, "No shared equipment. A station's power driver or the inventory names what it sits behind.");
}

function linkDetails() {
  try { return localStorage.getItem("hillab-link-details") === "1"; } catch (e) { return false; }
}
function detailsToggle() {
  const on = linkDetails();
  return h("button", { type: "button", class: "linkish small", "aria-pressed": on ? "true" : "false",
    onclick: () => {
      try { if (on) localStorage.removeItem("hillab-link-details"); else localStorage.setItem("hillab-link-details", "1"); } catch (e) { /* this page only */ }
      labBody();
    } }, on ? "Hide link details" : "Link details");
}

const stationAgents = (st) => Object.entries(st.agents || {}).filter(([, a]) => (a.stations || []).length || !(a.builds || a.runs))
  .sort((a, b) => a[0].localeCompare(b[0]));
// Under an agent's name when it runs another release than the coordinator: a fact, not a status
function otherRelease(a) {
  return a.other_release ? h("div", { class: "small muted", title: "Upgrade the coordinator, agents and workers together." },
    "HIL Lab " + buildLabel(a.version) + ", not the coordinator's release") : null;
}
function agentsTable(st) {
  const more = linkDetails();
  const agents = stationAgents(st).map(([name, a]) => {
    const q = a.quality || {};
    return h("tr", {},
      h("td", {}, h("span", { class: "mono" }, name), otherRelease(a)),
      h("td", {}, agentHealthCell(a)),
      h("td", { class: "num" }, (a.stations || []).length),
      h("td", { class: "small muted" }, a.last_seen_s !== undefined ? Math.round(a.last_seen_s) + " s ago" : ""),
      more ? [
        h("td", { class: "num mono" }, q.measured ? ms(q.rtt_ewma_ms) : "—"),
        h("td", { class: "num mono" }, q.measured ? ms(q.jitter_ms) : "—"),
        h("td", { class: "num mono" }, q.measured ? pct(q.loss || 0) : "—"),
        h("td", { class: "mono small" }, a.version || ""),
      ] : null);
  });
  const head = ["Agent|A machine that serves stations to this coordinator.", "Health|" + AGENT_HEALTH_HELP, "#Stations", "Last contact"];
  if (more) head.push("#Round trip|Smoothed time for a ping to the agent and back.", "#Jitter|How much the round trip varies.", "#Loss|Pings with no answer, recently.", "Version");
  return table(head, agents, "No agents: every station is wired to the coordinator.");
}

// Workers (decision 0026): machines that build and run tests and simulations but serve no
// station. What runs on them takes no station, so the lab shows it on the worker instead.
const workerAgents = (st) => Object.entries(st.agents || {}).filter(([, a]) => !(a.stations || []).length && (a.builds || a.runs))
  .sort((a, b) => a[0].localeCompare(b[0]));
function takes(a) {
  const out = [];
  if ((a.builds || []).length) out.push("builds " + a.builds.join(", "));
  if ((a.runs || []).length) out.push("runs " + a.runs.join(", "));
  if (a.sandbox) out.push(a.sandbox + " sandbox");
  if (a.untrusted_only) out.push("untrusted only");
  return out.join(" · ");
}
// The jobs running now, by where their code runs: a worker or build agent by name, "" for the
// coordinator itself. A hardware test run by the coordinator shows on its station instead.
function runningWork() {
  const running = new Set(state.status.running || []);
  const by = {};
  for (const [runId, jobs] of Object.entries(state.jobs || {})) {
    if (!running.has(runId)) continue;
    for (const j of jobs) {
      if (j.state !== "running" || (j.station && !j.agent)) continue;
      (by[j.agent || ""] ||= []).push([runId, j]);
    }
  }
  for (const list of Object.values(by)) list.sort((a, b) => (a[0] + a[1].id).localeCompare(b[0] + b[1].id));
  return by;
}
function jobLabel(runId, j) {
  const [kind, ...rest] = (j.id || "").split(":");
  const run = (state.runs || []).find((r) => r.id === runId);
  return { name: rest.join(":") || j.id, about: [kind, run && projectOf(run)].filter(Boolean).join(" · ") };
}
// The report has a page for a run once it has finished: no link before that
function runHref(id) {
  const run = (state.runs || []).find((r) => r.id === id);
  return REPORT && run && run.outcome && !LIVE_OUTCOMES.has(run.outcome) ? REPORT + "/runs/" + encodeURIComponent(id) + ".html" : null;
}
function workersTable(st) {
  const work = runningWork();
  const rows = workerAgents(st).map(([name, a]) => h("tr", {},
    h("td", {}, h("span", { class: "mono" }, name), otherRelease(a)),
    h("td", {}, agentHealthCell(a)),
    h("td", { class: "small muted" }, takes(a)),
    h("td", { class: "small" }, (work[name] || []).length
      ? h("ul", { class: "jobs" }, work[name].map(([runId, j]) => {
        const { name: n, about } = jobLabel(runId, j);
        return h("li", {}, tag("running"), " ", h("a", { href: "/ui/queue", class: "mono", title: j.id + " in run " + runId }, n), " ", h("span", { class: "muted" }, about));
      }))
      : h("span", { class: "muted" }, "idle")),
    h("td", { class: "small muted" }, a.last_seen_s !== undefined ? Math.round(a.last_seen_s) + " s ago" : "")));
  return table(["Worker|A machine that builds, or runs tests and simulations, for this coordinator. It serves no station.", "Health|" + AGENT_HEALTH_HELP,
    "Takes|The builds and jobs it accepts.", "Running now|Builds and tests running on it, linked to the Queue page.", "Last contact"], rows, "No workers registered: the coordinator builds and runs tests itself.");
}

// Facts beside a job's status (decision 0024): neutral tags, never a status colour.
function jobNotes(j) {
  const out = [];
  if (j.muted) out.push(h("span", { class: "tag t-plain", title: `A known issue in the plan (${j.muted}). Recorded as failed; gates count it neither way until the entry expires.` }, "muted"));
  if (j.flaky) {
    const ev = (j.flaky_evidence || []).map((e) => e.startsWith("attempt") ? e : "run " + e.slice(-8)).join(", ");
    out.push(h("span", { class: "tag t-plain", title: "Passed and failed on the same commit" + (ev ? ": " + ev : "") + "." }, "flaky"));
  }
  if (j.retried_pass) out.push(h("span", { class: "tag t-plain", title: "Failed, then passed when the test's retries ran it again." }, "passed on retry"));
  return out;
}
const JOB_HEAD = ["Job", "Status", "Where|The station, agent or worker it ran on.", "#Attempts|A job a station failed is retried on another station.", "Reason"];
// A job's row, and under it its evidence when opened (decision 0040, section 5). On Runs a job
// is its index row (id j_…); on the Queue it's folded from the run's log, keyed by its key,
// and opens once it has finished and its record exists.
const FINISHED = new Set(["passed", "failed", "broken", "skipped", "error", "incomplete"]);
function jobRows(jobs, runId) {
  const out = [];
  for (const j of jobs) {
    const status = j.state || j.status || "queued";
    const key = j.key || j.id;
    const canOpen = !!runId && FINISHED.has(status);
    const open = canOpen && state.openJob.has(runId + " " + key);
    const name = canOpen
      ? h("button", { type: "button", class: "linkish mono", "aria-expanded": open ? "true" : "false",
        onclick: (e) => { e.stopPropagation(); toggleJob(runId, key, j); } }, key)
      : key;
    out.push(h("tr", { class: open ? "sel" : null },
      h("td", { class: "mono" }, name),
      h("td", {}, tag(status), ...jobNotes(j)),
      h("td", { class: "mono small" }, j.station || j.station_id || j.agent || ""),
      h("td", { class: "num" }, j.attempt ?? j.attempts ?? ""),
      h("td", { class: "small muted" }, j.reason || j.detail || j.retry || ""),
      j.run_id ? reproCell(j) : null));
    if (open) out.push(h("tr", { class: "evidence-row" }, h("td", { colspan: j.run_id ? 6 : 5 }, evidenceView(runId, key))));
  }
  return out;
}
function toggleJob(runId, key, j) {
  const k = runId + " " + key;
  if (state.openJob.has(k)) state.openJob.delete(k);
  else { state.openJob.add(k); if (!state.evidence[k]) loadEvidence(runId, key, j); }
  redraw();
}
const redraw = () => render(new Set(["all"]));
const jobPath = (id) => "/jobs/" + encodeURIComponent(id);
async function loadEvidence(runId, key, j) {
  const k = runId + " " + key;
  const ev = state.evidence[k] = { loading: true, records: {}, files: {}, texts: {} };
  try {
    let id = j.run_id ? j.id : null;  // a Queue row: find its id in the run's jobs
    if (!id) {
      const rows = await api("GET", "/runs/" + encodeURIComponent(runId) + "/jobs");
      const row = rows.find((r) => r.key === key);
      if (!row) throw new Error("This job has no record yet.");
      id = row.id; j = row;
    }
    ev.id = id;
    const n = Number(j.attempts || j.attempt || 1);
    const recs = await Promise.all(Array.from({ length: n }, (_, i) =>
      api("GET", jobPath(id) + "/record?attempt=" + (i + 1)).catch(() => null)));
    recs.forEach((r, i) => { if (r) ev.records[i + 1] = r; });
    ev.attempt = n;
    ev.loading = false;
    await pickAttempt(k, n);
  } catch (e) {
    ev.loading = false;
    ev.error = e.message;
    redraw();
  }
}
// The console log first: it's what a failure is read from
function defaultFile(files) {
  return files.find((f) => /console[^/]*\.log$/.test(f)) || files.find((f) => f.endsWith(".log")) || files[0] || null;
}
async function pickAttempt(k, n) {
  const ev = state.evidence[k];
  ev.attempt = n;
  if (!ev.files[n]) {
    try {
      const got = await api("GET", jobPath(ev.id) + "/attachments?attempt=" + n);
      ev.files[n] = (got.attachments || []).filter((f) => f !== "attempt-spec.json");
    } catch (e) { ev.files[n] = []; }
  }
  await pickFile(k, defaultFile(ev.files[n]));
}
const LOG_TAIL = 2000;
// Fetched with the page's credential and shown as text, never linked or put in a frame: a test
// wrote it, so it never runs here. Not text (a NUL in its first 4 KiB): offered as a download.
async function pickFile(k, name) {
  const ev = state.evidence[k];
  ev.file = name;
  const tk = ev.attempt + "/" + name;
  if (name && !ev.texts[tk]) {
    ev.texts[tk] = { loading: true };
    redraw();
    try {
      const res = await fetch(jobPath(ev.id) + "/attachments/" + name.split("/").map(encodeURIComponent).join("/") + "?attempt=" + ev.attempt,
        { headers: headers(false), credentials: "same-origin", cache: "no-store" });
      if (!res.ok) throw new Error("HTTP " + res.status);
      const buf = await res.arrayBuffer();
      const head = new Uint8Array(buf, 0, Math.min(4096, buf.byteLength));
      if (head.includes(0)) ev.texts[tk] = { binary: true, blob: new Blob([buf]), size: buf.byteLength };
      else {
        const lines = new TextDecoder().decode(buf).replace(/\n$/, "").split("\n");
        ev.texts[tk] = { lines, size: buf.byteLength };
      }
    } catch (e) { ev.texts[tk] = { error: e.message }; }
  }
  redraw();
}
// A record's value is in SI base units: 0.000117 s reads as 117 µs (the exact value in the tip)
const SI = [[1e9, "G"], [1e6, "M"], [1e3, "k"], [1, ""], [1e-3, "m"], [1e-6, "µ"], [1e-9, "n"]];
function siValue(v, unit) {
  if (v === null || v === undefined) return "—";
  if (typeof v !== "number" || !Number.isFinite(v)) return String(v) + (unit ? " " + unit : "");
  if (!unit || v === 0) return String(Number(v.toPrecision(4)));
  const [f, p] = SI.find(([f]) => Math.abs(v) >= f) || SI[SI.length - 1];
  return String(Number((v / f).toPrecision(4))) + " " + p + unit;
}
const kb = (n) => n < 1024 ? n + " B" : n < 1048576 ? (n / 1024).toFixed(1) + " KB" : (n / 1048576).toFixed(1) + " MB";
function evidenceView(runId, key) {
  const k = runId + " " + key;
  const ev = state.evidence[k];
  if (!ev || ev.loading) return h("p", { class: "empty" }, "Loading…");
  if (ev.error) return h("p", { class: "empty" }, ev.error);
  const rec = ev.records[ev.attempt];
  const n = Object.keys(ev.records).length ? Math.max(...Object.keys(ev.records).map(Number)) : ev.attempt;
  // the attempts: each its status and where it ran; a station's fault moves a job to another
  const attempts = n > 1 ? h("div", { class: "seg attempts", role: "group", "aria-label": "Attempts" },
    Array.from({ length: n }, (_, i) => {
      const a = i + 1, r = ev.records[a];
      return h("button", { type: "button", class: "btn btn-small" + (a === ev.attempt ? "" : " btn-secondary"), "aria-pressed": a === ev.attempt ? "true" : "false",
        onclick: () => pickAttempt(k, a) }, "Attempt " + a, r ? [" ", tag(r.status)] : null, r && r.station_id ? h("span", { class: "mono small" }, " " + short(r.station_id)) : null);
    })) : null;
  const diags = rec && rec.diagnoses.length ? h("ul", { class: "diagnoses" }, rec.diagnoses.map((d) => h("li", {},
    h("span", { class: d.kind === "station" ? "diagnosis" : "diagnosis plain", title: d.kind === "station" ? "The lab's fault, not the code's." : null }, d.code),
    d.message ? " " + d.message : ""))) : null;
  const measures = rec ? rec.phases.flatMap((p) => p.measurements.map((m) => [p, m])) : [];
  const mtable = measures.length ? table(["Measurement", "#Value", "Outcome"], measures.map(([p, m]) => h("tr", {},
    h("td", { class: "mono" }, p.name + "." + m.name),
    h("td", { class: "num mono", title: m.value === null || m.value === undefined ? null : String(m.value) + (m.unit ? " " + m.unit : "") }, siValue(m.value, m.unit)),
    h("td", {}, m.outcome === "pass" ? tag("passed") : m.outcome === "fail" ? tag("failed") : h("span", { class: "muted small" }, m.outcome)))), "") : null;
  const files = ev.files[ev.attempt];
  const picker = files && files.length ? h("div", { class: "files", role: "group", "aria-label": "Files" },
    files.map((f) => h("button", { type: "button", class: "linkish mono small", "aria-pressed": f === ev.file ? "true" : "false",
      onclick: () => pickFile(k, f) }, f.replace(/^attachments\//, "")))) : h("p", { class: "empty" }, files ? "No files recorded for this attempt." : "Loading files…");
  const t = ev.file && ev.texts[ev.attempt + "/" + ev.file];
  let body = null;
  if (t && t.loading) body = h("p", { class: "empty" }, "Loading…");
  else if (t && t.error) body = h("p", { class: "empty" }, "Couldn't load " + ev.file + ": " + t.error);
  else if (t && t.binary) {
    const a = h("a", { class: "btn btn-small btn-secondary", href: URL.createObjectURL(t.blob), download: ev.file.split("/").pop() }, "Download");
    body = h("p", {}, h("span", { class: "muted small" }, "Not text (" + kb(t.size) + "). "), a);
  } else if (t) {
    const all = ev.all === ev.attempt + "/" + ev.file;
    const shown = all ? t.lines : t.lines.slice(-LOG_TAIL);
    const tk = ev.attempt + "/" + ev.file;
    const pre = h("pre", { class: "evidence", tabindex: 0, "aria-label": ev.file, onscroll: () => { (ev.scroll ||= {})[tk] = pre.scrollTop; } }, shown.join("\n"));
    // at the end first (a failure is there); a live redraw keeps where the reader scrolled to
    requestAnimationFrame(() => { pre.scrollTop = ev.scroll?.[tk] ?? pre.scrollHeight; });
    body = [t.lines.length > shown.length ? h("p", { class: "small muted" }, "The last " + LOG_TAIL + " of " + t.lines.length + " lines. ",
      h("button", { type: "button", class: "linkish", onclick: () => { ev.all = ev.attempt + "/" + ev.file; redraw(); } }, "Show all")) : null, pre];
  }
  const report = reportLinkTo(runId, { class: "small" }, "This run in the report");
  return h("div", { class: "evidence-panel" }, attempts,
    // the record's message, unless a diagnosis below already says it
    rec && rec.message && !rec.diagnoses.some((d) => d.message && rec.message.includes(d.message)) ? h("p", { class: "small" }, rec.message) : null, diags, mtable, picker, body, report);
}
function renderQueue() {
  const st = state.status;
  const running = new Set(st.running || []);
  const rows = (st.queue || []).map((q) => h("tr", {},
    h("td", {}, runLink(q.run_id)),
    h("td", {}, tag(running.has(q.run_id) ? "running" : q.state === "running" ? "running" : "queued")),
    h("td", {}, projectOf(q) || ""),
    h("td", { class: "num" }, q.priority),
    h("td", { class: "small muted" }, ago(q.enqueued_at)),
    runActions(q.run_id, projectOf(q))));
  const live = Object.entries(state.jobs).filter(([r]) => running.has(r)).map(([runId, jobs]) =>
    h("div", { class: "panel" }, h("h3", {}, runLink(runId)),
      table(JOB_HEAD, jobRows(jobs, runId), "No jobs started yet.")));
  const leases = (st.leases || []).map((l) => h("tr", {},
    h("td", { class: "mono" }, l.station_id),
    h("td", { class: "small" }, l.owner || ""),
    h("td", { class: "mono small" }, l.job_id || ""),
    h("td", { class: "small muted" }, ago(l.granted_at)),
    h("td", { class: "small muted" }, l.expires_at ? "until " + new Date(l.expires_at * 1000).toLocaleTimeString() : "")));
  fill(view(), 
    h("div", { class: "title-row" }, h("h1", {}, "Queue")),
    table(["Run", "State", "Project", "#Priority|Higher runs first: release, interactive, pr, nightly, background.", "Queued", ""], rows, "Nothing queued or running."),
    h("h2", {}, "Running jobs"), ...(live.length ? live : [h("p", { class: "empty" }, "Nothing is running.")]),
    h("h2", {}, "Leases"),
    table(["Station", "Held by", "Job", "Granted", "Ends"], leases, "No station is leased by a person."));
}

// The CI job that started a run (hil submit). The coordinator checked the URL when it came
// in; an http(s) one only, all the same, and a click on it doesn't open the row.
function ciLink(r) {
  if (!r.ci_url || !/^https?:\/\//.test(r.ci_url)) return null;
  return [" ", h("a", { href: r.ci_url, rel: "noopener noreferrer", title: "The CI job that started this run",
    onclick: (e) => e.stopPropagation(), onkeydown: (e) => e.stopPropagation() }, "CI job")];
}
function renderRuns() {
  const rows = [];
  for (const r of state.runs) {
    const open = state.open.has(r.id);
    const tr = h("tr", { class: open ? "sel" : null, tabindex: 0, "aria-expanded": open ? "true" : "false" },
      h("td", {}, runLink(r.id)),
      h("td", {}, tag(r.outcome || "unknown"), overrideOf(r) ? h("span", { class: "tag t-plain",
        title: "Published as passed by " + (overrideOf(r).by || "someone") + ": " + (overrideOf(r).reason || "") }, "overridden") : null,
        r.trigger === "import" ? h("span", { class: "tag t-plain",
          title: "Results imported from a JUnit file: they ran in your CI, with no station and no lab diagnosis" }, "imported") : null),
      h("td", {}, r.project || ""),
      h("td", { class: "mono small" }, [r.ref, r.commit && r.commit.slice(0, 10)].filter(Boolean).join("@")),  // an imported run may have no ref
      h("td", { class: "small" }, r.event || "", ciLink(r)),
      h("td", { class: "small muted" }, ago(r.started_at)),
      runActions(r.id, undefined));  // r.project is the plan's name
    const toggle = () => {
      if (state.open.has(r.id)) state.open.delete(r.id);
      else { state.open.add(r.id); loadRunJobs(r.id); }
      renderRuns();
    };
    tr.addEventListener("click", toggle);
    tr.addEventListener("keydown", (e) => { if (e.key === "Enter") toggle(); });
    rows.push(tr);
    if (open) {
      const jobs = state.runJobs[r.id];
      const inner = !jobs ? h("p", { class: "empty" }, "Loading…")
        : jobs.error ? h("p", { class: "empty" }, jobs.error)
        : table([...JOB_HEAD, ""], jobRows(jobs, r.id), "No jobs recorded yet.");
      rows.push(h("tr", { class: "detail" }, h("td", { colspan: 7 }, inner)));
    }
  }
  fill(view(), 
    h("div", { class: "title-row" }, h("h1", {}, "Recent runs")),
    REPORT ? null : h("p", { class: "muted small" }, "Set report.url in the coordinator's config to link each finished run to its report."),
    table(["Run", "Outcome|Point at an outcome, or tab to it, to see what it means.", "Project", "Ref|The branch or pull request, @ the commit.", "Event|What started it: push, pr, nightly, manual. A run a CI job submitted links to that job.", "Started", ""], rows, "No runs yet."));
}

// A station event in words: "drain->drained" is "drained"; "hold_end" is "hold end"
const eventWord = (kind) => (kind || "").split("->").pop().replace(/_/g, " ");
function renderStation() {
  const id = STATION;
  const s = state.status.stations[id];
  if (!s) {
    fill(view(), h("h1", {}, short(id)), h("p", { class: "empty" }, "No such station, or not one you may see."));
    return;
  }
  if (!state.last[id]) lastEvent(id);
  const labels = state.labels[id] || {};
  const stateCell = h("span", { class: "st-" + s.state }, ["quarantined", "drained"].includes(s.state) ? h("b", {}, s.state) : s.state);
  const acts = stationActions(id, s, h("div", { class: "row" }));
  const history = (state.last[id] || []).map((e) => h("tr", {},
    h("td", { class: "small muted" }, ago(e.at)),
    h("td", { title: e.kind }, eventWord(e.kind)),
    h("td", { class: "mono small" }, e.job_id || ""),
    h("td", { class: "small" }, e.detail || "")));
  fill(view(), 
    h("div", { class: "crumb" }, h("a", { href: "/ui" }, "The lab"), " / ", lab(id)),
    h("div", { class: "title-row" }, h("h1", {}, short(id)), tag(s.state), s.held ? onHold(s) : null),
    s.held ? h("p", {}, "On hold behind ", h("a", { href: pieceHref(heldBy(s)) }, pieceId(heldBy(s), true)),
      ", " + s.held.split(", ").slice(1).join(", ") + ". It takes no jobs until that equipment is requalified or undrained.") : null,
    h("div", { class: "plate", "aria-label": "Station plate" }, h("span", {}, short(id)), h("span", {}, lab(id)), h("span", {}, labels.board || "—"), stateCell),
    h("div", { class: "facts" },
      h("div", {}, h("b", { class: "hint", title: STATION_HEALTH_HELP }, "Health"), stationHealth(s)),
      h("div", {}, h("b", {}, "Held by"), s.owner || "nobody"),
      ...Object.entries(labels).map(([k, v]) => h("div", {}, h("b", { class: "key" }, k), v))),
    acts,
    h("h2", {}, "History"),
    table(["When", "Event", "Job", "Detail"], history, "Nothing recorded yet."));
}

// One piece of shared equipment (decision 0040, section 8): its state, its actions, the
// stations behind it and its history
async function loadPieceEvents() {
  try {
    const ev = await api("GET", "/equipment/" + encodeURIComponent(EQUIPMENT.replace("/", "~")) + "/events?limit=100");
    state.pieceEvents = ev.slice().reverse();  // the API's are newest last
  } catch (e) { state.pieceEvents = { error: e.message }; }
  render(new Set(["equipment"]));
}
function pieceEventWord(e) {
  if (e.kind === "state") return e.state || "state";
  if (e.kind === "fault") return "fault" + (e.code ? ": " + e.code : "");
  if (e.kind === "requalify_pass") return "requalified";
  if (e.kind === "requalify_fail") return "requalify failed";
  return eventWord(e.kind);
}
function renderEquipment() {
  const id = EQUIPMENT;
  const p = (state.status.equipment || []).find((x) => x.id === id);
  const agent = id.includes("/") ? id.slice(0, id.indexOf("/")) : "";
  const crumb = h("div", { class: "crumb" }, h("a", { href: "/ui" }, "The lab"), " / ", agent === "local" || !agent ? "the coordinator" : agent);
  if (!p) {
    fill(view(), crumb, h("h1", {}, pieceId(id, false)), h("p", { class: "empty" }, "No such equipment, or none you may see."));
    return;
  }
  if (state.pieceEvents === null) { state.pieceEvents = []; loadPieceEvents(); }
  const stations = (p.stations || []).filter((sid0) => state.status.stations[sid0]);
  const out = p.state === "quarantined" || p.state === "drained";
  const behind = stations.map((s0) => {
    const st = state.status.stations[s0];
    return h("tr", {},
      h("td", {}, h("a", { href: "/ui/stations/" + sid(s0), class: "mono" }, short(s0))),
      h("td", { class: "small" }, lab(s0)),
      h("td", {}, tag(st.state), st.held ? onHold(st) : null));
  });
  const evs = Array.isArray(state.pieceEvents) ? state.pieceEvents : [];
  const history = evs.map((e) => h("tr", {},
    h("td", { class: "small muted" }, ago(e.at)),
    h("td", { title: e.kind }, pieceEventWord(e)),
    h("td", {}, e.station ? h("a", { href: "/ui/stations/" + sid(e.station), class: "mono small" }, short(e.station)) : ""),
    h("td", { class: "small" }, e.detail || (e.previous ? "was " + e.previous : ""))));
  fill(view(),
    crumb,
    h("div", { class: "title-row" }, h("h1", {}, pieceId(id, false)), tag(p.state, null, EQUIPMENT_HELP[p.state])),
    p.name ? h("p", { class: "muted" }, p.name) : null,
    h("div", { class: "facts" },
      p.detail ? h("div", {}, h("b", {}, "Why"), p.detail) : null,
      p.since ? h("div", {}, h("b", {}, "Since"), ago(p.since)) : null,
      p.check ? h("div", {}, h("b", {}, "Check"), p.check + (p.check_ok === true ? ", passes" : p.check_ok === false ? ", fails" : ", hasn't run yet")) : null,
      p.behind ? h("div", {}, h("b", {}, "Behind"), h("a", { href: pieceHref(p.behind) }, pieceId(p.behind, false))) : null),
    equipmentActions(p, h("div", { class: "row" })),
    h("h2", {}, "Stations behind it"),
    out ? h("p", { class: "small muted" }, "On hold while it's " + p.state + ": they take no jobs until it's back.") : null,
    table(["Station", "Lab", "State"], behind, "No stations you may see are behind it."),
    stations.length ? h("p", { class: "small" }, h("a", { href: "/ui?equipment=" + encodeURIComponent(id) }, "Show these stations in the lab")) : null,
    h("h2", {}, "History"),
    state.pieceEvents && state.pieceEvents.error ? h("p", { class: "empty" }, state.pieceEvents.error)
      : table(["When", "Event", "Station", "Detail"], history, "Nothing recorded yet."));
}

// ------------------------------------------------------------------ tips
// One tooltip of our own instead of the browser's: the browser's wait varies, and starts over
// whenever a live redraw replaces the element under the pointer. Ours waits TIP_MS once, moves
// at once from one hint to the next, follows the element through redraws, and shows on
// keyboard focus too.
const TIP_MS = 350;
const tipBox = h("div", { id: "tip", class: "tip", role: "tooltip", hidden: true });
document.body.append(tipBox);
const tip = { el: null, timer: null, x: 0, y: 0 };
const tipFor = (node) => (node && node.closest ? node.closest("[data-tip]") : null);
function showTip(el) {
  tip.el = el;
  tipBox.textContent = el.dataset.tip;
  tipBox.hidden = false;
  el.setAttribute("aria-describedby", "tip");
  const r = el.getBoundingClientRect(), b = tipBox.getBoundingClientRect();
  const left = Math.min(Math.max(8, r.left), window.innerWidth - b.width - 8);
  const below = r.bottom + 6 + b.height < window.innerHeight;
  tipBox.style.left = left + "px";
  tipBox.style.top = (below ? r.bottom + 6 : r.top - 6 - b.height) + "px";
}
function hideTip() {
  clearTimeout(tip.timer);
  tip.el?.removeAttribute("aria-describedby");
  tip.el = null;
  tipBox.hidden = true;
}
function considerTip(el, now) {
  if (el === tip.el) return;
  clearTimeout(tip.timer);
  if (!el) { hideTip(); return; }
  const warm = !tipBox.hidden;  // already showing one: the next shows at once
  tip.el?.removeAttribute("aria-describedby");
  tip.el = el;
  if (warm || now) showTip(el);
  else tip.timer = setTimeout(() => { if (tip.el && document.contains(tip.el)) showTip(tip.el); }, TIP_MS);
}
function retip() {  // after a redraw: the element under the pointer is a new one
  if (!tip.el || document.contains(tip.el)) return;
  const el = tipFor(document.elementFromPoint(tip.x, tip.y));
  if (!el) { hideTip(); return; }
  if (tipBox.hidden) tip.el = el;  // still waiting: the same wait goes on
  else showTip(el);
}
document.addEventListener("pointermove", (e) => { tip.x = e.clientX; tip.y = e.clientY; if (e.pointerType !== "touch") considerTip(tipFor(e.target)); });
document.addEventListener("pointerdown", (e) => { if (e.pointerType === "touch") considerTip(tipFor(e.target), true); });
document.addEventListener("focusin", (e) => { if (e.target.matches?.(":focus-visible")) considerTip(tipFor(e.target), true); });
document.addEventListener("focusout", () => hideTip());
document.getElementById("live").addEventListener("click", (e) => considerTip(e.currentTarget, true));  // a tap, a screen reader's press
document.addEventListener("keydown", (e) => { if (e.key === "Escape") hideTip(); });
// moving the focus can scroll the page: the tip of what has the focus goes with it
window.addEventListener("scroll", () => { if (tip.el && !tipBox.hidden && tip.el === document.activeElement) showTip(tip.el); else hideTip(); }, true);

const RENDER = { lab: renderLab, queue: renderQueue, runs: renderRuns, station: renderStation, equipment: renderEquipment };
// what each page shows: other changes don't redraw it
const SHOWS = {
  lab: (c) => c.startsWith("station:") || c === "agent" || c === "equipment" || c === "job" || c === "queue" || c === "tick",
  queue: (c) => c === "queue" || c === "job" || c === "tick",
  runs: (c) => c === "run" || c === "tick",
  station: (c) => c === "station:" + STATION || c === "tick",
  equipment: (c) => c === "equipment" || c.startsWith("station:") || c === "tick",
};
let pressed = false;
let pending = null;
document.addEventListener("pointerdown", () => { pressed = true; });
document.addEventListener("pointerup", () => {
  pressed = false;
  if (pending) { const c = pending; pending = null; setTimeout(() => render(c), 0); }
});
function render(changed) {
  if (!state.status || !RENDER[PAGE]) return;
  if (!changed.has("all") && ![...changed].some(SHOWS[PAGE])) return;
  if (pressed) {  // never swap a control out from under a click
    pending = pending || new Set();
    for (const c of changed) pending.add(c);
    return;
  }
  // a control being confirmed or typed in isn't redrawn under the user's hands. The Admin page sees to
  // that itself: a link in a confirmation has to lead somewhere.
  const active = document.activeElement;
  if (active && view().contains(active) && active.closest(".confirming") && !changed.has("all") && !changed.has("admin")) return;
  RENDER[PAGE](changed);
  retip();
  saveView();
}
setInterval(() => { if (state.status) render(new Set(["tick"])); }, 15000);  // "s ago" ages

start();
