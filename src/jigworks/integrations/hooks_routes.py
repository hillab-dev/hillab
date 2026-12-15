"""``POST /hooks``: forge webhooks (GitHub, GitLab, Forgejo/Gitea), the forge plug-in's."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from jigworks.integrations import webhooks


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
            raise HTTPException(404, "no configured repo matches this webhook")
        secret = repo.secret()
        if not secret:
            raise HTTPException(403, f"set webhook_secret for {repo.url} in config.yaml")
        if not webhooks.verify(hook, secret, body):
            raise HTTPException(401, "bad webhook signature")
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
