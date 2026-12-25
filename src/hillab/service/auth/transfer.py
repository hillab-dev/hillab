"""Grants in and out of the access file as text (decision 0043, section 6): the roles that
``config.yaml`` used to hold (``hillab access import``), and a YAML file of every grant
(``export`` and ``apply``).

Nothing here asks, prints or records: ``access_cli`` does. Each change is worked out on the
data ``AccessFile.change`` yields, so what is written is what was compared.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from hillab.service.auth.access import PROJECT_ROLES, AccessData, Grant, Role, subject_key
from hillab.service.auth.roles import parse_subject, subject_problem

if TYPE_CHECKING:
    from hillab.home import Config

ANYWHERE = ("all", "")
SECTIONS = ("admins", "projects", "labs")


class TransferError(ValueError):
    """What's wrong with the file or the config, one problem per line. Nothing was changed."""

    def __init__(self, problems: list[str]):
        super().__init__("\n".join(problems))
        self.problems = problems


@dataclass(frozen=True)
class Entry:
    """A role as a file names it."""

    subject: str
    role: Role
    place: tuple[str, str]  # as Grant.place
    path: str  # where the file has it, for messages

    @property
    def key(self) -> tuple[str, tuple[str, str]]:
        return (subject_key(self.subject), self.place)

    def grant(self, *, by: str, by_id: str, via: str, label: str | None = None) -> Grant:
        kind, name = self.place
        return Grant(
            subject=self.subject,
            label=label,
            role=self.role,
            project=name if kind == "project" else None,
            lab=name if kind == "lab" else None,
            by=by,
            by_id=by_id,
            via=via,
        )


@dataclass
class Diff:
    """What makes the grants match a file. Compares equal to another made from the same grants."""

    add: list[Entry] = field(default_factory=list)
    change: list[tuple[Grant, Entry]] = field(default_factory=list)
    remove: list[Grant] = field(default_factory=list)
    kept: list[tuple[Grant, Entry]] = field(default_factory=list)  # import: theirs is higher

    def __bool__(self) -> bool:
        return bool(self.add or self.change or self.remove)

    @property
    def gives(self) -> list[tuple[Grant | None, Entry]]:
        return [*((None, e) for e in self.add), *self.change]


def _by_key(data: AccessData) -> dict[tuple[str, tuple[str, str]], Grant]:
    return {(subject_key(g.subject), g.place): g for g in data.grants}


def place_text(place: tuple[str, str]) -> str:
    return "everything" if place == ANYWHERE else f"{place[0]} {place[1]}"


def places(config: Config) -> set[tuple[str, str]]:
    """Every place config has a role for."""
    from hillab.home import repo_project

    return {
        ANYWHERE,
        *(("project", repo_project(r)) for r in config.repos),
        *(("lab", lab.id) for lab in config.labs),
    }


# ------------------------------------------------------------------ import
def config_entries(config: Config) -> list[Entry]:
    """The roles ``config.yaml`` still holds in ``repos[].roles`` and ``labs[].admins``."""
    from hillab.home import repo_project

    out: list[Entry] = []
    for i, repo in enumerate(config.repos):
        if repo.roles is None:
            continue
        for role in PROJECT_ROLES:
            for j, s in enumerate(getattr(repo.roles, role)):
                path = f"repos[{i}].roles.{role}[{j}]"
                out.append(Entry(s, role, ("project", repo_project(repo)), path))
    for i, lab in enumerate(config.labs):
        for j, s in enumerate(lab.admins):
            out.append(Entry(s, "lab-admin", ("lab", lab.id), f"labs[{i}].admins[{j}]"))
    return out


def _rank(role: Role) -> int:
    return PROJECT_ROLES.index(role) if role in PROJECT_ROLES else len(PROJECT_ROLES)


def plan_import(data: AccessData, config: Config) -> Diff:
    """What the config's roles add to the grants. Takes nothing away: whoever has a higher role
    there keeps it. Raises TransferError if any entry is wrong."""
    entries = config_entries(config)
    _check(entries, config)
    highest: dict[tuple[str, tuple[str, str]], Entry] = {}
    for e in entries:
        have = highest.get(e.key)
        if have is None or _rank(e.role) > _rank(have.role):
            highest[e.key] = e
    now = _by_key(data)
    out = Diff()
    for key, e in highest.items():
        g = now.get(key)
        if g is None:
            out.add.append(e)
        elif _rank(e.role) > _rank(g.role):
            out.change.append((g, e))
        elif _rank(e.role) < _rank(g.role):
            out.kept.append((g, e))
    return out


