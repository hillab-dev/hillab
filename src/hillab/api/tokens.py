"""API tokens for the TCP listener (decision D14).

Tokens live in ``<home>/tokens.json`` (mode 0600), stored as SHA-256 hashes: the secret is shown
once, at creation. Each token has scopes:

* ``read``: every GET.
* ``submit``: start runs.
* ``lab``: station operations (requalify, drain, leases, overrides, approvals, repro).
* ``agent``: a ``hillab agent`` registering its stations (and nothing else).
* ``admin``: everything, including shutting the daemon down.

A token may also be restricted (decision 0014): ``labs`` (the labs whose stations it changes,
registers or sees) and ``projects`` (the projects it runs, overrides, approves and sees). None
means every one; a token restricted to labs acts for no project unless it lists some.

The Unix socket needs no token: only the daemon's user can open it.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from hillab.util.ids import new_id
from hillab.util.timefmt import iso

SCOPES = ("read", "submit", "lab", "agent", "admin")
PREFIX = "hlt_"  # recognizable in logs and secret scanners


class TokenEntry(BaseModel):
    id: str
    name: str
    scopes: list[str]
    sha256: str
    created_at: str
    last_used_at: str | None = None
    labs: list[str] | None = None
    projects: list[str] | None = None


class TokenFile(BaseModel):
    schema_version: str = "1"
    tokens: list[TokenEntry] = Field(default_factory=list)


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


class TokenRegistry:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()

    def _load(self) -> TokenFile:
        if not self.path.exists():
            return TokenFile()
        return TokenFile.model_validate_json(self.path.read_text(encoding="utf-8"))

    def _save(self, data: TokenFile) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(data.model_dump_json(indent=2), encoding="utf-8")
        os.chmod(tmp, 0o600)
        tmp.replace(self.path)

    def create(
        self,
        name: str,
        scopes: list[str],
        *,
        labs: list[str] | None = None,
        projects: list[str] | None = None,
    ) -> tuple[TokenEntry, str]:
        bad = [s for s in scopes if s not in SCOPES]
        if bad or not scopes:
            raise ValueError(f"scopes must be some of {', '.join(SCOPES)} (got {scopes})")
        if "admin" in scopes and (labs is not None or projects is not None):
            raise ValueError("an admin token can't be restricted to labs or projects")
        secret = PREFIX + secrets.token_urlsafe(32)
        entry = TokenEntry(
            id=new_id("token"),
            name=name,
            scopes=sorted(set(scopes)),
            sha256=_hash(secret),
            created_at=iso(),
            labs=sorted(set(labs)) if labs is not None else None,
            projects=sorted(set(projects)) if projects is not None else None,
        )
        with self._lock:
            data = self._load()
            data.tokens.append(entry)
            self._save(data)
        return entry, secret

    def list(self) -> list[TokenEntry]:
        return self._load().tokens

    def revoke(self, token_id_or_name: str) -> bool:
        with self._lock:
            data = self._load()
            keep = [t for t in data.tokens if token_id_or_name not in (t.id, t.name)]
            if len(keep) == len(data.tokens):
                return False
            data.tokens = keep
            self._save(data)
            return True

    def check(self, secret: str) -> TokenEntry | None:
        """The token for this secret, or None. Records when it was last used."""
        digest = _hash(secret)
        with self._lock:
            data = self._load()
            for t in data.tokens:
                if hmac.compare_digest(t.sha256, digest):
                    t.last_used_at = iso()
                    self._save(data)
                    return t
        return None


def allows(entry: TokenEntry, scope: str) -> bool:
    return "admin" in entry.scopes or scope in entry.scopes


def may_lab(entry: TokenEntry | None, lab: str) -> bool:
    """May this token act on (or see) this lab's stations? None: the Unix socket's caller."""
    return entry is None or entry.labs is None or lab in entry.labs


def may_project(entry: TokenEntry | None, project: str | None) -> bool:
    """May this token act for (or see) this project's runs? A token restricted to labs acts for
    none unless it lists them. ``project`` None: a local directory's run, the operator's own."""
    if entry is None:
        return True
    if entry.projects is not None:
        return project is not None and project in entry.projects
    return entry.labs is None


def restricted(entry: TokenEntry | None) -> bool:
    return entry is not None and (entry.labs is not None or entry.projects is not None)


def token_warnings(config: Any, tokens: Path) -> list[str]:
    """Tokens (``tokens.json``) that name a project or lab the config doesn't know."""
    from hillab.home import repo_project

    try:
        data: dict[str, Any] = json.loads(tokens.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return []
    projects = {repo_project(r) for r in config.repos}
    labs = {lab.id for lab in config.labs}
    out: list[str] = []
    for t in data.get("tokens", []):
        for p in t.get("projects") or []:
            if p not in projects:
                out.append(f"token {t.get('name')!r} names project {p!r}, which no repo is")
        for lab in t.get("labs") or []:
            if lab not in labs:
                out.append(f"token {t.get('name')!r} names lab {lab!r}, which labs: doesn't list")
    return out
