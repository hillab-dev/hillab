"""deploy/cloud/coordinator-cloud-init.yaml: what a new cloud coordinator starts from
(docs/cloud-coordinator.md)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from ruamel.yaml import YAML

ROOT = Path(__file__).resolve().parents[2]
TEXT = (ROOT / "deploy" / "cloud" / "coordinator-cloud-init.yaml").read_text(encoding="utf-8")
DOC = YAML(typ="safe").load(TEXT)
FILES = {Path(f["path"]).name: f for f in DOC["write_files"]}


def test_it_is_cloud_config_and_runs_the_script_it_writes():
    assert TEXT.startswith("#cloud-config\n")  # cloud-init ignores the file without it
    assert DOC["runcmd"] == [FILES["apply"]["path"]]
    assert FILES["apply"]["permissions"] == "0755"
    assert {FILES[n]["permissions"] for n in ("config.yaml", "hillab.env")} == {"0600"}


@pytest.mark.skipif(shutil.which("sh") is None, reason="needs sh")
def test_the_script_parses():
    subprocess.run(["sh", "-n"], input=FILES["apply"]["content"].encode(), check=True)


def test_the_override_fits_the_compose_file():
    compose = YAML(typ="safe").load((ROOT / "deploy" / "compose.yaml").read_text(encoding="utf-8"))
    override = YAML(typ="safe").load(FILES["compose.override.yaml"]["content"])
    assert set(override["services"]) <= set(compose["services"])
    # the script makes the files that the compose file's secrets name
    for secret in compose["secrets"].values():
        assert Path(secret["file"]).name in FILES["apply"]["content"]


def test_the_coordinator_runs_no_jobs_and_uses_the_name_caddy_serves():
    config = YAML(typ="safe").load(FILES["config.yaml"]["content"])
    assert config["execution"]["local"] is False
    name = FILES["Caddyfile"]["content"].split(" {", 1)[0]
    assert config["report"]["url"] == f"https://{name}/report"


def test_adding_a_login_needs_nothing_else_in_the_config():
    from hillab.home import Config

    config = YAML(typ="safe").load(FILES["config.yaml"]["content"])
    provider = {"name": "github", "kind": "github", "client_id": "x", "client_secret": "env:X"}
    config["auth"] = {
        "public_url": "https://ci.example.com",
        "admins": ["github:alice"],
        "providers": [{**provider, "allow": {"users": ["alice"]}}],
    }
    assert Config.model_validate(config).auth is not None
