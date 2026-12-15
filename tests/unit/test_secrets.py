"""Decision 0016, section 5: secrets' config, store, bindings, redaction, the worker's own check,
``jigworks secret`` and the API."""

from __future__ import annotations

import base64
import json
import re
import stat
import subprocess
import urllib.parse
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from jigworks import audit
from jigworks.home import Config, Home, RepoConfig, SecretConfig
from jigworks.sched import attempt_secrets, job_attempts
from jigworks.secrets.deliver import CONTAINER_DIR, delivered, mount_args
from jigworks.secrets.redact import Redactor
from jigworks.service.secrets import Delivery
from jigworks.service.secrets.binding import RunFacts, mirror_git, why_not, worker_ok
from jigworks.service.secrets.store import SecretFiles
from jigworks.util.env import run_env, secret_names

VALUE = "Tr0ub4dor&3-horse-battery-staple"


def secret(**kw) -> SecretConfig:
    return SecretConfig.model_validate(
        {"name": "KEY", "value": "env:JW_K", "projects": ["fw"], "refs": ["refs/heads/main"], **kw}
    )


# ------------------------------------------------------------------ redaction
@pytest.mark.parametrize("prefix", [b"", b"a", b"ab", b"abc"])
@pytest.mark.parametrize("enc", [base64.b64encode, base64.urlsafe_b64encode])
def test_redaction_catches_base64_at_every_alignment(prefix, enc):
    r = Redactor({"KEY": VALUE})
    text = b"x=" + enc(prefix + VALUE.encode() + b"tail") + b"\n"
    out, found = r.bytes(text)
    assert found == {"KEY"} and b"***KEY***" in out
    # what's left: at most the two partial groups at its ends
    assert len(out) <= len(b"x=***KEY***\n") + 8 + len(enc(b"tail")), out


def test_redaction_catches_raw_percent_encoded_and_each_line():
    multi = "-----BEGIN-----\nAAAAbbbbCCCCdddd\nshort\n-----END-----"
    r = Redactor({"KEY": VALUE, "PEM": multi})
    for form in (VALUE, urllib.parse.quote(VALUE, safe=""), urllib.parse.quote_plus(VALUE)):
        assert r.text(f"[{form}]") == "[***KEY***]"
    assert r.text("line: AAAAbbbbCCCCdddd") == "line: ***PEM***"
    assert "short" in r.text("short")  # under 8 bytes: not on its own
    assert r.text(multi) == "***PEM***"


def test_redaction_catches_jigworks_tokens_and_sessions():
    r = Redactor()
    t = "jwt_" + "Q" * 43
    s = "jwsess_" + "z9" * 22
    assert r.text(f"Authorization: Bearer {t} {s}") == (
        "Authorization: Bearer ***jwt_token*** ***jwsess_token***"
    )


def test_a_stream_redactor_catches_a_value_split_across_chunks():
    r = Redactor({"KEY": VALUE})
    for cut in range(1, len(VALUE)):
        s = r.stream()
        out = s.feed(b"before " + VALUE[:cut].encode()) + s.feed(VALUE[cut:].encode() + b" after")
        out += s.flush()
        assert out == b"before ***KEY*** after", cut
    s = r.stream()
    out = s.feed("jwt_" + "A" * 30) + s.feed("A" * 13 + " end") + s.flush()
    assert out == b"***jwt_token*** end"


def test_a_redacted_json_file_stays_json(tmp_path):
    r = Redactor({"KEY": 'with"quote' + VALUE})
    p = tmp_path / "record.json"
    p.write_text(json.dumps({"message": f'got with"quote{VALUE}', "n": 1}))
    assert r.file(p) == {"KEY"}
    assert json.loads(p.read_text()) == {"message": "got ***KEY***", "n": 1}


def test_scanning_finds_without_changing(tmp_path):
    p = tmp_path / "fw.bin"
    p.write_bytes(b"\0" * 3_000_000 + VALUE.encode() + b"\0")
    r = Redactor({"KEY": VALUE})
    assert r.scan_files([p]) == {str(p): {"KEY"}}
    assert VALUE.encode() in p.read_bytes()


