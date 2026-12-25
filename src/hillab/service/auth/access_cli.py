"""``hillab access``: who has which role, on the coordinator itself (decision 0043).

It works on the access file directly, as ``hillab token`` does on its own, so it works with the
daemon stopped and when nobody can log in. A running daemon sees each change on its next
request. Audit events are written from this process: a grant that can't be recorded isn't made;
taking access away goes ahead, and the command says it isn't recorded and exits 1.
"""

from __future__ import annotations

import sys
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, NoReturn, cast

import typer
from pydantic import ValidationError

from hillab.cli import HomeOpt, JsonOpt
from hillab.cli.output import emit_json
from hillab.home import Home
from hillab.service.auth import access, transfer
from hillab.service.auth.access import (
    PROJECT_ROLES,
    AccessData,
    AccessError,
    AccessFile,
    Grant,
    Suspension,
    put_grant,
    same_subject,
    take_grant,
    why_unreadable,
)
from hillab.service.auth.known import Known, give, others, works

if TYPE_CHECKING:
    from hillab.api.tokens import TokenEntry
    from hillab.home import Config

access_app = typer.Typer(
    help="Who has which role here. Run it on the coordinator.", no_args_is_help=True
)

ROLES = (*PROJECT_ROLES, "lab-admin", "admin")

ProjectOpt = Annotated[str | None, typer.Option("--project", help="A project in config.yaml.")]
LabOpt = Annotated[str | None, typer.Option("--lab", help="A lab in config.yaml.")]
DryRunOpt = Annotated[
    bool, typer.Option("--dry-run", help="Show what would change, and change nothing.")
]


def _fail(message: str, code: int = 1) -> NoReturn:
    typer.echo(message, err=True)
    raise typer.Exit(code)


def _esc(text: Any) -> str:
    from hillab.util.text import esc

    return esc(text)


# ------------------------------------------------------------------ the home
def _open(home: Path | None) -> tuple[Home, Config, AccessFile]:
    h = Home.resolve(home)
    if not h.root.is_dir():
        _fail(f"no HIL Lab home at {h.root}: give --home or set HILLAB_HOME", 2)
    _not_as_root(h)
    try:
        config = h.config()
    except Exception as e:
        _fail(f"{h.config_path}: {why_unreadable(e)}", 2)
    return h, config, AccessFile.at(h)


def _not_as_root(h: Home) -> None:
    """Root would leave files the daemon's own user can't read, and the daemon would then
    refuse everyone."""
    if why := h.not_as_root():
        _fail(why, 2)


def _config_admins(config: Config) -> bool:
    return config.auth is not None and bool(config.auth.admins)


def _unreadable(f: AccessFile, e: Exception) -> NoReturn:
    _fail(f"{f.path} can't be read, so nothing was changed: {why_unreadable(e)}")


def _read(f: AccessFile) -> AccessData:
    try:
        return f.read()
    except (ValidationError, OSError, UnicodeDecodeError) as e:
        _unreadable(f, e)


def _works(h: Home, config: Config) -> Callable[[AccessData, Grant], bool]:
    """``known.works`` with this home's people, read only if there's an admin grant to judge."""
    seen: list[People] = []

    def check(data: AccessData, g: Grant) -> bool:
        if not seen:
            seen.append(People.of(h))
        # without the index, who has logged in can't be told: count them all
        return bool(seen[0].problem) or works(data, g, seen[0], config)

    return check


@contextmanager
def _change(h: Home, config: Config, f: AccessFile) -> Iterator[AccessData]:
    """The access file to change, with audit events going to the home's log. Any refusal ends
    the command, with nothing written."""
    from hillab import audit
    from hillab.plugins import offline_audit_sink

    _read(f)  # a damaged file is told apart from a bad change
    try:
        with (
            audit.installed(offline_audit_sink(h)),
            f.change(config_admins=_config_admins(config), works=_works(h, config)) as data,
        ):
            yield data
    except audit.AuditUnavailable as e:
        _fail(f"nothing was changed, because it can't be recorded in the audit log: {e}")
    except AccessError as e:
        _fail(f"nothing was changed: {e}")
    except transfer.TransferError as e:
        _fail(f"nothing was changed:\n{e}", 2)
    except OSError as e:
        _fail(f"nothing was changed: {e}")


