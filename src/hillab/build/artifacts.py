"""Content-addressed artifact store: ``artifacts/sha256/<ab>/<hash>``.

A build's *artifact* is the hash of its manifest (relative path -> file hash), so one id covers
every file the build produced. The manifest and any metadata are stored as JSON blobs too.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any

from hillab.util.fs import atomic_write_bytes, file_lock, sha256_file


class ArtifactGone(FileNotFoundError):
    """A build's artifacts aren't in the store (any more)."""


def use_lock(path: Path) -> Path:
    """What marking a stored file as used and removing it both hold, so that a file found here
    isn't removed the moment after: ``<store>/<aa>/<digest>``'s is in ``<store>``."""
    return path.parents[1] / ".use.lock"


def use(path: Path) -> bool:
    """Whether a stored file is there. If so it counts as used now, which is what keeps it
    (``retention``)."""
    if not path.exists():
        return False
    try:
        with file_lock(use_lock(path)):
            try:
                os.utime(path)
            except PermissionError:  # Windows: stored files are read-only
                path.chmod(0o644)
                os.utime(path)
                path.chmod(0o444)
    except FileNotFoundError:
        return False
    except OSError:  # another user's store: there, but not ours to mark
        return path.exists()
    return True


class ArtifactBlobs:
    def __init__(self, root: Path):
        self.root = root

    def path(self, digest: str) -> Path:
        h = digest.removeprefix("sha256:")
        return self.root / "sha256" / h[:2] / h

    def put_file(self, src: Path, *, link: bool = False) -> str:
        """Store a copy of ``src``; with ``link``, a hard link to it if the disk allows (for a
        ``src`` that nobody changes)."""
        h = sha256_file(src)
        dst = self.path(h)
        if not use(dst):
            dst.parent.mkdir(parents=True, exist_ok=True)
            # a temporary name of its own: two writers of one file (a worker's concurrent
            # attempts importing the same build) must not share one
            fd, name = tempfile.mkstemp(dir=dst.parent, prefix=f".{dst.name}.", suffix=".tmp")
            os.close(fd)
            tmp = Path(name)
            try:
                if link:
                    tmp.unlink()
                    try:
                        os.link(src, tmp)
                    except OSError:
                        shutil.copyfile(src, tmp)
                else:
                    shutil.copyfile(src, tmp)
                tmp.chmod(0o444)
                tmp.replace(dst)
            finally:
                tmp.unlink(missing_ok=True)
        return f"sha256:{h}"

    def share(self, digest: str, copy: Path) -> None:
        """Make ``copy``, a file with this stored file's content, a second name of it, so that it
        takes no space of its own. Where the disk can't, it stays as it is."""
        stored = self.path(digest)
        try:
            if os.path.samefile(stored, copy):
                return
            with tempfile.TemporaryDirectory(dir=copy.parent, prefix=".share.") as d:
                os.link(stored, Path(d) / "f")
                os.replace(Path(d) / "f", copy)  # at once: a reader finds the one or the other
        except OSError:
            pass

    def put_json(self, obj: Any) -> str:
        import hashlib

        data = json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()
        h = hashlib.sha256(data).hexdigest()
        dst = self.path(h)
        if not use(dst):
            atomic_write_bytes(dst, data)
        return f"sha256:{h}"

    def get_json(self, digest: str) -> Any:
        return json.loads(self.path(digest).read_text(encoding="utf-8"))

    def put_build(
        self, files: dict[str, Path], meta: dict[str, Any] | None = None
    ) -> tuple[str, dict[str, str]]:
        """Store every file; return (artifact id, manifest)."""
        manifest = {rel: self.put_file(p) for rel, p in sorted(files.items())}
        artifact = self.put_json(
            {"kind": "hillab.artifact/1", "files": manifest, "meta": meta or {}}
        )
        return artifact, manifest

    def manifest(self, artifact: str) -> dict[str, Any]:
        try:
            return self.get_json(artifact)
        except FileNotFoundError:
            raise ArtifactGone(
                f"artifact {artifact[:19]} isn't here any more: old artifacts are removed "
                "(artifacts: in config.yaml). hil repro builds a job's again"
            ) from None

    def file(self, artifact: str, relpath: str) -> Path:
        files = self.manifest(artifact)["files"]
        if relpath in files:
            return self.path(files[relpath])
        for rel, h in files.items():
            if rel.endswith("/" + relpath) or Path(rel).name == relpath:
                return self.path(h)
        raise KeyError(f"artifact {artifact[:19]} has no file {relpath!r}")

    def find_suffix(self, artifact: str, *suffixes: str) -> Path | None:
        files = self.manifest(artifact)["files"]
        for suffix in suffixes:
            for rel, h in files.items():
                if rel.endswith(suffix):
                    return self.path(h)
        return None

    def materialize(self, artifact: str, dest: Path) -> dict[str, Path]:
        """Lay the artifact's files out under ``dest`` with their original names.

        Stored blobs are named by hash, without extensions, and tools such as nrfutil pick the
        file format from the extension. Hard links (or copies across filesystems) keep the store
        untouched: tools that write scratch files next to an image write them in ``dest``.
        """
        out: dict[str, Path] = {}
        use(self.path(artifact))
        for rel, digest in self.manifest(artifact)["files"].items():
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            use(self.path(digest))
            if not target.exists():
                try:
                    os.link(self.path(digest), target)
                except OSError:
                    shutil.copyfile(self.path(digest), target)
            out[rel] = target
        return out