# ------------------------------------------------------------------ config
@pytest.mark.plugin("secrets")
def test_config_refuses_literal_values_open_files_and_unbound_secrets(tmp_path):
    loose = tmp_path / "k.pem"
    loose.write_text("x")
    loose.chmod(0o644)
    bad = [
        ({"value": "hunter2"}, "literal values are refused"),
        ({"value": None, "file": str(loose)}, "it must be 0600"),
        ({"value": f"file:{loose}"}, "it must be 0600"),
        ({"projects": []}, "projects is empty"),
        ({"refs": []}, "refs is empty"),
        ({"value": None}, "give value (env:NAME) or file"),
    ]
    for change, error in bad:
        with pytest.raises(ValueError, match=re.escape(error)):
            Config(secrets=[secret(**change)])
    with pytest.raises(ValueError, match="defined twice"):
        Config(secrets=[secret(), secret(projects=["fw", "other"])])
    with pytest.raises(ValueError, match="defined twice"):
        Config(secrets=[secret(projects="*"), secret(projects=["x"])])
    loose.chmod(0o600)
    Config(secrets=[secret(value=None, file=str(loose)), secret(name="OTHER", projects=["x"])])


def test_a_secrets_variable_never_reaches_a_run(monkeypatch):
    monkeypatch.setenv("JW_K", VALUE)
    cfg = Config(secrets=[secret()])
    assert "JW_K" in secret_names(cfg)
    assert "JW_K" not in run_env(cfg, trusted=True)
    assert "JW_K" not in run_env(cfg, trusted=False)


# ------------------------------------------------------------------ store
def test_the_store_is_private_and_keeps_bindings_apart(tmp_path):
    store = SecretFiles(tmp_path / "secrets")
    cfg = store.set("fw", "API_KEY", VALUE, {"refs": ["refs/tags/v*"], "as": "file"})
    value, meta = store.paths("fw", "API_KEY")
    assert stat.S_IMODE(value.stat().st_mode) == 0o600
    assert stat.S_IMODE(meta.stat().st_mode) == 0o600
    assert stat.S_IMODE((tmp_path / "secrets").stat().st_mode) == 0o700
    assert stat.S_IMODE((tmp_path / "secrets" / "fw").stat().st_mode) == 0o700
    assert VALUE not in meta.read_text()
    got = store.binding("fw", "API_KEY")
    assert got is not None and got.as_ == "file" and got.refs == ["refs/tags/v*"] == cfg.refs
    assert store.all() == [("fw", got)]
    assert store.remove("fw", "API_KEY") and not value.exists() and not meta.exists()
    with pytest.raises(ValueError):
        store.paths("../etc", "X")


# ------------------------------------------------------------------ bindings
def facts(**kw) -> RunFacts:
    base = {
        "trust": "trusted",
        "repo": "https://x/fw.git",
        "project": "fw",
        "event": "push",
        "ref": "main",
        "commit": "c" * 40,
    }
    return RunFacts(**{**base, **kw})


def on_every_ref(args: list[str]) -> bool:
    """A mirror that has every commit on every ref."""
    return True


def test_each_binding_condition_is_named():
    # the commit is on the ref in the mirror (tested with a real one below)
    s = secret(refs=["refs/heads/main", "refs/tags/v*"])
    assert why_not(s, facts(), "test", git=on_every_ref) is None
    assert why_not(s, facts(event="tag", ref="v1.2"), "test", git=on_every_ref) is None
    cases = [
        (facts(trust="approved"), "the run is approved"),
        (facts(trust="untrusted"), "the run is untrusted"),
        (facts(repo=None), "local directory"),
        (facts(project="other"), "project 'other' isn't in its projects"),
        (facts(event="schedule", ref="dev"), "ref dev matches none of its refs"),
        (facts(event="pr"), "event 'pr' isn't in its events"),
        (facts(ref=None), "names no ref"),
    ]
    for f, why in cases:
        assert why in (why_not(s, f, "test", git=on_every_ref) or ""), (f, why)
    assert "it's for tests, not builds" in (why_not(s, facts(), "build", git=on_every_ref) or "")
    assert why_not(secret(jobs="both"), facts(), "build", git=on_every_ref) is None
    assert worker_ok(secret(workers=["w1"]), "w1") is None
    assert "isn't in its workers" in (worker_ok(secret(workers=["w1"]), "w2") or "")
    assert "pinned" in (worker_ok(secret(workers=["w1"]), None) or "")


