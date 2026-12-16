// The live dashboard (decision 0023). Everything comes from the public HTTP API with the
// caller's own credential; GET /events keeps it current. Data is never put in innerHTML.
"use strict";

const body = document.body;
const PAGE = body.dataset.page;
const STATION = body.dataset.station || null;
const REPORT = body.dataset.report || "";
const LOGIN = body.dataset.login || null;
const TOKEN_KEY = "jigworks-token";

const auth = { token: null, csrf: null, me: null };
const state = { status: null, runs: [], jobs: {}, labels: {}, last: {}, open: new Set(), runJobs: {} };
let stream = null;
let everLive = false;  // this page has had the live stream: a drop is a reconnect

// ------------------------------------------------------------------ small helpers
function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "title") el.dataset.tip = v;  // our tooltip, not the browser's (see tips below)
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) {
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
  failed: "A test failed: the code under test.",
  broken: "The lab failed (a station, tool or link), not the code under test.",
  incomplete: "Stopped before every job ran: cancelled, or the lab couldn't finish it.",
  error: "Jigworks couldn't run it, e.g. its plan didn't load.",
  awaiting_approval: "Waiting for a maintainer to approve it (a fork's pull request).",
  skipped: "Not run.",
  queued: "Waiting for its turn.",
  waiting: "Waiting for a free station.",
  running: "Running now.",
  unknown: "No result recorded.",
  lost: "The coordinator can't reach this agent. Its stations are suspect until it is back.",
};
function tag(status, word) {
  const title = HELP[status] || null;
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
  el.textContent = text;
  el.className = "toast" + (bad ? " bad" : "");
  el.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { el.hidden = true; }, bad ? 8000 : 4000);
}

// ------------------------------------------------------------------ the API
class ApiError extends Error {
  constructor(status, message) { super(message); this.status = status; }
}
function headers(json) {
  const out = {};
  if (json) out["Content-Type"] = "application/json";
  if (auth.token) out.Authorization = "Bearer " + auth.token;
  if (auth.csrf) out["X-Jigworks-CSRF"] = auth.csrf;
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
  if (res.status === 401) { signOut("Your sign-in is no longer valid."); throw new ApiError(401, "not signed in"); }
  if (!res.ok) {
    const err = payload && payload.error;
    throw new ApiError(res.status, (err && (err.message || err)) || payload?.detail || "HTTP " + res.status);
  }
  return payload;
}

// ------------------------------------------------------------------ this tab's last view
// Moving between pages loads a new page; drawing the last view at once, then the live one,
// keeps the page from flashing empty. Kept in this tab only, and dropped on signing out.
const VIEW_KEY = "jigworks-view";
let saveTimer = null;
function saveView() {
  if (saveTimer) return;
  saveTimer = setTimeout(() => {
    saveTimer = null;
    if (!auth.me || !state.status) return;
    try {
      sessionStorage.setItem(VIEW_KEY, JSON.stringify({ me: auth.me, status: state.status, runs: state.runs,
        jobs: state.jobs, labels: state.labels, last: state.last }));
    } catch (e) { /* full: the next page waits for the stream */ }
  }, 500);
}
function restoreView() {
  let v = null;
  try { v = JSON.parse(sessionStorage.getItem(VIEW_KEY) || "null"); } catch (e) { v = null; }
  if (!v || !v.status) return;
  auth.me = v.me;
  Object.assign(state, { status: v.status, runs: v.runs || [], jobs: v.jobs || {}, labels: v.labels || {}, last: v.last || {} });
  showView();
  render(new Set(["all"]));
}

// ------------------------------------------------------------------ the colour theme
function themeControl() {
  const sel = document.getElementById("theme");
  let t = null;
  try { t = localStorage.getItem("jigworks-theme"); } catch (e) { t = null; }
  sel.value = t === "light" || t === "dark" ? t : "auto";
  sel.addEventListener("change", () => {
    const v = sel.value;
    try { if (v === "auto") localStorage.removeItem("jigworks-theme"); else localStorage.setItem("jigworks-theme", v); } catch (e) { /* this page only */ }
    if (v === "auto") document.documentElement.removeAttribute("data-theme");
    else document.documentElement.setAttribute("data-theme", v);
  });
}

