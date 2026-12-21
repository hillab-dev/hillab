"""The CI job a run came from: its URL, read from the job's environment, and checked.

A run records the link so its pages can point back at the job that started it. The URL comes
from whoever holds a submit token, so it is checked here before it is stored: ``http`` or
``https``, a host, and none of the characters that would let it break out of an HTML
attribute, a Markdown link or a table cell.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from urllib.parse import urlsplit

MAX_LENGTH = 2048
# RFC 3986's unreserved and reserved characters and %, less ' ( ) * (they end a Markdown link
# or quote an attribute); no spaces, quotes, angle brackets, backslashes, backticks or pipes
_SAFE = re.compile(r"https?://[A-Za-z0-9._~:/?#\[\]@!$&+,;=%-]+")


def check_ci_url(url: str) -> str:
    """``url`` if it's a link a page can show as it is; raises ValueError otherwise."""
    if len(url) > MAX_LENGTH:
        raise ValueError(f"a CI job URL is at most {MAX_LENGTH} characters")
    if not _SAFE.fullmatch(url):
        raise ValueError(f"not an http(s) URL a page can link to: {url[:200]!r}")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError(f"not an http(s) URL with a host: {url[:200]!r}")
    return url


_GITHUB = re.compile(r"/actions/runs/(\d+)(?:/attempts/(\d+))?/?$")
_GITLAB = re.compile(r"/-/jobs/(\d+)/?$")


def ci_parts(url: str) -> tuple[str, str]:
    """What a CI job's link is, in two parts: its number and what kind of job it is
    (``("123", "GitHub Actions run, attempt 2")``, ``("456", "GitLab job")``), or for
    another CI system, the URL's host and ``CI job``."""
    parts = urlsplit(url)
    if m := _GITHUB.search(parts.path):
        return m.group(1), "GitHub Actions run" + (f", attempt {m.group(2)}" if m.group(2) else "")
    if m := _GITLAB.search(parts.path):
        return m.group(1), "GitLab job"
    return parts.hostname or url, "CI job"


def ci_label(url: str) -> str:
    """A short name for a CI job's link: ``GitHub Actions run 123``, ``GitLab job 456`` (or
    the attempt), else the URL's host."""
    ident, kind = ci_parts(url)
    if kind == "CI job":
        return ident
    name, _, attempt = kind.partition(", ")
    return f"{name} {ident}" + (f", {attempt}" if attempt else "")


def ci_job_url(env: Mapping[str, str]) -> str | None:
    """The URL of the CI job running in ``env``, or None outside CI.

    ``HILLAB_CI_URL`` first (any CI system), then a GitHub Actions workflow run (its attempt,
    after the first), then a GitLab CI job. Raises ValueError when the environment names a URL
    that :func:`check_ci_url` refuses.
    """
    url = env.get("HILLAB_CI_URL") or None
    if url is None and env.get("GITHUB_ACTIONS") and env.get("GITHUB_RUN_ID"):
        server = (env.get("GITHUB_SERVER_URL") or "https://github.com").rstrip("/")
        repo = env.get("GITHUB_REPOSITORY")
        if repo:
            url = f"{server}/{repo}/actions/runs/{env['GITHUB_RUN_ID']}"
            attempt = env.get("GITHUB_RUN_ATTEMPT") or ""
            if attempt.isdigit() and int(attempt) > 1:
                url += f"/attempts/{attempt}"
    if url is None and env.get("GITLAB_CI"):
        url = env.get("CI_JOB_URL") or None
    return check_ci_url(url) if url is not None else None
