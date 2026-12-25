"""Which grants name one person, by id or by login: for the ``/access`` routes and ``hillab
access`` alike (decision 0043). No database here: the CLI imports this each time it starts."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from hillab.policy import DELEGATED, LEVELS, Forbidden
from hillab.service.auth import roles
from hillab.service.auth.access import AccessData, AccessError, Grant, put_grant, same_subject

if TYPE_CHECKING:
    from hillab.home import Config


@dataclass
class Known:
    """What a coordinator knows of who is who: the people who logged in (``person`` rows) and
    the names pinned to their ids (``Pins.load``). With the access file's own labels, it tells
    which grants name one person, by id or by login."""

    rows: list[dict[str, Any]] = field(default_factory=list)
    pins: dict[str, str] = field(default_factory=dict)

    def row(self, person_id: str) -> dict[str, Any] | None:
        return next((r for r in self.rows if r["id"] == person_id), None)

    def ids(self, name: str, data: AccessData) -> set[str]:
        """Everyone ``name`` (github:alice) is, or was, here: normally one id."""
        key = name.lower()
        provider = key.split(":", 1)[0]
        out = {r["id"] for r in self.rows if f"{r['provider']}:{r['login']}".lower() == key}
        if key in self.pins:
            out.add(f"{provider}:id/{self.pins[key]}")
        out |= {
            g.subject
            for g in data.grants
            if ":id/" in g.subject and g.label and g.label.lower() == key
        }
        out |= {s.person_id for s in data.suspended if s.label.lower() == key}
        out |= {a.person_id for a in data.admitted if a.label.lower() == key}
        return out

    def label(self, person_id: str, data: AccessData) -> str | None:
        """What to call them: their login as of their last one here."""
        if r := self.row(person_id):
            return f"{r['provider']}:{r['login']}"
        provider, _, ident = person_id.partition(":id/")
        for key, pinned in sorted(self.pins.items()):
            # a team's id may be the same number: its key has an @
            if pinned == ident and key.startswith(f"{provider}:") and ":@" not in key:
                return key
        return next((g.label for g in data.grants if g.subject == person_id and g.label), None)

    def names(self, subject: str, person_id: str, label: str | None) -> bool:
        """Is a grant's subject this person themselves (not a team they're in)?"""
        if subject == person_id:
            return True
        try:
            s = roles.parse_subject(subject)
        except ValueError:
            return False
        if s.kind != "login" or s.provider != person_id.split(":", 1)[0]:
            return False
        if s.pin_key in self.pins:
            return self.pins[s.pin_key] == person_id.partition(":id/")[2]
        return label is not None and s.pin_key == label.lower()


def same_grant(a: Grant, b: Grant) -> bool:
    """Would one replace the other?"""
    return a.place == b.place and same_subject(a.subject, b.subject)


def works(data: AccessData, g: Grant, known: Known, config: Config) -> bool:
    """Can this grant let someone in: its provider is configured, and a login is one that has
    logged in here? A misspelled one may never. One asleep for a guest doesn't count."""
    if roles.subject_problem(g.subject, config, star_ok=False) is not None:
        return False
    ids = {g.subject} if ":id/" in g.subject else known.ids(g.subject, data)
    return any((rule := data.guest_rule(i)) is None or rule(g) for i in ids)


def others(data: AccessData, gone: Grant, known: Known) -> list[Grant]:
    """The grants in ``gone``'s place that still name the same person, by id or by login."""
    ids = {gone.subject} if ":id/" in gone.subject else known.ids(gone.subject, data)
    return [
        g
        for g in data.grants
        if g.place == gone.place
        and any(known.names(g.subject, i, known.label(i, data) or gone.label) for i in ids)
    ]


def give(
    data: AccessData, new: Grant, known: Known, *, delegated: bool = False
) -> tuple[Grant, list[Grant]]:
    """Put a grant in ``data``: the grant as stored, and those it replaces, highest role first.

    Someone known here is stored by their id, and the grant replaces every one in that place
    that names them, by id or by login: else a lower role would leave a higher one in force.
    Grants to groups and to ``"*"`` stay. A login that is several accounts here is refused
    (AccessError ``ambiguous_person``).

    ``delegated``: a maintainer asks. Who is who then comes only from the grants in that project,
    which they see anyway: whether a name became an id, a label or an error would otherwise tell
    them who has logged in here. It never replaces a role they may not give (Forbidden)."""
    subject, label = new.subject, new.label
    who = data
    if delegated:
        known = Known()
        who = AccessData(grants=[g for g in data.grants if g.place == new.place])
    if subject != "*" and roles.parse_subject(subject).kind == "login":
        ids = known.ids(subject, who)
        if len(ids) > 1:
            raise AccessError(
                "ambiguous_person",
                f"{subject} is more than one account here: {', '.join(sorted(ids))}. Use the id "
                "of the one you mean",
            )
        subject = next(iter(ids), subject)
    person = subject if subject != "*" and roles.parse_subject(subject).kind == "id" else None
    if person is not None:
        label = known.label(person, who) or label
    new = new.model_copy(update={"subject": subject, "label": label})
    old = [
        g
        for g in data.grants
        if g.place == new.place and person is not None and known.names(g.subject, person, label)
    ]
    above = [g for g in data.grants if g in old or same_grant(g, new)]
    if delegated and any(g.role not in DELEGATED for g in above):
        raise Forbidden(
            f"{label or subject} is a maintainer of {new.project}: only an admin can change that"
        )
    data.grants[:] = [g for g in data.grants if g not in old]
    if (same := put_grant(data, new)) is not None:
        old.append(same)
    return new, sorted(old, key=lambda g: -LEVELS.get(g.role, 0))