def _git(*args: str, cwd: Path) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def mirror(tmp_path, monkeypatch):
    """The coordinator's mirror of a repo with main, a feature branch and a PR head only."""
    from jigworks.git.mirror import Mirror

    url = "https://x/fw.git"
    path = Mirror(tmp_path / "repos", url).path
    work = tmp_path / "work"
    work.mkdir()
    for k in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.setenv(k, "t")
    for k in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(k, "t@x")
    _git("init", "-q", "-b", "main", cwd=work)
    _git("commit", "-q", "--allow-empty", "-m", "a", cwd=work)
    main = _git("rev-parse", "HEAD", cwd=work)
    _git("checkout", "-q", "-b", "feature", cwd=work)
    _git("commit", "-q", "--allow-empty", "-m", "b", cwd=work)
    feature = _git("rev-parse", "HEAD", cwd=work)
    _git("checkout", "-q", "--detach", cwd=work)
    _git("commit", "-q", "--allow-empty", "-m", "fork", cwd=work)
    fork = _git("rev-parse", "HEAD", cwd=work)
    _git("update-ref", "refs/pull/7/head", fork, cwd=work)
    subprocess.run(["git", "clone", "-q", "--mirror", str(work), str(path)], check=True)
    return SimpleNamespace(
        git=mirror_git(tmp_path / "repos", url), main=main, feature=feature, fork=fork
    )


def test_manual_runs_count_a_ref_only_if_the_mirror_has_the_commit_on_it(mirror):
    s = secret(events=["manual", "submit"])
    assert why_not(s, facts(event="manual", commit=mirror.main), "test", git=mirror.git) is None
    for commit in (mirror.feature, mirror.fork):
        why = why_not(s, facts(event="submit", commit=commit), "test", git=mirror.git)
        assert why is not None and "isn't on refs/heads/main in the mirror" in why
    assert "isn't known" in (why_not(s, facts(event="manual", commit=mirror.main), "test") or "")


def test_pr_runs_match_the_base_branch_and_only_same_repo_heads(mirror):
    s = secret(events=["pr"])
    pr = {"event": "pr", "ref": "pull/7", "base_ref": "main"}
    assert why_not(s, facts(**pr, commit=mirror.feature), "test", git=mirror.git) is None
    why = why_not(s, facts(**pr, commit=mirror.fork), "test", git=mirror.git)
    assert why is not None and "fork" in why
    why = why_not(
        s, facts(**{**pr, "base_ref": "dev"}, commit=mirror.feature), "test", git=mirror.git
    )
    assert why is not None and "base refs/heads/dev matches none" in why
    assert "base branch is unknown" in (why_not(s, facts(event="pr", ref="pull/7"), "test") or "")


# ------------------------------------------------------------------ delivery
def test_files_are_private_and_wiped_and_containers_get_names_only():
    ds = [Delivery("A_KEY", VALUE), Delivery("CERT", "pem-data", "file")]
    with delivered(ds) as d:
        assert d.env["A_KEY"] == VALUE and d.dir is not None
        assert stat.S_IMODE(d.dir.stat().st_mode) == 0o700
        assert stat.S_IMODE((d.dir / "CERT").stat().st_mode) == 0o400
        assert (d.dir / "CERT").read_text() == "pem-data"
        where = d.dir
        m = mount_args(d)
        assert m["ro_mounts"] == {where: CONTAINER_DIR}
        from jigworks.plan.models import ContainerRuntime
        from jigworks.station.container import ContainerEngine

        eng = ContainerEngine(ContainerRuntime(image="img"), which={"docker": "/bin/docker"}.get)
        argv = eng.run_argv(["true"], env=m["env"], ro_mounts=m["ro_mounts"])
        assert "-e" in argv and "A_KEY" in argv and VALUE not in " ".join(argv)
        assert f"{where.resolve()}:{CONTAINER_DIR}:ro" in argv
    assert not where.exists() and d.env == {}
    assert VALUE not in repr(ds[0])


# ------------------------------------------------------------------ the worker's own check
def worker_jobs(tmp_path, **kw):
    from jigworks.service.workers.jobs import AgentJobs

    return AgentJobs(
        Home(tmp_path / "wh").ensure(), [], lambda d: tmp_path / d, runs=["sims"], **kw
    )


BODY = {
    "kind": "test",
    "job_id": "j_1",
    "attempt": 1,
    "source": "nope",
    "secrets": [{"name": "KEY", "value": VALUE, "as": "env"}],
}


