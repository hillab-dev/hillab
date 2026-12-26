"""Invitations: a link that gives one role, once (decision 0043, section 5).

The link is ``<public_url>/auth/invite#<secret>``. The access file keeps only the secret's
SHA-256, and so does a login on its way to accept one (``PendingLogin.invite``).

Accepting is one change under the access file's lock: the invitation is found and checked again
there, so two people with one link can't both get in, and one cancelled while its person was at
the login provider lets nobody in. It ties the role to the account's immutable id. An
invitation never gives ``admin`` and never lowers a role.

It works only while whoever made it could still give its role (``standing.inviter``). A project's
maintainers make them for its viewers and developers; someone the allow-list refuses who comes in
by one of those is a guest of that project (``AccessData.guest_in``).
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from hillab import audit, policy
from hillab.audit import AuditUnavailable, Subject
from hillab.home import auth_days
from hillab.policy import LEVELS, Forbidden
from hillab.service.auth import roles, standing
from hillab.service.auth import sessions as sessions_mod
from hillab.service.auth.access import (
    PROJECT_ROLES,
    AccessData,
    AccessError,
    AccessFile,
    Admission,
    Grant,
    Invite,
    put_grant,
    same_subject,
)

if TYPE_CHECKING:
    from hillab.home import Config
    from hillab.principal import Principal
    from hillab.service.auth.access import Role
    from hillab.service.auth.sessions import SessionTable

INVITE_PREFIX = "hlinv_"
NOTE_MAX = 200


@dataclass(frozen=True)
class Accepted:
    """What accepting did. ``kept``: the role the account already had there, if it was as high:
    it stays as it was."""

    invite: Invite
    kept: Role | None = None


def link(public_url: str, secret: str) -> str:
    """In the fragment: a browser sends that to no server, log or other site."""
    return f"{public_url.rstrip('/')}/auth/invite#{secret}"


def invite_json(i: Invite, problem: str | None = None) -> dict[str, Any]:
    """An invitation for the API: never its hash. ``problem``: why it doesn't work now."""
    return {
        **i.model_dump(exclude={"sha256", "by_id"}),
        "works": problem is None,
        "problem": problem,
    }


def expired(i: Invite) -> bool:
    """Past its time; a time that can't be read counts as past."""
    try:
        at = datetime.fromisoformat(i.expires_at)
    except ValueError:
        return True
    return (at if at.tzinfo else at.replace(tzinfo=UTC)).timestamp() <= sessions_mod.now()


def place_known(config: Config, project: str | None, lab: str | None) -> bool:
    """Does config have the project or lab?"""
    from hillab.home import repo_project

    if project is not None:
        return any(repo_project(r) == project for r in config.repos)
    return any(x.id == lab for x in config.labs)


def _config_admins(config: Config) -> bool:
    return config.auth is not None and bool(config.auth.admins)


# ------------------------------------------------------------------ an admin's part
def create(
    file: AccessFile,
    config: Config,
    who: Principal,
    *,
    role: Role,
    project: str | None = None,
    lab: str | None = None,
    note: str | None = None,
    table: SessionTable | None = None,
) -> tuple[Invite, str]:
    """A new invitation and its secret, which is shown once. Not made if it can't be recorded.
    Forbidden if ``who`` may not give that role, also by the time it's written (``table``)."""
    policy.check_give(who, role, project, lab)
    if role == "admin":
        raise AccessError(
            "admin_invite",
            "an invitation can't give admin: invite them to a project, then make them an admin",
        )
    if role in PROJECT_ROLES and (project is None or lab is not None):
        raise AccessError("bad_place", f"{role} is a role in a project: name the project, no lab")
    if role == "lab-admin" and (lab is None or project is not None):
        raise AccessError("bad_place", "lab-admin is a role in a lab: name the lab, no project")
    if not place_known(config, project, lab):
        kind, name = ("project", project) if project is not None else ("lab", lab)
        raise AccessError(f"unknown_{kind}", f"config.yaml has no {kind} {name!r}")
    secret = INVITE_PREFIX + secrets.token_urlsafe(32)
    t = sessions_mod.now()
    days = auth_days(config)["invite"]
    invite = Invite(
        sha256=sessions_mod.sha256(secret),
        role=role,
        project=project,
        lab=lab,
        note=(note or "").strip()[:NOTE_MAX] or None,
        by=who.name,
        by_id=who.id,
        created_at=sessions_mod.iso_at(t) or "",
        expires_at=sessions_mod.iso_at(t + days * 86400) or "",
    )
    with file.change(config_admins=_config_admins(config)) as data:
        if table is not None:
            policy.check_give(table.again(who, data), role, project, lab)
        _drop_expired(data)
        data.invites.append(invite)
        audit.emit(
            "invite.created",
            actor=who,
            subject=Subject("invite", invite.id),
            lab=lab,
            project=project,
            role=role,
            expires_at=invite.expires_at,
        )
    return invite, secret


