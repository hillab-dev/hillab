"""The source a worker gets (decision 0011, section 4): what goes in the tarball."""

from __future__ import annotations

import io
import os
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

from jigworks.remote.sources import pack, unpack

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="symlinks")


def _members(blob: bytes) -> dict[str, tuple[bytes, str]]:
    with tarfile.open(fileobj=io.BytesIO(blob)) as t:
        out = {}
        for m in t.getmembers():
            f = t.extractfile(m) if m.isfile() else None
            out[m.name] = (m.type, f.read().decode() if f else m.linkname)
        return out


def _tree(root: Path, outside: Path) -> None:
    (root / "src").mkdir(parents=True)
    (root / "src" / "main.c").write_text("int main;\n")
    os.symlink("src/main.c", root / "inside")  # stays in the tree
    os.symlink(os.path.relpath(outside, root), root / "leak")  # leads out of it
    os.symlink(str(outside), root / "leak-abs")


@pytest.mark.parametrize("git", [True, False])
def test_a_symlink_out_of_the_tree_never_sends_what_it_points_to(tmp_path: Path, git: bool):
    """A commit's link to a coordinator file (its tokens, say) mustn't carry the file's content
    to a worker, and into an untrusted build's sandbox."""
    outside = tmp_path / "tokens.json"
    outside.write_text("s3cret")
    root = tmp_path / "repo"
    _tree(root, outside)
    if git:
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        subprocess.run(["git", "-C", str(root), "add", "."], check=True)
    blob, _ = pack(root)
    got = _members(blob)
    assert "s3cret" not in str(got)
    assert "leak" not in got and "leak-abs" not in got
    assert got["inside"] == (tarfile.SYMTYPE, "src/main.c")
    assert got["src/main.c"] == (tarfile.REGTYPE, "int main;\n")

    tarball = tmp_path / "src.tar.gz"
    tarball.write_bytes(blob)
    dest = unpack(tarball, tmp_path / "unpacked")
    assert (dest / "inside").read_text() == "int main;\n"