@contextmanager
def _trying(h: Home, config: Config, f: AccessFile) -> Iterator[AccessData]:
    """As ``_change``, on a copy that isn't written: for a dry run."""
    data = _read(f).model_copy(deep=True)
    lets_in = _works(h, config)
    had = access.admins_there(data, lets_in)
    try:
        yield data
        if not _config_admins(config):
            access.check_admin_left(had, data, lets_in)
    except AccessError as e:
        _fail(str(e))


def _audit(kind: str, subject: tuple[str, str] | None, **details: Any) -> None:
    from hillab import audit
    from hillab.principal import local

    audit.emit(kind, actor=local(), subject=audit.Subject(*subject) if subject else None, **details)


def _granted(g: Grant, old: Iterable[Grant]) -> None:
    """Inside the change: no event, no grant."""
    _audit(
        "access.granted",
        ("person", g.subject),
        project=g.project,
        lab=g.lab,
        grant=g.id,
        role=g.role,
        label=g.label,
        via=g.via,
        replaces=", ".join(sorted({o.role for o in old})) or None,
    )


def _taken(h: Home, events: list[Callable[[], None]]) -> None:
    """After the change: access that was taken away stays away, recorded or not."""
    from hillab import audit
    from hillab.plugins import offline_audit_sink

    failed: Exception | None = None
    with audit.installed(offline_audit_sink(h)):
        for emit in events:
            try:
                emit()
            except audit.AuditUnavailable as e:
                failed = e
    if failed is not None:
        _fail(f"warning: this was done, but it isn't in the audit log: {failed}")


def _removed(g: Grant, via: str = "manual") -> Callable[[], None]:
    return lambda: _audit(
        "access.removed",
        ("person", g.subject),
        project=g.project,
        lab=g.lab,
        grant=g.id,
        role=g.role,
        label=g.label,
        via=via,
    )


def _taken_with_tokens(h: Home, events: list[Callable[[], None]], tokens: list[TokenEntry]) -> None:
    """``_taken``, and ``token.revoked`` for each token revoked with it."""
    from hillab.api.tokens import audit_revoked
    from hillab.principal import local

    def revoked() -> None:
        if (why := audit_revoked(tokens, local())) is not None:
            raise why

    _taken(h, [*events, revoked])


# ------------------------------------------------------------------ tokens
def _token_lines(tokens: Iterable[TokenEntry]) -> list[str]:
    return [
        f"  {t.id}  {_esc(t.name)}  "
        + (f"used {t.last_used_at}" if t.last_used_at else "never used")
        for t in tokens
    ]


def _left_by_admins(
    h: Home, config: Config, people: People, was: AccessData, now: AccessData
) -> None:
    """Say which tokens still work of anyone who was an admin with ``was`` and isn't with
    ``now``."""
    from hillab.api.tokens import TokenRegistry
    from hillab.service.auth.people import left_by_admins

    try:
        left = left_by_admins(TokenRegistry(h.tokens), people.rows, config, h, was, now)
    except (OSError, ValueError):
        typer.echo(f"{h.tokens} can't be read: tokens they made may still work", err=True)
        return
    if left:
        typer.echo("Tokens made by someone who loses admin, which still work:")
        for line in _token_lines(left):
            typer.echo(line)
        typer.echo("Revoke one with: hil token revoke <id>")


