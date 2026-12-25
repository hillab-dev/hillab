"""The policy (decision 0016, section 4): the action table per role, tokens as before, and who
may approve and override."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from hillab import audit, policy
from hillab.api.tokens import TokenEntry
from hillab.home import (
    ApiConfig,
    AuthConfig,
    Config,
    LabConfig,
    ProjectPolicy,
    ProviderConfig,
    RepoConfig,
)
from hillab.principal import Principal, forge_actor, from_token, local
from hillab.records.models import DiagnosisRecord, JobSummary, RunRecord, TestRecord
from hillab.records.writer import ResultsTree
from hillab.service.auth import roles
from hillab.service.auth.access import AccessData
from tests.helpers.access import given

FW = "https://github.com/acme/fw"
OTHER = "https://github.com/acme/other"
SHA = "3f2a9d1b7e4c5a6f8e9d0c1b2a3f4e5d6c7b8a90"


def config(fw_policy: ProjectPolicy | None = None, **kw) -> Config:
    defaults = {
        "api": ApiConfig(listen="127.0.0.1:8780"),  # login needs the TCP listener
        "auth": AuthConfig(
            public_url="https://hl.example",
            admins=["github:root"],
            providers=[
                ProviderConfig(
                    name="github",
                    kind="github",
                    client_id="x",
                    allow={"orgs": ["acme"]},  # type: ignore[arg-type]
                )
            ],
        ),
        "repos": [
            RepoConfig(
                url=FW,
                policy=fw_policy or ProjectPolicy(),
            ),
            RepoConfig(url=OTHER),
        ],
        "labs": [
            LabConfig(id="fw-bench", projects=["fw"]),
            LabConfig(id="other-bench", projects=["other"]),
        ],
    }
    return Config(**{**defaults, **kw})


ACCESS = given(
    {
        "fw": {
            "viewer": ["github:vic"],
            "developer": ["github:dev"],
            "maintainer": ["github:max"],
        },
        "other": {
            "viewer": ["github:o-vic"],
            "developer": ["github:o-dev"],
            "maintainer": ["github:o-max"],
        },
    },
    labs={"fw-bench": ["github:lab"], "other-bench": ["github:o-lab"]},
)

LOGINS = {
    "viewer": "vic",
    "developer": "dev",
    "maintainer": "max",
    "lab-admin": "lab",
    "admin": "root",
    "nobody": "zed",
}


def person(role: str, cfg: Config | None = None, access: AccessData = ACCESS) -> Principal:
    login = LOGINS.get(role, role)
    p = Principal(
        kind="person",
        id=f"github:id/{login}-id",
        name=f"github:{login}",
        provider="github",
        login=login,
        subject=f"{login}-id",
        authenticated_at=datetime.now(UTC),  # a fresh login: sensitive actions need one
    )
    return roles.grants(p, cfg or config(), access=access)


ROLES = list(LOGINS)
F, L, M = {"project": "fw"}, {"lab": "fw-bench"}, {"lab": "other-bench"}

# (action, where, the roles that may) -- decision 0016, section 4.1. "fw-bench" allows only fw;
# the lab-admin is fw-bench's.
TABLE = [
    ("read", F, {"viewer", "developer", "maintainer", "admin"}),
    ("read", {"project": "other"}, {"admin"}),
    ("read", {"project": None}, {"admin"}),  # a local directory's run: the operator's
    ("read", L, {"viewer", "developer", "maintainer", "lab-admin", "admin"}),
    ("read", M, {"admin"}),
    ("submit", F, {"developer", "maintainer", "admin"}),
    ("submit", L, {"admin"}),
    ("rerun", F, {"developer", "maintainer", "admin"}),
    ("rerun", L, {"lab-admin", "admin"}),
    ("rerun", M, {"admin"}),
    ("lease", L, {"developer", "maintainer", "lab-admin", "admin"}),
    ("lease", M, {"admin"}),
    ("station.operate", L, {"lab-admin", "admin"}),
    ("station.operate", M, {"admin"}),
    ("station.operate", F, {"admin"}),
    ("secrets.read", F, {"developer", "maintainer", "admin"}),
    ("secrets.manage", F, {"maintainer", "admin"}),
    ("audit.read", F, {"maintainer", "admin"}),
    ("audit.read", L, {"lab-admin", "admin"}),
    ("audit.read", M, {"admin"}),
    ("tokens.manage", {}, {"admin"}),
    ("sessions.manage", {}, {"admin"}),
    ("access.manage", {}, {"admin"}),
    ("access.project", F, {"maintainer", "admin"}),
    ("access.project", {"project": "other"}, {"admin"}),
    ("access.project", L, {"admin"}),
    ("access.project", {}, {"maintainer", "admin"}),
    ("tokens.own", {}, {"viewer", "developer", "maintainer", "lab-admin", "admin"}),
    ("shutdown", {}, {"admin"}),
    ("store.read", {}, {"admin"}),
    ("agent.register", {}, {"admin"}),
    # could it anywhere (need())
    ("read", {}, {"viewer", "developer", "maintainer", "lab-admin", "admin"}),
    ("submit", {}, {"developer", "maintainer", "admin"}),
    ("lease", {}, {"developer", "maintainer", "lab-admin", "admin"}),
    ("approve", {}, {"maintainer", "lab-admin", "admin"}),
    ("override", {}, {"maintainer", "lab-admin", "admin"}),
    ("secrets.read", {}, {"developer", "maintainer", "admin"}),
    ("audit.read", {}, {"maintainer", "lab-admin", "admin"}),
]


@pytest.mark.parametrize(("action", "where", "allowed"), TABLE)
@pytest.mark.parametrize("role", ROLES)
def test_the_action_table(role, action, where, allowed):
    cfg = config()
    p = person(role, cfg)
    got = policy.may(p, action, config=cfg, **where) if where else policy.allows(p, action)
    assert got == (role in allowed), (role, action, where)
    if where:
        if role in allowed:
            policy.check(p, action, config=cfg, **where)
        else:
            with pytest.raises(policy.Forbidden):
                policy.check(p, action, config=cfg, **where)


def test_every_action_is_in_the_table():
    assert set(policy.PROJECT_LEVEL) == set(policy.ACTION_SCOPE)
    assert {a for a, _, _ in TABLE} == set(policy.ACTION_SCOPE)


def test_a_public_lab_allows_every_project_and_an_unlisted_lab_is_public():
    cfg = config()
    vic = person("viewer", cfg)
    assert policy.may(vic, "read", lab="somewhere-else", config=cfg)
    assert not policy.may(person("nobody", cfg), "read", lab="somewhere-else", config=cfg)
    # without config, a person sees only its own labs (never more)
    assert not policy.may(vic, "read", lab="somewhere-else")
    lab = person("lab-admin", cfg)
    assert policy.may(lab, "read", lab="fw-bench")


def test_visible_feeds_the_filters():
    cfg = config()
    dev = person("developer", cfg)
    v = policy.visible(dev, "lease", config=cfg, labs={"fw-bench", "other-bench", "pub"})
    assert v == policy.Visible(("fw",), ("fw-bench", "pub"))
    assert policy.visible(person("viewer", cfg), "submit", config=cfg).projects == ()
    lab = person("lab-admin", cfg)
    assert policy.visible(lab, "station.operate", config=cfg).labs == ("fw-bench",)
    assert policy.visible(person("admin", cfg), "read") == policy.Visible(None, None)
    # what today's filters see for a person
    assert dev.projects == ("fw",) and dev.labs == ()
    assert lab.projects == () and lab.labs == ("fw-bench",)
    assert policy.restricted(dev) and not policy.restricted(person("admin", cfg))
    assert policy.lab_jobs(lab, "fw-bench") and not policy.lab_jobs(dev, "fw-bench")


# ------------------------------------------------------------------ tokens: as before
def token(scopes, labs=None, projects=None) -> Principal:
    return from_token(
        TokenEntry(
            id="t1",
            name="ci",
            sha256="0" * 64,
            scopes=scopes,
            labs=labs,
            projects=projects,
            created_at="2026-12-13T00:00:00Z",
        )
    )


@pytest.mark.parametrize("action", sorted(policy.ACTION_SCOPE))
def test_tokens_keep_their_scopes(action):
    scope = policy.ACTION_SCOPE[action]
    assert policy.allows(token([scope]), action)
    assert policy.allows(token(["admin"]), action)
    assert policy.allows(local("me"), action)
    others = [s for s in ("read", "submit", "lab", "agent") if s != scope]
    assert not policy.allows(token(others), action)


def test_tokens_keep_their_labs_and_projects():
    lab = token(["read", "lab"], labs=["fw-bench"])
    assert policy.may(lab, "station.operate", lab="fw-bench")
    assert not policy.may(lab, "station.operate", lab="other-bench")
    assert not policy.may(lab, "read", project="fw")  # restricted to labs: no project
    proj = token(["read", "submit"], projects=["fw"])
    assert policy.may(proj, "submit", project="fw") and not policy.may(proj, "submit", project="x")
    assert not policy.may(proj, "read", project=None)
    assert policy.may(token(["read"]), "read", project=None)  # unrestricted: as before
    assert not policy.may(proj, "lease", lab="fw-bench")  # no lab scope
    assert policy.lab_jobs(lab, "fw-bench") and not policy.lab_jobs(proj, "fw-bench")
    assert policy.visible(lab, "read") == policy.Visible(None, ("fw-bench",))


# ------------------------------------------------------------------ approve (4.3)
def pr_run(author: str = "mallory", **kw) -> RunRecord:
    return RunRecord(
        run_id="r_1",
        project="fw",
        event="pr",
        outcome="awaiting_approval",
        repo=FW,
        commit=SHA,
        pr=7,
        author=author,
        trust="untrusted",
        **kw,
    )


def approve_ok(p, run=None, cfg=None, **kw) -> bool:
    try:
        policy.check_approve(p, run or pr_run(), cfg or config(), **kw)
    except policy.Forbidden:
        return False
    return True


def test_approval_needs_a_maintainer_by_default():
    cfg = config()
    assert approve_ok(person("maintainer", cfg))
    for role in ("viewer", "developer", "lab-admin", "nobody"):
        assert not approve_ok(person(role, cfg)), role
    assert not approve_ok(person("o-max", cfg))  # another project's maintainer
    assert approve_ok(person("admin", cfg)) and approve_ok(local("me"))


def test_approval_by_lab_admins_needs_every_lab_that_allows_the_project():
    cfg = config(ProjectPolicy(approve=["lab-admin"]))
    assert not approve_ok(person("maintainer", cfg), cfg=cfg)  # not in the policy
    assert approve_ok(person("lab-admin", cfg), cfg=cfg)
    # a public lab with stations also allows fw: its admins would have to vouch too
    assert not approve_ok(person("lab-admin", cfg), cfg=cfg, known_labs=["pub"])
    # the other lab's admin isn't fw-bench's
    assert not approve_ok(person("o-lab", cfg), cfg=cfg)


def test_no_lab_admin_approval_when_no_lab_allows_the_project():
    cfg = config(
        ProjectPolicy(approve=["lab-admin"]),
        labs=[LabConfig(id="other-bench", projects=["other"])],
    )
    p = person("lab-admin", cfg, given(labs={"other-bench": ["github:lab"]}))
    assert p.roles == ("lab-admin:other-bench",)
    assert not approve_ok(p, cfg=cfg)  # never vacuously


def test_self_approval_is_refused_unless_the_policy_allows_it():
    cfg = config()
    me = person("maintainer", cfg)
    with pytest.raises(policy.Forbidden, match="author"):
        policy.check_approve(me, pr_run(author="MAX"), cfg)
    assert approve_ok(me, pr_run(author="someone"))
    cfg2 = config(ProjectPolicy(self_approve=True))
    assert approve_ok(person("maintainer", cfg2), pr_run(author="max"), cfg2)
    # admins and the socket are exempt
    assert approve_ok(person("admin", cfg), pr_run(author="root"))
    assert approve_ok(local("max"), pr_run(author="max"))


def test_self_approval_compares_logins_on_the_same_forge_only():
    cfg = config(
        repos=[
            RepoConfig(url="https://gitlab.example/acme/fw"),
        ],
        labs=[],
    )
    run = pr_run(author="max").model_copy(update={"repo": "https://gitlab.example/acme/fw"})
    assert approve_ok(person("maintainer", cfg), run, cfg)  # gitlab's "max" isn't github's


def test_a_pr_comment_counts_as_a_maintainers_approval_only_by_policy():
    cfg = config()
    assert approve_ok(forge_actor("github", "maint"))
    with pytest.raises(policy.Forbidden, match="author"):
        policy.check_approve(forge_actor("github", "Mallory"), pr_run(), cfg)
    lab_only = config(ProjectPolicy(approve=["lab-admin"]))
    with pytest.raises(policy.Forbidden, match="maintainer"):
        policy.check_approve(forge_actor("github", "maint"), pr_run(), lab_only)


def test_a_token_approves_for_its_projects_as_before():
    assert approve_ok(token(["lab"]))
    assert approve_ok(token(["lab"], projects=["fw"]))
    with pytest.raises(policy.Forbidden, match="a project this token doesn't act for"):
        policy.check_approve(token(["lab"], projects=["other"]), pr_run(), config())


@pytest.mark.plugin("auth")
def test_sensitive_actions_need_a_fresh_login(monkeypatch):
    from hillab.service.auth import sessions

    calls = []

    def require_fresh(p, action, cfg):
        calls.append(action)
        raise policy.Forbidden("log in again")

    monkeypatch.setattr(sessions, "require_fresh", require_fresh, raising=False)
    cfg = config()
    with pytest.raises(policy.Forbidden, match="log in again"):
        policy.check_approve(person("maintainer", cfg), pr_run(), cfg)
    with pytest.raises(policy.Forbidden, match="log in again"):
        policy.check(person("maintainer", cfg), "secrets.manage", project="fw", config=cfg)
    policy.check(person("maintainer", cfg), "read", project="fw", config=cfg)  # not sensitive
    policy.check_approve(token(["lab"]), pr_run(), cfg)  # tokens: never
    assert calls == ["approve", "secrets.manage"]


# ------------------------------------------------------------------ override (4.3)
def failed_run(tree: ResultsTree | None = None, station: str = "fw-bench/nrf-a") -> RunRecord:
    run = RunRecord(
        run_id="r_2",
        project="fw",
        event="push",
        outcome="failed",
        repo=FW,
        jobs=[
            JobSummary(job_id="j_1", key="t", kind="test", status="failed", station_id=station),
            JobSummary(job_id="j_2", key="b", kind="build", status="passed"),
        ],
    )
    if tree is not None:
        tree.write_run(run)
        tree.write_record(
            TestRecord(
                test_id="fw/smoke",
                job_id="j_1",
                run_id=run.run_id,
                status="failed",
                station_id=station,
                started_at="2026-12-01T00:00:00Z",
                diagnoses=[DiagnosisRecord(code="usb_gone", kind="station")],
            )
        )
    return run


def override_ok(p, run=None, cfg=None) -> bool:
    try:
        policy.check_override(p, run or failed_run(), None, cfg or config())
    except policy.Forbidden:
        return False
    return True


def test_override_needs_a_maintainer_by_default():
    cfg = config()
    assert override_ok(person("maintainer", cfg))
    for role in ("viewer", "developer", "lab-admin", "nobody", "o-max"):
        assert not override_ok(person(role, cfg)), role
    assert override_ok(person("admin", cfg)) and override_ok(local("me"))


def test_override_by_the_admin_of_every_lab_a_broken_job_ran_in():
    cfg = config(ProjectPolicy(override=["maintainer", "lab-admin"]))
    assert override_ok(person("lab-admin", cfg), cfg=cfg)
    assert override_ok(person("maintainer", cfg), cfg=cfg)
    assert not override_ok(person("o-lab", cfg), cfg=cfg)
    # a broken job on a station of another lab: fw-bench's admin can't vouch for it
    run = failed_run()
    run.jobs.append(
        JobSummary(job_id="j_3", key="t2", kind="test", status="broken", station_id="x-lab/b")
    )
    assert not override_ok(person("lab-admin", cfg), run, cfg)
    # a broken job that ran nowhere: nobody's lab
    run = failed_run(station="")
    assert not override_ok(person("lab-admin", cfg), run, cfg)
    # lab-admins only: maintainers no longer may
    lab_only = config(ProjectPolicy(override=["lab-admin"]))
    assert not override_ok(person("maintainer", lab_only), cfg=lab_only)


def test_tokens_override_for_their_projects_as_before():
    assert override_ok(token(["lab"], projects=["fw"]))
    assert not override_ok(token(["lab"], labs=["fw-bench"]))
    assert policy.may_override(token(["lab"]), {"repo": FW}, config())


# ------------------------------------------------------------------ the daemon
@pytest.fixture
def daemon(home):
    from hillab.records.index import Index
    from hillab.sched.daemon import Daemon

    def make(cfg: Config) -> Daemon:
        d = Daemon(home, cfg, None, poll=False)
        d.index = Index(home.index_location)
        d.submitted = []  # type: ignore[attr-defined]
        d.submit = lambda body: d.submitted.append(body) or "r_new"  # type: ignore[method-assign]
        return d

    return make


def waiting(d, author: str = "mallory") -> RunRecord:
    run = pr_run(author=author)
    ResultsTree(d.home.results).write_run(run)
    d.index.upsert_run(run)
    return run


def test_daemon_approval_by_a_maintainer_records_by_id(daemon):
    from hillab.integrations.trust import ApprovalLog

    cfg = config()
    d = daemon(cfg)
    waiting(d)
    me = person("maintainer", cfg)
    with audit.capture() as events:
        out = d.approve(SHA[:10], by=me.name, via="api", principal=me)
    assert out["run_id"] == "r_new"
    assert d.submitted[0]["approval"]["by_id"] == "github:id/max-id"
    assert ApprovalLog(d.home.approvals).get(FW, SHA)["by_id"] == "github:id/max-id"
    [ev] = [e for e in events if e["kind"] == "run.approved"]
    assert ev["outcome"] == "ok" and ev["actor"]["id"] == "github:id/max-id"


@pytest.mark.parametrize(
    ("role", "author", "pol", "ok"),
    [
        ("developer", "mallory", None, False),
        ("maintainer", "max", None, False),  # their own PR
        ("maintainer", "max", ProjectPolicy(self_approve=True), True),
        ("lab-admin", "mallory", ProjectPolicy(approve=["maintainer", "lab-admin"]), True),
        ("lab-admin", "mallory", None, False),
    ],
)
def test_daemon_approval_follows_the_policy(daemon, role, author, pol, ok):
    from hillab.sched.approvals import ApprovalForbidden

    cfg = config(pol)
    d = daemon(cfg)
    waiting(d, author)
    p = person(role, cfg)
    with audit.capture() as events:
        if ok:
            d.approve(SHA, by=p.name, via="api", principal=p)
        else:
            with pytest.raises(ApprovalForbidden):
                d.approve(SHA, by=p.name, via="api", principal=p)
    [ev] = [e for e in events if e["kind"] == "run.approved"]
    assert ev["outcome"] == ("ok" if ok else "refused")
    if not ok:
        assert ev["details"]["reason"] and d.submitted == []


def test_daemon_approval_by_pr_comment(daemon):
    from hillab.sched.approvals import ApprovalForbidden

    d = daemon(config())
    waiting(d)
    with pytest.raises(ApprovalForbidden, match="author"):
        d.approve(SHA, by="mallory", via="PR comment 1")
    with audit.capture() as events:
        d.approve(SHA, by="maint", via="PR comment 3")
    [ev] = [e for e in events if e["kind"] == "run.approved"]
    assert ev["actor"] == {"kind": "forge", "id": "forge:github:maint", "name": "maint"}


def test_daemon_approval_from_the_socket_is_unchanged(daemon):
    d = daemon(config())
    waiting(d, author="me")
    d.approve(SHA, by="me")
    assert d.submitted[0]["approval"]["by"] == "me"


def test_daemon_override(daemon):
    cfg = config(ProjectPolicy(override=["maintainer", "lab-admin"]))
    d = daemon(cfg)
    tree = ResultsTree(d.home.results)
    failed_run(tree)
    with audit.capture() as events, pytest.raises(policy.Forbidden):
        d.override("r_2", by="github:dev", reason="hub", principal=person("developer", cfg))
    [ev] = events
    assert (ev["kind"], ev["outcome"]) == ("run.overridden", "refused")
    assert tree.read_run("r_2").override is None

    lab = person("lab-admin", cfg)
    with audit.capture() as events:
        run = d.override("r_2", by=lab.name, reason="hub", principal=lab)
    assert run.override and run.override["by_id"] == "github:id/lab-id"
    assert [(e["kind"], e["outcome"]) for e in events] == [("run.overridden", "ok")]


def test_daemon_override_by_a_maintainer(daemon):
    cfg = config()
    d = daemon(cfg)
    failed_run(ResultsTree(d.home.results))
    me = person("maintainer", cfg)
    assert d.override("r_2", by=me.name, reason="hub", principal=me).override


def test_daemon_override_from_the_socket_is_unchanged(daemon):
    d = daemon(config())
    failed_run(ResultsTree(d.home.results))
    run = d.override("r_2", by="me", reason="hub")
    assert run.override and run.override["by"] == "me" and "by_id" not in run.override


# ------------------------------------------------------------------ PR comments (trust.py)
def test_a_comment_counts_only_by_policy_and_never_from_the_prs_author():
    from types import SimpleNamespace

    from hillab.integrations.forge import Comment
    from hillab.integrations.trust import approver

    forge: Any = SimpleNamespace(can_write=lambda login, uid: True)
    comments = [
        Comment(1, "Mallory", 66, f"/hillab approve {SHA[:8]}"),
        Comment(2, "maint", 5, f"/hillab approve {SHA[:8]}"),
    ]
    assert approver(forge, comments, SHA, author="mallory").id == 2  # type: ignore[union-attr]
    assert approver(forge, comments[:1], SHA, author="mallory") is None
    assert approver(forge, comments, SHA, author="mallory", maintainers_approve=False) is None


# ------------------------------------------------------------------ approvals name their repo
def waiting_in_both(d) -> None:
    """One commit waits for approval in FW (PR 7) and in OTHER (PR 9)."""
    tree = ResultsTree(d.home.results)
    other = {"run_id": "r_9", "repo": OTHER, "project": "other", "pr": 9}
    for run in (pr_run(author="sock"), pr_run(author="sock").model_copy(update=other)):
        tree.write_run(run)
        d.index.upsert_run(run)


@pytest.mark.plugin("forge")
def test_a_pr_comment_approves_only_its_own_repos_runs(daemon, monkeypatch):
    """Roles review #2: a writer on FW comments on FW's PR; OTHER's run of the same commit
    must stay waiting."""
    from types import SimpleNamespace

    import hillab.integrations.forge as forge_mod
    from hillab.integrations.forge import Comment

    cfg = config()
    d = daemon(cfg)
    waiting_in_both(d)
    fake = SimpleNamespace(
        comments=lambda pr: (
            [Comment(1, "fwwriter", 5, f"/hillab approve {SHA[:8]}")] if pr.number == 7 else []
        ),
        can_write=lambda login, uid: login == "fwwriter",
        pull=lambda number: SimpleNamespace(open=True),
    )
    monkeypatch.setattr(forge_mod, "forge_for", lambda repo, http: fake)
    from hillab.integrations.pulls import scan_approvals

    scan_approvals(d, next(r for r in cfg.repos if r.url == FW))
    assert [b["repo"] for b in d.submitted] == [FW]
    d.submitted.clear()
    scan_approvals(d, next(r for r in cfg.repos if r.url == OTHER))  # nobody wrote on PR 9
    assert d.submitted == []


def suspend(home, sub: str, login: str) -> None:
    from hillab.service.auth.access import AccessFile, Suspension

    with AccessFile.at(home).change(config_admins=True) as data:
        data.suspended.append(
            Suspension(person_id=f"github:id/{sub}", label=f"github:{login}", by="x", by_id="x")
        )


@pytest.mark.plugin("auth")
@pytest.mark.plugin("forge")
@pytest.mark.parametrize("others", [False, True])
def test_a_suspended_persons_pr_comment_approves_nothing(daemon, monkeypatch, others):
    """They may still have write access on the forge. A maintainer's comment after it counts."""
    from types import SimpleNamespace

    import hillab.integrations.forge as forge_mod
    from hillab.integrations.forge import Comment
    from hillab.integrations.pulls import scan_approvals

    cfg = config()
    d = daemon(cfg)
    waiting(d)
    suspend(d.home, "5", "gone")
    said = [Comment(1, "renamed-since", 5, f"/hillab approve {SHA[:8]}")]
    if others:
        said.append(Comment(2, "maint", 6, f"/hillab approve {SHA[:8]}"))
    fake = SimpleNamespace(
        comments=lambda pr: said,
        can_write=lambda login, uid: True,
        pull=lambda number: SimpleNamespace(open=True),
    )
    monkeypatch.setattr(forge_mod, "forge_for", lambda repo, http: fake)
    scan_approvals(d, next(r for r in cfg.repos if r.url == FW))
    assert [b["approval"]["by"] for b in d.submitted] == (["maint"] if others else [])


