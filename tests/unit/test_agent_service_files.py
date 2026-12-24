"""The service files in deploy/agent (systemd-analyze, shellcheck and pwsh run in CI's lint)."""

from __future__ import annotations

import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

AGENT = Path(__file__).resolve().parents[2] / "deploy" / "agent"

FAKE = """#!/bin/sh
echo "token=$HILLAB_AGENT_TOKEN"
echo "url=$URL"
for a in "$@"; do echo "arg=$a"; done
"""


@pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("sh") is None, reason="a POSIX shell script"
)
def test_run_hillab_reads_the_environment_file(tmp_path):
    fake = tmp_path / ".local" / "bin" / "hillab"
    fake.parent.mkdir(parents=True)
    fake.write_text(FAKE)
    fake.chmod(0o755)
    env_file = tmp_path / "agent.env"
    # a comment, a blank line, a value with "=" and "#" in it, and no newline at the end
    env_file.write_text(
        "# the token\nHILLAB_AGENT_TOKEN=hlt_a=b\n\nURL=http://h/?x=1#y\n"
        "HILLAB_ARGS=agent -i /lab --coordinator http://ci-host:8470"
    )
    r = subprocess.run(
        ["sh", str(AGENT / "launchd" / "run-hillab.sh"), str(env_file)],
        env={"HOME": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == [
        "token=hlt_a=b",
        "url=http://h/?x=1#y",
        "arg=agent",
        "arg=-i",
        "arg=/lab",
        "arg=--coordinator",
        "arg=http://ci-host:8470",
    ]


def test_the_launchd_plist_keeps_the_script_running():
    plist = plistlib.loads((AGENT / "launchd" / "local.hillab.agent.plist").read_bytes())
    assert plist["Label"] == "local.hillab.agent"
    assert plist["RunAtLoad"] is True and plist["KeepAlive"] is True
    caffeinate, flag, script, env_file = plist["ProgramArguments"]
    assert (caffeinate, flag) == ("/usr/bin/caffeinate", "-s")
    assert Path(script).name == "run-hillab.sh" and Path(env_file).name == "agent.env"


def test_the_example_environment_file_has_what_every_service_reads():
    lines = (AGENT / "hillab.env.example").read_text().splitlines()
    names = [x.split("=", 1)[0] for x in lines if x and not x.startswith("#")]
    assert names == ["HILLAB_AGENT_TOKEN", "HILLAB_ARGS"]