def _check(entries: list[Entry], config: Config) -> None:
    """Every entry is a subject that can have that role, somewhere config knows."""
    known = places(config)
    bad: list[str] = []
    for e in entries:
        if why := subject_problem(e.subject, config, star_ok=e.role == "viewer"):
            bad.append(f"{e.path}: {why}")
        if e.place not in known:
            bad.append(f"{e.path}: config.yaml has no {place_text(e.place)}")
    if bad:
        raise TransferError(bad)


@dataclass(frozen=True)
class Cut:
    """A key to delete from ``config.yaml``: whole lines, or part of one line."""

    path: str  # repos[0].roles
    first: int  # 1-based
    last: int
    lines: tuple[str, ...]  # the text of the lines, or of the part
    whole: bool


def cuts(text: str) -> list[Cut]:
    """Where ``text`` (a config.yaml) holds roles that moved to the access file."""
    from ruamel.yaml import YAML
    from ruamel.yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode

    def last_mark(node: Any) -> Any:
        """The end of the node's own text: a block collection's mark is past the comments and
        blank lines that follow it."""
        if isinstance(node, ScalarNode) or node.flow_style or not node.value:
            return node.end_mark
        last = node.value[-1]
        return last_mark(last[1] if isinstance(node, MappingNode) else last)

    def find(node: Node, key: str) -> tuple[Node, Node] | None:
        if isinstance(node, MappingNode):
            for k, v in node.value:
                if k.value == key:
                    return k, v
        return None

    yaml = YAML(typ="safe", pure=True)
    yaml.version = (1, 2)
    root = yaml.compose(text)
    lines = [x.rstrip("\r") for x in text.split("\n")]
    out: list[Cut] = []
    for section, key in (("repos", "roles"), ("labs", "admins")):
        found = find(root, section) if root is not None else None
        if found is None or not isinstance(found[1], SequenceNode):
            continue
        for i, item in enumerate(found[1].value):
            hit = find(item, key)
            if hit is None or not _holds(hit[1]):
                continue
            k, v = hit
            start, end = k.start_mark, last_mark(v)
            before = lines[start.line][: start.column]
            after = lines[end.line][end.column :].strip()
            whole = not before.strip() and (not after or after.startswith("#"))
            body = lines[start.line : end.line + 1]
            if not whole:
                # beside other keys on its line: name the text itself, not the line
                body[-1] = body[-1][: end.column]
                body[0] = body[0][start.column :]
            path = f"{section}[{i}].{key}"
            out.append(Cut(path, start.line + 1, end.line + 1, tuple(body), whole))
    return sorted(out, key=lambda c: c.first)


def _holds(node: Any) -> bool:
    """Whether the node names anyone (``roles: {}`` and ``admins: []`` don't)."""
    if isinstance(node.value, str):
        return False
    return any(
        bool(v[1].value) if isinstance(v, tuple) else True for v in cast("list[Any]", node.value)
    )


# ------------------------------------------------------------------ export and apply
_PLAIN = re.compile(r"[A-Za-z](?:[A-Za-z0-9._/@-]|:(?=[A-Za-z0-9@]))*")
_NOT_TEXT = {"null", "true", "false", "yes", "no", "on", "off", "y", "n"}


def _scalar(text: str) -> str:
    if _PLAIN.fullmatch(text) and text.lower() not in _NOT_TEXT:
        return text
    return json.dumps(text, ensure_ascii=False)


def export_yaml(data: AccessData, config: Config) -> str:
    """Every grant, sorted, one subject to a line: the same grants give the same text."""
    from hillab.service.audit.cli import esc

    known = places(config)

    def people(grants: list[Grant], indent: str) -> list[str]:
        out = []
        for g in sorted(grants, key=lambda g: (g.subject.lower(), g.subject)):
            # a comment, for the reader: whatever a provider calls them stays on its line
            label = f"  # {esc(g.label)}" if g.label and g.label != g.subject else ""
            out.append(f"{indent}- {_scalar(g.subject)}{label}")
        return out

    def name(place: tuple[str, str]) -> str:
        gone = "" if place in known else "  # not in config.yaml: gives nothing"
        return f"  {_scalar(place[1])}:{gone}"

    at: dict[tuple[str, str], list[Grant]] = {}
    for g in data.grants:
        at.setdefault(g.place, []).append(g)
    out = [
        "# Who has which role. Change it, then run: hil access apply FILE",
        "# Admins named in config.yaml and suspended people aren't here.",
    ]
    admins = at.pop(ANYWHERE, [])
    out += ["admins:", *people(admins, "  ")] if admins else ["admins: []"]
    projects = sorted(p for p in at if p[0] == "project")
    out.append("projects:" if projects else "projects: {}")
    for p in projects:
        out.append(name(p))
        for role in reversed(PROJECT_ROLES):
            if having := [g for g in at[p] if g.role == role]:
                out += [f"    {role}:", *people(having, "      ")]
    labs = sorted(p for p in at if p[0] == "lab")
    out.append("labs:" if labs else "labs: {}")
    for p in labs:
        out += [name(p), *people(at[p], "    ")]
    return "\n".join(out) + "\n"