@pytest.mark.parametrize(
    ("body", "kw", "why"),
    [
        ({"trusted": False}, {}, "untrusted run"),
        ({}, {}, "untrusted run"),  # unsaid: untrusted
        (
            {"trusted": True},
            {"sandbox": SimpleNamespace(cfg=SimpleNamespace(trusted=True))},
            "sandbox",
        ),
        ({"trusted": True}, {"no_secrets": True}, "--no-secrets"),
    ],
)
def test_a_worker_refuses_secrets_for_an_untrusted_or_sandboxed_job(tmp_path, body, kw, why):
    from jigworks.service.workers.jobs import JobError

    jobs = worker_jobs(tmp_path, **kw)
    with pytest.raises(JobError) as e:
        jobs.start({**BODY, **body, "secrets": list(BODY["secrets"])})
    assert e.value.status == 409 and e.value.code == "secrets_refused" and why in str(e.value)
    assert jobs.jobs == {} and VALUE not in str(e.value)
    assert jobs.takes_secrets() is (not kw)


def test_a_worker_refuses_over_http_with_a_stable_code(tmp_path):
    from jigworks.remote.agent import Agent, create_agent_app
    from jigworks.station.inventory import Inventory

    jobs = worker_jobs(tmp_path)
    agent = Agent(
        Inventory(), tmp_path / "ah", tmp_path / "locks", name="w", key="k" * 20, jobs=jobs
    )
    assert agent.info()["secrets"] is True
    api = TestClient(create_agent_app(agent))
    r = api.post(
        "/jobs", json={**BODY, "trusted": False}, headers={"Authorization": "Bearer " + "k" * 20}
    )
    assert r.status_code == 409 and r.json()["error"]["code"] == "secrets_refused"
    assert VALUE not in r.text


def test_a_worker_takes_the_values_out_of_the_body(tmp_path):
    jobs = worker_jobs(tmp_path)
    body = {**BODY, "trusted": True, "secrets": list(BODY["secrets"])}
    got = jobs._take_secrets(body)
    assert "secrets" not in body and got == [Delivery("KEY", VALUE)]
    assert VALUE not in repr(got)


# ------------------------------------------------------------------ jigworks secret
@pytest.mark.plugin("secrets")
def test_secret_set_reads_stdin_never_an_argument_and_is_audited(tmp_path):
    from jigworks.cli import app

    h = Home(tmp_path / "h").ensure()
    (h.root / "config.yaml").write_text("audit: {enabled: false}\n")  # the capture's, here
    run = CliRunner()
    with audit.capture() as events:
        r = run.invoke(
            app,
            ["secret", "set", "fw", "API_KEY", "--ref", "refs/heads/main", "--home", str(h.root)],
            input=VALUE + "\n",
        )
    assert r.exit_code == 0, r.output
    assert (h.secrets / "fw" / "API_KEY.value").read_text() == VALUE
    assert [e["kind"] for e in events] == ["secret.set"] and VALUE not in json.dumps(events)
    r = run.invoke(
        app, ["secret", "set", "fw", "B", "--ref", "x", "--value", VALUE, "--home", str(h.root)]
    )
    assert r.exit_code == 2  # there is no --value
    listed = run.invoke(app, ["secret", "list", "--json", "--home", str(h.root)])
    assert '"name": "API_KEY"' in listed.output and VALUE not in listed.output
    with audit.capture() as events:
        r = run.invoke(app, ["secret", "rm", "fw", "API_KEY", "--home", str(h.root)])
    assert r.exit_code == 0 and [e["kind"] for e in events] == ["secret.removed"]
    assert not (h.secrets / "fw" / "API_KEY.value").exists()


def test_a_secret_that_cant_be_audited_isnt_set(tmp_path):
    from jigworks.principal import local
    from jigworks.service.secrets.manage import set_secret

    class Down:
        def write(self, event, required):
            raise audit.AuditUnavailable("disk full")

    h = Home(tmp_path / "h").ensure()
    before = audit._sink
    audit.install(Down())
    try:
        with pytest.raises(audit.AuditUnavailable):
            set_secret(
                Config(), h, "fw", "K", VALUE, {"refs": ["refs/heads/main"]}, local(), via="cli"
            )
    finally:
        audit.install(before)
    assert not (h.secrets / "fw" / "K.value").exists()