def open_invites(
    file: AccessFile, config: Config, who: Principal, table: SessionTable
) -> list[dict[str, Any]]:
    """The invitations ``who`` may manage that haven't expired, newest first, with why one
    doesn't work any more. Expired ones are deleted on the way."""
    sweep(file, config)
    data = file.read()
    found = [
        i for i in data.invites if not expired(i) and policy.may_give(who, i.role, i.project, i.lab)
    ]
    return [
        invite_json(i, _problem(i, data, who, config, table))
        for i in sorted(found, key=lambda i: i.created_at, reverse=True)
    ]


def _problem(
    i: Invite, data: AccessData, who: Principal, config: Config, table: SessionTable
) -> str | None:
    """Why an open invitation doesn't work. A maintainer isn't told what became of whoever made
    it: that's about a person, not their project."""
    if not place_known(config, i.project, i.lab):
        return f"config.yaml no longer has {i.project or i.lab}"
    try:
        standing.inviter(table, i, data)
    except standing.NotNow as e:
        if policy.may(who, "access.manage"):
            return str(e)
        return "whoever made it can't give this role any more"
    return None


def sweep(file: AccessFile, config: Config) -> int:
    """Delete the expired invitations; how many. Writes nothing if there are none."""
    if not any(expired(i) for i in file.read().invites):
        return 0
    with file.change(config_admins=_config_admins(config)) as data:
        return _drop_expired(data)


def _drop_expired(data: AccessData) -> int:
    n = len(data.invites)
    data.invites[:] = [i for i in data.invites if not expired(i)]
    return n - len(data.invites)


def cancel(
    file: AccessFile,
    config: Config,
    who: Principal,
    invite_id: str,
    table: SessionTable | None = None,
) -> AuditUnavailable | None:
    """Cancel one. It goes ahead even if it can't be recorded; that error is returned.
    Forbidden if ``who`` may not manage it; a maintainer hears the same for one that isn't
    there."""
    unrecorded: AuditUnavailable | None = None
    with file.change(config_admins=_config_admins(config)) as data:
        found = next((i for i in data.invites if i.id == invite_id and not expired(i)), None)
        if table is not None:
            who = table.again(who, data)
        if not policy.may(who, "access.manage") and (
            found is None or not policy.may_give(who, found.role, found.project, found.lab)
        ):
            raise Forbidden(
                f"there's no open invitation {invite_id} that {who.name} may cancel: it was used,"
                " cancelled or expired, or only an admin can cancel it"
            )
        if found is None:
            raise AccessError(
                "no_invite", f"no open invitation {invite_id}: it was used, cancelled or expired"
            )
        data.invites.remove(found)
        try:
            audit.emit(
                "invite.cancelled",
                actor=who,
                subject=Subject("invite", found.id),
                lab=found.lab,
                project=found.project,
                role=found.role,
            )
        except AuditUnavailable as e:
            unrecorded = e
    return unrecorded


