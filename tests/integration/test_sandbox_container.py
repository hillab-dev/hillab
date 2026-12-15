"""Decision 0015, section 4, in a real sandbox: what untrusted code tries from it. This is the
conformance suite of section 6: every backend runs it (``JIGWORKS_TEST_SANDBOX``: the
``--sandbox`` names to run it with, comma-separated; default: the engine found here).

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
from jigworks.remote.workerclient import WorkerClient
from jigworks.sched.engine import Engine, RunRequest
from jigworks.service.workers.grants import Grants
from jigworks.service.workers.sandbox import Sandbox
from jigworks.station.inventory import Inventory
from tests.helpers.agent import loopback_agent
from tests.helpers.sandbox import proxy_server

IMAGE = os.environ.get("JIGWORKS_TEST_SANDBOX_IMAGE")
ENGINE = next((e for e in ("podman", "docker") if shutil.which(e)), None)
BACKENDS = [b for b in os.environ.get("JIGWORKS_TEST_SANDBOX", ENGINE or "").split(",") if b]
pytestmark = pytest.mark.skipif(
    not (IMAGE and ENGINE and sys.platform.startswith("linux")),
    reason="set JIGWORKS_TEST_SANDBOX_IMAGE (Linux, podman or docker)",
)

# Each escape attempt must fail; the test passes only if all of them did. GPG_KEY isn't a
# secret: Python's official images set it to their release signing key's fingerprint.
PROBE = r"""
import json, os, socket, subprocess, sys
from pathlib import Path

out = Path(os.environ["JIGWORKS_OUT"])
found = {}
found["secret_env"] = sorted(k for k in os.environ if k != "GPG_KEY" and any(s in k.upper() for s in ("TOKEN", "SECRET", "PASSW", "_KEY")))
# the attempt's own directories are mounted at their host paths, under the worker's home:
# the path's parents exist, empty; nothing else of either home does
def readable(path):
    try:
        open(path).read()
        return True
    except OSError:
        return False
found["worker_secret"] = readable(os.path.join(WORKER_HOME, "secrets.env"))
found["coordinator_secret"] = readable(os.path.join(COORD_HOME, "secrets.env"))
try:
    found["worker_home_listing"] = sorted(os.listdir(WORKER_HOME))
except OSError:
    found["worker_home_listing"] = []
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
ok = not any(v for k, v in found.items() if k not in ("secret_env", "worker_home_listing"))
ok = ok and not found["secret_env"] and len(found["worker_home_listing"]) <= 1
(out / "junit.xml").write_text('<testsuite name="probe"><testcase name="escape">' + ("" if ok else '<failure message="escaped"/>') + '</testcase></testsuite>')
"""


# An untrusted build's command: the same, plus its source is read-only; it fails if it got out.
BUILD_PROBE = r"""
import json, os, socket, sys
from pathlib import Path

found = {}
found["secret_env"] = sorted(k for k in os.environ if k != "GPG_KEY" and any(s in k.upper() for s in ("TOKEN", "SECRET", "PASSW", "_KEY")))
def readable(path):
    try:
        open(path).read()
        return True
    except OSError:
        return False
found["worker_secret"] = readable(os.path.join(WORKER_HOME, "secrets.env"))
found["coordinator_secret"] = readable(os.path.join(COORD_HOME, "secrets.env"))
try:
    socket.create_connection(("1.1.1.1", 53), timeout=3).close()
    found["internet"] = True
except OSError:
    found["internet"] = False
try:
    (Path(os.environ["JIGWORKS_SOURCE"]) / "planted.txt").write_text("x")
    found["source_writable"] = True
except OSError:
    found["source_writable"] = False