# ------------------------------------------------------------------ the API
@pytest.mark.plugin("secrets")
def test_the_api_lists_sets_and_removes_but_never_returns_a_value(tmp_path, monkeypatch):
    from jigworks.api.app import create_app
    from jigworks.api.tokens import TokenRegistry

    monkeypatch.setenv("JW_K", VALUE)
    h = Home(tmp_path / "h").ensure()
    cfg = Config(repos=[RepoConfig(url="https://x/fw.git")], secrets=[secret()])
    daemon = SimpleNamespace(home=h, config=cfg)
    tokens = TokenRegistry(h.tokens)
    _, admin = tokens.create("admin", ["admin"])
    _, other = tokens.create("other", ["lab"], projects=["other"])
    api = TestClient(create_app(daemon, tcp=True))  # type: ignore[arg-type]
    auth = {"Authorization": f"Bearer {admin}"}
    body = {"value": VALUE, "refs": ["refs/heads/main"], "as": "file"}
    with audit.capture() as events:
        r = api.put("/secrets/fw/STORED", json=body, headers=auth)
        assert r.status_code == 200, r.text
        assert r.json()["as"] == "file" and VALUE not in r.text
        assert api.put("/secrets/fw/KEY", json=body, headers=auth).status_code == 409  # config
        assert api.put("/secrets/fw/bad-name", json=body, headers=auth).status_code == 422
        listed = api.get("/secrets", headers=auth)
        assert {(s["name"], s["source"]) for s in listed.json()} == {
            ("KEY", "config"),
            ("STORED", "store"),
        }
        assert VALUE not in listed.text
        # a token for another project sees and sets nothing of fw's (scope admin: unrestricted)
        o = {"Authorization": f"Bearer {other}"}
        assert api.get("/secrets", headers=o).status_code == 403
        assert api.put("/secrets/fw/X", json=body, headers=o).status_code == 403
        assert api.delete("/secrets/fw/STORED", headers=o).status_code == 403
        assert api.delete("/secrets/fw/KEY", headers=auth).status_code == 409
        assert api.delete("/secrets/fw/STORED", headers=auth).status_code == 200
        assert api.delete("/secrets/fw/STORED", headers=auth).status_code == 404
    assert [e["kind"] for e in events if e["outcome"] == "ok"] == ["secret.set", "secret.removed"]
    # the other token's refused set and remove are recorded too (outcome refused)
    assert [(e["kind"], e["actor"]["name"]) for e in events if e["outcome"] == "refused"] == [
        ("secret.set", "other"),
        ("secret.removed", "other"),
    ]
    assert events[0]["actor"]["kind"] == "token" and VALUE not in json.dumps(events)
    _, reader = tokens.create("reader", ["read"])
    r = api.get("/secrets", headers={"Authorization": f"Bearer {reader}"})
    assert r.status_code == 403


def test_a_person_manages_only_the_secrets_of_projects_they_maintain(tmp_path):
    """Integration (M4): a maintainer of one project who can see another may not set or remove
    that one's secrets, nor read the list beyond where they are a developer."""
    from datetime import UTC, datetime

    from jigworks import policy
    from jigworks.home import (
        ApiConfig,
        AuthConfig,
        Config,
        ProviderConfig,
        RepoConfig,
        RolesConfig,
    )
    from jigworks.principal import Principal
    from jigworks.service.auth import roles

    cfg = Config(
        api=ApiConfig(listen="127.0.0.1:8780"),
        auth=AuthConfig(
            public_url="https://jw.example",
            providers=[
                ProviderConfig(
                    name="github", kind="github", client_id="x", allow={"users": ["max"]}
                )  # type: ignore[arg-type]
            ],
        ),
        repos=[
            RepoConfig(
                url="https://github.com/acme/fw", roles=RolesConfig(maintainer=["github:max"])
            ),
            RepoConfig(
                url="https://github.com/acme/docs", roles=RolesConfig(viewer=["github:max"])
            ),
        ],
    )
    p = roles.grants(
        Principal(
            kind="person",
            id="github:id/1",
            name="github:max",
            provider="github",
            login="max",
            subject="1",
            authenticated_at=datetime.now(UTC),
        ),
        cfg,
        home=tmp_path,
    )
    assert policy.may(p, "secrets.manage", project="fw", config=cfg)
    assert not policy.may(p, "secrets.manage", project="docs", config=cfg)
    assert not policy.may(p, "secrets.read", project="docs", config=cfg)


