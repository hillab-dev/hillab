"""Decision 0016, section 5: secrets reach only the attempts of trusted runs their binding
allows, here or on a worker; never an untrusted or approved run, a sandbox or a local
directory's run; never a spec, a record, an attachment, a log or the audit log."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import subprocess
import sys
import urllib.parse
from pathlib import Path

import pytest

from hillab import audit
from hillab.home import Config, ExecutionConfig, Home, RepoConfig, SecretConfig
from hillab.plan.compile import Filters
from hillab.records.writer import ResultsTree
from hillab.remote.workerclient import WorkerClient
from hillab.sched import attempt_secrets, job_attempts
from hillab.sched.engine import Engine, RunRequest
from hillab.station.inventory import Inventory
from hillab.util.ids import new_id
from tests.helpers.agent import loopback_agent

URL = "https://github.com/acme/fw.git"  # project "fw"
VALUE = "s3cr3t-Value_0123456789-abcdefXYZ"
FILE_VALUE = "-----BEGIN KEY-----\nAAAABBBBCCCCDDDD1234\nEEEEFFFFGGGGHHHH5678\n-----END KEY-----"
ENV_VAR = "HL_TEST_SIGNING"

# The test: reports what it got (as hashes, outside the results), prints the values in every
# form a redactor must catch, and passes.
PROBE = r"""
import base64, hashlib, json, os, stat, sys, urllib.parse
try:
    import resource
except ImportError:  # Windows
    resource = None
from pathlib import Path

def h(v):
    return hashlib.sha256(v.encode()).hexdigest() if v is not None else None

v = os.environ.get("SIGNING_KEY")
d = os.environ.get("HILLAB_SECRETS_DIR")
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
print("token: hlt_" + "A" * 43)
report = {
    "env": h(v), "file": h(fv), "dir": d, "dir_mode": dmode, "file_mode": fmode,
    "inherited": "HL_TEST_SIGNING" in os.environ,
    "core": list(resource.getrlimit(resource.RLIMIT_CORE)) if resource else [0, 0],
    "cwd": os.getcwd(),
}
out = Path(os.environ["PROBE_OUT"])
reports = json.loads(out.read_text()) if out.exists() else []
out.write_text(json.dumps(reports + [report]))
rotate = os.environ.get("PROBE_ROTATE")
if rotate and len(reports) == 0:
    Path(rotate).write_text("rotated-value-for-the-next-try-42")
    sys.exit(1)  # fails: the retry gets the new value
