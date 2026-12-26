// Invitations (decision 0043, section 5): the open ones, a new one, cancelling. Loaded before
// admin.js, whose tabs name invitesView. A new one's link is shown once, by madeView (tokens.js).
"use strict";

const NOTE_MAX = 200;
const inviteLasts = () => { const n = lastDays().invite; return n + (n === 1 ? " day" : " days"); };
const inviteHref = (key) => adminHash({ tab: "invites", in: key });
// key: a project or lab to have picked already
const inviteLink = (key, text, attrs) => h("a", { ...(attrs || {}), href: inviteHref(key) }, text);

function invitesView(d, at) {
  const open = d.invites;
  return [
    (adminState().made || {})[at.tab] ? null : inviteForm(d, at),
    h("h2", { id: "h-invites", tabindex: -1 }, "Open invitations"),
    stacked(table(["Role", "Who it's for|The note its maker left. The invited person doesn't see it.", "Made", "Expires", ""],
      open.map((i) => inviteRow(i, d)), "None. One leaves this list when it's accepted or cancelled, or after " + inviteLasts() + "."))];
}
function inviteRow(i, d) {
  const key = placeOf(i);
  const cell = h("td", { class: "actions" }), slot = h("div", { class: "control" }), problem = "invite " + i.id;
  const b = h("button", { class: "btn btn-small btn-secondary", type: "button", id: "uninvite-" + i.id, "aria-label": "Cancel the invitation" + (i.note ? " for " + i.note : "") + ", " + roleWords(i) }, "Cancel");
  b.addEventListener("click", () => {
    adminState().problem = null;
    document.querySelector(".problem")?.remove();
    confirmInline(slot, h("div", { class: "change-what" }, h("p", {}, h("b", {}, "Cancel this invitation to be " + roleIn(i.role, key) + "?")),
      h("p", {}, "Its link stops working at once, even for someone who is logging in with it now.")), "Cancel invitation", false, false,
    () => save({ button: b, key: problem, heading: ["h-invites"], call: ["DELETE", "/access/invites/" + encodeURIComponent(i.id)],
      done: () => "The invitation is cancelled" }), "Keep it", { cancelled: () => { if (adminState().held) redrawAdmin(); } });
  });
  slot.append(b);
  cell.append(slot);
  const note = problemNote(problem);
  if (note) cell.append(note);
  return h("tr", {}, h("td", { class: "any" }, roleWords(i), i.works === false ? h("div", { class: "small" }, h("b", {}, "Its link doesn't work now"), i.problem ? ": " + i.problem : null) : null),
    h("td", { class: "any" }, i.note || h("span", { class: "muted" }, "No note")),
    h("td", { class: "small made" }, h("span", { class: "mono any" }, i.by), h("div", { class: "muted day", title: exactly(i.created_at) }, ago(i.created_at))),
    h("td", { class: "small day" }, h("span", { title: exactly(i.expires_at) }, inDays(i.expires_at))), cell);
}
function inviteForm(d, at) {
  const { access } = d;
  const top = [h("h2", { class: "form-name", id: "h-invite", tabindex: -1 }, "Invite someone")];
  if (!access) return [top, accessNote(d)];
  if (!access.projects.length && !access.labs.length) return [top, h("p", { class: "empty" }, access.all ? "config.yaml has no projects or labs yet, so there's nothing to invite anyone to." : "You don't maintain any project now, so you can't invite anyone.")];
  const known = [...access.projects.map((x) => "project:" + x.id), ...access.labs.map((x) => "lab:" + x.id)];
  const place = h("select", { class: "input", id: "invite-place", "data-draft": "" }, h("option", { value: "" }, "Choose…"), placeOptions(access, known.includes(at.in) ? at.in : ""));
  const role = h("select", { class: "input", id: "invite-role", "data-draft": "" });
  const note = h("input", { class: "input", id: "invite-note", maxlength: NOTE_MAX, autocomplete: "off", "data-draft": "", "aria-describedby": "invite-hint" });
  const button = h("button", { class: "btn", type: "submit", id: "invite-go" }, "Make invitation"), wrong = errorLine("invite-error");
  const roles = () => fill(role, rolesToGive(access, place.value || "project:").map((r) => h("option", { value: r }, r)));
  roles();
  place.addEventListener("change", () => { const was = role.value; roles(); if ([...role.options].some((o) => o.value === was)) role.value = was; wrong.say(null, place); });
  const form = h("form", { class: "addform", novalidate: true }, top,
    h("p", {}, "You get a link that gives one role. HIL Lab sends no email, so send the link yourself, to one person: ", h("b", {}, "whoever accepts it first gets the role"), ". It works once, for " + inviteLasts() + ", and lets them log in even if the allow-list wouldn't."),
    h("div", { class: "row" }, h("label", { class: "field" }, "Project or lab", place), h("label", { class: "field" }, "Role", role), h("label", { class: "field" }, "Who it's for (optional)", note), button),
    wrong.line, problemNote("invite"),
    h("p", { class: "small muted", id: "invite-hint" }, "Who it's for is a note for this list. The invited person doesn't see it."));
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    if (isBusy(button)) return;
    if (!place.value) { wrong.say("Choose the project or lab to invite them to.", place); return; }
    const body = { role: role.value, ...inPlace(place.value) };
    if (note.value.trim()) body.note = note.value.trim();
    adminState().problem = null;
    document.querySelector(".problem")?.remove();
    save({ button, key: "invite", focus: ["made-title"], call: ["POST", "/access/invites", body], done: (r) => { keepMade(at.tab, madeInvite(r)); return "Made the invitation"; } });
  });
  return form;
}
function madeInvite(i) {
  return { title: "Copy this link now", label: "Link to be " + roleIn(i.role, placeOf(i)), value: i.url, copy: "Copy link", kept: "I've sent it", back: "invite-place",
    lost: "If you lose it, cancel the invitation below and make another.",
    about: h("p", {}, "Send it yourself, privately, to ", i.note ? h("b", {}, i.note) : "one person", ". Whoever accepts it first becomes " + roleIn(i.role, placeOf(i)) + "."),
    uses: h("p", {}, "It works once, until " + exactly(i.expires_at) + ".") };
}
