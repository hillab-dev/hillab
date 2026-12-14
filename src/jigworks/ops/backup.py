"""``jigworks backup``: a tar.gz of what the home must keep, taken online (decision 0017,
section 3.7).

What goes in is ``store.durable()``'s paths (and ``artifacts/`` with ``with_artifacts``), with
``MANIFEST.json`` first. No quiesce is needed: Jigworks writes its JSON files by atomic
replace, so an open file is one whole version; append-only logs (the audit log, a station's
``history.jsonl``) are cut at their last complete line. The index never goes in: it's derived,
and a dump of it would bring back another machine's queue and leases. Nor do sockets, locks,
half-written temporary files or caches.

Members are first copied to a spool (hashing on the way), then written behind the manifest,
which needs every member's hash.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import socket
import stat
import tarfile
import tempfile
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any, BinaryIO

from jigworks import __version__
from jigworks.audit.chain import FILE_RE, last_line, line_hash
from jigworks.home import Config, Home
from jigworks.ops.manifest import NAME, AuditTail, Manifest, Member
from jigworks.store import Durable, durable
from jigworks.util.timefmt import iso

# util.fs.atomic_write_bytes's temporary files (".NAME.xxxxxxxx"), and other writers' leftovers
TEMP_RE = re.compile(r"^\..+\.[a-z0-9_]{8}$")
SKIP_SUFFIXES = (".lock", ".tmp", ".partial", ".sock")
EXTERNAL = "external"
RUN_JSON = re.compile(r"^results/runs/([^/]+)/run\.json$")


@dataclass(frozen=True)
class Source:
    """A file to back up, and its name in the archive."""

    path: Path
    name: str
    kind: str
    cut_lines: bool  # an append-only log: up to its last complete line


def index_backend(location: Path | str) -> str:
    """The index's backend kind (``sqlite``, ``postgresql``...), never its URL."""
    from jigworks.records.index import is_db_url

    if not is_db_url(location):
        return "sqlite"
    return str(location).split("://", 1)[0].split("+", 1)[0]


def index_counts(home: Home) -> dict[str, int] | None:
    """``Index.counts()``, or None if the home has no index yet (none is made)."""
    if not home.has_index():
        return None
    from jigworks.records.index import Index

    idx = Index(home.index_location)
    try:
        return idx.counts()
    finally:
        idx.engine.dispose()


def _skipped(path: Path) -> bool:
    n = path.name
    return n.endswith(SKIP_SUFFIXES) or bool(TEMP_RE.match(n))


def _walk(root: Path) -> Iterator[Path]:
    """Regular files under ``root`` (or ``root`` itself), sorted; links and special files
    aren't followed or kept."""
    try:
        st = root.lstat()
    except FileNotFoundError:
        return
    if stat.S_ISREG(st.st_mode):
        yield root
        return
    if not stat.S_ISDIR(st.st_mode):
        return
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for f in sorted(filenames):
            p = Path(dirpath) / f
            try:
                if stat.S_ISREG(p.lstat().st_mode):
                    yield p
            except FileNotFoundError:
                continue  # replaced or removed meanwhile


def sources(
    home: Home, config: Config, *, with_artifacts: bool = False, no_secrets: bool = False
) -> tuple[list[Source], dict[str, str], list[str]]:
    """What to back up: the files, the external prefixes (an inventory outside the home) and
    what was left out on purpose."""
    paths: list[Durable] = durable(home, config)
    if with_artifacts:
        paths.append(Durable(home.artifacts, "records", False))
    out: list[Source] = []
    external: dict[str, str] = {}
    left_out: list[str] = []
    seen: set[Path] = set()
    for d in paths:
        if d.path.is_relative_to(home.root):
            base, prefix = home.root, ""
        else:
            prefix = f"{EXTERNAL}/{len(external)}"
            external[prefix] = str(d.path)
            base = d.path.parent
        kind = "artifacts" if d.path == home.artifacts else d.kind
        for p in _walk(d.path):
            if p in seen or _skipped(p):
                continue
            seen.add(p)
            rel = p.relative_to(base).as_posix()
            if no_secrets and d.path == home.secrets and p.suffix == ".value":
                continue
            log = (d.kind == "log" and bool(FILE_RE.match(p.name))) or p.suffix == ".jsonl"
            out.append(Source(p, f"{prefix}/{rel}" if prefix else rel, kind, log))
    if no_secrets:
        left_out.append("secrets/*/*.value: --no-secrets (set them again after a restore)")
    return out, external, left_out


