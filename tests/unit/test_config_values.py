"""Values in ``config.yaml`` are checked when it loads, not when something first uses them (#200)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from hillab.home import Config, HealthConfig
from hillab.sched.health import HealthKeeper
from hillab.sched.stations import StationInfo

REPO = {"url": "https://a.example/x/fw"}


def _config(path: str, value: object) -> dict[str, object]:
    section, _, key = path.partition(".")
    if section == "repos":
        return {"repos": [{**REPO, key: value}]}
    return {section: {key: value}} if key else {section: value}


@pytest.mark.parametrize(
    "path",
    [
        "repos.poll_interval",
        "health.canary_idle",
        "health.equipment_window",
        "health.board_check",
        "leases.idle",
        "execution.wait",
        "imports.close_after",
    ],
)
def test_a_bad_duration_is_an_error_that_names_the_key(path):
    with pytest.raises(ValidationError, match="invalid duration 'soon'") as e:
        Config.model_validate(_config(path, "soon"))
    assert path.split(".")[1] in e.value.errors()[0]["loc"]


@pytest.mark.parametrize(
    ("path", "value"),
    [
        ("repos.poll_interval", 0),
        ("health.equipment_window", "0s"),
        ("imports.close_after", 0),
        ("health.ewma_alpha", 0),
        ("health.ewma_alpha", 1.1),
        ("health.quarantine_threshold", -0.1),
        ("health.quarantine_threshold", 1.1),
        ("health.quarantine_min_jobs", -1),
        ("health.retry_budget", -1),
        ("health.requalify_cycles", 0),
        ("workers.host", 0),
        ("workers.emulated", 0),
        ("workers.build", -3),
        ("report.history", 0),
        ("build_cache_size", -1),
        ("environments.keep_days", -1),
        ("environments.min_free_gb", -1),
        ("builds.cpus", -1),
        ("builds.memory", "lots"),
        ("sandbox.cpus", -1),
        ("sandbox.memory", "4x"),
        ("sandbox.pids", -1),
        ("sandbox.tmpfs", "big"),
    ],
)
def test_a_value_out_of_range_is_an_error(path, value):
    with pytest.raises(ValidationError):
        Config.model_validate(_config(path, value))


@pytest.mark.parametrize(
    ("path", "value"),
    [
        ("repos.poll_interval", 30),
        ("health.canary_idle", None),
        ("health.canary_idle", 0),  # a canary before every lease
        ("health.board_check", None),
        ("health.retry_budget", 0),
        ("health.ewma_alpha", 1),
        ("health.equipment_min_stations", 0),
        ("leases.idle", None),
        ("execution.wait", "0s"),
        ("imports.close_after", None),
        ("build_cache_size", 0),
        ("environments.min_free_gb", 0),
        ("builds.cpus", 0),  # no limit
        ("builds.memory", "24g"),
        ("sandbox.cpus", None),
        ("sandbox.memory", "1.5GiB"),
        ("sandbox.memory", None),
        ("sandbox.tmpfs", "512m"),
        ("sandbox.tmpfs", "50%"),
    ],
)
def test_values_with_a_meaning_still_load(path, value):
    Config.model_validate(_config(path, value))


def test_a_station_is_never_requalified_without_a_canary():
    class Book:
        on_state_change = None
        equipment = None

        def __init__(self):
            self.events = []
            self.info = {"lab/s1": StationInfo()}

        def set_state(self, sid, event, detail):
            self.events.append(event)

    book = Book()
    config = HealthConfig.model_construct(canary_idle=None, requalify_cycles=0)
    res = HealthKeeper(book, None, None, config).requalify("lab/s1")  # type: ignore[arg-type]
    assert not res.ok
    assert book.events == ["requalify_fail"]
