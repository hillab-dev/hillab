// The tour: a walk through the dashboard's pages, one thing lit at a time. Offered once in a
// browser, dismissed at any step, and always in the user menu. What is lit stays in use: the
// page is live, and people learn it by pressing it. After app.js, whose helpers it uses.
"use strict";

const TOUR_SEEN = "hillab-tour";  // localStorage: offered or taken here, so never offered again
const TOUR_AT = "hillab-tour-at";  // sessionStorage: {id, on, lab}: the step this tab is at or left off at, and the Lab page's filter
const TOUR_PATH = { lab: "/ui", queue: "/ui/queue", runs: "/ui/runs" };

// Each step: the page it's on, what it lights (the first selector with something in sight, and
// with it what `also` finds), and what it says. Few, and the one that matters most comes early:
// people leave a tour part-way.
const TOUR = [
  { id: "pages", page: "lab", at: ["#tabs"], title: "Find your way around",
    text: () => ["Lab shows the boards, and the machines that serve them. Queue shows what's waiting and running. Runs shows how the latest runs ended."
      + (auth.me?.report && document.getElementById("report-link") ? " Report has the past runs, with charts." : "")] },
  { id: "outcome", page: "lab", at: ["#tabs a[href='/ui/runs']"], title: "Your code or the lab",
    text: () => ["Each job on the Runs page says who is at fault.", h("dl", { class: "tour-key" },
      h("dt", {}, tag("failed")), h("dd", {}, "Your code: a gate failed on a healthy board."),
      h("dt", {}, tag("broken")), h("dd", {}, "The lab: power, a cable, flashing or the console. The job is retried on another station, and never turns a run red by itself."))] },
  { id: "station", page: "lab", at: ["#lab-body .tile", "#lab-body .zone tbody tr", "#lab-body .labzone > summary", "#lab-body .empty"], title: "A station is one board",
    also: (el) => [el.closest(".bench")?.querySelector(".node.agent")],
    text: (el) => [
      Object.keys(state.status.stations).length ? null : "There are none yet. They show here once one is connected.",
      "One that's ready is free for the next job. Any other state is marked with a colour and a name: point at it to see what it means.",
      pluggedInto(el),
      "Open a station for its history" + (may("station.operate", {}) ? ", and to drain or requalify it." : ".")] },
  // once they filter, what they found is lit too
  { id: "filter", page: "lab", at: [".filterbar"], title: "Find a board", right: true,
    also: () => [document.querySelector(".title-row .seg"), filtering() ? document.getElementById("lab-body") : null],
    text: () => ["Type a station, board, agent or holder, or press a state to see only the stations in it. The filter stays in the page's address, so you can bookmark it or send it to someone.",
      "Table lists the same lab, with each station's actions in its row and the hubs and plugs that stations share."] },
  { id: "queue", page: "queue", at: ["#view > .wrap", "#view > .empty"], title: "What's next",
    text: () => ["Runs wait here, the highest priority first. Below are the jobs of each running run as they start, retry and finish, and the stations people hold."] },
  { id: "runs", page: "runs", at: ["#view tbody > tr", "#view > .empty"], title: "From a run to its evidence",
    also: () => [document.querySelector("#view tbody > tr:first-child + tr.detail")],
    text: () => ["Open a run to see its jobs. Open a finished job by its name for its console log, measurements and diagnoses."] },
  { id: "menu", page: "runs", at: ["#account-button"], title: "Live, and your menu", open: () => showAccount(true),
    also: () => [document.getElementById("live"), document.getElementById("account-panel")],
    text: () => ["While this says Live, the page changes as the lab does. If it says Reconnecting, what you see may be out of date.",
      "Your menu has the theme and the documentation. You can also take this tour again from here."] },
];
// What the lit station is plugged into: an agent, or the coordinator's own machine
function pluggedInto(el) {
  const link = el && (el.matches("a.tile") ? el : el.querySelector("a[href^='/ui/stations/']"));
  if (!link) return null;
  const id = decodeURIComponent(link.getAttribute("href").slice("/ui/stations/".length)).replace(/~/g, "/");
  const agent = benchOf(state.status)[id];
  if (!agent) return "This one is plugged into the coordinator itself. Boards can also be plugged into other machines, called agents.";
  return ["This one is plugged into ", h("span", { class: "mono" }, agent), ", an agent. If an agent's link to the coordinator is lost, its stations are suspect until it's back."];
}

