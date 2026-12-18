"""Small registries filled from an entry-point group (forges, notifiers, service backends).

Each entry point names a class or an object; its name is the ``kind`` (or ``backend``) that
``config.yaml`` uses. Loaded once, on first use. A broken entry is logged and skipped, a name
that doesn't match the object's own is skipped, and when two packages register one name the
first wins, with a warning. Built-in kinds register the same way, in ``pyproject.toml``.

``declared(group)`` lists the names without importing anything, so ``config.yaml``'s own
validation (core) can check a kind against a group that a plug-in fills.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cache
from importlib.metadata import entry_points
from typing import Any, Generic, TypeVar

NAME_RX = re.compile(r"^[a-z][a-z0-9_-]*$")
log = logging.getLogger(__name__)

T = TypeVar("T")


@cache
def declared(group: str) -> tuple[str, ...]:
    """The valid names registered in ``group``, sorted, without loading them."""
    return tuple(sorted({ep.name for ep in entry_points(group=group) if NAME_RX.match(ep.name)}))


def check(group: str, value: str, what: str) -> str:
    """``value`` if ``group`` has it; else a ValueError that lists the names it has."""
    names = declared(group)
    if value not in names:
        known = ", ".join(names) or "none installed"
        raise ValueError(f"unknown {what} {value!r} (known: {known})")
    return value


_registries: list[Registry[Any]] = []


def clear_all() -> None:
    """Forget what every registry loaded (tests that register a kind)."""
    for r in _registries:
        r.clear()
    declared.cache_clear()


@dataclass
class Found(Generic[T]):
    obj: T
    source: str  # the entry point's value: where it came from


class Registry(Generic[T]):
    """The objects of one entry-point group, by name.

    ``attr``: the attribute that must equal the entry point's name when the object has it
    (``kind``, ``backend``). ``needs``: methods it must have. Classes are kept as classes;
    the caller makes instances, since each kind takes its own arguments.
    """

    def __init__(self, group: str, what: str, *, attr: str, needs: Iterable[str] = ()):
        self.group = group
        self.what = what
        self.attr = attr
        self.needs = tuple(needs)
        self._found: dict[str, Found[T]] | None = None
        _registries.append(self)

    def _load(self) -> dict[str, Found[T]]:
        if self._found is not None:
            return self._found
        out: dict[str, Found[T]] = {}
        for ep in entry_points(group=self.group):
            if not NAME_RX.match(ep.name):
                log.warning("%s %r (%s): not a valid name, ignored", self.what, ep.name, ep.value)
                continue
            if ep.name in out:
                log.warning(
                    "%s %r: %s ignored, %s registered it first",
                    self.what,
                    ep.name,
                    ep.value,
                    out[ep.name].source,
                )
                continue
            try:
                obj = ep.load()
            except Exception as e:  # a broken plug-in must not take the others down
                log.warning("%s %r (%s) failed to load: %s", self.what, ep.name, ep.value, e)
                continue
            own = getattr(obj, self.attr, ep.name)
            missing = [m for m in self.needs if not callable(getattr(obj, m, None))]
            if own != ep.name or missing:
                log.warning(
                    "%s %r (%s): needs %s %r%s",
                    self.what,
                    ep.name,
                    ep.value,
                    self.attr,
                    ep.name,
                    f" and {', '.join(m + '()' for m in missing)}" if missing else "",
                )
                continue
            out[ep.name] = Found(obj, ep.value)
        self._found = out
        return out

    def get(self, name: str) -> T | None:
        found = self._load().get(name)
        return found.obj if found else None

    def require(self, name: str) -> T:
        """The object for ``name``; a ValueError naming the ones that loaded if it isn't one."""
        obj = self.get(name)
        if obj is None:
            hint = (
                "registered but did not load (see the log)"
                if name in declared(self.group)
                else f"known: {', '.join(self.names()) or 'none installed'}"
            )
            raise ValueError(f"unknown {self.what} {name!r} ({hint})")
        return obj

    def names(self) -> list[str]:
        return sorted(self._load())

    def items(self) -> list[tuple[str, T]]:
        return [(n, f.obj) for n, f in sorted(self._load().items())]

    def clear(self) -> None:
        """Forget what was loaded (tests that register a kind)."""
        self._found = None
        declared.cache_clear()