# ------------------------------------------------------------------ the invited person's part
def find(data: AccessData, sha256: str, config: Config, table: SessionTable) -> Invite:
    """The good invitation with this hash. AccessError ``bad_invite`` for any other, the same
    whether it was used, cancelled, expired or never there. One whose maker couldn't give its
    role now is no good either."""
    return _find(data, sha256, config, table)[0]


def _find(
    data: AccessData, sha256: str, config: Config, table: SessionTable
) -> tuple[Invite, Principal]:
    """``find``, and whoever made it, as they are now."""
    bad = AccessError("bad_invite", "this invitation was used, cancelled or has expired")
    found: Invite | None = None
    for i in data.invites:  # every one, in constant time each
        if secrets.compare_digest(i.sha256.encode(), sha256.encode()):
            found = i
    if (
        found is None
        or found.role == "admin"  # ``create`` refuses it: the file was edited by hand
        or expired(found)
        or not place_known(config, found.project, found.lab)
    ):
        raise bad
    try:
        return found, standing.inviter(table, found, data)
    except standing.NotNow:
        raise bad from None


def accept(
    file: AccessFile,
    config: Config,
    sha256: str,
    person: Principal,
    table: SessionTable,
    *,
    admit: bool = True,
) -> Accepted:
    """Give ``person`` the invitation's role and delete the invitation: all of it or nothing, the
    audit event included. ``admit``: also let them log in from now on whatever the allow-list
    says; not for someone it lets in, who must still lose access by leaving the org. Raises AccessError
    (``bad_invite``, ``suspended``, ``bad_account``) or AuditUnavailable."""
    with file.change(config_admins=_config_admins(config)) as data:
        invite, inviter = _find(data, sha256, config, table)
        if data.suspension(person.id) is not None:
            raise AccessError("suspended", f"{person.name} is suspended")
        # an id no role could match: don't use the invitation up on it
        if why := roles.subject_problem(person.id, config, star_ok=False):
            raise AccessError("bad_account", f"{person.name} can't be given a role: {why}")
        new = Grant(
            subject=person.id,
            label=person.name,
            role=invite.role,
            project=invite.project,
            lab=invite.lab,
            by=invite.by,
            by_id=invite.by_id,
            at=sessions_mod.iso_at(sessions_mod.now()) or "",
            via=f"invite:{invite.id}",
        )
        # Another entry (their login, a team) can only add to this one: the highest role counts.
        old = next(
            (
                g
                for g in data.grants
                if same_subject(g.subject, new.subject) and g.place == new.place
            ),
            None,
        )
        kept = old.role if old is not None and _rank(old.role) >= _rank(new.role) else None
        if kept is None:
            put_grant(data, new)
        # Whoever manages access lets someone in everywhere; a maintainer, to their project. For
        # someone in by an invitation already, this one may let them in further.
        guest = data.guest_in(person.id)
        everywhere = policy.may(inviter, "access.manage")
        new_here = admit and not data.is_admitted(person.id)
        if new_here or (guest is not None and (everywhere or invite.project not in guest)):
            data.admitted.append(
                Admission(
                    person_id=person.id,
                    label=person.name,
                    invite=invite.id,
                    at=new.at,
                    project=None if everywhere else invite.project,
                )
            )
        data.invites.remove(invite)
        change: dict[str, Any] = {}
        if old is not None:
            change = {"kept_role": kept} if kept else {"replaced_role": old.role}
        audit.emit(
            "invite.accepted",
            actor=person,
            subject=Subject("invite", invite.id),
            lab=invite.lab,
            project=invite.project,
            role=invite.role,
            invited_by=invite.by,
            invited_by_id=invite.by_id,
            **change,
        )
    return Accepted(invite, kept)


def _rank(role: str) -> int:
    return LEVELS.get(role, 0)  # lab-admin: the only role in a lab, so always equal