// ------------------------------------------------------------------ signing in
async function start() {
  themeControl();
  restoreView();
  document.getElementById("token-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const input = document.getElementById("token");
    auth.token = input.value.trim();
    input.value = "";
    sessionStorage.setItem(TOKEN_KEY, auth.token);
    begin();
  });
  document.getElementById("signout").addEventListener("click", () => signOut(null));
  // a person's browser login (the auth plug-in), else a token kept in this tab only
  if (LOGIN) {
    try {
      const res = await fetch("/auth/session", { credentials: "same-origin", cache: "no-store" });
      if (res.ok) {
        const s = await res.json();
        if (s.session_kind || s.csrf) { auth.csrf = s.csrf; return begin(); }
      }
    } catch (e) { /* no session */ }
  }
  auth.token = sessionStorage.getItem(TOKEN_KEY);
  if (auth.token) return begin();
  showSignIn(null);
}
function showSignIn(message) {
  document.getElementById("view").hidden = true;
  document.getElementById("signin").hidden = false;
  const err = document.getElementById("signin-error");
  err.hidden = !message;
  err.textContent = message || "";
  setLive(null);
}
function signOut(message) {
  sessionStorage.removeItem(TOKEN_KEY);
  sessionStorage.removeItem(VIEW_KEY);
  state.status = null;
  auth.token = null;
  auth.csrf = null;
  auth.me = null;
  if (stream) stream.abort();
  stream = null;
  document.getElementById("who").textContent = "";
  document.getElementById("signout").hidden = true;
  showSignIn(message);
}
async function begin() {
  try {
    auth.me = await api("GET", "/me");
  } catch (e) {
    if (e.status !== 401) showSignIn("The coordinator refused: " + e.message);
    return;
  }
  showView();
  follow();
  try {
    for (const s of await api("GET", "/stations")) state.labels[s.id] = s.labels || {};
    render(new Set(["all"]));
  } catch (e) { /* labels are a nicety */ }
}
function showView() {
  document.getElementById("signin").hidden = true;
  document.getElementById("view").hidden = false;
  document.getElementById("who").textContent = auth.me.name;
  document.getElementById("signout").hidden = false;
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
  const el = document.getElementById("live");
  const [text, title] = LIVE[which] || ["", ""];
  el.textContent = text;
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
      if (res.status === 401) { signOut("Your sign-in is no longer valid."); return; }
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
    if (e.status !== 401) toast(e.message, true);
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
};
function confirmInline(cell, question, yes, danger, withReason, run, no) {
  const keep = Array.from(cell.childNodes);
  const reason = withReason ? h("input", { class: "input", placeholder: "why (shown in its history)", maxlength: 500, "aria-label": "Reason" }) : null;
  const back = () => cell.replaceChildren(...keep);
  const ok = h("button", { class: "btn btn-small" + (danger ? " btn-danger" : ""), type: "button" }, yes);
  ok.addEventListener("click", () => { back(); run(reason ? reason.value.trim() : ""); });
  cell.replaceChildren(h("span", { class: "row confirming" }, h("span", { class: "small" }, question), reason, ok,
    h("button", { class: "btn btn-small btn-secondary", type: "button", onclick: back }, no || "Back")));
  (reason || ok).focus();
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
    const q = h("button", { class: "btn btn-small btn-secondary", type: "button", disabled: !allowed }, "Requalify");
    q.dataset.tip = DO.requalify;
    q.addEventListener("click", () => act(q, "POST", path + "/requalify", undefined,
      (r) => short(id) + ": " + (r.ok === false ? "requalify failed: " + (r.message || "") : "requalified, " + (r.state || "ready"))));
    cell.append(q);
  }
  return cell;
}
function cancelButton(runId, project) {
  const cell = h("td", { class: "actions" });
  const b = h("button", { class: "btn btn-small btn-secondary", type: "button", disabled: !may("submit", { project }) }, "Cancel");
  b.dataset.tip = DO.cancel;
  b.addEventListener("click", (e) => {
    e.stopPropagation();
    confirmInline(cell, "Cancel " + runId + "? Running jobs stop.", "Cancel run", false, false,
      () => act(b, "POST", "/runs/" + encodeURIComponent(runId) + "/cancel", {}, (r) => runId + ": " + (r.result === "dequeued" ? "taken out of the queue" : "stopping")), "Keep running");
  });
  cell.append(b);
  return cell;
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
function runLink(id) {
  return REPORT ? h("a", { href: REPORT + "/runs/" + encodeURIComponent(id) + ".html", class: "mono" }, id) : h("span", { class: "mono" }, id);
}
function projectOf(row) {
  if (row.project) return row.project;
  try { return JSON.parse(row.request || "{}").project || null; } catch (e) { return null; }
}

const URGENCY = ["quarantined", "suspect", "drained", "resetting", "leased", "ready"];
function renderLab(changed) {
  const st = state.status;
  const agentsOnly = changed && !changed.has("all") && [...changed].every((c) => c === "agent");
  if (agentsOnly && document.getElementById("agents")) {
    document.getElementById("agents").replaceChildren(agentsTable(st));
    document.getElementById("workers")?.replaceChildren(workersTable(st));
    return;
  }
  const byLab = {};
  for (const [id, s] of Object.entries(st.stations)) (byLab[lab(id) || "(local)"] ||= []).push([id, s]);
  const counts = {};
  for (const s of Object.values(st.stations)) counts[s.state] = (counts[s.state] || 0) + 1;
  const key = h("div", { class: "keyrow", "aria-label": "Stations by state" },
    URGENCY.filter((k) => counts[k]).map((k) => h("span", {}, tag(k), " ", h("b", {}, counts[k]))));
  const mode = labMode();
  const switcher = h("div", { class: "seg", role: "group", "aria-label": "Show the lab as" },
    ["table", "graph"].map((m) => h("button", { type: "button", class: "btn btn-small" + (m === mode ? "" : " btn-secondary"), "aria-pressed": m === mode ? "true" : "false",
      onclick: () => { try { localStorage.setItem("jigworks-lab-view", m); } catch (e) { /* this page only */ } renderLab(new Set(["all"])); } },
      m === "table" ? "Table" : "Graph")));
  const zones = mode === "graph" ? [labGraph(st)] : Object.keys(byLab).sort().map((name) => {
    const rows = byLab[name].sort((a, b) => a[0].localeCompare(b[0])).map(([id, s]) => {
      const last = (state.last[id] || [])[0];
      const labels = state.labels[id] || {};
      return h("tr", { id: "st-" + sid(id) },
        h("td", {}, h("a", { href: "/ui/stations/" + sid(id), class: "mono" }, short(id))),
        h("td", {}, tag(s.state)),
        h("td", { class: "small muted" }, labels.board || ""),
        h("td", { class: "num mono" }, stationHealth(s)),
        h("td", { class: "small" }, s.owner || ""),
        h("td", { class: "small muted" }, last ? [last.kind, " · ", ago(last.at)] : ""),
        stationActions(id, s));
    });
    return h("section", { class: "zone", "aria-label": "Lab " + name },
      h("h2", {}, name, h("small", {}, byLab[name].length + " stations")),
      table(["Station", "State|Hover a state for what it means.", "Board", "#Health|" + STATION_HEALTH_HELP, "Held by|The job, check (canary, requalify) or person using it now.", "Last event", ""], rows, "No stations."));
  });
  view().replaceChildren(
    h("div", { class: "title-row" }, h("h1", {}, "The lab"), switcher), key, ...zones,
    h("div", { class: "title-row h2-row" }, h("h2", {}, "Agents"), detailsToggle()),
    h("div", { id: "agents" }, agentsTable(st)),
    h("h2", {}, "Workers"),
    h("div", { id: "workers" }, workersTable(st)));
  if (mode === "graph") drawEdges();
}
function labMode() {
  try { return localStorage.getItem("jigworks-lab-view") === "table" ? "table" : "graph"; } catch (e) { return "graph"; }
}
function linkDetails() {
  try { return localStorage.getItem("jigworks-link-details") === "1"; } catch (e) { return false; }
}
function detailsToggle() {
  const on = linkDetails();
  return h("button", { type: "button", class: "linkish small", "aria-pressed": on ? "true" : "false",
    onclick: () => {
      try { if (on) localStorage.removeItem("jigworks-link-details"); else localStorage.setItem("jigworks-link-details", "1"); } catch (e) { /* this page only */ }
      renderLab(new Set(["all"]));
    } }, on ? "Hide link details" : "Link details");
}

const stationAgents = (st) => Object.entries(st.agents || {}).filter(([, a]) => (a.stations || []).length || !(a.builds || a.runs))
  .sort((a, b) => a[0].localeCompare(b[0]));
function agentsTable(st) {
  const more = linkDetails();
  const agents = stationAgents(st).map(([name, a]) => {
    const q = a.quality || {};
    return h("tr", {},
      h("td", { class: "mono" }, name),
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
const runHref = (id) => (REPORT ? REPORT + "/runs/" + encodeURIComponent(id) + ".html" : null);
function jobNode(runId, j) {
  const { name, about } = jobLabel(runId, j);
  const title = j.id + " in run " + runId + (j.station ? ", on " + j.station : "");
  const href = runHref(runId);
  return h(href ? "a" : "div", { class: "node job", href, title },
    h("span", { class: "mono" }, name), h("span", { class: "small muted" }, about), tag("running"));
}
function workersTable(st) {
  const work = runningWork();
  const rows = workerAgents(st).map(([name, a]) => h("tr", {},
    h("td", { class: "mono" }, name),
    h("td", {}, agentHealthCell(a)),
    h("td", { class: "small muted" }, takes(a)),
    h("td", { class: "small" }, (work[name] || []).length
      ? h("ul", { class: "jobs" }, work[name].map(([runId, j]) => {
        const { name: n, about } = jobLabel(runId, j);
        const href = runHref(runId);
        return h("li", {}, tag("running"), " ", h(href ? "a" : "span", { href, class: "mono", title: j.id + " in run " + runId }, n), " ", h("span", { class: "muted" }, about));
      }))
      : h("span", { class: "muted" }, "idle")),
    h("td", { class: "small muted" }, a.last_seen_s !== undefined ? Math.round(a.last_seen_s) + " s ago" : "")));
  return table(["Worker|A machine that builds, or runs tests and simulations, for this coordinator. It serves no station.", "Health|" + AGENT_HEALTH_HELP,
    "Takes|The builds and jobs it accepts.", "Running now|Builds and tests running on it, linked to their runs.", "Last contact"], rows, "No workers registered: the coordinator builds and runs tests itself.");
}

// ------------------------------------------------------------------ the lab as a graph
// The coordinator, the agents it reaches and the stations each serves, joined by their links.
function labGraph(st) {
  const served = new Set();
  const groups = stationAgents(st).map(([name, a]) => {
    const ids = (a.stations || []).filter((id) => st.stations[id]).sort();
    ids.forEach((id) => served.add(id));
    return { name, a, ids };
  });
  const local = Object.keys(st.stations).filter((id) => !served.has(id)).sort();
  const work = runningWork();
  const stationNode = (id) => {
    const s = st.stations[id];
    return h("a", { class: "node station st-" + s.state, href: "/ui/stations/" + sid(id) },
      h("span", { class: "mono" }, short(id)), h("span", { class: "small muted" }, (state.labels[id] || {}).board || lab(id)), tag(s.state));
  };
  // an agent, then a box of the stations it serves, labelled with their lab
  const box = (ids, from, lost, jobs) => h("div", { class: "node group" + (lost ? " lost" : ""), "data-from": from },
    h("span", { class: "small muted" }, [...new Set(ids.map(lab))].join(", ") || "no stations"),
    h("div", { class: "g-stations" }, ids.map(stationNode), (jobs || []).map(([r, j]) => jobNode(r, j))));
  // a worker: what it takes, then the builds and tests running on it
  const workBox = (name, a, jobs) => h("div", { class: "node group work" + (a && a.link !== "ok" ? " lost" : ""), "data-from": "agent:" + name },
    h("span", { class: "small muted" }, a ? takes(a) : "builds and tests the coordinator runs itself"),
    h("div", { class: "g-stations" }, jobs.length ? jobs.map(([r, j]) => jobNode(r, j)) : h("span", { class: "small muted idle" }, "idle")));
  const rows = groups.map((g) => h("div", { class: "g-row" },
    h("div", { class: "node agent" + (g.a.link === "ok" ? "" : " lost"), "data-from": "coordinator", "data-id": "agent:" + g.name, title: linkNumbers(g.a) },
      h("span", { class: "small muted" }, "Agent"), h("span", { class: "mono" }, g.name), agentHealthCell(g.a)),
    box(g.ids, "agent:" + g.name, g.a.link !== "ok", work[g.name])));
  if (local.length || work[""]) {
    rows.push(h("div", { class: "g-row" },
      h("div", { class: "node agent ghost", "data-from": "coordinator", "data-id": "agent:", title: "Stations wired to the coordinator's own machine, and work it runs itself." }, h("span", { class: "small muted" }, "On the coordinator")),
      local.length ? box(local, "agent:", false, work[""]) : workBox("", null, work[""])));
  }
  for (const [name, a] of workerAgents(st)) {
    rows.push(h("div", { class: "g-row" },
      h("div", { class: "node agent" + (a.link === "ok" ? "" : " lost"), "data-from": "coordinator", "data-id": "agent:" + name, title: linkNumbers(a) },
        h("span", { class: "small muted" }, "Worker"), h("span", { class: "mono" }, name), agentHealthCell(a)),
      workBox(name, a, work[name] || [])));
  }
  return h("section", { class: "graph", "aria-label": "The lab as a graph" },
    h("div", { class: "node coord", "data-id": "coordinator" }, h("span", { class: "small muted" }, "Coordinator"), h("span", { class: "mono" }, location.host)),
    h("div", { class: "g-rows" }, rows));
}
function drawEdges() {
  const g = view().querySelector(".graph");
  if (!g) return;
  g.querySelector("svg.edges")?.remove();
  const box = g.getBoundingClientRect();
  const NS = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(NS, "svg");
  svg.setAttribute("class", "edges");
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("width", box.width);
  svg.setAttribute("height", box.height);
  const nodes = {};
  for (const n of g.querySelectorAll(".node")) nodes[n.dataset.id] = n;
  for (const n of g.querySelectorAll(".node[data-from]")) {
    const src = nodes[n.dataset.from];
    if (!src) continue;
    const a = src.getBoundingClientRect(), b = n.getBoundingClientRect();
    if (a.right > b.left) continue;  // stacked (narrow screens): the order says it
    const x1 = a.right - box.left, y1 = a.top + a.height / 2 - box.top;
    const x2 = b.left - box.left, y2 = b.top + b.height / 2 - box.top;
    const mid = (x1 + x2) / 2;
    const path = document.createElementNS(NS, "path");
    path.setAttribute("d", `M${x1},${y1} C${mid},${y1} ${mid},${y2} ${x2},${y2}`);
    const lost = n.classList.contains("lost") || src.classList.contains("lost");
    path.setAttribute("class", lost ? "edge lost" : "edge");
    svg.append(path);
  }
  g.prepend(svg);
}
window.addEventListener("resize", () => { if (PAGE === "lab" && labMode() === "graph") drawEdges(); });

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
function jobRows(jobs) {
  return jobs.map((j) => h("tr", {},
    h("td", { class: "mono" }, j.key || j.id),
    h("td", {}, tag(j.state || j.status || "queued"), ...jobNotes(j)),
    h("td", { class: "mono small" }, j.station || j.station_id || j.agent || ""),
    h("td", { class: "num" }, j.attempt ?? j.attempts ?? ""),
    h("td", { class: "small muted" }, j.reason || j.detail || j.retry || "")));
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
    cancelButton(q.run_id, projectOf(q))));
  const live = Object.entries(state.jobs).filter(([r]) => running.has(r)).map(([runId, jobs]) =>
    h("div", { class: "panel" }, h("h3", {}, runLink(runId)),
      table(["Job", "State", "Where|The station, agent or worker it runs on.", "#Attempt|A job a station failed is retried on another station.", "Note"], jobRows(jobs), "No jobs started yet.")));
  const leases = (st.leases || []).map((l) => h("tr", {},
    h("td", { class: "mono" }, l.station_id),
    h("td", { class: "small" }, l.owner || ""),
    h("td", { class: "mono small" }, l.job_id || ""),
    h("td", { class: "small muted" }, ago(l.granted_at)),
    h("td", { class: "small muted" }, l.expires_at ? "until " + new Date(l.expires_at * 1000).toLocaleTimeString() : "")));
  view().replaceChildren(
    h("div", { class: "title-row" }, h("h1", {}, "Queue")),
    table(["Run", "State", "Project", "#Priority|Higher runs first: release, interactive, pr, nightly, background.", "Queued", ""], rows, "Nothing queued or running."),
    h("h2", {}, "Running jobs"), ...(live.length ? live : [h("p", { class: "empty" }, "No run is going.")]),
    h("h2", {}, "Leases"),
    table(["Station", "Held by", "Job", "Granted", "Ends"], leases, "No station is leased by a person."));
}

function renderRuns() {
  const rows = [];
  for (const r of state.runs) {
    const open = state.open.has(r.id);
    const live = r.outcome === "running" || r.outcome === "queued" || r.outcome === "awaiting_approval";
    const tr = h("tr", { class: open ? "sel" : null, tabindex: 0, "aria-expanded": open ? "true" : "false" },
      h("td", {}, runLink(r.id)),
      h("td", {}, tag(r.outcome || "unknown")),
      h("td", {}, r.project || ""),
      h("td", { class: "mono small" }, (r.ref || "") + (r.commit ? "@" + r.commit.slice(0, 10) : "")),
      h("td", { class: "small" }, r.event || ""),
      h("td", { class: "small muted" }, ago(r.started_at)),
      live ? cancelButton(r.id, undefined) : h("td", {}));  // r.project is the plan's name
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
        : jobs.error ? h("p", { class: "err" }, jobs.error)
        : table(["Job", "Status", "Station", "#Attempts|A job a station failed is retried on another station.", "Reason"], jobRows(jobs), "No jobs recorded yet.");
      rows.push(h("tr", { class: "detail" }, h("td", { colspan: 7 }, inner)));
    }
  }
  view().replaceChildren(
    h("div", { class: "title-row" }, h("h1", {}, "Recent runs")),
    REPORT ? null : h("p", { class: "muted small" }, "Set report.url in the coordinator's config to link each run to its report."),
    table(["Run", "Outcome|Hover an outcome for what it means.", "Project", "Ref|The branch or pull request, @ the commit.", "Event|What started it: push, pr, nightly, manual.", "Started", ""], rows, "No runs yet."));
}

function renderStation() {
  const id = STATION;
  const s = state.status.stations[id];
  if (!s) {
    view().replaceChildren(h("h1", {}, short(id)), h("p", { class: "empty" }, "No such station, or not one you may see."));
    return;
  }
  if (!state.last[id]) lastEvent(id);
  const labels = state.labels[id] || {};
  const stateCell = h("span", { class: "st-" + s.state }, ["quarantined", "drained"].includes(s.state) ? h("b", {}, s.state) : s.state);
  const acts = stationActions(id, s, h("div", { class: "row" }));
  const history = (state.last[id] || []).map((e) => h("tr", {},
    h("td", { class: "small muted" }, ago(e.at)),
    h("td", { class: "mono" }, e.kind),
    h("td", { class: "mono small" }, e.job_id || ""),
    h("td", { class: "small" }, e.detail || "")));
  view().replaceChildren(
    h("div", { class: "crumb" }, h("a", { href: "/ui" }, "The lab"), " / ", lab(id)),
    h("div", { class: "title-row" }, h("h1", {}, short(id)), tag(s.state)),
    h("div", { class: "plate", "aria-label": "Station plate" }, h("span", {}, short(id)), h("span", {}, lab(id)), h("span", {}, labels.board || "—"), stateCell),
    h("div", { class: "facts" },
      h("div", {}, h("b", { class: "hint", title: STATION_HEALTH_HELP }, "Health"), stationHealth(s)),
      h("div", {}, h("b", {}, "Held by"), s.owner || "nobody"),
      ...Object.entries(labels).map(([k, v]) => h("div", {}, h("b", {}, k), v))),
    acts,
    h("h2", {}, "History"),
    table(["When", "Event", "Job", "Detail"], history, "Nothing recorded yet."));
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
document.addEventListener("keydown", (e) => { if (e.key === "Escape") hideTip(); });
window.addEventListener("scroll", hideTip, true);

const RENDER = { lab: renderLab, queue: renderQueue, runs: renderRuns, station: renderStation };
// what each page shows: other changes don't redraw it
const SHOWS = {
  lab: (c) => c.startsWith("station:") || c === "agent" || c === "job" || c === "queue" || c === "tick",
  queue: (c) => c === "queue" || c === "job" || c === "tick",
  runs: (c) => c === "run" || c === "tick",
  station: (c) => c === "station:" + STATION || c === "tick",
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
  // a control being confirmed or typed in isn't redrawn under the user's hands
  const active = document.activeElement;
  if (active && view().contains(active) && active.closest(".confirming") && !changed.has("all")) return;
  RENDER[PAGE](changed);
  retip();
  saveView();
}
setInterval(() => { if (state.status) render(new Set(["tick"])); }, 15000);  // "s ago" ages

start();
