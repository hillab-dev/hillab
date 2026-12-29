"""deploy/cloud/worker-cloud-init.yaml: what a new cloud worker starts from (docs/cloud-workers.md)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from ruamel.yaml import YAML

from hillab.home import Config

ROOT = Path(__file__).resolve().parents[2]
TEXT = (ROOT / "deploy" / "cloud" / "worker-cloud-init.yaml").read_text(encoding="utf-8")
DOC = YAML(typ="safe").load(TEXT)
FILES = {Path(f["path"]).name: f for f in DOC["write_files"]}


def test_it_is_cloud_config_and_holds_no_token():
    assert TEXT.startswith("#cloud-config\n")  # cloud-init ignores the file without it
    assert "hlt_" not in TEXT


def test_the_worker_reads_a_valid_config():
    config = YAML(typ="safe").load(FILES["config.yaml"]["content"])
    agent = Config.model_validate(config).agent
    assert agent.coordinator == "https://ci.example.com"
    assert agent.builds == ["zephyr"]
    assert agent.runs == ["sims"]


def test_the_service_starts_what_the_file_installs():
    unit = FILES["hillab-worker.service"]["content"]
    assert "ExecStart=/opt/hillab/bin/hillab worker\n" in unit
    assert "User=hillab\n" in unit
    assert f"HILLAB_HOME={Path(FILES['config.yaml']['path']).parent}\n" in unit
    assert any(c.startswith("/opt/hillab/bin/pip install") for c in DOC["runcmd"])
    # west, with what its `sdk` and `twister` commands import, for the first Zephyr workspace
    west = next(c for c in DOC["runcmd"] if c.startswith("/opt/west/bin/pip install"))
    assert " west " in west and "requirements.txt" in west
    assert ":/opt/west/bin:" in unit


@pytest.mark.skipif(shutil.which("sh") is None, reason="needs sh")
def test_the_script_parses_and_writes_the_file_the_service_reads():
    script = FILES["hillab-join"]
    assert script["permissions"] == "0755"
    subprocess.run(["sh", "-n"], input=script["content"].encode(), check=True)
    assert ">/etc/hillab/worker.env" in script["content"]
    assert "EnvironmentFile=/etc/hillab/worker.env\n" in FILES["hillab-worker.service"]["content"]
