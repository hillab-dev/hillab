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

// ------------------------------------------------------------------ small helpers
function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") el.className = v;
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
function tag(status, word) {
  if (status === "quarantined" || status === "drained") {
    return h("span", { class: "tag t-" + status }, h("span", {}, glyph(status), word || status));
  }
  if (status === "ready") return h("span", { class: "tag t-plain" }, word || "ready");
  const [cls, g] = TAGS[status] || ["t-plain", null];
  return h("span", { class: "tag " + cls }, g ? glyph(g) : null, word || status.replace("_", " "));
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

// ------------------------------------------------------------------ signing in
async function start() {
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
  setLive("signed out");
}
function signOut(message) {
  sessionStorage.removeItem(TOKEN_KEY);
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
  document.getElementById("signin").hidden = true;
  document.getElementById("view").hidden = false;
  document.getElementById("who").textContent = auth.me.name;
  document.getElementById("signout").hidden = false;
  try {
    for (const s of await api("GET", "/stations")) state.labels[s.id] = s.labels || {};
  } catch (e) { /* labels are a nicety */ }
  follow();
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
function setLive(text) {
  const el = document.getElementById("live");
  el.textContent = text;
  el.dataset.state = text === "live" ? "live" : "off";
}
async function follow() {
  let wait = 1000;
  for (;;) {
    const ctl = new AbortController();
    stream = ctl;
    try {
      setLive(state.status ? "reconnecting" : "connecting");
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
function confirmInline(cell, question, yes, danger, withReason, run) {
  const keep = Array.from(cell.childNodes);
  const reason = withReason ? h("input", { class: "input", placeholder: "why (shown in its history)", maxlength: 500, "aria-label": "Reason" }) : null;
  const back = () => cell.replaceChildren(...keep);
  const ok = h("button", { class: "btn btn-small" + (danger ? " btn-danger" : ""), type: "button" }, yes);
  ok.addEventListener("click", () => { back(); run(reason ? reason.value.trim() : ""); });
  cell.replaceChildren(h("span", { class: "row confirming" }, h("span", { class: "small" }, question), reason, ok,
    h("button", { class: "btn btn-small btn-secondary", type: "button", onclick: back }, "Keep")));
  (reason || ok).focus();
}
function stationActions(id, st, wrapper) {
  const cell = wrapper || h("td", { class: "actions" });
  const allowed = may("station.operate", { lab: lab(id) });
  const path = "/stations/" + sid(id);
  if (st.state === "drained") {
    const b = h("button", { class: "btn btn-small btn-secondary", type: "button", disabled: !allowed }, "Undrain");
    b.addEventListener("click", () => act(b, "POST", path + "/undrain", {}, (r) => short(id) + ": " + (r.state || "back")));
    cell.append(b);
  } else {
    const b = h("button", { class: "btn btn-small btn-danger", type: "button", disabled: !allowed }, "Drain");
    b.addEventListener("click", () => confirmInline(cell, "Drain " + short(id) + "?", "Drain", true, true,
      (why) => act(b, "POST", path + "/drain", { reason: why }, (r) => short(id) + ": " + (r.state === "drained" ? "drained" : "drains after its job"))));
    cell.append(b);
  }
  if (["suspect", "quarantined", "drained", "ready"].includes(st.state)) {
    const q = h("button", { class: "btn btn-small btn-secondary", type: "button", disabled: !allowed }, "Requalify");
    q.addEventListener("click", () => act(q, "POST", path + "/requalify", undefined,
      (r) => short(id) + ": " + (r.ok === false ? "requalify failed: " + (r.message || "") : "requalified, " + (r.state || "ready"))));
    cell.append(q);
  }
  return cell;
}
function cancelButton(runId, project) {
  const cell = h("td", { class: "actions" });
  const b = h("button", { class: "btn btn-small btn-secondary", type: "button", disabled: !may("submit", { project }) }, "Cancel");
  b.addEventListener("click", (e) => {
    e.stopPropagation();
    confirmInline(cell, "Cancel " + runId + "? Running jobs stop.", "Cancel run", false, false,
      () => act(b, "POST", "/runs/" + encodeURIComponent(runId) + "/cancel", {}, (r) => runId + ": " + (r.result === "dequeued" ? "taken out of the queue" : "stopping")));
  });
  cell.append(b);
  return cell;
}

// ------------------------------------------------------------------ pages
const view = () => document.getElementById("view");
function table(head, rows, empty) {
  if (!rows.length) return h("p", { class: "empty" }, empty);
  return h("div", { class: "wrap" }, h("table", {},
    h("thead", {}, h("tr", {}, head.map((c) => h("th", { class: c.startsWith("#") ? "num" : null }, c.replace(/^#/, ""))))),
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
    return;
  }
  const byLab = {};
  for (const [id, s] of Object.entries(st.stations)) (byLab[lab(id) || "(local)"] ||= []).push([id, s]);
  const counts = {};
  for (const s of Object.values(st.stations)) counts[s.state] = (counts[s.state] || 0) + 1;
  const key = h("div", { class: "keyrow", "aria-label": "Stations by state" },
    URGENCY.filter((k) => counts[k]).map((k) => h("span", {}, tag(k), " ", h("b", {}, counts[k]))));
  const zones = Object.keys(byLab).sort().map((name) => {
    const rows = byLab[name].sort((a, b) => a[0].localeCompare(b[0])).map(([id, s]) => {
      const last = (state.last[id] || [])[0];
      const labels = state.labels[id] || {};
      return h("tr", { id: "st-" + sid(id) },
        h("td", {}, h("a", { href: "/ui/stations/" + sid(id), class: "mono" }, short(id))),
        h("td", {}, tag(s.state)),
        h("td", { class: "small muted" }, labels.board || ""),
        h("td", { class: "num mono" }, (s.health ?? 0).toFixed(2)),
        h("td", { class: "small" }, s.owner || ""),
        h("td", { class: "small muted" }, last ? [last.kind, " · ", ago(last.at)] : ""),
        stationActions(id, s));
    });
    return h("section", { class: "zone", "aria-label": "Lab " + name },
      h("h2", {}, name, h("small", {}, byLab[name].length + " stations")),
      table(["Station", "State", "Board", "#Health", "Held by", "Last event", ""], rows, "No stations."));
  });
  view().replaceChildren(
    h("div", { class: "title-row" }, h("h1", {}, "The lab")), key, ...zones,
    h("h2", {}, "Agents"), h("div", { id: "agents" }, agentsTable(st)));
}

function agentsTable(st) {
  const agents = Object.entries(st.agents || {}).filter(([, a]) => (a.stations || []).length || !(a.builds || a.runs))
    .sort((a, b) => a[0].localeCompare(b[0])).map(([name, a]) => {
      const q = a.quality || {};
      return h("tr", {},
        h("td", { class: "mono" }, name),
        h("td", {}, a.link === "ok" ? h("span", { class: "tag t-plain" }, "connected") : tag("broken", a.link || "lost")),
        h("td", { class: "mono small" }, a.version || ""),
        h("td", { class: "num" }, (a.stations || []).length),
        h("td", { class: "num mono" }, q.measured ? ms(q.rtt_ewma_ms) : "—"),
        h("td", { class: "num mono" }, q.measured ? ms(q.jitter_ms) : "—"),
        h("td", { class: "num mono" }, q.measured ? Math.round((q.loss || 0) * 100) + "%" : "—"),
        h("td", { class: "small muted" }, a.last_seen_s !== undefined ? a.last_seen_s + " s ago" : ""));
    });
  return table(["Agent", "Link", "Version", "#Stations", "#RTT", "#Jitter", "#Loss", "Last contact"], agents, "No agents registered.");
}

function jobRows(jobs) {
  return jobs.map((j) => h("tr", {},
    h("td", { class: "mono" }, j.key || j.id),
    h("td", {}, tag(j.state || j.status || "queued")),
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
      table(["Job", "State", "Where", "#Attempt", "Note"], jobRows(jobs), "No jobs started yet.")));
  const leases = (st.leases || []).map((l) => h("tr", {},
    h("td", { class: "mono" }, l.station_id),
    h("td", { class: "small" }, l.owner || ""),
    h("td", { class: "mono small" }, l.job_id || ""),
    h("td", { class: "small muted" }, ago(l.granted_at)),
    h("td", { class: "small muted" }, l.expires_at ? "until " + new Date(l.expires_at * 1000).toLocaleTimeString() : "")));
  view().replaceChildren(
    h("div", { class: "title-row" }, h("h1", {}, "Queue")),
    table(["Run", "State", "Project", "#Priority", "Queued", ""], rows, "Nothing queued or running."),
    h("h2", {}, "Running jobs"), ...(live.length ? live : [h("p", { class: "empty" }, "No run is going.")]),
    h("h2", {}, "Leases"),
    table(["Station", "Held by", "Job", "Granted", "Ends"], leases, "No station is leased."));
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
        : table(["Job", "Status", "Station", "#Attempts", "Reason"], jobRows(jobs), "No jobs recorded yet.");
      rows.push(h("tr", { class: "detail" }, h("td", { colspan: 7 }, inner)));
    }
  }
  view().replaceChildren(
    h("div", { class: "title-row" }, h("h1", {}, "Recent runs")),
    REPORT ? null : h("p", { class: "muted small" }, "Set report.url in the coordinator's config to link each run to its report."),
    table(["Run", "Outcome", "Project", "Ref", "Event", "Started", ""], rows, "No runs yet."));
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
      h("div", {}, h("b", {}, "Health"), (s.health ?? 0).toFixed(3)),
      h("div", {}, h("b", {}, "Held by"), s.owner || "nobody"),
      ...Object.entries(labels).map(([k, v]) => h("div", {}, h("b", {}, k), v))),
    acts,
    h("h2", {}, "History"),
    table(["When", "Event", "Job", "Detail"], history, "Nothing recorded yet."));
}

const RENDER = { lab: renderLab, queue: renderQueue, runs: renderRuns, station: renderStation };
// what each page shows: other changes don't redraw it
const SHOWS = {
  lab: (c) => c.startsWith("station:") || c === "agent" || c === "tick",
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
}
setInterval(() => { if (state.status) render(new Set(["tick"])); }, 15000);  // "s ago" ages

start();
