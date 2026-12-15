"""The plug-in loader (decision 0020): entry points, JIGWORKS_PLUGINS, configured or not."""

from __future__ import annotations

from typing import Any

import pytest

from jigworks import plugins
from jigworks.audit import NullSink
from jigworks.home import Config


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    plugins.reset()
    yield
    plugins.reset()


def test_every_registered_plugin_loads(monkeypatch):
    """Each entry point in the group loads (a plug-in that fails to load is skipped with a
    log line, so nothing else would notice), and Jigworks's own are all there."""
    from importlib.metadata import entry_points

    monkeypatch.delenv("JIGWORKS_PLUGINS", raising=False)
    names = [p.name for p in plugins.installed()]
    assert names == sorted(ep.name for ep in entry_points(group=plugins.GROUP))
    own = {"audit", "auth", "fairshare", "gitnotes", "mcp", "mirror", "ops", "publish", "secrets"}
    own |= {"forge", "workers"}
    assert own <= set(names)


def test_none_loads_no_plugin(monkeypatch):
    monkeypatch.setenv("JIGWORKS_PLUGINS", "none")
    assert plugins.installed() == []
    assert plugins.metadata() == []
    assert isinstance(plugins.audit_sink(object(), Config()), NullSink)


def test_a_list_limits_which_load(monkeypatch):
    monkeypatch.setenv("JIGWORKS_PLUGINS", "audit")
    assert [p.name for p in plugins.installed()] == ["audit"]
    monkeypatch.setenv("JIGWORKS_PLUGINS", "nonesuch")
    plugins.reset()
    assert plugins.installed() == []


def test_installed_is_not_active(monkeypatch):
    monkeypatch.delenv("JIGWORKS_PLUGINS", raising=False)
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

    from jigworks.secrets import NOT_CONFIGURED, NoSecrets, SecretRefused

    monkeypatch.setenv("JIGWORKS_PLUGINS", "none")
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
    from jigworks.home import Home
    from jigworks.secrets import leftovers

    home = Home(tmp_path / "home")
    job = home.results / "runs" / "r_1" / "jobs" / "j_1"
    attempt = job / "attempts" / "1"
    attempt.mkdir(parents=True)
    (attempt / "console.log").write_text("the value was here\n")
    leftovers.mark(attempt, "fw", ["API_KEY"])
    assert leftovers.recover(home, None) == [str(attempt)]
    assert not attempt.exists() and not leftovers.marker(attempt).exists()


def test_without_a_publisher_a_run_is_published_nowhere(monkeypatch):
    monkeypatch.setenv("JIGWORKS_PLUGINS", "none")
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

    import jigworks

    root = Path(jigworks.__file__).parent
    top = {
        p.stem
        for p in root.iterdir()
        if (p.suffix == ".py" or (p.is_dir() and (p / "__init__.py").exists()))
        and p.stem not in ("__init__", "service", "integrations")
    }
    pyproject = tomllib.loads((root.parents[1] / "pyproject.toml").read_text())
    [contract] = pyproject["tool"]["importlinter"]["contracts"]
    assert {m.removeprefix("jigworks.") for m in contract["source_modules"]} == top
    assert "ignore_imports" not in contract
