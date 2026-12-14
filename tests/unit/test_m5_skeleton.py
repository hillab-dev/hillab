"""M5's shared pieces (decision 0017): config, the home, what must be kept, station notes,
``daemon --listen``."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from jigworks.cli import app
from jigworks.home import Config, Home
from jigworks.records.index import Index
from jigworks.records.writer import ResultsTree
from jigworks.sched.stations import StationBook
from jigworks.store import durable, store_id

REPOS = [
    {"url": "https://example.com/acme/fw.git"},
    {"url": "https://example.com/acme/web.git", "name": "web"},
]


# ------------------------------------------------------------------ config
def test_defaults_keep_todays_behaviour():
    c = Config()
    assert c.scheduling.fair_share and c.scheduling.half_life == "1h"
    assert c.store.pool_size == 10 and c.store.max_overflow == 20 and c.store.mirror is None
    assert Config.model_validate({"repos": REPOS}).repos[0].share == 1.0


def test_own_projects_must_be_configured_and_allowed():
    ok = Config.model_validate(
        {
            "repos": REPOS,
            "labs": [
                {"id": "a", "own_projects": ["fw"]},
                {"id": "b", "projects": ["fw", "web"], "own_projects": ["web", "fw"]},
            ],
        }
    )
    assert ok.labs[1].own_projects == ["web", "fw"]
    with pytest.raises(ValueError, match=r"labs\[0\]: own_projects: 'nope' is no configured"):
        Config.model_validate({"repos": REPOS, "labs": [{"id": "a", "own_projects": ["nope"]}]})
    with pytest.raises(ValueError, match=r"labs\[0\]: own_projects: lab 'a' doesn't allow"):
        Config.model_validate(
            {"repos": REPOS, "labs": [{"id": "a", "projects": ["fw"], "own_projects": ["web"]}]}
        )


@pytest.mark.parametrize(
    ("raw", "match"),
    [
        ({"repos": [{"url": "https://x/y.git", "share": 0}]}, "greater than 0"),
        ({"scheduling": {"half_life": 0}}, "half_life: must be more than 0"),
        ({"scheduling": {"half_life": "soon"}}, "half_life: invalid duration"),
        (
            {
                "store": {
                    "mirror": {"url": "https://b", "access_key": "env:A", "secret_key": "env:B"}
                }
            },
            "url",
        ),
        (
            {"store": {"mirror": {"url": "s3://b", "access_key": "AKIA", "secret_key": "env:B"}}},
            "literal",
        ),
        ({"store": {"bogus": 1}}, "bogus"),
    ],
)
def test_bad_scheduling_and_store_config_is_refused(raw: dict[str, Any], match: str):
    with pytest.raises(ValueError, match=match):
        Config.model_validate(raw)


def test_a_mirror_with_references_is_accepted():
    c = Config.model_validate(
        {
            "store": {
                "mirror": {
                    "url": "s3://bucket/jigworks",
                    "endpoint": "https://minio.lan:9000",
                    "access_key": "env:S3_KEY",
                    "secret_key": "file:/etc/jigworks/s3-secret",
                }
            }
        }
    )
    assert c.store.mirror is not None and c.store.mirror.region == "us-east-1"


# ------------------------------------------------------------------ the home
def test_index_url_from_a_file(tmp_path, monkeypatch):
    h = Home.resolve(tmp_path / "home")
    monkeypatch.delenv("JIGWORKS_INDEX_URL", raising=False)
    monkeypatch.delenv("JIGWORKS_INDEX_URL_FILE", raising=False)
    assert h.index_location == h.index_db and not h.has_index()
    url_file = tmp_path / "url"
    url_file.write_text("postgresql+psycopg://jw:pw@db/jigworks\n")
    monkeypatch.setenv("JIGWORKS_INDEX_URL_FILE", str(url_file))
    assert h.index_location == "postgresql+psycopg://jw:pw@db/jigworks"
    assert h.has_index()
    monkeypatch.setenv("JIGWORKS_INDEX_URL", "sqlite:///x.db")
    with pytest.raises(ValueError, match="both set"):
        _ = h.index_location
    monkeypatch.delenv("JIGWORKS_INDEX_URL")
    url_file.write_text("")
    with pytest.raises(ValueError, match="is empty"):
        _ = h.index_location


def test_ensure_makes_the_store_id_once(tmp_path):
    h = Home.resolve(tmp_path / "home").ensure()
    first = (h.results / ".store-id").read_text().strip()
    assert len(first) == 26  # a ULID
    assert Home.resolve(tmp_path / "home").ensure().ensure_store_id() == first
    assert store_id(h) == first


def test_the_index_keeps_a_store_id(index_location):
    idx = Index(index_location)
    idx.set_store_id("01ABC")
    idx.set_store_id("01XYZ")
    assert idx.store_id() == "01XYZ"


# ------------------------------------------------------------------ what must be kept
def test_durable_classifies_the_home(tmp_path):
    h = Home.resolve(tmp_path / "home")
    got = {
        d.path.relative_to(h.root).as_posix(): (d.kind, d.sensitive) for d in durable(h, Config())
    }
    assert got == {
        "results/runs": ("records", False),
        "results/stations": ("records", False),
        "results/.store-id": ("records", False),
        "audit": ("log", False),
        "config.yaml": ("state", False),
        "tokens.json": ("state", True),
        "agents": ("state", True),
        "approvals.json": ("state", False),
        "triage.json": ("state", False),
        "auth": ("state", True),
        "secrets": ("state", True),
    }
    for derived in ("index.db", "artifacts", "work", "report", "results"):
        assert derived not in got


def test_durable_keeps_an_inventory_outside_the_home(tmp_path):
    h = Home.resolve(tmp_path / "home")
    outside = tmp_path / "lab"
    extra = durable(h, Config(inventory=str(outside)))[-1]
    assert (extra.path, extra.kind, extra.sensitive) == (outside, "state", False)
    assert len(durable(h, Config(inventory=str(h.root / "auth" / "x")))) == 11  # covered


# ------------------------------------------------------------------ station notes
def test_a_note_logs_an_event_without_a_state_change(tmp_path, fake_lab):
    events: list[tuple[str, str, str | None, str]] = []
    book = StationBook(
        fake_lab,
        tmp_path / "locks",
        ResultsTree(tmp_path / "results"),
        record_event=lambda *a: events.append(a),
    )
    sid = "fake-bench/nrf-a"
    before = book.state(sid)
    book.note(sid, "hold", "held for run r_1's next job", job_id="j_1")
    book.note(sid, "known_good", "ok")
    assert book.state(sid) == before
    assert events == [
        (sid, "hold", "j_1", "held for run r_1's next job"),
        (sid, "known_good", None, "ok"),
    ]
    lines = (tmp_path / "results" / "stations" / "fake-bench__nrf-a" / "history.jsonl").read_text()
    first = json.loads(lines.splitlines()[0])
    assert first["kind"] == "hold" and first["from"] == first["to"] == before
    assert first["job_id"] == "j_1"


def test_want_takes_a_project(tmp_path, fake_lab):
    book = StationBook(fake_lab, tmp_path / "locks")
    book.want("j_1", ["fake-bench/nrf-a"], 50, since=1.0, project="fw")
    assert book.acquire("fake-bench/nrf-a", "j_1")


# ------------------------------------------------------------------ daemon --listen
class _Stop(Exception):
    pass


def test_daemon_listen_overrides_the_config(tmp_path, monkeypatch):
    import jigworks.sched.daemon as daemon_mod

    seen: list[str | None] = []

    class FakeDaemon:
        def __init__(self, home: Home, config: Config, inv: Any, **kw: Any):
            seen.append(config.api.listen)
            raise _Stop

    monkeypatch.setattr(daemon_mod, "Daemon", FakeDaemon)
    home = tmp_path / "home"
    home.mkdir()
    (home / "config.yaml").write_text("api:\n  listen: 127.0.0.1:8470\n")
    runner = CliRunner()
    args = ["daemon", "--home", str(home), "--no-poll"]
    assert isinstance(runner.invoke(app, [*args, "--listen", "0.0.0.0:9000"]).exception, _Stop)
    assert isinstance(runner.invoke(app, args).exception, _Stop)
    assert seen == ["0.0.0.0:9000", "127.0.0.1:8470"]
    bad = runner.invoke(app, [*args, "--listen", "nope"])
    assert bad.exit_code == 2 and "HOST:PORT" in bad.output


def test_stub_commands_say_they_are_not_built(tmp_path: Path):
    runner = CliRunner()
    for args, stream in (
        (["index", "rebuild"], "S"),
        (["store", "status"], "S"),
        (["store", "pull"], "S"),
        (["backup"], "O"),
        (["restore"], "O"),
        (["health"], "O"),
        (["history"], "H"),
        (["timeline"], "H"),
    ):
        r = runner.invoke(app, args)
        assert r.exit_code == 2 and f"stream {stream}" in r.output, (args, r.output)
