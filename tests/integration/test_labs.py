"""Labs as boundaries (decision 0014): a lab's allowed projects, `lab` and lab labels in
`requires`, a multi-node job's stations from one lab."""

from __future__ import annotations

import pytest

from jigworks.home import Config, HealthConfig, LabConfig, RepoConfig
from jigworks.plan.compile import Filters
from jigworks.station.inventory import Inventory
from tests.conftest import FIXTURES
from tests.integration.test_multi_station import _project as pair_project
from tests.integration.test_run import records, run

REPO = "https://example.com/acme/demo.git"
HW = Filters(kinds=["hardware"], tests=["smoke"])
UNSCHEDULABLE = (
    "stations in lab(s) fake-bench, other-bench match, but they don't allow project 'demo'"
)


@pytest.fixture
def two_labs(fake_lab, tmp_path):
    """The fake lab's boards split across two labs, each its own inventory file (an attempt
    reloads its station from the file): nrf-a in fake-bench, nrf-b in other-bench."""
    import io
    import shutil

    from ruamel.yaml import YAML

    yaml = YAML(typ="safe")
    d = tmp_path / "two-labs"
    shutil.copytree(FIXTURES / "fake_lab", d)
    data = yaml.load((d / "stations.yaml").read_text())
    other = {**data, "lab": "other-bench"}
    other["stations"] = [s for s in data["stations"] if s["id"] == "nrf-b"]
    data["stations"] = [s for s in data["stations"] if s["id"] != "nrf-b"]
    for name, doc in (("stations.yaml", data), ("other.yaml", other)):
        out = io.StringIO()
        yaml.dump(doc, out)
        (d / name).write_text(out.getvalue())
    return Inventory.load(d)


def _config(*labs: LabConfig, repos: list[RepoConfig] | None = None) -> Config:
    return Config(health=HealthConfig(canary_idle=None), labs=list(labs), repos=repos or [])


def _hw(record):
    return next(j for j in record.jobs if j.key.startswith("test:smoke:hw"))


def test_a_lab_takes_only_the_projects_it_allows(project, home, two_labs):
    cfg = _config(
        LabConfig(id="fake-bench", projects=["demo"]),
        LabConfig(id="other-bench", projects=["someone-else"]),
    )
    for _ in range(2):  # never other-bench's board, though it's free
        record, _, _ = run(project, home, two_labs, cfg, repo=REPO, filters=HW)
        assert _hw(record).status == "passed", _hw(record)
        (rec,) = [r for r in records(home, record.run_id) if r.job_id == _hw(record).job_id]
        assert rec.station_id == "fake-bench/nrf-a"

    # no lab allows it: unschedulable, saying why
    cfg = _config(LabConfig(id="fake-bench", projects=[]), LabConfig(id="other-bench", projects=[]))
    record, _, _ = run(project, home, two_labs, cfg, repo=REPO, filters=HW)
    hw = _hw(record)
    assert (hw.status, hw.reason) == ("broken", "unschedulable"), hw
    (rec,) = [r for r in records(home, record.run_id) if r.job_id == hw.job_id]
    assert [d.message for d in rec.diagnoses] == [UNSCHEDULABLE]

    # a run of a local directory is the daemon's own user's: every lab
    record, _, _ = run(project, home, two_labs, cfg, filters=HW)
    assert _hw(record).status == "passed"


def test_the_project_is_the_configured_repos_name_not_the_plans(project, home, two_labs):
    cfg = _config(
        LabConfig(id="fake-bench", projects=["widgets"]),
        LabConfig(id="other-bench", projects=["widgets"]),
        repos=[RepoConfig(url=REPO, name="widgets")],
    )
    record, _, _ = run(project, home, two_labs, cfg, repo=REPO, filters=HW)
    assert _hw(record).status == "passed"
    cfg.repos = []  # the URL's last part, "demo", now: not allowed
    record, _, _ = run(project, home, two_labs, cfg, repo=REPO, filters=HW)
    assert _hw(record).reason == "unschedulable"


@pytest.mark.parametrize(
    "requires", ["{ board: nrf52840dk, lab: other-bench }", "{ board: nrf52840dk, region: eu }"]
)
def test_requires_names_a_lab_or_a_lab_label(project, home, two_labs, requires):
    plan = project / "jigworks.yaml"
    plan.write_text(
        plan.read_text().replace("requires: { board: nrf52840dk }", f"requires: {requires}")
    )
    cfg = _config(LabConfig(id="other-bench", labels={"region": "eu"}))
    for _ in range(2):
        record, _, _ = run(project, home, two_labs, cfg, filters=HW)
        hw = _hw(record)
        assert hw.status == "passed", hw
        (rec,) = [r for r in records(home, record.run_id) if r.job_id == hw.job_id]
        assert rec.station_id == "other-bench/nrf-b"


def test_a_multi_node_job_needs_its_stations_in_one_lab(project, home, two_labs, fake_lab):
    pair_project(project, "{ board: nrf52840dk }")
    record, _, _ = run(project, home, two_labs, _config(), filters=Filters(tests=["pair"]))
    (pair,) = [j for j in record.jobs if j.key.startswith("test:pair")]
    assert (pair.status, pair.reason) == ("broken", "unschedulable")
    # both boards in one lab: it runs
    record, _, _ = run(project, home, fake_lab, _config(), filters=Filters(tests=["pair"]))
    (pair,) = [j for j in record.jobs if j.key.startswith("test:pair")]
    assert pair.status == "passed", pair
