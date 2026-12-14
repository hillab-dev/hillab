"""systemd's readiness protocol (``Type=notify``), with the standard library only.

``notify("READY=1")`` sends one datagram to ``$NOTIFY_SOCKET``: a path, or an abstract socket
(``@name``). Without ``NOTIFY_SOCKET`` (not started by systemd) it does nothing.
"""

from __future__ import annotations

import logging
import os
import socket

log = logging.getLogger("jigworks.sdnotify")


def notify(state: str) -> bool:
    """Send ``state`` (``READY=1``, ``STOPPING=1``, ``STATUS=...``); True if it was sent."""
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr:
        return False
    if addr.startswith("@"):
        addr = "\0" + addr[1:]  # an abstract socket
    elif not addr.startswith("/"):
        log.warning("NOTIFY_SOCKET %r: not a path or an abstract socket; not notified", addr)
        return False
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.connect(addr)
            s.sendall(state.encode())
    except OSError as e:
        log.warning("sd_notify %s: %s", state, e)
        return False
    return True
