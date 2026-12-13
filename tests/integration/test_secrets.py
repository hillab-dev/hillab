"""Decision 0016, section 5: secrets reach only the attempts of trusted runs their binding
allows, here or on a worker; never an untrusted or approved run, a sandbox or a local
directory's run; never a spec, a record, an attachment, a log or the audit log."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
import urllib.parse
from pathlib import Path

import pytest

from jigworks import audit
from jigworks.home import Config, ExecutionConfig, RepoConfig, SecretConfig
from jigworks.plan.compile import Filters
from jigworks.records.writer import ResultsTree
from jigworks.remote.buildclient import BuildAgent
from jigworks.sched.engine import Engine, RunRequest
from jigworks.station.inventory import Inventory
from tests.helpers.agent import loopback_agent

URL = "https://github.com/acme/fw.git"  # project "fw"
VALUE = "s3cr3t-Value_0123456789-abcdefXYZ"
FILE_VALUE = "-----BEGIN KEY-----\nAAAABBBBCCCCDDDD1234\nEEEEFFFFGGGGHHHH5678\n-----END KEY-----"
ENV_VAR = "JW_TEST_SIGNING"

# The test: reports what it got (as hashes, outside the results), prints the values in every
# form a redactor must catch, and passes.
PROBE = r"""
import base64, hashlib, json, os, resource, stat, sys, urllib.parse
from pathlib import Path

def h(v):
    return hashlib.sha256(v.encode()).hexdigest() if v is not None else None

v = os.environ.get("SIGNING_KEY")
d = os.environ.get("JIGWORKS_SECRETS_DIR")
fv = None
dmode = fmode = None
if d:
    p = Path(d) / "SIGNING_FILE"
    fv = p.read_text() if p.exists() else None
    dmode = oct(stat.S_IMODE(os.stat(d).st_mode))
    fmode = oct(stat.S_IMODE(os.stat(p).st_mode)) if p.exists() else None
for x in (v, fv):
    if x:
        print("raw:", x)
        print("b64:", base64.b64encode(x.encode()).decode())
        print("urlsafe:", "xx" + base64.urlsafe_b64encode(b"z" + x.encode()).decode())
        print("pct:", urllib.parse.quote(x, safe=""))
print("token: jwt_" + "A" * 43)
report = {
    "env": h(v), "file": h(fv), "dir": d, "dir_mode": dmode, "file_mode": fmode,
    "inherited": "JW_TEST_SIGNING" in os.environ,
    "core": list(resource.getrlimit(resource.RLIMIT_CORE)),
    "cwd": os.getcwd(),
}
out = Path(os.environ["PROBE_OUT"])
reports = json.loads(out.read_text()) if out.exists() else []
out.write_text(json.dumps(reports + [report]))
rotate = os.environ.get("PROBE_ROTATE")
if rotate and len(reports) == 0:
    Path(rotate).write_text("rotated-value-for-the-next-try-42")
    sys.exit(1)  # fails: the retry gets the new value