# ------------------------------------------------------------------ people
@dataclass
class People(Known):
    """What this home knows of who is who: people who logged in (from the index, which may be
    gone or unreachable) and the names pinned to their ids."""

    problem: str | None = None  # why the index couldn't be read

    @classmethod
    def of(cls, h: Home) -> People:
        from sqlalchemy import create_engine, select
        from sqlalchemy.exc import SQLAlchemyError

        from hillab.records.index import is_db_url
        from hillab.service.auth.people import person_t
        from hillab.service.auth.roles import Pins

        out = cls()
        try:
            out.pins = Pins.at(h).load()
        except (OSError, ValueError) as e:
            _fail(f"{h.auth / 'pins.json'} can't be read, so nothing was changed: {e}")
        if not h.has_index():
            out.problem = "there is no index yet"
            return out
        try:
            where = h.index_location
            engine = create_engine(str(where) if is_db_url(where) else f"sqlite:///{where}")
            try:
                with engine.connect() as c:
                    out.rows = [dict(r) for r in c.execute(select(person_t)).mappings()]
            finally:
                engine.dispose()
        except (SQLAlchemyError, OSError, ValueError, ImportError) as e:
            out.problem = f"the index can't be read ({str(e).splitlines()[0]})"
        return out


def _one_person(text: str, ids: set[str], people: People) -> str:
    """The one id ``text`` is, or the command ends saying which to choose from."""
    if len(ids) == 1:
        return next(iter(ids))
    provider = text.split(":", 1)[0]
    if ids:
        _fail(
            f"{text} is more than one account here: {', '.join(sorted(ids))}. "
            "Use the id of the one you mean",
            2,
        )
    why = f" ({people.problem})" if people.problem else ""
    _fail(f"nobody who logged in here is {text}{why}. Use their id: {provider}:id/<id>", 2)


def _person(text: str, data: AccessData, people: People, config: Config) -> str:
    from hillab.service.auth.roles import parse_subject, subject_problem

    if people.row(text) is not None:
        return text  # whatever a provider's ids look like
    try:
        s = parse_subject(text)
        if s.kind in ("any", "group"):
            raise ValueError(f"{text!r} isn't one person: use github:alice or github:id/583231")
    except ValueError as e:
        _fail(str(e), 2)
    if s.kind == "id":
        if why := subject_problem(text, config, star_ok=False):
            _fail(why, 2)
        return text
    return _one_person(text, people.ids(text, data), people)


def _is_config_admin(person_id: str, label: str | None, people: People, h: Home, c: Config) -> bool:
    from hillab.principal import Principal
    from hillab.service.auth import roles, sessions

    provider, _, ident = person_id.partition(":id/")
    row = people.row(person_id)
    p = Principal(
        kind="person",
        id=person_id,
        name=label or person_id,
        provider=provider,
        login=label.partition(":")[2] if label else None,
        subject=ident,
        groups=sessions.groups_of(row) if row else frozenset(),
    )
    return roles.is_config_admin(p, c, roles.PinsSnapshot.at(h))


# ------------------------------------------------------------------ showing it
def _who(subject: str, label: str | None) -> str:
    return _esc(f"{label} ({subject})" if label and label != subject else subject)


def _role(g: Grant) -> str:
    """``a developer of project fw``, to follow "is now"."""
    return "an admin" if g.role == "admin" else f"a {g.role} of {transfer.place_text(g.place)}"


def summary(data: AccessData, config: Config) -> dict[str, Any]:
    """Who has access, as ``hillab access list --json`` prints it."""
    known = transfer.places(config)
    admins = config.auth.admins if config.auth is not None else []
    return {
        "config_admins": [
            {"subject": s, "path": f"auth.admins[{i}]"} for i, s in enumerate(admins)
        ],
        "grants": [
            {**g.model_dump(), "known": g.place in known}
            for g in sorted(data.grants, key=lambda g: (g.place, g.subject.lower()))
        ],
        "suspended": [s.model_dump() for s in data.suspended],
        "admitted": [a.model_dump() for a in data.admitted],
    }