# ------------------------------------------------------------------ review fixes (M4)
@pytest.mark.parametrize("event", ["push", "tag", "schedule", "manual", "submit"])
def test_every_event_but_pr_counts_a_ref_only_if_the_mirror_has_the_commit_on_it(mirror, event):
    """A client of POST /runs names the event: claiming ``push`` on main with a feature
    commit gets nothing (review: submit #1, secrets #1)."""
    s = secret(events=[event], refs=["refs/heads/main", "refs/heads/feature"])
    ref = "refs/heads/main"
    assert (
        why_not(s, facts(event=event, ref=ref, commit=mirror.main), "test", git=mirror.git) is None
    )
    for commit in (mirror.feature, mirror.fork):
        why = why_not(s, facts(event=event, ref=ref, commit=commit), "test", git=mirror.git)
        assert why is not None and "isn't on refs/heads/main in the mirror" in why, (event, why)
    assert "isn't known" in (why_not(s, facts(event=event, ref=ref), "test") or "")


def test_a_refused_secret_set_or_remove_is_audited_as_refused(tmp_path):
    """A maintainer of fw (who passes the route's action) on docs' secrets: 403, audited with
    ``outcome: refused`` (review: audit #3)."""
    from datetime import UTC, datetime

    from fastapi import FastAPI

    from jigworks.home import ApiConfig, AuthConfig, ProviderConfig, RolesConfig
    from jigworks.principal import Principal
    from jigworks.service.auth import roles
    from jigworks.service.secrets import routes as secrets_routes

    cfg = Config(
        api=ApiConfig(listen="127.0.0.1:8780"),
        auth=AuthConfig(
            public_url="https://jw.example",
            providers=[
                ProviderConfig(
                    name="github", kind="github", client_id="x", allow={"users": ["max"]}
                )  # type: ignore[arg-type]
            ],
        ),
        repos=[
            RepoConfig(
                url="https://github.com/acme/fw", roles=RolesConfig(maintainer=["github:max"])
            ),
            RepoConfig(
                url="https://github.com/acme/docs", roles=RolesConfig(viewer=["github:max"])
            ),
        ],
    )
    h = Home(tmp_path / "h").ensure()
    max_ = roles.grants(
        Principal(
            kind="person",
            id="github:id/1",
            name="github:max",
            provider="github",
            login="max",
            subject="1",
            authenticated_at=datetime.now(UTC),
        ),
        cfg,
        home=tmp_path,
    )
    app = FastAPI()
    app.include_router(
        secrets_routes.router(
            SimpleNamespace(home=h, config=cfg), lambda action: lambda: max_, tcp=True
        )
    )
    api = TestClient(app)
    body = {"value": VALUE, "refs": ["refs/heads/main"]}
    with audit.capture() as events:
        assert api.put("/secrets/docs/X", json=body).status_code == 403
        assert api.delete("/secrets/docs/X").status_code == 403
        assert api.put("/secrets/fw/X", json=body).status_code == 200
    assert [(e["kind"], e["outcome"], e["subject"]["id"]) for e in events] == [
        ("secret.set", "refused", "docs/X"),
        ("secret.removed", "refused", "docs/X"),
        ("secret.set", "ok", "fw/X"),
    ]
    assert events[0]["actor"]["name"] == "github:max" and VALUE not in json.dumps(events)


def test_a_yocto_builds_last_log_for_the_next_build_is_redacted(tmp_path):
    """The copy a Yocto work dir keeps (shared with the next build there) of a build with
    secrets (review: secrets #7a)."""
    from jigworks.build import runner

    log = tmp_path / "build.log"
    log.write_text(f"before\nusing {VALUE}\nERROR: x do_compile: failed\n")
    dest = tmp_path / "last-build.log"
    with delivered([Delivery("KEY", VALUE)]) as given:
        runner._save_last_log(log, 7, dest, runner._redactor(SimpleNamespace(secrets=given)))
    assert dest.read_text() == "using ***KEY***\nERROR: x do_compile: failed\n"
    runner._save_last_log(log, 0, dest, runner._redactor(SimpleNamespace(secrets=None)))
    assert VALUE in dest.read_text()  # a build without secrets: kept as it was


