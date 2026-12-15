"""Repository URLs compared by what they name, whatever their form."""

from __future__ import annotations

import re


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