(Path(os.environ["HILLAB_OUT"]) / "j.xml").write_text(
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
    plan = project / "hillab.yaml"
    pristine = project / "hillab.yaml.orig"
    if not pristine.exists():
        pristine.write_text(plan.read_text())
    plan.write_text(
        pristine.read_text().replace(
            "  - id: smoke\n",
            "  - id: probe\n    runner: command\n"
            f"    args: [{Path(sys.executable).as_posix()!r}, probe.py]\n"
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


def mirror_main(home: Home, url: str = URL) -> str:
    """The coordinator's mirror of ``url`` (made once per home) and its main's commit."""
    from hillab.git.mirror import Mirror

    path = Mirror(home.work / "repos", url).path
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_COMMITTER_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@x",
        "GIT_COMMITTER_EMAIL": "t@x",
    }

    def git(*args: str, cwd: Path) -> str:
        out = subprocess.run(
            ["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True
        )
        return out.stdout.strip()

    if not path.is_dir():
        work = home.root.parent / "mirror-src"
        work.mkdir(parents=True, exist_ok=True)
        git("init", "-q", "-b", "main", cwd=work)
        git("commit", "-q", "--allow-empty", "-m", "a", cwd=work)
        path.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "clone", "-q", "--mirror", str(work), str(path)], check=True)
    return git("rev-parse", "refs/heads/main", cwd=path)


def request(project: Path, **kw) -> RunRequest:
    """A repo's run as the daemon makes one: its plan in the coordinator's checkout for the
    run, its commit on main in the coordinator's mirror (decision 0016, section 5.1)."""
    args = {
        "plan_root": project,
        "repo": URL,
        "ref": "main",
        "event": "push",
        "filters": Filters(tests=["probe"]),
        **kw,
    }
    if args["repo"] is not None and "plan_root" not in kw:
        home = Home.resolve(project.parent / "home")
        args.setdefault("run_id", new_id("run"))
        checkout = home.work / "checkouts" / args["run_id"]
        shutil.copytree(project, checkout, symlinks=True)
        args["plan_root"] = checkout
        args.setdefault("commit", mirror_main(home, args["repo"]))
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
@pytest.mark.posix_only
@pytest.mark.plugin("secrets")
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
    assert "***hlt_token***" in text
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


@pytest.mark.plugin("secrets")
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


@pytest.mark.plugin("secrets")
def test_a_local_directorys_run_gets_no_secret(project, home, tmp_path, probe):
    engine = Engine(home, config(tmp_path))
    run = engine.execute(engine.prepare(request(project, repo=None)))
    (job,) = [j for j in run.jobs if j.kind == "test"]
    assert (job.status, job.reason) == ("broken", "secret_not_bound")
    assert not probe.exists()


@pytest.mark.plugin("secrets")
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


@pytest.mark.plugin("secrets")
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


@pytest.mark.posix_only
@pytest.mark.plugin("secrets")
def test_a_rotated_value_applies_to_the_next_retry(project, home, tmp_path, monkeypatch):
    out = tmp_path / "probe-out.json"
    monkeypatch.setenv("PROBE_OUT", str(out))
    add_probe(project, "[STORED]", retries=1)
    store = home.secrets / "fw"
    from hillab.service.secrets.store import SecretFiles

    SecretFiles(home.secrets).set("fw", "STORED", "first-value-0001", {"refs": ["refs/heads/*"]})
    monkeypatch.setenv("PROBE_ROTATE", str(store / "STORED.value"))
    probe_text = (project / "probe.py").read_text().replace('"SIGNING_KEY"', '"STORED"')
    (project / "probe.py").write_text(probe_text)
    engine = Engine(home, Config(repos=[RepoConfig(url=URL)]))
    run = engine.execute(engine.prepare(request(project)))
    assert run.outcome == "passed", [(j.key, j.status, j.reason) for j in run.jobs]
    first, second = json.loads(out.read_text())
    assert first["env"] == sha("first-value-0001")
    assert second["env"] == sha("rotated-value-for-the-next-try-42")


@pytest.mark.plugin("secrets")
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


@pytest.mark.plugin("secrets")
def test_a_build_gets_its_secret_and_an_artifact_holding_it_is_flagged(
    project, home, tmp_path, monkeypatch
):
    monkeypatch.setenv(ENV_VAR, VALUE)
    plan = project / "hillab.yaml"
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
        "pathlib.Path(os.environ['HILLAB_BUILD_DIR'], 'out.bin').write_bytes(b'img:' + v.encode())\n"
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
def worker_ref(lb, secrets: bool = True) -> WorkerClient:
    return WorkerClient(lb.agent.name, lb.url, lb.agent.key, [], [], ["sims"], None, False, secrets)


@pytest.mark.plugin("secrets")
def test_a_worker_gets_the_values_in_the_body_and_keeps_none(project, home, tmp_path, probe):
    with loopback_agent(Inventory(), tmp_path / "w", name="w1", tunnel=False, runs=["sims"]) as lb:
        assert lb.agent.info()["secrets"] is True
        ref = worker_ref(lb)
        engine = Engine(home, config(tmp_path), connected_workers=lambda: [ref])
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


@pytest.mark.plugin("secrets")
def test_a_job_with_secrets_goes_only_to_a_worker_that_takes_them(project, home, tmp_path, probe):
    with loopback_agent(Inventory(), tmp_path / "w", name="w1", tunnel=False, runs=["sims"]) as lb:
        ref = worker_ref(lb, secrets=False)
        cfg = config(tmp_path)
        cfg.execution = ExecutionConfig(local=False, wait="1s")
        engine = Engine(home, cfg, connected_workers=lambda: [ref])
        run = engine.execute(engine.prepare(request(project)))
        assert lb.agent.jobs is not None and lb.agent.jobs.jobs == {}
    (rec,) = [r for r in records(home, run.run_id) if r.kind == "test"]
    assert rec.status == "broken" and rec.diagnoses[0].code == "no_worker"
    assert "takes secrets" in rec.diagnoses[0].message


@pytest.mark.plugin("secrets")
def test_a_secret_pinned_to_workers_never_runs_elsewhere(project, home, tmp_path, probe):
    with loopback_agent(Inventory(), tmp_path / "w", name="w1", tunnel=False, runs=["sims"]) as lb:
        ref = worker_ref(lb)
        cfg = config(tmp_path, workers=["w2"])
        cfg.execution = ExecutionConfig(wait="1s")
        engine = Engine(home, cfg, connected_workers=lambda: [ref])
        run = engine.execute(engine.prepare(request(project)))
    (rec,) = [r for r in records(home, run.run_id) if r.kind == "test"]
    assert rec.status == "broken" and "pinned to workers" in rec.diagnoses[0].message
    assert not probe.exists()


@pytest.mark.plugin("secrets")
def test_a_worker_refusing_secrets_breaks_the_job(project, home, tmp_path, probe):
    """Defence in depth: the coordinator thinks it takes them; it was started --no-secrets."""
    with loopback_agent(Inventory(), tmp_path / "w", name="w1", tunnel=False, runs=["sims"]) as lb:
        assert lb.agent.jobs is not None
        lb.agent.jobs.no_secrets = True
        assert lb.agent.info()["secrets"] is False
        engine = Engine(home, config(tmp_path), connected_workers=lambda: [worker_ref(lb)])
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
    from hillab.service.secrets import Broker, Delivery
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


# ------------------------------------------------------------------ review fixes (M4)
@pytest.mark.plugin("secrets")
def test_a_run_claiming_push_with_a_commit_not_on_the_ref_gets_no_secret(
    project, home, tmp_path, probe
):
    """``POST /runs`` lets a client name the event: the mirror decides for every event but
    ``pr`` (review: submit #1, secrets #1)."""
    engine = Engine(home, config(tmp_path))
    run = engine.execute(engine.prepare(request(project, commit="deadbeef" * 5)))
    (rec,) = [r for r in records(home, run.run_id) if r.kind == "test"]
    assert rec.status == "broken" and rec.diagnoses[0].code == "secret_not_bound"
    assert "isn't on refs/heads/main in the mirror" in rec.diagnoses[0].message
    assert not probe.exists()


@pytest.mark.plugin("secrets")
def test_a_plan_root_run_is_a_local_directorys_whatever_repo_it_names(
    project, home, tmp_path, probe
):
    """A local client's ``plan_root`` with ``repo`` set: the plan isn't the repo's (review:
    secrets #5a)."""
    engine = Engine(home, config(tmp_path))
    req = request(project, plan_root=project, commit=mirror_main(home))
    run = engine.execute(engine.prepare(req))
    (rec,) = [r for r in records(home, run.run_id) if r.kind == "test"]
    assert rec.status == "broken" and rec.diagnoses[0].code == "secret_not_bound"
    assert "local directory" in rec.diagnoses[0].message
    assert not probe.exists()


@pytest.mark.plugin("secrets")
def test_a_run_of_a_repo_config_doesnt_list_gets_no_secret(project, home, tmp_path, probe):
    """Not even a secret for every project (``projects: "*"``): a repo of the requester's
    choosing, or a local path ``hillab repro`` clones, isn't a configured repo's (review:
    secrets #5)."""
    other = "https://github.com/someone/else.git"
    engine = Engine(home, config(tmp_path, projects="*"))
    run = engine.execute(engine.prepare(request(project, repo=other)))
    (rec,) = [r for r in records(home, run.run_id) if r.kind == "test"]
    assert rec.status == "broken" and rec.diagnoses[0].code == "secret_not_bound"
    assert "doesn't list" in rec.diagnoses[0].message
    assert not probe.exists()


@pytest.mark.posix_only
@pytest.mark.plugin("secrets")
def test_an_attempts_files_are_redacted_before_its_record_exists(
    project, home, tmp_path, probe, monkeypatch
):
    """The API serves an attempt's files once its record.json exists: never before the
    redaction pass, and the test process's own record isn't written there (review: secrets
    #3)."""
    from hillab.secrets.leftovers import marker

    seen: list = []
    after, write = attempt_secrets.after, ResultsTree.write_record

    def checked_after(self, p, js, n, secrets, record):
        d = self.results.attempt_dir(p.run.run_id, js.job_id, n)
        seen.append(("record before redaction", (d / "record.json").exists()))
        seen.append(("marked", marker(d).exists()))
        after(self, p, js, n, secrets, record)

    def checked_write(self, record):
        d = self.attempt_dir(record.run_id, record.job_id, record.attempt)
        seen.append(("leaks when its record is written", leaks(d, [VALUE, FILE_VALUE])))
        return write(self, record)

    monkeypatch.setattr(attempt_secrets, "after", checked_after)
    monkeypatch.setattr(ResultsTree, "write_record", checked_write)
    engine = Engine(home, config(tmp_path))
    run = engine.execute(engine.prepare(request(project)))
    assert run.outcome == "passed", [(j.key, j.status, j.reason) for j in run.jobs]
    assert ("record before redaction", False) in seen and ("marked", True) in seen
    assert ("record before redaction", True) not in seen
    assert [x for x in seen if x[0].startswith("leaks") and x[1]] == []
    (job,) = [j for j in run.jobs if j.kind == "test"]
    job_dir = ResultsTree(home.results).job_dir(run.run_id, job.job_id)
    assert sorted(x.name for x in job_dir.iterdir() if x.name.startswith(".")) == []
    assert "***SIGNING_KEY***" in next(job_dir.rglob("command.log")).read_text()


@pytest.mark.posix_only
@pytest.mark.plugin("secrets")
def test_a_killed_daemons_unredacted_attempt_is_redacted_when_it_starts(
    home, tmp_path, monkeypatch
):
    """An attempt a dead daemon left mid-way (marked, no record): redacted with the current
    values, or removed if one can't be read, before the daemon serves anything (review:
    secrets #3, #7b)."""
    from hillab.sched.daemon import Daemon
    from hillab.secrets.leftovers import mark

    monkeypatch.setenv(ENV_VAR, VALUE)
    tree = ResultsTree(home.results)
    a1 = tree.attempt_dir("run-1", "j1", 1)
    a2 = tree.attempt_dir("run-1", "j2", 1)
    for d, names in ((a1, ["SIGNING_KEY"]), (a2, ["SIGNING_KEY", "GONE"])):
        (d / "attachments").mkdir(parents=True)
        (d / "attachments" / "runner.log").write_text(f"key={VALUE}\n")
        mark(d, "fw", names)
        pending = d.parent.parent / f".record-{d.name}"
        pending.mkdir()
        (pending / "record.json").write_text(json.dumps({"message": VALUE}))
    daemon = Daemon(home, config(tmp_path), None, poll=False)
    daemon.start()
    try:
        assert (a1 / "attachments" / "runner.log").read_text() == "key=***SIGNING_KEY***\n"
        assert not a2.exists()  # GONE has no value to redact with: its files are removed
        assert leaks(home.results, [VALUE]) == []
        # markers, pending records (the store's id stays: decision 0017, section 2.4)
        assert [x for x in home.results.rglob(".*") if x != home.store_id_file] == []
    finally:
        daemon.stop()


@pytest.mark.plugin("secrets")
def test_a_test_run_where_its_build_ran_gets_secrets_only_from_a_worker_that_takes_them(
    project, home, tmp_path, probe
):
    """ptest/oeqa tests run on their build's worker: that worker must take the secrets, and
    the job body says the run is trusted (review: secrets #4)."""
    with loopback_agent(Inventory(), tmp_path / "w", name="w1", tunnel=False, runs=["sims"]) as lb:
        assert lb.agent.jobs is not None
        got = {}
        for takes in (False, True):
            ref = worker_ref(lb, secrets=takes)
            engine = Engine(home, config(tmp_path), connected_workers=lambda ref=ref: [ref])
            p = engine.prepare(request(project))
            (js,) = [j for j in p.jobs.values() if j.job.kind == "test"]
            job_attempts.run_test_remote(engine, p, js, "w1", 1)
            got[takes] = js.attempts[-1]
            if not takes:
                assert lb.agent.jobs.jobs == {}  # nothing sent
    refused, ran = got[False], got[True]
    assert refused.status == "broken" and refused.diagnoses[0].code == "secret_not_bound"
    assert "doesn't take its secrets" in refused.diagnoses[0].message
    assert ran.status == "passed", ran.diagnoses
    (report,) = json.loads(probe.read_text())
    assert report["env"] == sha(VALUE)


@pytest.mark.plugin("secrets")
def test_a_workers_redaction_is_audited_by_the_coordinator(project, home, tmp_path, probe):
    """The worker's audit has no sink: it names what it redacted in the job's result, the
    coordinator records secret.redacted (review: audit #8)."""
    with loopback_agent(Inventory(), tmp_path / "w", name="w1", tunnel=False, runs=["sims"]) as lb:
        engine = Engine(home, config(tmp_path), connected_workers=lambda: [worker_ref(lb)])
        with audit.capture() as audited:
            run = engine.execute(engine.prepare(request(project)))
    assert run.outcome == "passed"
    # the coordinator's (in-process here, the worker's own pass emits too: a real one has no
    # audit sink)
    on_worker = [
        e
        for e in audited
        if e["kind"] == "secret.redacted"
        and e["details"]["where"] == "worker"
        and "worker" in e["details"]
    ]
    (ev,) = on_worker
    assert set(ev["details"]["names"]) >= {"SIGNING_KEY", "SIGNING_FILE"}
    (job,) = [j for j in run.jobs if j.kind == "test"]
    assert ev["details"]["worker"] == "w1" and ev["subject"]["id"] == job.job_id
    (rec,) = [r for r in records(home, run.run_id) if r.kind == "test"]
    assert "secrets_redacted" not in rec.environment


@pytest.mark.posix_only
@pytest.mark.plugin("secrets")
def test_reconcile_ties_each_delivery_to_its_attempts_record(project, home, tmp_path, probe):
    """`audit reconcile` (decision 0018, section 4): the record's secrets and the delivery's
    names agree; a record that says otherwise is a mismatch."""
    from hillab.service.audit.reconcile import reconcile
    from hillab.service.audit.sink import FileSink

    engine = Engine(home, config(tmp_path))
    with audit.installed(FileSink(home.audit)):
        run = engine.execute(engine.prepare(request(project)))
    assert run.outcome == "passed"
    r = reconcile(home.audit, home.results)
    assert r.mismatches == [] and r.checked["secret"] == 2

    (path,) = [
        p
        for p in (home.results / "runs" / run.run_id).rglob("record.json")
        if json.loads(p.read_text()).get("environment", {}).get("secrets")
    ]
    rec = json.loads(path.read_text())
    rec["environment"]["secrets"] = ["SIGNING_KEY"]
    path.write_text(json.dumps(rec))
    (m,) = reconcile(home.audit, home.results).mismatches
    assert m.rule == "secret" and "SIGNING_FILE" in m.message