def summary_lines(s: dict[str, Any]) -> list[str]:
    """``summary`` for a person to read."""
    rows = [
        (_who(a["subject"], None), "admin", "everything", f"config.yaml, {a['path']}", "")
        for a in s["config_admins"]
    ]
    for g in s["grants"]:
        place = Grant.model_validate({k: v for k, v in g.items() if k != "known"}).place
        where = transfer.place_text(place)
        if not g["known"]:
            where += " (not in config.yaml: gives nothing)"
        by = f"{g['by']}, {g['at'][:10]}"
        if g["via"] != "manual":
            by += f" ({g['via']})"
        rows.append((_who(g["subject"], g["label"]), g["role"], _esc(where), _esc(by), g["id"]))
    out = []
    if rows:
        table = [("WHO", "ROLE", "WHERE", "GIVEN BY", "ID"), *rows]
        widths = [max(len(r[i]) for r in table) for i in range(5)]
        out += [
            "  ".join(c.ljust(w) for c, w in zip(r, widths, strict=True)).rstrip() for r in table
        ]
    else:
        out.append("Nobody has a role.")
    if s["suspended"]:
        out += ["", "Suspended (their roles give them nothing):"]
        for x in s["suspended"]:
            why = f": {x['reason']}" if x["reason"] else ""
            out.append(
                f"  {_who(x['person_id'], x['label'])}  by {_esc(x['by'])}, "
                f"{x['at'][:10]}{_esc(why)}"
            )
    if s["admitted"]:
        out += ["", "Let in by an invitation, whatever the allow-list says:"]
        out += [f"  {_who(x['person_id'], x['label'])}  {x['at'][:10]}" for x in s["admitted"]]
    return out


def leftover(config: Config) -> str | None:
    """What to say while config still holds roles that moved."""
    if not transfer.config_entries(config):
        return None
    return (
        "config.yaml still has roles: or admins: under repos: or labs:. They no longer "
        "give anyone access. Run: hil access import"
    )


# ------------------------------------------------------------------ commands
@access_app.command("list")
def list_(
    project: ProjectOpt = None,
    lab: LabOpt = None,
    home: HomeOpt = None,
    json_out: JsonOpt = False,
) -> None:
    """Who has which role, and who is suspended.

    With --project or --lab: the roles there, and the admins, who may do everything."""
    _, config, f = _open(home)
    data = _read(f)
    wanted = {p for p in (("project", project), ("lab", lab)) if p[1] is not None}
    known = transfer.places(config) | {g.place for g in data.grants}
    for p in wanted:
        if p not in known:
            _fail(f"no {transfer.place_text(cast('tuple[str, str]', p))}", 2)
    if wanted:
        shown = [g for g in data.grants if g.place in wanted or g.role == "admin"]
        data = data.model_copy(update={"grants": shown})
    s = summary(data, config)
    if json_out:
        emit_json("access.list", s)
    else:
        for line in summary_lines(s):
            typer.echo(line)
    if note := leftover(config):
        typer.echo(note, err=True)


def _place_for(role: str, project: str | None, lab: str | None, config: Config) -> None:
    if role not in ROLES:
        _fail(f"no role {role!r}: use {', '.join(ROLES)}", 2)
    if role in PROJECT_ROLES and (project is None or lab is not None):
        _fail(f"{role} is a role in one project: give --project, and not --lab", 2)
    if role == "lab-admin" and (lab is None or project is not None):
        _fail("lab-admin is a role in one lab: give --lab, and not --project", 2)
    if role == "admin" and (lab is not None or project is not None):
        _fail("an admin may do everything: leave out --project and --lab", 2)
    known = transfer.places(config)
    for kind, name in (("project", project), ("lab", lab)):
        if name is not None and (kind, name) not in known:
            have = ", ".join(sorted(n for k, n in known if k == kind)) or "none"
            _fail(f"config.yaml has no {kind} {name!r} (it has: {have})", 2)


