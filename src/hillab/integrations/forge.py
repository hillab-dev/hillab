"""Forge clients (decision D16): commit statuses and one PR comment edited in place, for GitHub,
GitLab and Forgejo/Gitea, over their REST APIs with a token from ``config.yaml``.

States are HIL Lab' own (``pending``, ``success``, ``failure``, ``error``); each client maps
them to its forge's vocabulary.

A forge is a class registered in the ``hillab.forges`` entry-point group under its ``kind``
(the built-in four too), so a plug-in package can add one::

    [project.entry-points."hillab.forges"]
    bitbucket = "acme_hillab.bitbucket:Bitbucket"

It is made as ``cls(api, project, token, http)`` and does what :class:`ForgeClient` says.
Subclassing :class:`Forge` gives the comment paging and ``upsert_comment``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, ClassVar, Literal, Protocol
from urllib.parse import quote

from hillab.home import FORGES, ForgeConfig, RepoConfig, resolve_secret
from hillab.integrations.webhooks import norm_url
from hillab.util.http import Http, HttpError, call, urllib_http
from hillab.util.registry import Registry

State = Literal["pending", "success", "failure", "error"]
DESCRIPTION_MAX = 140  # GitHub's limit; the others accept more
PAGE_LIMIT = 20  # comment pages to search for our own comment


class ForgeError(Exception):
    pass


@dataclass
class PullRequest:
    number: int  # GitHub/Gitea PR number; GitLab MR iid
    url: str | None = None


@dataclass
class PullInfo:
    """What trust decisions need about a PR (decision D17)."""

    number: int
    author: str
    author_id: int | None
    from_fork: bool  # the head branch lives in another repository
    base_ref: str
    head_sha: str
    open: bool
    url: str | None = None


@dataclass
class Comment:
    id: int
    author: str
    author_id: int | None
    body: str


WRITE_PERMISSIONS = {"admin", "maintain", "write", "owner"}


class ForgeClient(Protocol):
    """What publishing and pull-request trust use of a forge. The class is made with
    ``(api, project, token, http)``; ``default_api`` and ``claims_host`` are class methods."""

    kind: ClassVar[str]

    def __init__(self, api: str, project: str, token: str, http: Http | None = None) -> None: ...

    @classmethod
    def default_api(cls, host: str) -> str:
        """The API root when ``forge.api`` isn't set (``host``: the repo URL's)."""
        ...

    @classmethod
    def claims_host(cls, host: str) -> bool:
        """True for a host that is this forge without ``forge.kind`` (github.com)."""
        ...

    def set_status(
        self, sha: str, context: str, state: State, description: str, url: str | None
    ) -> None: ...

    def pull_request_for(self, sha: str) -> PullRequest | None: ...

    def upsert_comment(
        self, pr: PullRequest, marker: str, body: str
    ) -> Literal["created", "updated"]: ...

    def comments(self, pr: PullRequest) -> list[Comment]: ...

    def pull(self, number: int) -> PullInfo: ...

    def can_write(self, user: str, user_id: int | None = None) -> bool: ...


class Forge:
    """The shared part of the built-in clients: paging through comments, one comment per PR."""

    kind: ClassVar[str] = ""
    per_page = 100

    @classmethod
    def default_api(cls, host: str) -> str:
        raise NotImplementedError

    @classmethod
    def claims_host(cls, host: str) -> bool:
        return False

    def __init__(self, api: str, project: str, token: str, http: Http | None = None):
        self.api = api.rstrip("/")
        self.project = project
        self.token = token
        self.http = http or urllib_http

    # -- subclass hooks
    def headers(self) -> dict[str, str]:
        raise NotImplementedError

    def set_status(self, sha: str, context: str, state: State, description: str, url: str | None):
        raise NotImplementedError

    def pull_request_for(self, sha: str) -> PullRequest | None:
        raise NotImplementedError

    def _comments_path(self, pr: PullRequest) -> str:
        raise NotImplementedError

    def _comment_path(self, pr: PullRequest, comment_id: int) -> str:
        raise NotImplementedError

    _edit_method = "PATCH"

    def pull(self, number: int) -> PullInfo:
        raise NotImplementedError

    def can_write(self, user: str, user_id: int | None = None) -> bool:
        """True if ``user`` may push to the repository (a maintainer, for approvals)."""
        raise NotImplementedError

    def _comment_of(self, c: dict[str, Any]) -> Comment:
        u = c.get("user") or {}
        return Comment(int(c["id"]), u.get("login") or "", u.get("id"), c.get("body") or "")

    # -- shared
    def _call(self, method: str, path: str, body: Any = None) -> Any:
        return call(self.http, method, f"{self.api}{path}", self.headers(), body)

    def _comment_pages(self, pr: PullRequest) -> Any:
        path = self._comments_path(pr)
        sep = "&" if "?" in path else "?"
        for page in range(1, PAGE_LIMIT + 1):
            items = self._call("GET", f"{path}{sep}per_page={self.per_page}&page={page}") or []
            yield items
            if len(items) < self.per_page:
                return

    def comments(self, pr: PullRequest) -> list[Comment]:
        return [self._comment_of(c) for items in self._comment_pages(pr) for c in items]

    def find_comment(self, pr: PullRequest, marker: str) -> int | None:
        for items in self._comment_pages(pr):
            for c in items:
                if marker in (c.get("body") or ""):
                    return int(c["id"])
        return None

    def upsert_comment(
        self, pr: PullRequest, marker: str, body: str
    ) -> Literal["created", "updated"]:
        """One comment per PR (found by ``marker``), edited in place on later runs."""
        if marker not in body:
            body = f"{body}\n\n{marker}"
        existing = self.find_comment(pr, marker)
        if existing is None:
            self._call("POST", self._comments_path(pr), {"body": body})
            return "created"
        self._call(self._edit_method, self._comment_path(pr, existing), {"body": body})
        return "updated"


def _short(text: str) -> str:
    return text if len(text) <= DESCRIPTION_MAX else text[: DESCRIPTION_MAX - 1] + "…"


class GitHub(Forge):
    kind = "github"

    @classmethod
    def default_api(cls, host: str) -> str:
        return "https://api.github.com" if host == "github.com" else f"https://{host}/api/v3"

    @classmethod
    def claims_host(cls, host: str) -> bool:
        return host == "github.com"

    def headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    def set_status(self, sha: str, context: str, state: State, description: str, url: str | None):
        body: dict[str, Any] = {
            "state": state,
            "context": context,
            "description": _short(description),
        }
        if url:
            body["target_url"] = url
        self._call("POST", f"/repos/{self.project}/statuses/{sha}", body)

    def pull_request_for(self, sha: str) -> PullRequest | None:
        prs = self._call("GET", f"/repos/{self.project}/commits/{sha}/pulls") or []
        open_prs = [p for p in prs if p.get("state") == "open"]
        if not open_prs:
            return None
        p = open_prs[0]
        return PullRequest(int(p["number"]), p.get("html_url"))

    def _comments_path(self, pr: PullRequest) -> str:
        return f"/repos/{self.project}/issues/{pr.number}/comments"

    def pull(self, number: int) -> PullInfo:
        p = self._call("GET", f"/repos/{self.project}/pulls/{number}")
        head_repo = ((p.get("head") or {}).get("repo") or {}).get("full_name")
        base_repo = ((p.get("base") or {}).get("repo") or {}).get("full_name")
        user = p.get("user") or {}
        return PullInfo(
            number=int(p["number"]),
            author=user.get("login") or "",
            author_id=user.get("id"),
            # a deleted fork has no head repo: treat it as a fork
            from_fork=head_repo is None or head_repo != base_repo,
            base_ref=(p.get("base") or {}).get("ref") or "",
            head_sha=(p.get("head") or {}).get("sha") or "",
            open=p.get("state") == "open",
            url=p.get("html_url"),
        )

    def can_write(self, user: str, user_id: int | None = None) -> bool:
        if not user:
            return False
        try:
            r = self._call(
                "GET", f"/repos/{self.project}/collaborators/{quote(user, safe='')}/permission"
            )
        except HttpError as e:
            if e.status in (403, 404):  # not a collaborator
                return False
            raise
        return (r or {}).get("permission") in WRITE_PERMISSIONS

    def _comment_path(self, pr: PullRequest, comment_id: int) -> str:
        return f"/repos/{self.project}/issues/comments/{comment_id}"


class Gitea(GitHub):
    """Forgejo and Gitea (same API)."""

    kind = "gitea"
    per_page = 50  # the server's default maximum

    @classmethod
    def default_api(cls, host: str) -> str:
        return f"https://{host}/api/v1"

    @classmethod
    def claims_host(cls, host: str) -> bool:
        return False  # not GitHub's

    def headers(self) -> dict[str, str]:
        return {"Authorization": f"token {self.token}"}

    def pull_request_for(self, sha: str) -> PullRequest | None:
        try:
            p = self._call("GET", f"/repos/{self.project}/commits/{sha}/pull")
        except HttpError as e:
            if e.status == 404:  # no PR for this commit
                return None
            raise
        if not p or p.get("state") != "open":
            return None
        return PullRequest(int(p["number"]), p.get("html_url"))

    def _comment_pages(self, pr: PullRequest) -> Any:
        path = self._comments_path(pr)
        for page in range(1, PAGE_LIMIT + 1):
            items = self._call("GET", f"{path}?limit={self.per_page}&page={page}") or []
            yield items
            if len(items) < self.per_page:
                return


class Forgejo(Gitea):
    kind = "forgejo"

    @classmethod
    def claims_host(cls, host: str) -> bool:
        return host == "codeberg.org"


class GitLab(Forge):
    kind = "gitlab"
    _edit_method = "PUT"

    @classmethod
    def default_api(cls, host: str) -> str:
        return f"https://{host}/api/v4"

    @classmethod
    def claims_host(cls, host: str) -> bool:
        return host.startswith("gitlab.") or host == "gitlab.com"

    STATES = {"pending": "pending", "success": "success", "failure": "failed", "error": "failed"}

    @property
    def pid(self) -> str:
        return quote(self.project, safe="")

    def headers(self) -> dict[str, str]:
        return {"PRIVATE-TOKEN": self.token}

    def set_status(self, sha: str, context: str, state: State, description: str, url: str | None):
        body: dict[str, Any] = {
            "state": self.STATES[state],
            "name": context,
            "description": _short(description),
        }
        if url:
            body["target_url"] = url
        try:
            self._call("POST", f"/projects/{self.pid}/statuses/{sha}", body)
        except HttpError as e:
            # GitLab refuses to "move" a status to the state it's already in.
            if e.status == 400 and "transition" in str(e.body):
                return
            raise

    def pull_request_for(self, sha: str) -> PullRequest | None:
        mrs = self._call("GET", f"/projects/{self.pid}/repository/commits/{sha}/merge_requests")
        open_mrs = [m for m in mrs or [] if m.get("state") == "opened"]
        if not open_mrs:
            return None
        m = open_mrs[0]
        return PullRequest(int(m["iid"]), m.get("web_url"))

    def _comments_path(self, pr: PullRequest) -> str:
        return f"/projects/{self.pid}/merge_requests/{pr.number}/notes"

    def _comment_of(self, c: dict[str, Any]) -> Comment:
        u = c.get("author") or {}
        return Comment(int(c["id"]), u.get("username") or "", u.get("id"), c.get("body") or "")

    def pull(self, number: int) -> PullInfo:
        m = self._call("GET", f"/projects/{self.pid}/merge_requests/{number}")
        user = m.get("author") or {}
        return PullInfo(
            number=int(m["iid"]),
            author=user.get("username") or "",
            author_id=user.get("id"),
            from_fork=m.get("source_project_id") != m.get("target_project_id"),
            base_ref=m.get("target_branch") or "",
            head_sha=m.get("sha") or "",
            open=m.get("state") == "opened",
            url=m.get("web_url"),
        )

    def can_write(self, user: str, user_id: int | None = None) -> bool:
        if user_id is None:
            return False
        try:
            m = self._call("GET", f"/projects/{self.pid}/members/all/{int(user_id)}")
        except HttpError as e:
            if e.status in (403, 404):
                return False
            raise
        return int((m or {}).get("access_level") or 0) >= 30  # Developer and up can push

    def _comment_path(self, pr: PullRequest, comment_id: int) -> str:
        return f"/projects/{self.pid}/merge_requests/{pr.number}/notes/{comment_id}"


forges: Registry[type[ForgeClient]] = Registry(
    FORGES, "forge kind", attr="kind", needs=("default_api", "set_status", "pull_request_for")
)


def forge_for(repo: RepoConfig, http: Http | None = None) -> Forge | None:
    """The forge client for a configured repo, or None when it has no ``forge`` section."""
    fc: ForgeConfig | None = repo.forge
    if fc is None:
        return None
    token = resolve_secret(fc.token)
    if not token:
        raise ForgeError(
            f"{repo.url}: forge.token is not set (or its environment variable is empty)"
        )
    host, _, path = norm_url(repo.url).partition("/")
    kind = fc.kind
    if kind is None:
        kind = next((k for k, cls in forges.items() if cls.claims_host(host)), None)
        if kind is None:
            raise ForgeError(f"{repo.url}: set forge.kind ({', '.join(forges.names())})")
    try:
        cls = forges.require(kind)
    except ValueError as e:
        raise ForgeError(f"{repo.url}: {e}") from None
    client: Any = cls(fc.api or cls.default_api(host), fc.project or path, token, http)
    return client