const tour = { step: null, layer: null, card: null, box: null, scrims: [], queued: false, reveal: false };

function tourAt() {
  try { return JSON.parse(sessionStorage.getItem(TOUR_AT) || "null"); } catch (e) { return null; }
}
function setTourAt(at) {
  try { if (at) sessionStorage.setItem(TOUR_AT, JSON.stringify(at)); else sessionStorage.removeItem(TOUR_AT); } catch (e) { /* this page only */ }
  nameTour();
}
// With storage off, "seen" can't be kept: say yes, or the offer would come back on every page
function tourSeen() {
  try { return localStorage.getItem(TOUR_SEEN) !== null; } catch (e) { return true; }
}
function setTourSeen() {
  try { localStorage.setItem(TOUR_SEEN, "seen"); } catch (e) { /* never offered then */ }
}
function nameTour() {
  document.getElementById("tour-start").textContent = tourAt() && !tour.step ? "Continue the tour" : "Take the tour";
}

// ------------------------------------------------------------------ what is lit
const inSight = (el) => el.getClientRects().length > 0;
function tourTargets(step) {
  for (const sel of step.at) {
    const el = [...document.querySelectorAll(sel)].find(inSight);
    if (el) return [el, ...(step.also ? step.also(el) : []).filter((x) => x && inSight(x))];
  }
  return [];
}
// The part of the window a target can be seen in: under the sticky header, unless it's in it
function tourTop(el) {
  const header = document.querySelector(".site-header");
  return header.contains(el) || getComputedStyle(header).position !== "sticky" ? 0 : header.offsetHeight;
}
// The card is a sheet at the bottom where there's no room beside things (dashboard.css, the same query)
const sheet = window.matchMedia("(max-width: 640px), (max-height: 480px)");
const TOUR_GAP = 8;  // from what is lit to the outside of the ink line around it
const TOUR_BAND = 5;  // the yellow line outside that

function placeTour() {
  tour.queued = false;
  const { step, card, box, scrims } = tour;
  if (!step) return;
  const W = document.documentElement.clientWidth, H = window.innerHeight;
  const cover = sheet.matches ? card.offsetHeight : 0;
  document.body.style.paddingBottom = cover ? cover + "px" : "";  // room to scroll the page's end clear of the sheet
  const els = tourTargets(step);
  if (els.length && tour.reveal) {  // once for each step: after that the page is theirs to scroll
    tour.reveal = false;
    const r = els[0].getBoundingClientRect(), top = tourTop(els[0]) + 16;
    const room = H - top - 16 - cover;
    if (r.top < top || r.bottom > top + room) window.scrollBy(0, r.height > room || cover ? r.top - top : r.top - top - (room - r.height) / 2);
  }
  let hole = null;
  if (els.length) {
    const rects = els.map((e) => e.getBoundingClientRect()), top = tourTop(els[0]);
    hole = {
      l: Math.max(TOUR_BAND, Math.min(...rects.map((r) => r.left)) - TOUR_GAP), t: Math.max(top + TOUR_BAND, Math.min(...rects.map((r) => r.top)) - TOUR_GAP),
      r: Math.min(W - TOUR_BAND, Math.max(...rects.map((r) => r.right)) + TOUR_GAP), b: Math.min(H - cover - TOUR_BAND, Math.max(...rects.map((r) => r.bottom)) + TOUR_GAP),
    };
    if (hole.r <= hole.l || hole.b <= hole.t) hole = null;  // scrolled away
  }
  const put = (el, l, t, r, b) => { el.style.left = l + "px"; el.style.top = t + "px"; el.style.width = Math.max(0, r - l) + "px"; el.style.height = Math.max(0, b - t) + "px"; };
  const o = hole || { l: 0, t: H, r: W, b: H };
  put(scrims[0], 0, 0, W, o.t);
  put(scrims[1], 0, o.b, W, H);
  put(scrims[2], 0, o.t, o.l, o.b);
  put(scrims[3], o.r, o.t, W, o.b);
  box.hidden = !hole;
  if (hole) put(box, hole.l, hole.t, hole.r, hole.b);
  if (cover) { card.style.left = card.style.top = ""; return; }
  // the card goes where it covers nothing lit: below, above, beside; else over a corner of it
  const w = card.offsetWidth, c = card.offsetHeight, gap = 16, edge = 16;
  const x = Math.max(edge, Math.min(step.right ? o.r - w : o.l, W - w - edge)), y = Math.max(edge, Math.min(o.t, H - c - edge));
  const spots = hole ? [[x, o.b + gap], [x, o.t - gap - c], [o.r + gap, y], [o.l - gap - w, y]] : [[(W - w) / 2, (H - c) / 2]];
  const [left, at] = spots.find(([a, b]) => a >= edge && a + w <= W - edge && b >= edge && b + c <= H - edge) || [W - w - edge, H - c - edge];
  card.style.left = left + "px";
  card.style.top = at + "px";
}
function queueTour() {
  if (tour.queued || !tour.step) return;
  tour.queued = true;
  requestAnimationFrame(placeTour);
}

