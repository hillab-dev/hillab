"""Whose ``/hillab approve`` comments on pull requests don't count: suspended people's."""

from __future__ import annotations

import logging
from typing import Any

from hillab import policy
from hillab.principal import Principal
from hillab.service.auth.access import AccessFile

log = logging.getLogger("hillab.roles")


def refusal(daemon: Any, repo: str | None, login: str, author_id: int | str | None) -> str | None:
    """Why this comment's author can't approve (None: nothing against it). Only a provider whose
    accounts are the forge's own tells who they are (``policy.same_forge``). If the access file
    can't be read, no comment approves."""
    config = daemon.config
    names = [
        p.name
        for p in (config.auth.providers if config.auth is not None else [])
        if policy.same_forge(
            Principal(kind="person", id="", name="", provider=p.name), repo, config
        )
    ]
    if not names:
        return None
    try:
        suspended = AccessFile.at(daemon.home).read().suspended
    except (OSError, ValueError) as e:
        log.error("PR comments approve nothing: the access file: %s", type(e).__name__)
        return "the coordinator can't read who is suspended, so PR comments approve nothing"
    # the immutable id if the forge gave it: a login may be someone else's by now
    if author_id not in (None, ""):
        hit = {f"{n}:id/{author_id}" for n in names} & {s.person_id for s in suspended}
    else:
        hit = {f"{n}:{login}".lower() for n in names} & {s.label.lower() for s in suspended}
    return f"{login} is suspended, so their PR comments approve nothing" if hit else None