@pytest.mark.plugin("auth")
def test_an_approval_by_a_suspended_commenter_is_refused_and_recorded(daemon):
    from hillab.sched.approvals import ApprovalForbidden

    d = daemon(config())
    waiting(d)
    suspend(d.home, "5", "gone")
    for by, ident in (("renamed-since", 5), ("Gone", None)):
        with audit.capture() as events, pytest.raises(ApprovalForbidden, match="suspended"):
            d.approve(SHA, by=by, via="PR comment 3", author_id=ident)
        assert [(e["kind"], e["outcome"]) for e in events] == [("run.approved", "refused")]
    assert d.submitted == []
    # someone else who has the login now
    d.approve(SHA, by="gone", via="PR comment 4", author_id=9)
    assert len(d.submitted) == 1


@pytest.mark.plugin("auth")
def test_no_pr_comment_approves_while_the_access_file_cant_be_read(daemon):
    from hillab.sched.approvals import ApprovalForbidden

    d = daemon(config())
    waiting(d)
    path = d.home.root / "auth" / "access.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text("{")
    with pytest.raises(ApprovalForbidden, match="can't read who is suspended"):
        d.approve(SHA, by="maint", via="PR comment 3", author_id=6)
    d.approve(SHA, by="me")  # the Unix socket still may


@pytest.mark.plugin("auth")
def test_a_check_that_fails_refuses_the_pr_comment(daemon, monkeypatch):
    from hillab import plugins
    from hillab.sched.approvals import ApprovalForbidden

    def broken(*a):
        raise RuntimeError("no")

    monkeypatch.setattr(plugins.get("auth"), "comment_refusal", broken)
    d = daemon(config())
    waiting(d)
    with pytest.raises(ApprovalForbidden, match="couldn't check"):
        d.approve(SHA, by="maint", via="PR comment 3", author_id=6)
    assert d.submitted == []


def test_approving_a_commit_waiting_in_two_repos_needs_the_repo(daemon):
    from hillab.sched.approvals import ApprovalError

    d = daemon(config())
    waiting_in_both(d)
    with pytest.raises(ApprovalError, match="several repos"):
        d.approve(SHA, by="me")
    assert d.submitted == []
    out = d.approve(SHA, by="me", repo=OTHER + ".git")  # the URL's spelling doesn't matter
    assert [b["repo"] for b in d.submitted] == [OTHER] and out["approved_runs"] == ["r_9"]
    with pytest.raises(ApprovalError, match="no run is waiting"):
        d.approve(SHA, by="me", repo="https://github.com/acme/elsewhere")


def test_a_pr_comment_approval_is_by_the_authors_immutable_id(daemon, monkeypatch):
    """Roles review #6: the audit actor and by_id come from the comment's author_id."""
    import hillab.principal as principal_mod
    from hillab.principal import Actor

    seen: list[Any] = []

    def forge_actor(provider: str, login: str, author_id: Any = None) -> Actor:
        seen.append(author_id)
        return Actor(kind="forge", id=f"forge:{provider}:id/{author_id}", name=login)

    monkeypatch.setattr(principal_mod, "forge_actor", forge_actor)
    d = daemon(config())
    waiting(d)
    d.approve(SHA, by="maint", via="PR comment 3", author_id=5)
    assert seen == [5] and d.submitted[0]["approval"]["by_id"] == "forge:github:id/5"


# ------------------------------------------------------------------ refused overrides
def test_an_override_refused_for_the_codes_failure_is_audited(daemon):
    """Audit review #3: OverrideRefused (a code diagnosis) is recorded as refused."""
    from hillab.records.override import OverrideRefused

    d = daemon(config())
    tree = ResultsTree(d.home.results)
    run = failed_run(tree)
    tree.write_record(
        TestRecord(
            test_id="fw/smoke",
            job_id="j_1",
            run_id=run.run_id,
            status="failed",
            station_id="fw-bench/nrf-a",
            started_at="2026-12-01T00:00:01Z",
            diagnoses=[DiagnosisRecord(code="assert_failed", kind="code")],
        )
    )
    with audit.capture() as events, pytest.raises(OverrideRefused):
        d.override("r_2", by="me", reason="the lab")
    [ev] = events
    assert (ev["kind"], ev["outcome"]) == ("run.overridden", "refused")
    assert "assert_failed" in ev["details"]["reason"] and ev["project"] == "fw"
    with audit.capture() as events, pytest.raises(OverrideRefused):
        d.override("r_2", by="me", reason="  ")
    assert [(e["kind"], e["outcome"]) for e in events] == [("run.overridden", "refused")]


def test_the_approve_command_passes_the_repo(home, monkeypatch):
    from typer.testing import CliRunner

    import hillab.sched.client as client_mod
    from hillab.cli import app as cli_app

    posted: list[Any] = []
    monkeypatch.setattr(client_mod.DaemonClient, "alive", lambda self: True)
    monkeypatch.setattr(
        client_mod.DaemonClient,
        "post",
        lambda self, path, body: posted.append((path, body)) or {"commit": SHA, "run_id": "r"},
    )
    r = CliRunner().invoke(cli_app, ["approve", SHA[:8], "--repo", OTHER, "--home", str(home.root)])
    assert r.exit_code == 0, r.output
    assert posted[0][0] == "/approvals" and posted[0][1]["repo"] == OTHER
    CliRunner().invoke(cli_app, ["approve", SHA[:8], "--home", str(home.root)])
    assert "repo" not in posted[1][1]
