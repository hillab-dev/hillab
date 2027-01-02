"""One owner per debug probe in this process (decision 0046).

A probe takes one session at a time. What reads through it while the board runs (``rtt``
consoles) shares one, held here; what needs the probe to itself (a flash tool) has them all let go
first, which the node does (``Node._port_handover``).
"""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Callable, Iterable, Iterator
from typing import Any


class Yield(Exception):
    """Someone wants the probe now: whoever is in the middle of a long search starts it again."""


class Probe:
    """A probe's session and whose turn it is."""

    def __init__(self) -> None:
        self.turn = threading.RLock()  # held for every use of the session
        self._link: Any = None
        self._users: set[int] = set()
        self._wanted = 0
        self._count = threading.Lock()

    def link(self, user: object, connect: Callable[[], Any]) -> Any:
        """The session, opened with ``connect`` if nobody has it yet. Call with ``turn`` held."""
        if self._link is None:
            self._link = connect()
        self._users.add(id(user))
        return self._link

    def failed(self, link: Any) -> None:
        """``link`` no longer works: the next user opens another."""
        with self.turn:
            if link is not None and link is self._link:
                self._link = None
                self._users.clear()
                link.close()

    def leave(self, user: object) -> None:
        """``user`` is done with the session. The last one out closes it."""
        with self.turn:
            self._users.discard(id(user))
            if not self._users and self._link is not None:
                link, self._link = self._link, None
                link.close()

    def current(self, link: Any) -> bool:
        """Whether ``link`` is still the session (another user may have found it broken)."""
        return link is not None and link is self._link

    def check(self) -> None:
        """Called between the steps of a long use of the probe: raises if someone waits."""
        if self._wanted:
            raise Yield

    @contextlib.contextmanager
    def wanted(self) -> Iterator[None]:
        """Long uses of the probe give way while this is held."""
        with self._count:
            self._wanted += 1
        try:
            yield
        finally:
            with self._count:
                self._wanted -= 1


@contextlib.contextmanager
def letting_go(consoles: Iterable[Any]) -> Iterator[None]:
    """While several consoles pause one after the other: none of them opens a probe again, or goes
    on searching through it, because another has just left it."""
    owners = {id(o): o for c in consoles if (o := getattr(c, "probe_owner", None)) is not None}
    with contextlib.ExitStack() as held:
        for o in owners.values():
            held.enter_context(o.wanted())
        yield


_probes: dict[str, Probe] = {}
_guard = threading.Lock()


def owner(serial: str | None) -> Probe:
    """The owner of the probe with this serial number (None: the only one attached)."""
    with _guard:
        return _probes.setdefault((serial or "").lstrip("0").lower(), Probe())