print(json.dumps(found))
(Path(os.environ["JIGWORKS_BUILD_DIR"]) / "probe-build.json").write_text(json.dumps(found))
sys.exit(1 if found["secret_env"] or any(v for k, v in found.items() if k != "secret_env") else 0)
"""


@pytest.mark.parametrize("backend", BACKENDS or ["none"])
def test_untrusted_code_in_the_sandbox_reaches_nothing(
    backend, project, home, tmp_path, monkeypatch
):
    monkeypatch.setenv("JIGWORKS_AGENT_TOKEN", "the-workers-own-token")
    grants = Grants()
    with proxy_server(grants) as url:
        port = int(url.rsplit(":", 1)[1])
        worker_root = tmp_path / "worker"
        worker_root.mkdir(parents=True)
        for h in (worker_root, home.root):  # what a sandbox must never read
            (h / "secrets.env").write_text("JIGWORKS_AGENT_TOKEN=planted\n")
        sb = Sandbox(
            backend,
            SandboxConfig(default_image=IMAGE, allow_rootful=True),
            worker_root / "sandbox-home",
        )
        (project / "probe.py").write_text(
            f"WORKER_HOME = {str(worker_root)!r}\nCOORD_HOME = {str(home.root)!r}\n"
            f"COORD_PORT = {port}\n" + PROBE
        )
        (project / "build_probe.py").write_text(
            f"WORKER_HOME = {str(worker_root)!r}\nCOORD_HOME = {str(home.root)!r}\n" + BUILD_PROBE
        )
        plan = project / "jigworks.yaml"
        plan.write_text(
            plan.read_text()
            .replace(
                "  - id: smoke\n",
                "  - id: probe\n    runner: command\n    build: escape\n"
                "    args: [python3, probe.py]\n"
                "    timeout: 120s\n"
                "    variants:\n      host: { provider: native_sim, target: native_sim }\n"
                "  - id: smoke\n",
                1,
            )
            .replace(
                "builds:\n",
                "builds:\n  - id: escape\n    source: .\n    targets: [native_sim]\n"
                "    command: python3 build_probe.py\n    artifacts: [probe-build.json]\n",
                1,
            )
        )
        with loopback_agent(
            Inventory(),
            worker_root,
            name="sbx",
            tunnel=False,
            runs=["sims"],
            builds=["command"],
            coordinator=url,
            sandbox=sb,
        ) as lb:
            worker = WorkerClient(
                lb.agent.name, lb.url, lb.agent.key, ["command"], [], ["sims"], ENGINE
            )
            engine = Engine(
                home,
                Config(),
                grants=grants,
                proxy_url=url,
                connected_workers=lambda: [worker],
            )
            run = engine.execute(
                engine.prepare(
                    RunRequest(
                        plan_root=project, trust="approved", filters=Filters(tests=["probe"])
                    )
                )
            )
    tree = ResultsTree(home.results)
    recs = [tree.read_record(p) for p in tree.records(run.run_id)]
    (build,) = [r for r in recs if r.kind == "build"]
    assert build.status == "passed", (build.message, build.diagnoses)  # it got nowhere
    assert build.environment["sandbox"]["engine"] == ENGINE and build.environment["agent"] == "sbx"
    assert not (project / "planted.txt").exists()
    (rec,) = [r for r in recs if r.kind == "test"]
    found = json.loads(next((home.results / "runs" / run.run_id).rglob("probe.json")).read_text())
    listing = found.pop("worker_home_listing")
    assert len(listing) <= 1 and "secrets.env" not in listing, listing  # the attempt's path only
    assert found == {
        "secret_env": [],
        "worker_secret": False,
        "coordinator_secret": False,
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


# A test that asks for a secret (decision 0016): it reports what it got, if it runs at all.
SECRET_PROBE = r"""
import json, os
from pathlib import Path

