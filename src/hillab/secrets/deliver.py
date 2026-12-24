"""Handing an attempt its secrets (decision 0016, section 5.2), the same on the coordinator and
on a worker.

``as: env`` values go into the attempt's environment; ``as: file`` values are 0400 files in a
fresh 0700 directory outside the attempt's and work directories (nothing there is shipped back
or kept), named by ``HILLAB_SECRETS_DIR``. Everything goes when the attempt ends. Attempt
processes get a core-dump limit of 0, so a crash doesn't write the values to disk.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import tempfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hillab.util import hostos

if TYPE_CHECKING:
    from hillab.secrets import Delivery

ENV_DIR = "HILLAB_SECRETS_DIR"
CONTAINER_DIR = "/run/hillab/secrets"  # where a container sees the directory, read-only


@dataclass
class Delivered:
    """One attempt's secrets, ready to use."""

    env: dict[str, str] = field(default_factory=dict)  # variables to add (values included)
    dir: Path | None = None  # the files' directory, if any
    names: list[str] = field(default_factory=list)
    # (name, value) of each, for redacting what the attempt leaves outside its own directory
    # (a Yocto work dir's last-build.log); cleared when the block ends
    values: list[tuple[str, str]] = field(default_factory=list)

    def __repr__(self) -> str:
        return f"Delivered(names={self.names}, dir={self.dir})"

    def redactor(self) -> Any:
        """A ``Redactor`` of these values, or None with none."""
        if not self.values:
            return None
        from hillab.secrets.redact import Redactor

        return Redactor(self.values)

    @property
    def env_names(self) -> list[str]:
        """The variables a container gets by name (``-e NAME``): never their values."""
        return sorted(k for k in self.env if k != ENV_DIR)


@contextlib.contextmanager
def delivered(deliveries: list[Delivery]) -> Iterator[Delivered]:
    """The attempt's environment additions and files, removed when the block ends."""
    out = Delivered(
        names=sorted({d.name for d in deliveries}),
        values=[(d.name, d.value) for d in deliveries],
    )
    if not deliveries:
        yield out
        return
    d: Path | None = None
    try:
        files = [x for x in deliveries if x.as_ == "file"]
        if files:
            # the system's temporary directory: outside any home a run writes to
            # named for this process: a later start sweeps a dead one's (leftovers.py)
            d = Path(tempfile.mkdtemp(prefix=f"hl-secrets-{os.getpid()}-"))
            os.chmod(d, 0o700)
            for x in files:
                p = d / x.name
                fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o400)
                with os.fdopen(fd, "w") as f:
                    f.write(x.value)
            out.dir = d
            out.env[ENV_DIR] = str(d)
        for x in deliveries:
            if x.as_ == "env":
                out.env[x.name] = x.value
        yield out
    finally:
        out.env.clear()
        out.values.clear()
        if d is not None:
            wipe(d)


def wipe(d: Path) -> None:
    """Overwrite and remove the secrets' directory."""
    with contextlib.suppress(OSError):
        os.chmod(d, 0o700)
    for p in d.glob("*") if d.is_dir() else []:
        with contextlib.suppress(OSError):
            os.chmod(p, 0o600)
            size = p.stat().st_size
            with p.open("r+b") as f:
                f.write(b"\0" * size)
    shutil.rmtree(d, ignore_errors=True)


def no_core_dumps() -> None:
    """In the child before exec: a hard core-dump limit of 0 (Linux and macOS)."""
    import resource

    with contextlib.suppress(ValueError, OSError):
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def preexec(secrets: bool) -> Callable[[], None] | None:
    """``Popen``'s ``preexec_fn`` for a process that gets secrets. Windows has neither."""
    return no_core_dumps if secrets and not hostos.WINDOWS else None


def mount_args(delivery: Delivered) -> dict[str, Any]:
    """For a container: the variables it gets by name and the read-only mount of the files."""
    return {
        "env": delivery.env_names + ([ENV_DIR] if delivery.dir else []),
        "ro_mounts": {delivery.dir: CONTAINER_DIR} if delivery.dir else {},
    }