// ------------------------------------------------------------------ the steps
function openTourLayer() {
  if (tour.layer) return;
  tour.scrims = [0, 1, 2, 3].map(() => h("div", { class: "tour-scrim" }));
  tour.box = h("div", { class: "tour-box", hidden: true });
  tour.card = h("div", { class: "tour-card", role: "dialog", tabindex: -1, "aria-labelledby": "tour-title", "aria-describedby": "tour-text" });
  tour.layer = h("div", { id: "tour" }, tour.scrims, tour.box, tour.card);
  // a press on the tour isn't a press outside the user menu, which would close it while it's lit
  tour.layer.addEventListener("pointerdown", (e) => e.stopPropagation());
  document.body.append(tour.layer);
}
function closeTourLayer() {
  tour.layer?.remove();
  document.body.style.paddingBottom = "";
  tour.step = tour.layer = tour.card = tour.box = null;
  tour.scrims = [];
}
function showTourStep(step) {
  const i = TOUR.indexOf(step);
  closeOffer();
  openTourLayer();
  hideTip();
  document.getElementById("toast").hidden = true;  // it would lie over the card
  if (tour.step?.open) showAccount(false);
  tour.step = step;
  tour.reveal = true;
  step.open?.();
  const last = i === TOUR.length - 1;
  fill(tour.card,
    h("div", { class: "tour-head" }, h("span", { class: "kind" }, "Tour · " + (i + 1) + " of " + TOUR.length),
      last ? null : h("button", { type: "button", class: "linkish small", onclick: leaveTour }, "End tour")),
    h("h2", { id: "tour-title" }, step.title),
    h("div", { id: "tour-text" }, step.text(tourTargets(step)[0]).filter(Boolean).map((p) => (p instanceof HTMLDListElement ? p : h("p", {}, p)))),
    h("div", { class: "row" },
      i ? h("button", { type: "button", class: "btn btn-small btn-secondary", onclick: () => moveTour(-1) }, "Back") : null,
      h("button", { type: "button", class: "btn btn-small", onclick: () => moveTour(1) }, last ? "Done" : "Next")));
  nameTour();
  placeTour();
  // no room for the open menu above the sheet: its button is enough
  if (step.open && sheet.matches && document.getElementById("account-panel").getBoundingClientRect().bottom > window.innerHeight - tour.card.offsetHeight) {
    showAccount(false);
    placeTour();
  }
  tour.card.focus({ preventScroll: true });
}
function goToTour(step) {
  closeOffer();
  setTourSeen();
  const lab = PAGE === "lab" ? location.search + location.hash : tourAt()?.lab || "";  // their filter, to come back to
  setTourAt({ id: step.id, on: true, lab });
  if (step.page !== PAGE) location.assign(TOUR_PATH[step.page] + (step.page === "lab" ? lab : ""));  // that page takes it from there
  else if (state.status) showTourStep(step);
  else toast("The tour starts once the lab has loaded.");  // followTour() shows it then
}
function moveTour(by) {
  const next = TOUR[TOUR.indexOf(tour.step) + by];
  if (next) goToTour(next);
  else if (by > 0) endTour(null);
}
function endTour(at) {
  const menu = tour.step?.open;
  closeTourLayer();
  closeOffer();
  if (menu) showAccount(false);
  setTourAt(at);
  document.getElementById("account-button").focus({ preventScroll: true });  // where the tour is from now on
}
// Dismissed part-way: the menu takes this tab back to the same step
function leaveTour() {
  const at = tourAt();
  endTour(at && { ...at, on: false });
  toast("To go on with the tour, open your menu at the top right.");
}
function startTour() {
  const at = tour.step ? null : tourAt();  // pressed while the tour lights it: from the start
  showAccount(false);
  goToTour(TOUR.find((s) => at && s.id === at.id) || TOUR[0]);
}

