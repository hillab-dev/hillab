"""The plug-in loader (decision 0020): entry points, HILLAB_PLUGINS, configured or not."""

from __future__ import annotations

from typing import Any

import pytest

from hillab import plugins
from hillab.audit import NullSink
from hillab.home import Config


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    plugins.reset()
    yield
    plugins.reset()


def test_every_registered_plugin_loads(monkeypatch):
    """Each entry point in the group loads (a plug-in that fails to load is skipped with a
    log line, so nothing else would notice), and HIL Lab's own are all there."""
    from importlib.metadata import entry_points

    monkeypatch.delenv("HILLAB_PLUGINS", raising=False)
    names = [p.name for p in plugins.installed()]
    assert names == sorted(ep.name for ep in entry_points(group=plugins.GROUP))
    own = {"audit", "auth", "fairshare", "gitnotes", "mcp", "mirror", "ops", "publish", "secrets"}
    own |= {"forge", "workers"}
    assert own <= set(names)


def test_none_loads_no_plugin(monkeypatch):
    monkeypatch.setenv("HILLAB_PLUGINS", "none")
    assert plugins.installed() == []
    assert plugins.metadata() == []
    assert isinstance(plugins.audit_sink(object(), Config()), NullSink)


def test_a_list_limits_which_load(monkeypatch):
    monkeypatch.setenv("HILLAB_PLUGINS", "audit")
    assert [p.name for p in plugins.installed()] == ["audit"]
    monkeypatch.setenv("HILLAB_PLUGINS", "nonesuch")
    plugins.reset()
    assert plugins.installed() == []


def test_installed_is_not_active(monkeypatch):
    monkeypatch.delenv("HILLAB_PLUGINS", raising=False)
    off = Config.model_validate({"audit": {"enabled": False}})
    assert "audit" not in [p.name for p in plugins.active(off)]
    assert "audit" in [p.name for p in plugins.active(Config())]
    assert isinstance(plugins.audit_sink(object(), off), NullSink)


def test_a_broken_plugin_does_not_stop_core(monkeypatch):
    class Broken:
        name = "broken"

        def configured(self, config):
            raise RuntimeError("boom")

        def status(self, daemon):
            raise AssertionError("not called: configured() failed")

    monkeypatch.setattr(plugins, "_installed", [Broken()])
    assert plugins.active(Config()) == []


def test_hooks_are_found_by_name():
    class P:
        name = "p"

        def configured(self, config):
            return True

        def status(self, daemon):
            return {"p": 1}

    class Q:
        name = "q"

        def configured(self, config):
            return True

    class D:
        config = Config()

    plugins._installed = [P(), Q()]
    assert plugins.status(D()) == {"p": 1}


def test_without_the_secrets_plug_in_a_job_naming_a_secret_is_refused(monkeypatch):
    """Core's broker (decision 0020): no secrets, so a job that names one is refused with
    secrets_not_configured and never given a value; a job that names none is untouched."""
    from types import SimpleNamespace

    from hillab.secrets import NOT_CONFIGURED, NoSecrets, SecretRefused

    monkeypatch.setenv("HILLAB_PLUGINS", "none")
    plugins.reset()
    broker = plugins.secrets_broker(Config(), None)
    assert isinstance(broker, NoSecrets)

    def test(test_id: str, secrets: list[str]) -> Any:
        return SimpleNamespace(test_id=test_id, secrets=secrets)

    tests = {"t/a": test("t/a", ["API_KEY"]), "t/b": test("t/b", [])}
    plan = SimpleNamespace(test_by_id=tests.get, build_by_id=lambda _: None)
    jobs = {
        k: SimpleNamespace(job_id=k, job=SimpleNamespace(kind="test", test_id=k, build_id=None))
        for k in tests
    }
    prepared = SimpleNamespace(plan=plan, jobs=jobs)
    refused = broker.check_run(prepared)
    assert list(refused) == ["t/a"] and refused["t/a"].startswith(NOT_CONFIGURED + ": API_KEY")
    with pytest.raises(SecretRefused) as e:
        broker.deliveries(prepared, jobs["t/a"], 1, None)
    assert e.value.code == NOT_CONFIGURED
    assert broker.deliveries(prepared, jobs["t/b"], 1, None) == []
    assert broker.empty() is broker and broker.source() is None


def test_without_the_secrets_plug_in_a_dead_daemons_marked_attempt_is_removed(tmp_path):
    """No source to read values from (no secrets plug-in): an attempt a stopped daemon left
    with secrets and no redaction can't be redacted, so its files go (decision 0016, 5.3)."""
    from hillab.home import Home
    from hillab.secrets import leftovers

    home = Home(tmp_path / "home")
    job = home.results / "runs" / "r_1" / "jobs" / "j_1"
    attempt = job / "attempts" / "1"
    attempt.mkdir(parents=True)
    (attempt / "console.log").write_text("the value was here\n")
    leftovers.mark(attempt, "fw", ["API_KEY"])
    assert leftovers.recover(home, None) == [str(attempt)]
    assert not attempt.exists() and not leftovers.marker(attempt).exists()


def test_without_a_publisher_a_run_is_published_nowhere(monkeypatch):
    monkeypatch.setenv("HILLAB_PLUGINS", "none")
    pub = plugins.publisher(object(), Config())
    assert isinstance(pub, plugins.NullPublisher)
    assert not pub.wants(object()) and pub.errors == []