@access_app.command("grant")
def grant(
    subject: Annotated[
        str,
        typer.Argument(
            help="github:alice, github:id/583231, github:@org/team, or '*' for everyone who can "
            "log in (viewer only)."
        ),
    ],
    role: Annotated[str, typer.Argument(help=f"One of {', '.join(ROLES)}.")],
    project: ProjectOpt = None,
    lab: LabOpt = None,
    home: HomeOpt = None,
) -> None:
    """Give a person or a team a role, in place of the one they have there.

    Someone who has logged in is stored by their id, so a rename changes nothing. A name nobody
    has logged in with is tied to the first account that does."""
    from hillab.principal import local
    from hillab.service.auth.roles import parse_subject, subject_problem

    h, config, f = _open(home)
    _place_for(role, project, lab, config)
    if config.auth is None:
        _fail("config.yaml has no auth:, so nobody can log in. Set up login first", 2)
    if why := subject_problem(subject, config, star_ok=role == "viewer"):
        _fail(why, 2)
    s = parse_subject(subject)
    people = People.of(h)
    me = local()
    with _change(h, config, f) as data:
        if s.kind == "login" and (ids := people.ids(subject, data)):
            subject = _one_person(subject, ids, people)
        new = Grant.model_validate(
            {
                "subject": subject,
                "role": role,
                "project": project,
                "lab": lab,
                "by": me.name,
                "by_id": me.id,
            }
        )
        # tried on a copy first: the role they already have is no change, and no audit event
        new, old = give(data.model_copy(deep=True), new, people)
        subject, label = new.subject, new.label
        same = len(old) == 1 and old[0].role == role and old[0].subject == subject
        if not same:
            new, old = give(data, new, people)
            _granted(new, old)
    who = _who(subject, label)
    if same:
        typer.echo(f"{who} is already {_role(new)}. Nothing changed.")
        return
    was = f" (was {', '.join(sorted({g.role for g in old}))})" if old else ""
    typer.echo(f"{who} is now {_role(new)}{was}: {new.id}")
    if s.kind == "login" and ":id/" not in subject:
        typer.echo(f"The role goes to the first account that logs in as {subject}.")
    if any(people.names(subject, x.person_id, x.label) for x in data.suspended):
        typer.echo(
            f"They are suspended, so it gives them nothing until: hil access restore {_esc(subject)}"
        )


@access_app.command("revoke")
def revoke(
    who: Annotated[
        str, typer.Argument(metavar="GRANT|SUBJECT", help="An id from the list, or who has it.")
    ],
    project: ProjectOpt = None,
    lab: LabOpt = None,
    home: HomeOpt = None,
) -> None:
    """Take a role away, from the person's next request on."""
    if project is not None and lab is not None:
        _fail("give --project or --lab, not both", 2)
    h, config, f = _open(home)
    people = People.of(h)
    with _change(h, config, f) as data:
        was = AccessData(grants=list(data.grants), admitted=list(data.admitted))
        by_id = data.grant(who)
        if by_id is not None:
            found = [by_id]
        else:
            found = [g for g in data.grants if same_subject(g.subject, who)]
            if ids := _ids_for(who, data, people):
                person = _one_person(who, ids, people)
                label = people.label(person, data)
                found = [
                    g for g in data.grants if g in found or people.names(g.subject, person, label)
                ]
        if project is not None:
            found = [g for g in found if g.place == ("project", project)]
        if lab is not None:
            found = [g for g in found if g.place == ("lab", lab)]
        if not found:
            where = f" in {project or lab}" if project or lab else ""
            _fail(f"no grant {who}{where}: see hil access list")
        if len({g.place for g in found}) > 1:
            for g in found:
                typer.echo(f"{g.id}  {g.role}  {transfer.place_text(g.place)}", err=True)
            _fail(f"{who} has more than one role: give an id, --project or --lab", 2)
        for g in found:
            take_grant(data, g.id)
        now = AccessData(grants=list(data.grants), admitted=was.admitted)
        left = [x for g in found for x in others(data, g, people)]
    for g in found:
        typer.echo(f"{_who(g.subject, g.label)} is no longer {_role(g)}")
    for g in {g.id: g for g in left}.values():
        typer.echo(f"They are still {_role(g)}, through {g.id} ({_esc(g.subject)})")
    if any(g.role == "admin" for g in found):
        _left_by_admins(h, config, people, was, now)
    _taken(h, [_removed(g) for g in found])


