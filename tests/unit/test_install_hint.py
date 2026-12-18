"""Messages about a missing extra name the command for the install that's running, and drivers
find their extras' tools when the install keeps them off PATH (uv tool, pipx)."""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

from hillab.station.drivers.base import default_exec
from hillab.util import install


def test_uv_tool_keeps_installed_extras_and_withs(tmp_path: Path):
    (tmp_path / "uv-receipt.toml").write_text(
        """[tool]
requirements = [
    { name = "hillab", extras = ["hardware"] },
    { name = "numpy" },
    { name = "my-drivers", directory = "/src/my-drivers" },
]
"""
    )
    cmd = install.extra_command("mcp", tmp_path)
    assert cmd == ("uv tool install 'hillab[hardware,mcp]' --with 'numpy' --with '/src/my-drivers'")


def test_uv_tool_extra_already_there_is_not_repeated(tmp_path: Path):
    (tmp_path / "uv-receipt.toml").write_text(
        '[tool]\nrequirements = [{ name = "hillab", extras = ["pyocd"] }]\n'
    )
    assert install.extra_command("pyocd", tmp_path) == "uv tool install 'hillab[pyocd]'"


def test_pipx_injects_the_extras_packages(tmp_path: Path):
    (tmp_path / "pipx_metadata.json").write_text("{}")
    cmd = install.extra_command("mcp", tmp_path)
    assert cmd.startswith("pipx inject hillab 'mcp")


def test_a_plain_environment_gets_pip_and_uv_pip(tmp_path: Path):
    cmd = install.extra_command("pyocd", tmp_path)
    assert "uv pip install 'hillab[pyocd]'" in cmd and "pip install" in cmd


def test_hint_reads(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(sys, "prefix", str(tmp_path))
    assert install.extra_hint("mcp").startswith("needs HIL Lab's mcp extra: ")


def test_drivers_find_tools_next_to_hillabs_python(tmp_path: Path, monkeypatch):
    """A uv tool install's bin/ holds pyocd, but only hillab is linked onto PATH."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    fake = bindir / "fake-probe-tool"
    fake.write_text("#!/bin/sh\necho found-me\n")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setattr(sys, "executable", str(bindir / "python"))
    monkeypatch.setenv("PATH", os.defpath)
    res = default_exec(["fake-probe-tool"], 10)
    assert "found-me" in res.output
