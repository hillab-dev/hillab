"""A plan's source as a worker gets it (decision 0011, section 4): the coordinator packs the
plan's directory into a tarball, named by its hash, and sends it once; the agent unpacks it.

In a git checkout the tarball holds the files git knows or would add (tracked, and untracked
but not ignored), so local edits go too and build output doesn't; elsewhere every file but
``.git``. It is deterministic (sorted, no times or owners), so the same source has the same hash
and an agent that has it isn't sent it again.

Symlinks are never followed: one inside the tree goes as a link, one that leads out of it is
left out. Otherwise a commit could link to a file of the coordinator's (its tokens, say) and
have its content sent to the worker, and into an untrusted build's sandbox.
"""

from __future__ import annotations

import hashlib
import io
import os
import subprocess
import tarfile
from pathlib import Path

MAX_MB = 200.0  # a plan dir, not a workspace: Yocto's layers come through kas
SKIP = {".git", "__pycache__", ".venv", "node_modules"}


class SourceTooLarge(Exception):
    pass


def _files(root: Path) -> list[Path]:
    try:
        out = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-co", "--exclude-standard", "-z", "."],
            capture_output=True,
            check=True,
            timeout=60,
        ).stdout
        rels = [r for r in out.decode().split("\0") if r]
        return sorted(root / r for r in rels if (root / r).is_symlink() or (root / r).is_file())
    except (OSError, subprocess.SubprocessError):
        pass
    return sorted(
        p
        for p in root.rglob("*")
        if (p.is_symlink() or p.is_file())
        and not any(part in SKIP for part in p.relative_to(root).parts)
    )


def _link_in_tree(root: Path, p: Path) -> str | None:
    """The link's target if it stays inside ``root`` (relative, resolving there), else None."""
    target = os.readlink(p)
    if os.path.isabs(target):
        return None
    resolved = (p.parent / target).resolve()
    return target if resolved.is_relative_to(root.resolve()) else None


def pack(root: Path, max_mb: float = MAX_MB) -> tuple[bytes, str]:
    """(tar.gz bytes, sha256 hex) of the plan directory ``root``."""
    buf = io.BytesIO()
    total = 0
    # gzip without a timestamp, so the bytes depend on the files only
    import gzip

    with (
        gzip.GzipFile(fileobj=buf, mode="wb", mtime=0) as gz,
        tarfile.open(fileobj=gz, mode="w") as tar,
    ):
        for p in _files(root):
            rel = p.relative_to(root).as_posix()
            if p.is_symlink():
                target = _link_in_tree(root, p)
                if target is not None:  # never followed: out of the tree, it's left out
                    link = tarfile.TarInfo(rel)
                    link.type = tarfile.SYMTYPE
                    link.linkname = target
                    link.mode = 0o777
                    tar.addfile(link)
                continue
            data = p.read_bytes()
            total += len(data)
            if total > max_mb * 2**20:
                raise SourceTooLarge(
                    f"{root} holds more than {max_mb:g} MB: too much to send a worker "
                    "(limits.source_mb in the coordinator's config.yaml)"
                )
            info = tarfile.TarInfo(rel)
            info.size = len(data)
            info.mode = 0o755 if p.stat().st_mode & 0o111 else 0o644
            tar.addfile(info, io.BytesIO(data))
    blob = buf.getvalue()
    return blob, hashlib.sha256(blob).hexdigest()


def unpack(tarball: Path, dest: Path) -> Path:
    """Unpack a source tarball into ``dest`` (once: kept by its hash) and return it. Jobs of
    one run may unpack it at once: each into a directory of its own, the first rename wins."""
    if (dest / ".complete").exists():
        return dest
    import shutil
    import tempfile

    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():  # an unpack cut short
        shutil.rmtree(dest, ignore_errors=True)
    tmp = Path(tempfile.mkdtemp(prefix=dest.name + ".", suffix=".tmp", dir=dest.parent))
    try:
        with tarfile.open(tarball, "r:gz") as tar:
            tar.extractall(tmp, filter="data")  # no absolute paths, links out or devices
        (tmp / ".complete").touch()
        try:
            tmp.rename(dest)
        except OSError:
            if not (dest / ".complete").exists():  # not another job's complete copy
                raise
    finally:
        if tmp.exists():
            shutil.rmtree(tmp, ignore_errors=True)
    return dest