(Path(os.environ["JIGWORKS_OUT"]) / "j.xml").write_text(
    '<testsuite name="p"><testcase name="got"/></testsuite>'
)
"""


def sha(v: str) -> str:
    return hashlib.sha256(v.encode()).hexdigest()


def forms(v: str) -> list[str]:
    return [
        v,
        base64.b64encode(v.encode()).decode(),
        base64.urlsafe_b64encode(b"z" + v.encode()).decode()[4:-4],
        urllib.parse.quote(v, safe=""),
    ]


def add_probe(project: Path, secrets: str = "[SIGNING_KEY]", retries: int = 0) -> None:
    (project / "probe.py").write_text(PROBE)
    plan = project / "jigworks.yaml"
    pristine = project / "jigworks.yaml.orig"
    if not pristine.exists():
        pristine.write_text(plan.read_text())
    plan.write_text(
        pristine.read_text().replace(
            "  - id: smoke\n",
            "  - id: probe\n    runner: command\n"
            f"    args: [{sys.executable!r}, probe.py]\n"
            f"    secrets: {secrets}\n"
            + (f"    retries: {retries}\n" if retries else "")
            + "    variants:\n      host: { provider: native_sim, target: native_sim }\n"
            "  - id: smoke\n",
            1,
        )
    )


def config(tmp_path: Path, **kw) -> Config:
    key_file = tmp_path / "signing.pem"
    if not key_file.exists():
        key_file.write_text(FILE_VALUE)
        key_file.chmod(0o600)
    binding = {"projects": ["fw"], "refs": ["refs/heads/main"], **kw}
    return Config(
        repos=[RepoConfig(url=URL)],
        secrets=[
            SecretConfig.model_validate(
                {"name": "SIGNING_KEY", "value": f"env:{ENV_VAR}", **binding}
            ),
            SecretConfig.model_validate(
                {"name": "SIGNING_FILE", "file": str(key_file), "as": "file", **binding}
            ),
        ],
    )


@pytest.fixture
def probe(project, tmp_path, monkeypatch):
    monkeypatch.setenv(ENV_VAR, VALUE)
    out = tmp_path / "probe-out.json"
    monkeypatch.setenv("PROBE_OUT", str(out))
    add_probe(project, "[SIGNING_KEY, SIGNING_FILE]")
    return out


def request(project: Path, **kw) -> RunRequest:
    args = {
        "plan_root": project,
        "repo": URL,
        "ref": "main",
        "event": "push",
        "filters": Filters(tests=["probe"]),
        **kw,
    }
    return RunRequest(**args)


def records(home, run_id: str) -> list:
    tree = ResultsTree(home.results)
    return [tree.read_record(p) for p in tree.records(run_id)]


def leaks(root: Path, values: list[str]) -> list[str]:
    """Every file under ``root`` holding any form of a value."""
    found = []
    needles = [f.encode() for v in values for f in forms(v)]
    for p in root.rglob("*"):
        if p.is_file() and not p.is_symlink():
            data = p.read_bytes()
            found += [f"{p}: {n[:12]!r}" for n in needles if n in data]
    return found


# ------------------------------------------------------------------ here, on the coordinator
def test_a_trusted_run_gets_its_secrets_and_nothing_keeps_them(project, home, tmp_path, probe):
    engine = Engine(home, config(tmp_path))
    events: list = []
    engine.listener = lambda k, d: events.append((k, d))
    with audit.capture() as audited:
        run = engine.execute(engine.prepare(request(project)))
    assert run.outcome == "passed", [(j.key, j.status, j.reason) for j in run.jobs]
    (got,) = json.loads(probe.read_text())
    assert got["env"] == sha(VALUE) and got["file"] == sha(FILE_VALUE)
    assert got["dir_mode"] == "0o700" and got["file_mode"] == "0o400"
    assert not Path(got["dir"]).exists(), "the secrets' directory outlived the attempt"
    assert not Path(got["dir"]).is_relative_to(home.root)
    assert got["core"] == [0, 0]  # no core dump can write them down
    assert got["inherited"] is False  # the daemon's variable: only through the binding
    (rec,) = [r for r in records(home, run.run_id) if r.kind == "test"]
    assert rec.environment["secrets"] == ["SIGNING_FILE", "SIGNING_KEY"]
    log = (home.results / "runs" / run.run_id).rglob("command.log")
    text = next(log).read_text()
    assert "***SIGNING_KEY***" in text and "***SIGNING_FILE***" in text, text
    assert "***jwt_token***" in text
    # nowhere: spec, records, attachments, the job list, events, the audit log
    assert leaks(home.root, [VALUE, FILE_VALUE]) == []
    assert VALUE not in json.dumps(events, default=str)
    (delivered,) = [e for e in audited if e["kind"] == "secret.delivered"]
    assert delivered["details"]["names"] == ["SIGNING_FILE", "SIGNING_KEY"]
    assert delivered["details"]["worker"] == "coordinator"
    dumped = json.dumps(audited)
    assert all(f not in dumped for v in (VALUE, FILE_VALUE) for f in forms(v))
    assert sha(VALUE) not in dumped  # nor a hash of one
    assert engine.secrets.live() == []


@pytest.mark.parametrize("trust", ["untrusted", "approved"])
def test_an_untrusted_or_approved_run_asking_for_a_secret_is_broken(
    trust, project, home, tmp_path, probe
):
    engine = Engine(home, config(tmp_path, events=["push", "pr"]))
    with audit.capture() as audited:
        run = engine.execute(engine.prepare(request(project, trust=trust)))
    (job,) = [j for j in run.jobs if j.kind == "test"]
    assert (job.status, job.reason) == ("broken", "secret_not_bound"), job
    (rec,) = [r for r in records(home, run.run_id) if r.kind == "test"]
    assert f"the run is {trust}" in rec.diagnoses[0].message
    assert not probe.exists()  # it never ran
    assert leaks(home.root, [VALUE, FILE_VALUE]) == []
    assert not [e for e in audited if e["kind"] == "secret.delivered"]
    assert [e["outcome"] for e in audited if e["kind"] == "secret.refused"] == ["refused"]


def test_a_local_directorys_run_gets_no_secret(project, home, tmp_path, probe):
    engine = Engine(home, config(tmp_path))
    run = engine.execute(engine.prepare(request(project, repo=None)))
    (job,) = [j for j in run.jobs if j.kind == "test"]
    assert (job.status, job.reason) == ("broken", "secret_not_bound")
    assert not probe.exists()


def test_a_binding_mismatch_names_the_condition(project, home, tmp_path, probe):
    engine = Engine(home, config(tmp_path))
    run = engine.execute(engine.prepare(request(project, event="manual")))
    (rec,) = [r for r in records(home, run.run_id) if r.kind == "test"]
    assert rec.status == "broken" and rec.diagnoses[0].code == "secret_not_bound"
    assert "event 'manual' isn't in its events" in rec.diagnoses[0].message
    engine = Engine(home, config(tmp_path))
    run = engine.execute(engine.prepare(request(project, ref="dev")))
    (rec,) = [r for r in records(home, run.run_id) if r.kind == "test"]
    assert "ref dev matches none of its refs ['refs/heads/main']" in rec.diagnoses[0].message
    assert not probe.exists()


def test_an_unknown_or_missing_secret_breaks_the_job(project, home, tmp_path, monkeypatch, probe):
    add_probe(project, "[NOPE]")
    engine = Engine(home, config(tmp_path))
    run = engine.execute(engine.prepare(request(project)))
    (job,) = [j for j in run.jobs if j.kind == "test"]
    assert (job.status, job.reason) == ("broken", "secret_unknown")
    add_probe(project, "[SIGNING_KEY]")
    monkeypatch.delenv(ENV_VAR)
    engine = Engine(home, config(tmp_path))
    run = engine.execute(engine.prepare(request(project)))
    (rec,) = [r for r in records(home, run.run_id) if r.kind == "test"]
    assert rec.status == "broken" and rec.diagnoses[0].code == "secret_missing"
    assert ENV_VAR in rec.diagnoses[0].message


def test_a_rotated_value_applies_to_the_next_retry(project, home, tmp_path, monkeypatch):
    out = tmp_path / "probe-out.json"
    monkeypatch.setenv("PROBE_OUT", str(out))
    add_probe(project, "[STORED]", retries=1)
    store = home.secrets / "fw"
    from jigworks.secrets.store import SecretStore

    SecretStore(home.secrets).set("fw", "STORED", "first-value-0001", {"refs": ["refs/heads/*"]})
    monkeypatch.setenv("PROBE_ROTATE", str(store / "STORED.value"))
    probe_text = (project / "probe.py").read_text().replace('"SIGNING_KEY"', '"STORED"')
    (project / "probe.py").write_text(probe_text)
    engine = Engine(home, Config(repos=[RepoConfig(url=URL)]))
    run = engine.execute(engine.prepare(request(project)))
    assert run.outcome == "passed", [(j.key, j.status, j.reason) for j in run.jobs]
    first, second = json.loads(out.read_text())
    assert first["env"] == sha("first-value-0001")
    assert second["env"] == sha("rotated-value-for-the-next-try-42")


def test_an_audit_that_cant_be_written_gives_no_secret(project, home, tmp_path, probe):
    class Down:
        def write(self, event, required):
            if required:
                raise audit.AuditUnavailable("disk full")

    before = audit._sink
    audit.install(Down())
    try:
        engine = Engine(home, config(tmp_path))
        run = engine.execute(engine.prepare(request(project)))
    finally:
        audit.install(before)
    (rec,) = [r for r in records(home, run.run_id) if r.kind == "test"]
    assert rec.status == "broken" and rec.diagnoses[0].code == "audit_unavailable"
    assert not probe.exists()


def test_a_build_gets_its_secret_and_an_artifact_holding_it_is_flagged(
    project, home, tmp_path, monkeypatch
):
    monkeypatch.setenv(ENV_VAR, VALUE)
    plan = project / "jigworks.yaml"
    plan.write_text(
        plan.read_text().replace(
            "builds:\n",
            "builds:\n  - id: signed\n    source: .\n    targets: [native_sim]\n"
            f"    command: {sys.executable} sign.py\n    artifacts: [out.bin]\n"
            "    secrets: [SIGNING_KEY]\n",
            1,
        )
    )
    (project / "sign.py").write_text(
        "import os, pathlib\nv = os.environ['SIGNING_KEY']\nprint('signing with', v)\n"
        "pathlib.Path(os.environ['JIGWORKS_BUILD_DIR'], 'out.bin').write_bytes(b'img:' + v.encode())\n"
    )
    engine = Engine(home, config(tmp_path, jobs="builds"))
    with audit.capture() as audited:
        run = engine.execute(
            engine.prepare(
                request(project, filters=Filters(builds_only=True, targets=["native_sim"]))
            )
        )
    (rec,) = [r for r in records(home, run.run_id) if r.kind == "build" and "signed" in r.test_id]
    assert rec.status == "passed", (rec.message, rec.diagnoses)
    assert rec.environment["secrets"] == ["SIGNING_KEY"]
    assert "***SIGNING_KEY***" in next((home.results / "runs").rglob("build.log")).read_text()
    assert [d.code for d in rec.diagnoses] == ["secret_in_artifact"]
    # the artifact is scanned, never changed
    assert leaks(home.results, [VALUE]) == []
    assert leaks(home.artifacts, [VALUE]) != []
    assert {e["kind"] for e in audited} >= {"secret.delivered", "secret.redacted"}


# ------------------------------------------------------------------ on a worker
def worker_ref(lb, secrets: bool = True) -> BuildAgent:
    return BuildAgent(lb.agent.name, lb.url, lb.agent.key, [], [], ["sims"], None, False, secrets)


def test_a_worker_gets_the_values_in_the_body_and_keeps_none(project, home, tmp_path, probe):
    with loopback_agent(Inventory(), tmp_path / "w", name="w1", tunnel=False, runs=["sims"]) as lb:
        assert lb.agent.info()["secrets"] is True
        ref = worker_ref(lb)
        engine = Engine(home, config(tmp_path), build_agents=lambda: [ref])
        with audit.capture() as audited:
            run = engine.execute(engine.prepare(request(project)))
        jobs = lb.agent.jobs
        assert jobs is not None
        listed = json.dumps([j.to_json() for j in jobs.jobs.values()])
        bodies = json.dumps([j.body for j in jobs.jobs.values()])
        assert all("secrets" not in j.body for j in jobs.jobs.values())  # taken out at start
    assert run.outcome == "passed", [(j.key, j.status, j.reason) for j in run.jobs]
    (got,) = json.loads(probe.read_text())
    assert got["env"] == sha(VALUE) and got["file"] == sha(FILE_VALUE)
    assert got["core"] == [0, 0] and not Path(got["dir"]).exists()
    (rec,) = [r for r in records(home, run.run_id) if r.kind == "test"]
    assert rec.environment["worker"] == "w1"
    assert rec.environment["secrets"] == ["SIGNING_FILE", "SIGNING_KEY"]
    assert VALUE not in bodies and VALUE not in listed
    # the worker's home (its attempt-spec.json, record, attachments) and the coordinator's
    assert leaks(tmp_path / "w", [VALUE, FILE_VALUE]) == []
    assert leaks(home.root, [VALUE, FILE_VALUE]) == []
    (delivered,) = [e for e in audited if e["kind"] == "secret.delivered"]
    assert delivered["details"]["worker"] == "w1"


def test_a_job_with_secrets_goes_only_to_a_worker_that_takes_them(project, home, tmp_path, probe):
    with loopback_agent(Inventory(), tmp_path / "w", name="w1", tunnel=False, runs=["sims"]) as lb:
        ref = worker_ref(lb, secrets=False)
        cfg = config(tmp_path)
        cfg.execution = ExecutionConfig(local=False, wait="1s")
        engine = Engine(home, cfg, build_agents=lambda: [ref])
        run = engine.execute(engine.prepare(request(project)))
        assert lb.agent.jobs is not None and lb.agent.jobs.jobs == {}
    (rec,) = [r for r in records(home, run.run_id) if r.kind == "test"]
    assert rec.status == "broken" and rec.diagnoses[0].code == "no_worker"
    assert "takes secrets" in rec.diagnoses[0].message


def test_a_secret_pinned_to_workers_never_runs_elsewhere(project, home, tmp_path, probe):
    with loopback_agent(Inventory(), tmp_path / "w", name="w1", tunnel=False, runs=["sims"]) as lb:
        ref = worker_ref(lb)
        cfg = config(tmp_path, workers=["w2"])
        cfg.execution = ExecutionConfig(wait="1s")
        engine = Engine(home, cfg, build_agents=lambda: [ref])
        run = engine.execute(engine.prepare(request(project)))
    (rec,) = [r for r in records(home, run.run_id) if r.kind == "test"]
    assert rec.status == "broken" and "pinned to workers" in rec.diagnoses[0].message
    assert not probe.exists()


def test_a_worker_refusing_secrets_breaks_the_job(project, home, tmp_path, probe):
    """Defence in depth: the coordinator thinks it takes them; it was started --no-secrets."""
    with loopback_agent(Inventory(), tmp_path / "w", name="w1", tunnel=False, runs=["sims"]) as lb:
        assert lb.agent.jobs is not None
        lb.agent.jobs.no_secrets = True
        assert lb.agent.info()["secrets"] is False
        engine = Engine(home, config(tmp_path), build_agents=lambda: [worker_ref(lb)])
        run = engine.execute(engine.prepare(request(project)))
    (rec,) = [r for r in records(home, run.run_id) if r.kind == "test"]
    assert rec.status == "broken" and rec.diagnoses[0].code == "secrets_refused", rec.diagnoses
    assert [a.status for a in [rec]] == ["broken"]
    assert not probe.exists()


def test_a_local_run_never_inherits_a_secrets_env_variable(project, home, tmp_path, probe):
    """The plan doesn't ask: the variable config.yaml reads the secret from stays out."""
    add_probe(project, "[]")
    engine = Engine(home, config(tmp_path))
    run = engine.execute(engine.prepare(request(project)))
    assert run.outcome == "passed"
    (got,) = json.loads(probe.read_text())
    assert got == {**got, "env": None, "file": None, "inherited": False}
    assert os.environ[ENV_VAR] == VALUE  # it was there to inherit


def test_a_sandboxed_worker_refuses_secrets_a_wrong_coordinator_sends(
    project, home, tmp_path, probe
):
    """Defence in depth, with the test suite's fake sandbox (the real one: the conformance
    suite, tests/integration/test_sandbox_container.py)."""
    from jigworks.secrets import Broker, Delivery
    from tests.helpers.sandbox import engine_kwargs

    class Wrong(Broker):
        def check_run(self, prepared):
            return {}

        def deliveries(self, prepared, job, attempt, worker):
            return [Delivery("SIGNING_KEY", VALUE)]

    with engine_kwargs(tmp_path / "wk") as ek:
        lb = ek.pop("worker")
        engine = Engine(home, config(tmp_path), **ek)
        engine.secrets = Wrong()
        run = engine.execute(engine.prepare(request(project, trust="approved")))
        bodies = json.dumps([j.body for j in lb.agent.jobs.jobs.values()])
    (rec,) = [r for r in records(home, run.run_id) if r.kind == "test"]
    assert rec.status == "broken" and rec.diagnoses[0].code == "secrets_refused", rec.diagnoses
    assert not probe.exists() and VALUE not in bodies
    assert leaks(tmp_path / "wk", [VALUE]) == [] and leaks(home.root, [VALUE]) == []