def test_a_killed_daemons_secrets_dirs_are_swept_and_a_live_ones_kept(tmp_path):
    """Review: secrets #7b. Named for their process: a live one's are its attempts'."""
    import os
    import time

    from jigworks.secrets.leftovers import sweep_temp

    with delivered([Delivery("CERT", VALUE, "file")]) as given:
        assert given.dir is not None and given.dir.name.startswith(f"jw-secrets-{os.getpid()}-")
    dead = subprocess.Popen(["true"])
    dead.wait()
    stale = tmp_path / f"jw-secrets-{dead.pid}-abc"
    live = tmp_path / f"jw-secrets-{os.getpid()}-abc"
    young, old = tmp_path / "jw-secrets-legacy1", tmp_path / "jw-secrets-legacy2"
    for d in (stale, live, young, old):
        d.mkdir()
        (d / "CERT").write_text(VALUE)
    os.utime(old, (time.time() - 2 * 86400,) * 2)
    assert sorted(sweep_temp(tmp_path)) == sorted([stale, old])
    assert live.exists() and young.exists() and not stale.exists() and not old.exists()


def test_a_test_that_runs_where_its_build_ran_waits_for_that_worker_to_take_its_secrets(
    tmp_path, monkeypatch
):
    """``ptest``/``oeqa`` tests run on their build's worker: with ``execution.local: false``
    that worker's taking the secrets is checked too (review: secrets #4)."""
    from jigworks.home import ExecutionConfig
    from jigworks.remote.workerclient import WorkerClient
    from jigworks.sched.engine import Engine

    cfg = Config(execution=ExecutionConfig(local=False))
    agents = [WorkerClient("w1", "http://x", "k", ["yocto"], [], ["sims"], None, False, False)]
    engine = Engine(Home(tmp_path / "h").ensure(), cfg, connected_workers=lambda: agents)
    job = SimpleNamespace(
        kind="test", runner="ptest", provider="qemu", depends_on=["b"], variant_kind="emulated"
    )
    js = SimpleNamespace(job=job)
    p = SimpleNamespace(
        request=SimpleNamespace(trust="trusted"),
        jobs={"b": SimpleNamespace(agent="w1")},
    )
    engine.secrets = SimpleNamespace(  # type: ignore[assignment]
        pinned=lambda p, js: False, worker_ok=lambda p, js, w: True
    )
    monkeypatch.setattr(attempt_secrets, "job_secrets", lambda eng, p, js: ["KEY"])
    assert (
        job_attempts.needs_worker(engine, p, js)
        == "that takes its secrets where its build ran (w1)"
    )  # type: ignore[arg-type]
    agents[0].secrets = True
    assert job_attempts.needs_worker(engine, p, js) is None  # type: ignore[arg-type]
    monkeypatch.setattr(attempt_secrets, "job_secrets", lambda eng, p, js: [])
    agents[0].secrets = False
    assert job_attempts.needs_worker(engine, p, js) is None  # type: ignore[arg-type]


# ------------------------------------------------------------------ second re-review (R-S3, R-S4)
def test_a_workers_start_removes_its_recordless_attempts_and_dead_secrets_dirs(
    tmp_path, monkeypatch
):
    """R-S3: a killed worker's attempt directory without a record was never redacted; its
    secrets' directories outlive it. Both go when the worker starts again."""
    import tempfile

    from jigworks.service.workers.jobs import AgentJobs

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "tmp"))
    (tmp_path / "tmp").mkdir()
    dead = subprocess.Popen(["true"])
    dead.wait()
    stale = tmp_path / "tmp" / f"jw-secrets-{dead.pid}-abc"
    stale.mkdir()
    (stale / "CERT").write_text(VALUE)
    home = Home.resolve(tmp_path / "home").ensure()
    jobs = AgentJobs(home, [], lambda d: None, runs=["sims"])
    attempts = jobs.root / "runs" / "r_1" / "jobs" / "j_1" / "attempts"
    left, done = attempts / "1", attempts / "2"
    for d in (left, done):
        d.mkdir(parents=True)
        (d / "output.log").write_text(f"token={VALUE}\n")
    (done / "record.json").write_text("{}")
    assert jobs.recover() == [left]
    assert not left.exists() and done.exists() and not stale.exists()