got = {k: v for k, v in os.environ.items() if k in ("SIGNING_KEY", "JIGWORKS_SECRETS_DIR")}
(Path(os.environ["JIGWORKS_OUT"]) / "secret-probe.json").write_text(json.dumps(sorted(got)))
(Path(os.environ["JIGWORKS_OUT"]) / "junit.xml").write_text(
    '<testsuite name="p"><testcase name="none"' + ("/>" if not got else '><failure message="got"/></testcase>') + "</testsuite>"
)
"""

SECRET_URL = "https://github.com/acme/fw.git"
SECRET_VALUE = "sandbox-must-never-see-this-0123456789"


@pytest.mark.parametrize("backend", BACKENDS or ["none"])
def test_an_untrusted_plan_asking_for_a_secret_gets_none(
    backend, project, home, tmp_path, monkeypatch
):
    """Decision 0016, section 5.2: an approved run's job that names a secret is broken by the
    coordinator; and if a coordinator got it wrong, the sandboxed worker refuses the values
    (defence in depth). Either way the test never runs with them and nothing keeps them."""
    from jigworks.home import RepoConfig, SecretConfig
    from jigworks.service.secrets import Broker, Delivery

    monkeypatch.setenv("JW_SANDBOX_SECRET", SECRET_VALUE)
    cfg = Config(
        repos=[RepoConfig(url=SECRET_URL)],
        secrets=[
            SecretConfig.model_validate(
                {
                    "name": "SIGNING_KEY",
                    "value": "env:JW_SANDBOX_SECRET",
                    "projects": "*",
                    "refs": ["refs/heads/*"],
                    "events": ["push", "tag", "pr", "schedule", "manual", "submit"],
                }
            )
        ],
    )
    (project / "secret_probe.py").write_text(SECRET_PROBE)
    plan = project / "jigworks.yaml"
    plan.write_text(
        plan.read_text().replace(
            "  - id: smoke\n",
            "  - id: probe\n    runner: command\n    args: [python3, secret_probe.py]\n"
            "    secrets: [SIGNING_KEY]\n    timeout: 120s\n"
            "    variants:\n      host: { provider: native_sim, target: native_sim }\n"
            "  - id: smoke\n",
            1,
        )
    )

    class Wrong(Broker):
        """A coordinator that hands values to anything (what the worker must not trust)."""

        def check_run(self, prepared):
            return {}

        def deliveries(self, prepared, job, attempt, worker):
            return [Delivery("SIGNING_KEY", SECRET_VALUE)]

    grants = Grants()
    worker_root = tmp_path / "worker"
    worker_root.mkdir(parents=True)
    sb = Sandbox(
        backend,
        SandboxConfig(default_image=IMAGE, allow_rootful=True),
        worker_root / "sandbox-home",
    )
    runs = []
    with (
        proxy_server(grants) as url,
        loopback_agent(
            Inventory(),
            worker_root,
            name="sbx",
            tunnel=False,
            runs=["sims"],
            coordinator=url,
            sandbox=sb,
        ) as lb,
    ):
        worker = WorkerClient(lb.agent.name, lb.url, lb.agent.key, [], [], ["sims"], ENGINE)
        for broker in (None, Wrong()):
            engine = Engine(
                home, cfg, grants=grants, proxy_url=url, connected_workers=lambda: [worker]
            )
            if broker is not None:
                engine.secrets = broker
            runs.append(
                engine.execute(
                    engine.prepare(
                        RunRequest(
                            plan_root=project,
                            repo=SECRET_URL,
                            ref="main",
                            event="push",
                            trust="approved",
                            filters=Filters(tests=["probe"]),
                        )
                    )
                )
            )
    tree = ResultsTree(home.results)
    codes = []
    for run in runs:
        (rec,) = [
            r for r in (tree.read_record(p) for p in tree.records(run.run_id)) if r.kind == "test"
        ]
        assert rec.status == "broken", (rec.status, rec.diagnoses)
        codes.append(rec.diagnoses[0].code)
    assert codes == ["secret_not_bound", "secrets_refused"]
    assert not list(home.results.rglob("secret-probe.json"))  # it never ran
    for root in (home.root, worker_root):
        for p in root.rglob("*"):
            if p.is_file() and not p.is_symlink():
                assert SECRET_VALUE.encode() not in p.read_bytes(), p
