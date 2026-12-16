"""``POST /hooks``: forge webhooks (GitHub, GitLab, Forgejo/Gitea), the forge plug-in's."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from jigworks.integrations import webhooks

log = logging.getLogger("jigworks.hooks")

# One answer whatever is wrong (decision 0027): a caller can't learn which repos the
# coordinator runs, or which have no secret. The log says which.
REFUSED = (
    "webhook refused: no configured repo with that secret signs it (the coordinator's log says why)"
)


class HookResult(BaseModel):
    action: Literal["poll", "ignored", "pong"]
    repo: str | None = None
    reason: str | None = None


def router(daemon: Any, need: Callable[[str], Callable[..., Any]], *, tcp: bool) -> APIRouter:
    """The route; verified by the repo's shared secret instead of a token (no ``need``)."""
    r = APIRouter()

    @r.post("/hooks", response_model=HookResult)
    async def hooks(request: Request) -> HookResult:
        """Forge webhooks (GitHub, GitLab, Forgejo/Gitea), verified by the repo's shared secret
        instead of a token: a push makes the daemon poll that repo now."""
        body = await request.body()
        hook = webhooks.parse(dict(request.headers), body)
        if hook is None:
            raise HTTPException(400, "not a GitHub, GitLab or Forgejo/Gitea webhook")
        repo = webhooks.match_repo(hook, daemon.config.repos)
        if repo is None:
            log.warning("webhook refused: no configured repo matches it")
            raise HTTPException(401, REFUSED)
        secret = repo.secret()
        if not secret:
            log.warning(
                "webhook for %s refused: set webhook_secret for it in config.yaml", repo.url
            )
            raise HTTPException(401, REFUSED)
        if not webhooks.verify(hook, secret, body):
            log.warning("webhook for %s refused: bad signature", repo.url)
            raise HTTPException(401, REFUSED)
        if hook.kind == "ping":
            return HookResult(action="pong", repo=repo.url)
        if hook.kind in ("push", "tag"):
            daemon.poll_now(repo.url)
            return HookResult(action="poll", repo=repo.url)
        reason = (
            "pull request runs need trust levels and approval (not yet supported)"
            if hook.kind == "pull_request"
            else "event not used"
        )
        return HookResult(action="ignored", repo=repo.url, reason=reason)

    return r