def test_after_run_reports_each_failing_plug_in_and_runs_the_rest():
    """after_run's plug-ins never change a run's outcome: a failure is an error message, and
    the next plug-in still runs."""
    ran: list[str] = []

    class Fails:
        name = "fails"

        def configured(self, config):
            return True

        def after_run(self, config, root, run):
            raise OSError("no such repo")

    class Works:
        name = "works"

        def configured(self, config):
            return True

        def after_run(self, config, root, run):
            ran.append(run)

    plugins._installed = [Fails(), Works()]
    assert plugins.after_run(Config(), None, "r_1") == ["fails: no such repo"]
    assert ran == ["r_1"]


def test_the_import_contract_covers_every_core_module():
    """Decision 0020's import-linter contract names each core package and module: a new one
    left out could import a plug-in unchecked."""
    import tomllib
    from pathlib import Path

    import hillab

    root = Path(hillab.__file__).parent
    top = {
        p.stem
        for p in root.iterdir()
        if (p.suffix == ".py" or (p.is_dir() and (p / "__init__.py").exists()))
        and p.stem not in ("__init__", "service", "integrations")
    }
    pyproject = tomllib.loads((root.parents[1] / "pyproject.toml").read_text())
    [contract] = pyproject["tool"]["importlinter"]["contracts"]
    assert {m.removeprefix("hillab.") for m in contract["source_modules"]} == top
    assert "ignore_imports" not in contract


class _Pub:
    """A publisher that records what it was given, wants runs named in ``wanted``, and raises
    from ``fails``."""

    def __init__(self, calls: list[str], tag: str, wanted=("r_1",), fails=()):
        self.calls, self.tag, self.wanted, self.fails = calls, tag, wanted, fails
        self.errors: list[str] = []

    def wants(self, run):
        return run in self.wanted

    def _call(self, what, *a):
        if what in self.fails:
            raise RuntimeError(f"{self.tag} {what} broke")
        self.calls.append(f"{self.tag}.{what}")

    def started(self, run, gate_ids):
        self._call("started")

    def finished(self, run, previous_outcome=None):
        self._call("finished")
        self.errors.append(f"{self.tag}: kept its own")

    def quarantined(self, station, detail):
        self._call("quarantined")


def _publishing(name: str, make) -> Any:
    class P:
        def configured(self, config):
            return True

        def publisher(self, home, config, http):
            return make()

    p = P()
    p.name = name  # type: ignore[attr-defined]
    return p


def test_every_active_publisher_gets_the_run():
    """Two publishers (a forge and a dashboard, say) both publish; one that raises doesn't stop
    the other, and what it raised is one of the errors."""
    calls: list[str] = []
    plugins._installed = [
        _publishing("a", lambda: _Pub(calls, "a", fails=("finished", "quarantined"))),
        _publishing("b", lambda: _Pub(calls, "b")),
    ]
    pub = plugins.publisher(object(), Config())
    assert isinstance(pub, plugins.FanOutPublisher)
    assert pub.wants("r_1")
    pub.started("r_1", ["all-jobs"])
    pub.finished("r_1")
    pub.quarantined("st-1", "power_failed")
    assert calls == ["a.started", "b.started", "b.finished", "b.quarantined"]
    assert pub.errors == [
        "b: kept its own",
        "a: a finished broke",
        "a: a quarantined broke",
    ]


def test_station_states_reach_publishers_old_and_new():
    """A publisher with ``station`` hears every announced state; one written before it hears
    only quarantines, through ``quarantined``."""
    calls: list[str] = []

    class New(_Pub):
        def station(self, station, state, detail):
            self._call(f"station:{state}")

    plugins._installed = [
        _publishing("old", lambda: _Pub(calls, "old")),
        _publishing("new", lambda: New(calls, "new")),
    ]
    pub = plugins.publisher(object(), Config())
    pub.station("st-1", "suspect", "")
    pub.station("st-1", "quarantined", "power_failed")
    pub.quarantined("st-1", "power_failed")
    assert calls == [
        "new.station:suspect",
        "old.quarantined",
        "new.station:quarantined",
        "old.quarantined",
        "new.station:quarantined",
    ]


def test_a_run_goes_only_to_the_publishers_that_want_it():
    calls: list[str] = []
    plugins._installed = [
        _publishing("a", lambda: _Pub(calls, "a", wanted=("r_1",))),
        _publishing("b", lambda: _Pub(calls, "b", wanted=("r_2",))),
    ]
    pub = plugins.publisher(object(), Config())
    assert pub.wants("r_2") and not pub.wants("r_3")
    pub.started("r_2", [])
    pub.finished("r_2")
    pub.finished("r_3")
    assert calls == ["b.started", "b.finished"]


def test_a_publisher_that_cannot_be_made_is_left_out():
    calls: list[str] = []

    def broken():
        raise RuntimeError("no token")

    plugins._installed = [_publishing("a", broken), _publishing("b", lambda: _Pub(calls, "b"))]
    pub = plugins.publisher(object(), Config())
    pub.finished("r_1")
    assert calls == ["b.finished"]
    plugins._installed = [_publishing("a", broken)]
    assert isinstance(plugins.publisher(object(), Config()), plugins.NullPublisher)
