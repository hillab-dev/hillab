"""The CI job a run links back to: where its URL comes from, what's accepted, and where it's
shown (the report, the PR comment, chat)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from hillab.records.models import JobSummary, Provenance, RunRecord
from hillab.util.ci import check_ci_url, ci_job_url, ci_label

GITHUB = {
    "GITHUB_ACTIONS": "true",
    "GITHUB_SERVER_URL": "https://github.com",
    "GITHUB_REPOSITORY": "acme/fw",
    "GITHUB_RUN_ID": "1234",
    "GITHUB_RUN_ATTEMPT": "1",
}
GITLAB = {"GITLAB_CI": "true", "CI_JOB_URL": "https://gitlab.com/acme/fw/-/jobs/987"}


def test_github_actions():
    assert ci_job_url(GITHUB) == "https://github.com/acme/fw/actions/runs/1234"
    # a re-run links to its own attempt
    assert ci_job_url({**GITHUB, "GITHUB_RUN_ATTEMPT": "3"}) == (
        "https://github.com/acme/fw/actions/runs/1234/attempts/3"
    )
    # GitHub Enterprise Server; none given is github.com
    ghe = {**GITHUB, "GITHUB_SERVER_URL": "https://ghe.acme.test/"}
    assert ci_job_url(ghe) == "https://ghe.acme.test/acme/fw/actions/runs/1234"
    no_server = {k: v for k, v in GITHUB.items() if k != "GITHUB_SERVER_URL"}
    assert ci_job_url(no_server) == "https://github.com/acme/fw/actions/runs/1234"


def test_gitlab_ci():
    assert ci_job_url(GITLAB) == "https://gitlab.com/acme/fw/-/jobs/987"


def test_hillab_ci_url_wins_and_works_anywhere():
    url = "https://jenkins.acme.test/job/fw/55/"
    assert ci_job_url({"HILLAB_CI_URL": url}) == url
    assert ci_job_url({**GITHUB, "HILLAB_CI_URL": url}) == url
    assert ci_job_url({**GITLAB, "HILLAB_CI_URL": url}) == url


def test_outside_ci():
    assert ci_job_url({}) is None
    assert ci_job_url({"GITHUB_REPOSITORY": "acme/fw"}) is None  # not a workflow run
    assert ci_job_url({"GITLAB_CI": "true"}) is None
    assert ci_job_url({"HILLAB_CI_URL": ""}) is None


def test_a_url_a_page_cant_link_to_is_an_error():
    with pytest.raises(ValueError):
        ci_job_url({"HILLAB_CI_URL": "javascript:alert(1)"})


@pytest.mark.parametrize(
    "bad",
    [
        "javascript:alert(1)",
        "data:text/html,<b>x</b>",
        "ftp://ci.test/job",
        "https://",
        "https:///path",
        "//ci.test/job",
        "https://ci.test/a b",
        'https://ci.test/"onmouseover="x',
        "https://ci.test/'x'",
        "https://ci.test/<script>",
        "https://ci.test/a)b",
        "https://ci.test/a|b",
        "https://ci.test/a`b",
        "https://ci.test/a\\b",
        "https://ci.test/\nx",
        "https://ci.test/" + "a" * 2048,
    ],
)
def test_check_ci_url_refuses(bad):
    with pytest.raises(ValueError):
        check_ci_url(bad)


@pytest.mark.parametrize(
    "good",
    [
        "https://github.com/acme/fw/actions/runs/1/attempts/2",
        "http://jenkins.lan:8080/job/fw/55/console",
        "https://buildkite.com/acme/fw/builds/9#0190-ab",
        "https://ci.test/x?a=1&b=%20",
    ],
)
def test_check_ci_url_accepts(good):
    assert check_ci_url(good) == good


def test_labels():
    assert ci_label("https://github.com/a/b/actions/runs/12") == "GitHub Actions run 12"
    assert ci_label("https://github.com/a/b/actions/runs/12/attempts/3") == (
        "GitHub Actions run 12, attempt 3"
    )
    assert ci_label("https://gitlab.com/a/b/-/jobs/9") == "GitLab job 9"
    assert ci_label("https://jenkins.lan:8080/job/fw/55/") == "jenkins.lan"


def run_record(**kw) -> RunRecord:
    return RunRecord(
        run_id="run_1",
        project="fw",
        repo="https://github.com/acme/fw",
        commit="3f2a" * 10,
        ref="refs/heads/main",
        event="submit",
        trigger="submit",
        outcome="failed",
        jobs=[
            JobSummary(
                job_id="job_1",
                key="unit:host",
                kind="test",
                test_id="unit",
                variant="host",
                status="failed",
            )
        ],
        **kw,
    )


def test_the_run_record_keeps_it_and_checks_it():
    url = "https://github.com/acme/fw/actions/runs/1234"
    run = run_record(ci_url=url)
    assert RunRecord.model_validate_json(run.model_dump_json()).ci_url == url
    assert run_record().ci_url is None  # runs from before have none
    with pytest.raises(ValidationError):
        run_record(ci_url="javascript:alert(1)")


def test_pr_comment_and_chat_link_the_ci_job():
    from hillab.integrations.publish import chat_message, comment

    url = "https://github.com/acme/fw/actions/runs/1234"
    run = run_record(ci_url=url)
    assert f"[GitHub Actions run 1234]({url})" in comment(run)
    for event in ("run_failed", "run_incomplete", "run_error"):
        assert f"CI job: [GitHub Actions run 1234]({url})" in chat_message(run, event, None)
    assert "CI job" not in chat_message(run, "run_passed", None)  # nothing to look at there
    plain = run_record()
    assert "CI job" not in comment(plain) and "](" not in comment(plain)
    assert "CI job" not in chat_message(plain, "run_failed", None)


def test_the_report_shows_the_link_and_what_the_run_was_built_with(home, tmp_path):
    """The run page: the CI link, and a folded card of the provenance with every value
    escaped (a branch name or tool version is data, never markup)."""
    from hillab.home import Config
    from hillab.records.index import Index
    from hillab.records.models import EnvironmentRecord
    from hillab.records.writer import ResultsTree
    from hillab.report.generate import generate

    home.ensure()
    tree = ResultsTree(home.results)
    url = "https://ci.test/job/fw/55/?a=1&b=2"
    run = run_record(ci_url=url)
    run.jobs[0].station_id = "bench/nrf52-1"
    tree.write_run(run)
    tree.write_provenance(
        run.run_id,
        Provenance(
            commit="3f2a" * 10,
            ref="refs/heads/<script>alert(1)</script>",
            dirty=True,
            toolchain="zephyr-sdk-0.16.8",
            tools={"west": "1.2.0", "cmake": '3.28 "<b>"'},
            builder="ci-runner (Linux x86_64)",
            python="3.12.8",
            west_lock="manifest:\n  projects: []\n",
            environments={
                "abc": EnvironmentRecord(
                    kind="zephyr", key="abcdef0123456789", source="adopted", wanted="v3.7.0"
                )
            },
        ),
    )
    out = generate(home, Index(home.index_location), Config(), tmp_path / "site").parent
    page = (out / "runs" / "run_1.html").read_text()
    assert (
        f'<a href="{url.replace("&", "&amp;")}" rel="noopener noreferrer" aria-label="ci.test">ci.test</a></b><span class="muted">CI job</span>'
        in page
    )
    assert "<script>alert(1)" not in page and "refs/heads/&lt;script&gt;" in page
    assert "&#34;&lt;b&gt;&#34;" in page or "&quot;&lt;b&gt;&quot;" in page
    assert '<details class="built">' in page and '<details class="built" open' not in page
    assert "uncommitted changes" in page and "zephyr-sdk-0.16.8" in page
    assert "zephyr environment" in page and "abcdef012345" in page and "v3.7.0" in page
    assert '<a class="mono" href="../stations/' in page and "bench/nrf52-1" in page
    assert "Frozen, 2 lines" in page
    # the card is folded under the counts: the gates come after it, the jobs further down
    assert page.index('class="built"') < page.index("<h2>Gates</h2>") < page.index("<h2>Jobs")
    for name in ("runs.html", "index.html"):  # the runs list, and the overview's latest runs
        listed = (out / name).read_text()
        assert ">CI job</a>" in listed and 'title="ci.test"' in listed


def test_a_run_with_no_provenance_or_ci_job_shows_neither(home, tmp_path):
    from hillab.home import Config
    from hillab.records.index import Index
    from hillab.records.writer import ResultsTree
    from hillab.report.generate import generate

    home.ensure()
    ResultsTree(home.results).write_run(run_record())
    out = generate(home, Index(home.index_location), Config(), tmp_path / "site").parent
    page = (out / "runs" / "run_1.html").read_text()
    assert 'class="built"' not in page and "CI job" not in page