def _cut(f: IO[bytes], size: int) -> int:
    """The length of ``f`` up to its last complete line, within its first ``size`` bytes."""
    pos = size
    while pos > 0:
        step = min(65536, pos)
        f.seek(pos - step)
        buf = f.read(step)
        nl = buf.rfind(b"\n")
        if nl >= 0:
            return pos - step + nl + 1
        pos -= step
    return 0


class _Hashing:
    """Reads at most ``limit`` bytes of ``f``, hashing them."""

    def __init__(self, f: IO[bytes], limit: int, keep: bool = False):
        self.f = f
        self.left = limit
        self.h = hashlib.sha256()
        self.kept: bytearray | None = bytearray() if keep else None

    def read(self, n: int = -1) -> bytes:
        if self.left <= 0:
            return b""
        n = self.left if n is None or n < 0 else min(n, self.left)
        data = self.f.read(n)
        self.left -= len(data)
        self.h.update(data)
        if self.kept is not None:
            self.kept += data
        return data


def _spool(src: Source, tar: tarfile.TarFile, manifest: Manifest) -> None:
    try:
        f = src.path.open("rb")
    except FileNotFoundError:
        return  # removed since the walk
    with f:
        st = os.fstat(f.fileno())  # this inode: an atomic replace meanwhile doesn't touch it
        size = st.st_size
        if src.cut_lines:
            size = _cut(f, size)
            f.seek(0)
        info = tarfile.TarInfo(src.name)
        info.size = size
        info.mode = stat.S_IMODE(st.st_mode)
        info.mtime = int(st.st_mtime)
        run = RUN_JSON.match(src.name)
        reader = _Hashing(f, size, keep=bool(run))
        tar.addfile(info, reader)  # type: ignore[arg-type]  (read() is all it needs)
    digest = reader.h.hexdigest()
    manifest.members.append(Member(src.name, digest, size, info.mode, src.kind))
    if run and reader.kept is not None:
        manifest.runs += 1
        try:
            outcome = json.loads(bytes(reader.kept)).get("outcome")
        except ValueError:
            outcome = None
        if outcome == "queued":  # a placeholder: no index row until it starts
            manifest.queued.append(run.group(1))
    if src.kind == "log" and FILE_RE.match(src.path.name):
        raw = last_line(src.path, size) if size else None
        manifest.audit[src.path.name] = AuditTail(size, line_hash(raw) if raw else None)


def backup(
    home: Home,
    config: Config,
    out: BinaryIO,
    *,
    with_artifacts: bool = False,
    no_secrets: bool = False,
    spool_dir: Path | None = None,
) -> Manifest:
    """Write the archive to ``out`` (a gzip stream); returns its manifest."""
    manifest = Manifest(
        version=__version__,
        created=iso(),
        hostname=socket.gethostname(),
        home=str(home.root),
        index_backend=index_backend(home.index_location) if home.has_index() else None,
        runs=0,
        no_secrets=no_secrets,
        with_artifacts=with_artifacts,
    )
    manifest.counts_before = index_counts(home)
    files, manifest.external, manifest.left_out = sources(
        home, config, with_artifacts=with_artifacts, no_secrets=no_secrets
    )
    with tempfile.TemporaryFile(dir=spool_dir, prefix=".jigworks-backup-") as spool:
        with tarfile.open(fileobj=spool, mode="w", format=tarfile.PAX_FORMAT) as body:
            for src in files:
                _spool(src, body, manifest)
        manifest.counts = index_counts(home)
        spool.seek(0)
        with (
            tarfile.open(fileobj=spool, mode="r:") as body,
            tarfile.open(fileobj=out, mode="w|gz", format=tarfile.PAX_FORMAT) as tar,
        ):
            raw = manifest.to_bytes()
            info = tarfile.TarInfo(NAME)
            info.size = len(raw)
            info.mode = 0o600
            info.mtime = int(time.time())
            tar.addfile(info, io.BytesIO(raw))
            for m in body:
                f = body.extractfile(m)
                tar.addfile(m, f)
    return manifest


def default_name() -> str:
    """``jigworks-backup-<host>-<UTC time>.tgz``."""
    stamp = iso().replace("-", "").replace(":", "")[:15] + "Z"
    host = re.sub(r"[^A-Za-z0-9_.-]", "-", socket.gethostname()) or "host"
    return f"jigworks-backup-{host}-{stamp}.tgz"


def to_file(path: Path, write: Any) -> None:
    """``write(f)`` into ``path.partial`` (0600), then rename it into place."""
    partial = path.with_name(path.name + ".partial")
    fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.fchmod(fd, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            write(f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(partial, path)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