// ------------------------------------------------------------------ the offer
// A panel in the corner that waits: someone who came to read a failure isn't stopped
function offerTour(title, text, yes, go, no, dismiss) {
  closeOffer();
  document.body.append(h("section", { id: "tour-offer", class: "panel tour-offer", "aria-labelledby": "tour-offer-title" },
    h("h2", { id: "tour-offer-title" }, title), h("p", {}, text),
    h("div", { class: "row" }, h("button", { type: "button", class: "btn btn-small", onclick: go }, yes),
      h("button", { type: "button", class: "btn btn-small btn-secondary", onclick: dismiss }, no))));
}
function closeOffer() { document.getElementById("tour-offer")?.remove(); }

// Called when the page's view is shown or taken away, and once there is a lab to show
function followTour() {
  if (document.getElementById("view").hidden) { closeTourLayer(); closeOffer(); return; }  // logged out
  if (!state.status || tour.step || document.getElementById("tour-offer")) return;
  const at = tourAt(), step = at && at.on && TOUR.find((s) => s.id === at.id);
  if (step && step.page === PAGE) showTourStep(step);
  else if (step) offerTour("You're part-way through the tour", "You can pick it up where you left off.", "Continue the tour", startTour, "End tour", leaveTour);
  else if (!tourSeen() && RENDER[PAGE]) {
    offerTour("New to the dashboard?", "A short tour shows what's on each page. You can leave it at any step.", "Take the tour", startTour, "Not now", () => {
      setTourSeen();
      closeOffer();
      document.getElementById("account-button").focus({ preventScroll: true });
      toast("The tour is in your menu at the top right, whenever you want it.");
    });
  }
}

document.getElementById("tour-start").addEventListener("click", startTour);
nameTour();
document.addEventListener("hillab:view", followTour);
// a live redraw replaces what is lit: find it again
new MutationObserver(() => { followTour(); queueTour(); }).observe(document.getElementById("view"), { childList: true, subtree: true });
window.addEventListener("resize", () => { tour.reveal = true; queueTour(); });
window.addEventListener("scroll", queueTour, true);
document.addEventListener("click", queueTour);  // the user menu opened or closed
document.fonts?.ready.then(queueTour);
// Back in the browser may bring back a page as it was left: go by where the tour is now
window.addEventListener("pageshow", (e) => { if (e.persisted) { closeTourLayer(); closeOffer(); followTour(); } });

// The keyboard stays with the card and what is lit: the rest is under the scrim
function tourStops() {
  const lit = tour.step ? tourTargets(tour.step) : [];
  const can = "a[href], button:not(:disabled), input:not(:disabled), select, summary, [tabindex='0']";
  const inside = [tour.card, ...lit].flatMap((el) => [...(el.matches(can) ? [el] : []), ...el.querySelectorAll(can)]);
  return [...new Set(inside)].filter(inSight);
}
document.addEventListener("keydown", (e) => {
  if (!tour.step) return;
  if (e.key === "Escape") { if (!e.defaultPrevented) leaveTour(); return; }
  if (e.key === "Tab") {
    const stops = tourStops(), i = stops.indexOf(document.activeElement);
    e.preventDefault();
    stops[i < 0 ? (e.shiftKey ? stops.length - 1 : 0) : (i + (e.shiftKey ? -1 : 1) + stops.length) % stops.length]?.focus();
    queueTour();
  } else if ((e.key === "ArrowRight" || e.key === "ArrowLeft") && tour.card.contains(document.activeElement) && !(e.altKey || e.ctrlKey || e.metaKey || e.shiftKey)) {
    e.preventDefault();
    const i = TOUR.indexOf(tour.step);
    if (e.key === "ArrowRight" ? i < TOUR.length - 1 : i > 0) moveTour(e.key === "ArrowRight" ? 1 : -1);
  }
});

followTour();
