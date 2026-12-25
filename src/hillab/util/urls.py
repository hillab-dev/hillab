"""Repository URLs compared by what they name, whatever their form."""

from __future__ import annotations

import re
from urllib.parse import urlsplit, urlunsplit


def norm_url(url: str) -> str:
    """``git@github.com:o/r.git``, ``https://github.com/o/r`` and ``ssh://git@github.com/o/r.git``
    all become ``github.com/o/r``."""
    u = url.strip().rstrip("/")
    u = re.sub(r"^[a-z+]+://", "", u)
    u = re.sub(r"^[^@/]+@", "", u)
    m = re.match(r"^([^/:]+):(?!\d+/)(.*)$", u)  # scp-like host:path (not host:port/)
    if m:
        u = f"{m.group(1)}/{m.group(2)}"
    u = re.sub(r"^([^/]+):\d+/", r"\1/", u)  # drop a port
    u = u.removesuffix(".git")
    host, _, path = u.partition("/")
    return f"{host.lower()}/{path}"


def public_url(url: str) -> str:
    """A repo's URL to show to people: without a password or token in it (``https://ci:TOKEN@host/``
    or ``https://TOKEN@host/``), a query or a fragment. The user of ``ssh://git@host/`` and
    ``git@host:path`` is no secret, and a path on disk stays as it is."""
    if "://" not in url:
        return url
    try:
        u = urlsplit(url)
    except ValueError:
        return url.partition("://")[0] + "://..."  # can't tell what's in it
    user, at, host = u.netloc.rpartition("@")
    keep = user.partition(":")[0] + at if "ssh" in u.scheme else ""
    return urlunsplit((u.scheme, keep + host, u.path, "", ""))