@dataclass
class Wanted:
    """A file's entries, and every project and lab it names (one may have nobody)."""

    entries: list[Entry] = field(default_factory=list)
    places: set[tuple[str, str]] = field(default_factory=set)


def parse_file(source: Path | str, name: str | None = None) -> Wanted:
    """A file as ``export_yaml`` writes it. Raises TransferError. Whether
    config has the projects, labs and providers is ``plan_apply``'s."""
    from hillab.util.yamlio import YamlError, load_yaml

    try:
        loaded = load_yaml(source, name=name)
    except YamlError as e:
        raise TransferError([str(e)]) from e
    if loaded.lint:
        raise TransferError([str(e) for e in loaded.lint])
    bad: list[str] = []
    out = Wanted()
    seen: dict[tuple[str, tuple[str, str]], str] = {}

    def mapping(value: Any, path: str) -> dict[str, Any]:
        if isinstance(value, dict):
            for k in value:
                if not isinstance(k, str):
                    bad.append(f"{path}: {k!r} is not a name: quote it")
            return {k: v for k, v in value.items() if isinstance(k, str)}
        bad.append(f"{path}: expected names and their people")
        return {}

    def people(value: Any, role: Role, place: tuple[str, str], path: str) -> None:
        if not isinstance(value, list):
            bad.append(f"{path}: expected a list of people")
            return
        for i, s in enumerate(value):
            e = Entry(s, role, place, f"{path}[{i}]") if isinstance(s, str) else None
            if e is None:
                bad.append(f"{path}[{i}]: {s!r} is not a person or a team")
                continue
            try:
                if parse_subject(s).kind == "any" and role != "viewer":
                    raise ValueError('"*" (anyone who may log in) is allowed only in viewer')
            except ValueError as err:
                bad.append(f"{e.path}: {err}")
            if e.key in seen:
                bad.append(f"{e.path}: {s!r} is also {seen[e.key]}: one role in each place")
            seen.setdefault(e.key, e.path)
            out.entries.append(e)

    if not isinstance(loaded.data, dict):
        raise TransferError([f"{loaded.file}: expected admins, projects and labs"])
    top = mapping(loaded.data, "the file")
    for k in top:
        if k not in SECTIONS:
            bad.append(f"{k}: unknown key (known: {', '.join(SECTIONS)})")
    for k in SECTIONS:
        # a section left out would take those roles from everyone who has one
        if k not in top:
            empty = "[]" if k == "admins" else "{}"
            bad.append(f"{k}: missing (write `{k}: {empty}` for none)")
    if "admins" in top:
        people(top["admins"], "admin", ANYWHERE, "admins")
    for project, by_role in mapping(top.get("projects", {}), "projects").items():
        path = f"projects.{project}"
        out.places.add(("project", project))
        for role, who in mapping(by_role, path).items():
            if role not in PROJECT_ROLES:
                bad.append(f"{path}.{role}: unknown key (known: {', '.join(PROJECT_ROLES)})")
                continue
            people(who, role, ("project", project), f"{path}.{role}")
    for lab, who in mapping(top.get("labs", {}), "labs").items():
        out.places.add(("lab", lab))
        people(who, "lab-admin", ("lab", lab), f"labs.{lab}")
    if bad:
        raise TransferError(bad)
    return out


def plan_apply(data: AccessData, wanted: Wanted, config: Config) -> Diff:
    """What makes the grants match ``wanted``. A grant that's there already isn't checked
    again, so an export always applies, one for a project that has gone included. Raises
    TransferError if anything new is wrong."""
    known = places(config) | {g.place for g in data.grants}
    if unknown := sorted(wanted.places - known):
        raise TransferError([f"config.yaml has no {place_text(p)}" for p in unknown])
    now = _by_key(data)
    out = Diff()
    for e in wanted.entries:
        g = now.pop(e.key, None)
        if g is None:
            out.add.append(e)
        elif g.role != e.role:
            out.change.append((g, e))
    out.remove = list(now.values())
    _check([e for _, e in out.gives], config)
    return out
