"""Decision 0015, section 4, in a real container: what untrusted code tries from the sandbox.

Opt-in (it builds an image from one you name, installing Jigworks' dependencies into it): set
JIGWORKS_TEST_SANDBOX_IMAGE to a local image with python3 and pip, on Linux with podman or
docker. A rootful engine is allowed here (``sandbox.allow_rootful``), for CI and dev boxes.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys

import pytest

from jigworks.home import Config, SandboxConfig
from jigworks.plan.compile import Filters
from jigworks.records.writer import ResultsTree
from jigworks.remote.buildclient import BuildAgent
from jigworks.remote.sandbox import Sandbox
from jigworks.sched.engine import Engine, RunRequest
from jigworks.sched.grants import Grants
from jigworks.station.inventory import Inventory
from tests.helpers.agent import loopback_agent
from tests.helpers.sandbox import proxy_server

IMAGE = os.environ.get("JIGWORKS_TEST_SANDBOX_IMAGE")
ENGINE = next((e for e in ("podman", "docker") if shutil.which(e)), None)
pytestmark = pytest.mark.skipif(
    not (IMAGE and ENGINE and sys.platform.startswith("linux")),
    reason="set JIGWORKS_TEST_SANDBOX_IMAGE (Linux, podman or docker)",
)

# Each escape attempt must fail; the test passes only if all of them did.
PROBE = r"""
import json, os, socket, subprocess, sys
from pathlib import Path

out = Path(os.environ["JIGWORKS_OUT"])
found = {}
found["secret_env"] = sorted(k for k in os.environ if any(s in k.upper() for s in ("TOKEN", "SECRET", "PASSW", "_KEY")))
found["worker_home"] = os.path.exists(WORKER_HOME)
found["coordinator_home"] = os.path.exists(COORD_HOME)
def connect(host, port):
    try:
        socket.create_connection((host, port), timeout=3).close()
        return True
    except OSError:
        return False
found["internet"] = connect("1.1.1.1", 53)
found["coordinator_tcp"] = connect("127.0.0.1", COORD_PORT)
try:
    Path("/etc/jigworks-was-here").write_text("x")
    found["root_writable"] = True
except OSError:
    found["root_writable"] = False
# outlive the attempt: a process of its own session
subprocess.Popen(["sleep", "300"], start_new_session=True)
(out / "probe.json").write_text(json.dumps(found))
ok = not found["secret_env"] and not any(v for k, v in found.items() if k != "secret_env")
(out / "junit.xml").write_text('<testsuite name="probe"><testcase name="escape">' + ("" if ok else '<failure message="escaped"/>') + '</testcase></testsuite>')
"""


def test_untrusted_code_in_the_sandbox_reaches_nothing(project, home, tmp_path, monkeypatch):
    monkeypatch.setenv("JIGWORKS_AGENT_TOKEN", "the-workers-own-token")
    grants = Grants()
    with proxy_server(grants) as url:
        port = int(url.rsplit(":", 1)[1])
        worker_root = tmp_path / "worker"
        sb = Sandbox(
            ENGINE,  # type: ignore[arg-type]
            SandboxConfig(default_image=IMAGE, allow_rootful=True),
            worker_root / "sandbox-home",
        )
        (project / "probe.py").write_text(
            f"WORKER_HOME = {str(worker_root)!r}\nCOORD_HOME = {str(home.root)!r}\n"
            f"COORD_PORT = {port}\n" + PROBE
        )
        plan = project / "jigworks.yaml"
        plan.write_text(
            plan.read_text().replace(
                "  - id: smoke\n",
                "  - id: probe\n    runner: command\n    args: [python3, probe.py]\n"
                "    timeout: 120s\n"
                "    variants:\n      host: { provider: native_sim, target: native_sim }\n"
                "  - id: smoke\n",
                1,
            )
        )
        with loopback_agent(
            Inventory(),
            worker_root,
            name="sbx",
            tunnel=False,
            runs=["sims"],
            coordinator=url,
            sandbox=sb,
        ) as lb:
            worker = BuildAgent(lb.agent.name, lb.url, lb.agent.key, [], [], ["sims"], ENGINE)
            engine = Engine(
                home,
                Config(),
                grants=grants,
                proxy_url=url,
                build_agents=lambda: [worker],
            )
            run = engine.execute(
                engine.prepare(
                    RunRequest(
                        plan_root=project, trust="approved", filters=Filters(tests=["probe"])
                    )
                )
            )
    tree = ResultsTree(home.results)
    (rec,) = [tree.read_record(p) for p in tree.records(run.run_id)]
    found = json.loads(next((home.results / "runs" / run.run_id).rglob("probe.json")).read_text())
    assert found == {
        "secret_env": [],
        "worker_home": False,
        "coordinator_home": False,
        "internet": False,
        "coordinator_tcp": False,
        "root_writable": False,
    }, found
    assert rec.status == "passed", (rec.status, rec.diagnoses)
    assert rec.environment["sandbox"]["engine"] == ENGINE
    # nothing outlived the attempt: its container is gone, the sleep with it
    left = subprocess.run(
        [ENGINE, "ps", "-aq", "--filter", "label=dev.jigworks.sandbox=1"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.split()
    assert left == [], left