def _ids_for(who: str, data: AccessData, people: People) -> set[str]:
    if who == "*" or ":" not in who or ":@" in who:
        return set()
    return {who} if ":id/" in who else people.ids(who, data)


@access_app.command("suspend")
def suspend(
    person: Annotated[str, typer.Argument(help="github:id/583231, or github:alice.")],
    reason: Annotated[str | None, typer.Option("--reason", help="Shown to admins.")] = None,
    revoke_tokens: Annotated[
        bool, typer.Option("--revoke-tokens", help="Also revoke every token they made.")
    ] = False,
    dry_run: DryRunOpt = False,
    home: HomeOpt = None,
) -> None:
    """Refuse a person's login and every request, whatever roles they have.

    Their roles stay, and give nothing until you restore them. Tokens they made for machines keep
    working, unless you add --revoke-tokens: the command lists them. Their personal tokens stop, and
    work again if you restore them."""
    from hillab.api.tokens import TokenRegistry
    from hillab.principal import local

    h, config, f = _open(home)
    people = People.of(h)
    store = TokenRegistry(h.tokens)
    me = local()
    with _trying(h, config, f) if dry_run else _change(h, config, f) as data:
        pid = _person(person, data, people, config)
        label = people.label(pid, data)
        already = data.suspension(pid)
        if already is None:
            if _is_config_admin(pid, label, people, h, config):
                _fail(
                    f"{_who(pid, label)} is an admin in config.yaml, and can't be suspended. "
                    "Take them out of auth.admins and restart the coordinator first"
                )
            data.suspended.append(
                Suspension(
                    person_id=pid, label=label or pid, reason=reason, by=me.name, by_id=me.id
                )
            )
    if already is not None:
        typer.echo(f"{_who(pid, label)} is already suspended.")
    elif dry_run:
        typer.echo(f"would suspend {_who(pid, label)}")
    else:
        typer.echo(
            f"suspended {_who(pid, label)}: they can't log in, and their sessions are refused"
        )
    gone: list[TokenEntry] = []
    unreadable = False
    try:
        if revoke_tokens and not dry_run:
            gone = store.revoke_made_by(pid)
        left, paused, expired = store.made_by(pid)
    except (OSError, ValueError):
        left, paused, expired, unreadable = [], [], [], True
    if gone:
        typer.echo("Revoked the tokens they made:")
    elif left:
        typer.echo(
            "Would revoke these tokens they made:"
            if revoke_tokens
            else "These tokens they made still work. To revoke them all, run this again with "
            "--revoke-tokens:"
            if not dry_run
            else "These tokens they made would still work, without --revoke-tokens:"
        )
    for line in _token_lines(gone or left):
        typer.echo(line)
    if paused:
        does = "would be revoked too" if revoke_tokens else "work again if you restore them"
        typer.echo(f"Their {len(paused)} personal token(s) {does}.")
    if expired and dry_run and revoke_tokens:
        typer.echo(f"{len(expired)} of their tokens have expired already, and would go too.")
    if already is None and label is None:
        typer.echo("This home has no record of that id logging in: check that it's the right one.")
    if not dry_run:
        events: list[Callable[[], None]] = []
        if already is None:
            events.append(
                lambda: _audit(
                    "access.suspended", ("person", pid), person=label or pid, reason=reason
                )
            )
        _taken_with_tokens(h, events, gone)
    if unreadable:
        _fail(f"{h.tokens} can't be read: tokens they made may still work")