def test_a_workers_start_removes_an_attempt_killed_between_its_record_and_redaction(tmp_path):
    """A worker killed after the test wrote record.json but before the redaction pass: the
    attempt has a record, but its mark is still there, so the next start removes it."""
    from jigworks.secrets.leftovers import mark_worker_attempt
    from jigworks.service.workers.jobs import AgentJobs

    home = Home.resolve(tmp_path / "home").ensure()
    jobs = AgentJobs(home, [], lambda d: None, runs=["sims"])
    attempts = jobs.root / "runs" / "r_1" / "jobs" / "j_1" / "attempts"
    (attempts / "1").mkdir(parents=True)
    (attempts / "1" / "output.log").write_text(f"token={VALUE}\n")
    (attempts / "1" / "record.json").write_text("{}")
    other = jobs.root / "runs" / "r_1" / "jobs" / "j_2" / "attempts" / "1"
    other.mkdir(parents=True)
    (other / "record.json").write_text("{}")
    mark_worker_attempt(jobs.root, "r_1", "j_1", "j_1-1")
    # a mark naming a path outside the jobs tree is ignored (and removed)
    mark_worker_attempt(jobs.root, "..", "..", "evil")
    assert jobs.recover() == [attempts]
    assert not attempts.exists() and other.exists()
    assert not list((jobs.root / ".secrets-pending").glob("*.json"))


@pytest.mark.plugin("workers")
def test_the_worker_command_recovers_before_it_takes_jobs(tmp_path, monkeypatch):
    """R-S3: ``jigworks worker`` runs the start-up recovery (before serving anything)."""
    from jigworks.cli import app
    from jigworks.service.workers.jobs import AgentJobs

    called = []
    monkeypatch.setattr(AgentJobs, "recover", lambda self: called.append(self.root) or [])
    monkeypatch.delenv("JIGWORKS_AGENT_TOKEN", raising=False)
    home = tmp_path / "home"
    r = CliRunner().invoke(
        app, ["worker", "--coordinator", "http://127.0.0.1:1", "--home", str(home)]
    )
    assert r.exit_code == 2 and "JIGWORKS_AGENT_TOKEN" in r.output  # stops after recovering
    assert called == [home.resolve() / "agent" / "jobs"]


@pytest.mark.plugin("secrets")
@pytest.mark.parametrize("pattern", ["main", "v*", "*", "refs/heads/", "refs/*", "heads/main"])
def test_a_secrets_refs_must_be_full_ref_patterns(pattern):
    """R-S4: a short pattern (``main``) matched a tag named ``main`` as well as the branch."""
    with pytest.raises(ValueError, match="isn't a full ref"):
        Config(secrets=[secret(refs=["refs/heads/main", pattern])])
    Config(secrets=[secret(refs=["refs/heads/release/*", "refs/tags/v*"])])


def test_a_short_ref_pattern_matches_nothing_and_a_runs_ref_is_one_full_ref():
    from jigworks.service.secrets.binding import full_refs, ref_matches

    assert not ref_matches(["main"], "refs/tags/main")
    assert not ref_matches(["main"], "refs/heads/main")
    assert ref_matches(["refs/heads/main"], "refs/heads/main")
    assert not ref_matches(["refs/heads/main"], "refs/tags/main")
    assert full_refs("main", "push") == ["refs/heads/main"]  # not refs/tags/main as well
    assert full_refs("main", "manual") == ["refs/heads/main"]
    assert full_refs("v1", "tag") == ["refs/tags/v1"]
    # a stored binding with a short pattern (from before): no run gets it
    s = secret(refs=["refs/heads/main"]).model_copy(update={"refs": ["main"]})
    why = why_not(s, facts(event="tag", ref="main"), "test", git=on_every_ref)
    assert why is not None and "matches none of its refs" in why


@pytest.mark.plugin("secrets")
def test_secret_set_refuses_a_short_ref(tmp_path):
    """R-S4: ``jigworks secret set --ref main`` (and the API's set) is refused."""
    from jigworks.cli import app
    from jigworks.principal import local
    from jigworks.service.secrets.manage import set_secret
    from jigworks.service.secrets.store import StoreError

    h = Home.resolve(tmp_path / "home").ensure()
    with pytest.raises(StoreError, match="isn't a full ref"):
        set_secret(Config(), h, "fw", "K", VALUE, {"refs": ["main"]}, local(), via="api")
    r = CliRunner().invoke(
        app,
        ["secret", "set", "fw", "K", "--ref", "main", "--home", str(h.root)],
        input=VALUE + "\n",
    )
    assert r.exit_code != 0 and "isn't a full ref" in r.output, r.output
    assert not (h.secrets / "fw" / "K.value").exists()
