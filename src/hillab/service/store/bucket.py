"""Where the mirror writes: a bucket of objects under a prefix (decision 0017, section 2.9).

``s3`` (``s3.py``) is the built-in backend. Another is a class registered in the
``hillab.mirrors`` entry-point group under its ``backend`` name, made by
``cls.from_config(cfg, url)`` (``cfg``: ``config.yaml``'s ``store.mirror``, whose ``options``
hold the backend's own settings) and doing what :class:`Bucket` says. The mirror thread and
``hillab store pull`` use only this.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO, ClassVar, Protocol

from hillab.home import MIRRORS
from hillab.util.registry import Registry

if TYPE_CHECKING:
    from hillab.home import MirrorConfig


class BucketError(Exception):
    """A request the bucket refused or couldn't answer. ``status``: the HTTP status, or 0 for
    no answer (a dropped connection): 0 and 5xx stop a sweep, 404 is "not there"."""

    def __init__(self, message: str, status: int = 0, code: str = ""):
        super().__init__(message)
        self.status = status
        self.code = code


@dataclass
class Object:
    key: str
    size: int
    etag: str = ""


class Bucket(Protocol):
    backend: ClassVar[str]
    max_put: ClassVar[int]  # the largest object one put() takes; larger files aren't mirrored

    @classmethod
    def from_config(cls, cfg: MirrorConfig, url: str | None = None) -> Bucket:
        """The bucket at ``url`` (default: ``cfg.url``)."""
        ...

    def key(self, *parts: str) -> str:
        """A key under the URL's prefix."""
        ...

    def put(self, key: str, body: bytes | Path, *, sha256: str | None = None) -> None: ...

    def get(self, key: str) -> bytes: ...

    def get_to(self, key: str, sink: BinaryIO) -> None: ...

    def head(self, key: str) -> dict[str, str] | None:
        """The object's headers, or None if it isn't there."""
        ...

    def list(self, prefix: str = "") -> Iterator[Object]: ...

    def describe(self) -> str:
        """Where it writes, without credentials (``/status``)."""
        ...


buckets: Registry[type[Bucket]] = Registry(
    MIRRORS, "mirror backend", attr="backend", needs=("from_config", "put", "get")
)


def bucket_for(cfg: MirrorConfig, url: str | None = None) -> Bucket:
    """``cfg.backend``'s bucket (``s3`` unless set); BucketError if it isn't installed."""
    try:
        cls = buckets.require(cfg.backend)
    except ValueError as e:
        raise BucketError(f"store.mirror.backend: {e}") from None
    return cls.from_config(cfg, url)