@access_app.command("restore")
def restore(
    person: Annotated[str, typer.Argument(help="github:id/583231, or github:alice.")],
    home: HomeOpt = None,
) -> None:
    """Restore someone who is suspended: they can log in again, with the roles they have.

    The sessions they had before stay ended."""
    from hillab.service.auth import sessions

    h, config, f = _open(home)
    people = People.of(h)
    with _change(h, config, f) as data:
        s = data.suspension(person)
        if s is None:
            ids = _ids_for(person, data, people) & {x.person_id for x in data.suspended}
            if not ids:
                _fail(f"{person} isn't suspended: see hil access list")
            s = data.suspension(_one_person(person, ids, people))
        assert s is not None
        data.suspended.remove(s)
        data.restored[s.person_id] = sessions.now()  # their sessions from before stay ended
        _audit("access.restored", ("person", s.person_id), person=s.label)
    typer.echo(f"{_who(s.person_id, s.label)} is restored: no longer suspended")


# ------------------------------------------------------------------ import, export, apply
def _entry_text(e: transfer.Entry) -> str:
    return f"{_esc(e.subject)}  {e.role}  {_esc(transfer.place_text(e.place))}"


def _write(data: AccessData, diff: transfer.Diff, people: People, via: str) -> list[Grant]:
    """Make ``diff``'s grants in ``data``."""
    from hillab.principal import local

    me = local()
    made = []
    for old, e in diff.gives:
        label = old.label if old is not None else None
        if label is None and ":id/" in e.subject:
            label = people.label(e.subject, data)
        g = e.grant(by=me.name, by_id=me.id, via=via, label=label)
        put_grant(data, g)
        made.append(g)
    for g in diff.remove:
        take_grant(data, g.id)
    return made


def _gave(made: list[Grant], diff: transfer.Diff) -> list[dict[str, Any]]:
    """The grants ``_write`` made, for the audit log."""
    return [
        {
            "grant": g.id,
            "who": g.subject,
            "role": g.role,
            "project": g.project,
            "lab": g.lab,
            "was": old.role if old is not None else None,
        }
        for g, (old, _) in zip(made, diff.gives, strict=True)
    ]


@access_app.command("import")
def import_(dry_run: DryRunOpt = False, home: HomeOpt = None) -> None:
    """Copy the roles in config.yaml to the access file.

    That's roles: under repos: and admins: under labs:. The command never edits config.yaml: it
    prints the lines to delete. Running it again changes nothing."""
    h, config, f = _open(home)
    entries = transfer.config_entries(config)
    if not entries:
        typer.echo("config.yaml has no roles to import.")
        return
    try:
        diff = transfer.plan_import(_read(f), config)
    except transfer.TransferError as e:
        _fail(f"nothing was imported. Fix these in config.yaml first:\n{e}", 2)
    if diff and not dry_run:
        people = People.of(h)
        with _change(h, config, f) as data:
            diff = transfer.plan_import(data, config)
            made = _write(data, diff, people, "import")
            _audit(
                "access.imported",
                None,
                grants=_gave(made, diff),
            )
    for old, e in diff.gives:
        was = f" (was {old.role})" if old is not None else ""
        typer.echo(f"{'would add' if dry_run else 'added'}  {_entry_text(e)}{was}")
    for g, e in diff.kept:
        typer.echo(
            f"kept   {_esc(e.subject)}  {g.role}  {_esc(transfer.place_text(e.place))}: "
            f"higher than {e.role} in config.yaml"
        )
    if not diff:
        typer.echo("Nothing to add: the access file has these roles already.")
    _print_cuts(h, dry_run)


def _print_cuts(h: Home, dry_run: bool) -> None:
    found = transfer.cuts(h.config_path.read_text(encoding="utf-8"))
    if not found:
        return
    then = "After the import, delete" if dry_run else "Now delete"
    typer.echo(f"\n{then} this from {h.config_path}:")
    for c in found:
        where = f"line {c.first}" if c.first == c.last else f"lines {c.first} to {c.last}"
        part = "" if c.whole else ", only this part"
        typer.echo(f"\n{c.path}, {where}{part}:")
        for n, line in enumerate(c.lines, c.first):
            typer.echo(f"{n:>5} | {_esc(line)}")
    typer.echo("\nThe coordinator won't start until they're gone.")


@access_app.command("export")
def export(home: HomeOpt = None) -> None:
    """Print everyone's roles as YAML, for a file that `hil access apply` takes.

    Suspensions, invitations and the admins in config.yaml aren't in it."""
    _, config, f = _open(home)
    typer.echo(transfer.export_yaml(_read(f), config), nl=False)


@access_app.command("apply")
def apply(
    file: Annotated[str, typer.Argument(metavar="FILE|-", help="As export prints it.")],
    dry_run: DryRunOpt = False,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Don't ask.")] = False,
    home: HomeOpt = None,
) -> None:
    """Make people's roles match a file: whoever isn't in it loses theirs.

    It shows the changes and asks first. Suspensions, invitations and config.yaml stay as they
    are."""
    h, config, f = _open(home)
    if file == "-" and not (yes or dry_run):
        _fail("reading the file from stdin leaves no way to ask: add --yes or --dry-run", 2)
    try:
        if file == "-":
            wanted = transfer.parse_file(sys.stdin.read(), name="stdin")
        else:
            wanted = transfer.parse_file(Path(file).expanduser())
        diff = transfer.plan_apply(_read(f), wanted, config)
    except (OSError, UnicodeDecodeError) as e:
        _fail(f"{file} can't be read: {e}", 2)
    except transfer.TransferError as e:
        _fail(f"nothing was changed. Fix these in {file}:\n{e}", 2)
    if not diff:
        typer.echo("No changes.")
        return
    for g in diff.remove:
        where = _esc(transfer.place_text(g.place))
        typer.echo(f"- {_who(g.subject, g.label)}  {g.role}  {where}")
    for g, e in diff.change:
        where = _esc(transfer.place_text(g.place))
        typer.echo(f"~ {_who(g.subject, g.label)}  {g.role} -> {e.role}  {where}")
    for e in diff.add:
        typer.echo(f"+ {_entry_text(e)}")
    counts = f"{len(diff.add)} to add, {len(diff.change)} to change, {len(diff.remove)} to remove"
    typer.echo(counts)
    people = People.of(h)
    if any(g.role == "admin" for g in [*diff.remove, *(g for g, _ in diff.change)]):
        was = _read(f)
        then = was.model_copy(deep=True)
        _write(then, diff, people, "apply")
        _left_by_admins(h, config, people, was, then)
    if dry_run:
        return
    if not yes and not typer.confirm("Make these changes?"):
        _fail("Nothing changed.")
    with _change(h, config, f) as data:
        if transfer.plan_apply(data, wanted, config) != diff:
            _fail("nothing was changed: someone else changed the roles meanwhile. Run it again")
        counts = _works(h, config)
        had = access.has_admin(data), access.has_admin(data, counts)
        made = _write(data, diff, people, "apply")
        has = access.has_admin(data), access.has_admin(data, counts)
        if not _config_admins(config) and any(a and not b for a, b in zip(had, has, strict=True)):
            # change() checks this too, but only after the event below
            raise AccessError("last_admin", "that would leave no admin: keep one in admins:")
        if made:  # one event for them all: they're made together or not at all
            _audit("access.applied", None, grants=_gave(made, diff))
    typer.echo("Done.")
    _taken(h, [_removed(g, "apply") for g in diff.remove])
