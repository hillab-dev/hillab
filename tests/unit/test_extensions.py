"""The extension contract (decision 0029): API versions for drivers, runners and plug-ins, the
plug-in hooks' Protocols, and ``hillab extensions``."""

from __future__ import annotations

import inspect
import json
import logging
import re
from importlib.metadata import EntryPoint

import pytest
from typer.testing import CliRunner

from hillab import extensions, plugins
from hillab.cli import app
from hillab.runners import registry as runners
from hillab.station.drivers import registry as drivers
from hillab.station.drivers.base import DriverError


class FuturePlugin:
    name = "future"
    api = 2

    def configured(self, config):
        return True


class TypoPlugin:
    name = "typo"

    def configured(self, config):
        return True

    def audit_snk(self, home, config):
        return None

    def _helper(self):
        return None


future_plugin = FuturePlugin()
typo_plugin = TypoPlugin()


class FuturePower:
    slot = "power"
    name = "future"
    api = 2

    def on(self) -> None: ...
    def off(self) -> None: ...
    def cycle(self) -> None: ...


class FutureRunner:
    name = "future"
    api = 2
    needs_station = False
    needs_entry = False

    def run(self, spec, station, record):
        return record


class TodayRunner(FutureRunner):
    name = "today"
    api = 1


@pytest.fixture(autouse=True)
def _fresh():
    plugins.reset()
    drivers.reset()
    runners.clear()
    yield
    plugins.reset()
    drivers.reset()
    runners.clear()


def test_an_extension_without_api_is_at_the_current_version():
    class Old:
        pass

    for group in extensions.GROUPS:
        assert extensions.api_of(group, Old) == extensions.SUPPORTED[group][0] == 1
        assert extensions.api_refusal(group, Old) is None
        assert extensions.api_refusal(group, FuturePlugin) is not None


@pytest.mark.parametrize("version", [2, 0, "1", True, None])
def test_a_version_this_hillab_does_not_support_is_refused(version):
    class Ext:
        api = version

    why = extensions.api_refusal(extensions.PLUGINS, Ext)
    assert why is not None and "supports 1" in why and repr(version) in why


def test_a_plugin_at_an_unsupported_api_does_not_load(monkeypatch):
    eps = [
        EntryPoint("future", f"{__name__}:future_plugin", plugins.GROUP),
        EntryPoint("missing", "no.such.module:plugin", plugins.GROUP),
    ]
    monkeypatch.setattr(plugins, "entry_points", lambda group: eps)
    monkeypatch.delenv("HILLAB_PLUGINS", raising=False)
    assert plugins.installed() == []
    failed = plugins.failed()
    assert set(failed) == {"future", "missing"}
    assert "hillab.plugins API 2" in failed["future"]
    assert failed["missing"].startswith("ModuleNotFoundError")


def test_a_public_method_that_is_not_a_hook_is_warned_about(monkeypatch, caplog):
    eps = [EntryPoint("typo", f"{__name__}:typo_plugin", plugins.GROUP)]
    monkeypatch.setattr(plugins, "entry_points", lambda group: eps)
    monkeypatch.delenv("HILLAB_PLUGINS", raising=False)
    with caplog.at_level(logging.WARNING, logger="hillab.plugins"):
        [p] = plugins.installed()
    assert p is typo_plugin and plugins.failed() == {}
    assert "audit_snk is not a hook" in caplog.text
    assert extensions.unknown_hooks(TypoPlugin()) == ["audit_snk"]


def test_hillabs_own_plugins_have_only_hooks():
    for p in plugins.installed():
        assert extensions.unknown_hooks(p) == [], p.name


def test_hillabs_own_plugins_hooks_match_their_protocols():
    """A hook's parameters are its Protocol's, by name and kind (a renamed or missing
    parameter would fail only when core calls it)."""

    def params(fn) -> list[tuple[str, object]]:
        return [(p.name, p.kind) for p in inspect.signature(fn).parameters.values()]

    for p in plugins.installed():
        for hook, proto in extensions.HOOKS.items():
            fn = getattr(p, hook, None)
            if fn is None:
                continue
            expected = params(getattr(proto, hook))[1:]  # without self
            assert params(fn) == expected, f"{p.name}.{hook}"


def test_every_core_hook_has_a_protocol():
    """Each hook core calls through hillab.plugins is in HOOKS, and nothing else is."""
    src = inspect.getsource(plugins)
    called = set(re.findall(r'(?:implementing\(|getattr\(p, )"(\w+)"', src))
    assert called == set(extensions.HOOKS)


def test_a_driver_at_an_unsupported_api_does_not_load(monkeypatch):
    eps = [EntryPoint("power.future", f"{__name__}:FuturePower", drivers.GROUP)]
    monkeypatch.setattr(drivers, "entry_points", lambda group: eps)
    drivers.reset()
    assert drivers.drivers() == []
    assert "hillab.drivers API 2" in drivers.failed()["power.future"]
    with pytest.raises(DriverError) as e:
        drivers.find("power", "future")
    assert e.value.code == "unknown_driver" and "API 2" in str(e.value)


def test_a_driver_path_at_an_unsupported_api_does_not_load():
    with pytest.raises(DriverError) as e:
        drivers.find("power", f"{__name__}:FuturePower")
    assert e.value.code == "unknown_driver" and "API 2" in str(e.value)


def test_a_runner_at_an_unsupported_api_does_not_load(monkeypatch):
    eps = [
        EntryPoint("future", f"{__name__}:FutureRunner", runners.GROUP),
        EntryPoint("today", f"{__name__}:TodayRunner", runners.GROUP),
        EntryPoint("Bad Name", f"{__name__}:TodayRunner", runners.GROUP),
    ]
    monkeypatch.setattr(runners, "entry_points", lambda group: eps)
    runners.clear()
    assert runners.names() == ["today"]
    failed = runners.failed()
    assert set(failed) == {"future", "Bad Name"}
    assert "hillab.runners API 2" in failed["future"]
    assert [f.source for f in runners.found()] == [f"{__name__}:TodayRunner"]


def _extensions(*args: str) -> dict:
    r = CliRunner().invoke(app, ["extensions", "--json", *args])
    assert r.exit_code == 0, r.output
    out = json.loads(r.stdout)
    assert out["schema"] == "hillab.cli.extensions/1"
    return out["data"]


def test_extensions_lists_drivers_runners_and_plugins(tmp_path):
    data = _extensions("--home", str(tmp_path))
    fake = next(d for d in data["drivers"] if d["name"] == "power.fake")
    assert fake["api"] == 1 and fake["maturity"] in drivers.MATURITY
    assert fake["source"].startswith("hillab ")
    pytest_runner = next(r for r in data["runners"] if r["name"] == "pytest")
    assert pytest_runner["api"] == 1 and pytest_runner["source"].startswith("hillab ")
    assert [p["name"] for p in data["plugins"]] == [p.name for p in plugins.installed()]
    for p in data["plugins"]:
        assert p["active"] in (True, False) and p["unknown_hooks"] == []
    assert data["failed"] == [] and data["config_error"] is None
    kinds = {(k["group"], k["name"]) for k in data["kinds"]}
    assert {("hillab.forges", "github"), ("hillab.reporters", "junit")} <= kinds
    assert {("hillab.mirrors", "s3"), ("hillab.sandboxes", "oci")} <= kinds


def test_extensions_shows_what_did_not_load(tmp_path, monkeypatch):
    monkeypatch.delenv("HILLAB_PLUGINS", raising=False)
    monkeypatch.setattr(
        plugins,
        "entry_points",
        lambda group: [EntryPoint("future", f"{__name__}:future_plugin", plugins.GROUP)],
    )
    monkeypatch.setattr(
        drivers,
        "entry_points",
        lambda group: [EntryPoint("power.future", f"{__name__}:FuturePower", drivers.GROUP)],
    )
    data = _extensions("--home", str(tmp_path))
    assert data["plugins"] == [] and data["drivers"] == []
    assert {(f["kind"], f["name"]) for f in data["failed"]} == {
        ("plugin", "future"),
        ("driver", "power.future"),
    }
    r = CliRunner().invoke(app, ["extensions", "--home", str(tmp_path)])
    assert r.exit_code == 0
    assert "plugin future: did not load" in r.stderr


def test_extensions_with_a_broken_config_still_lists(tmp_path):
    (tmp_path / "config.yaml").write_text("nonsense: [\n")
    data = _extensions("--home", str(tmp_path))
    assert data["config_error"]
    assert all(p["active"] is None for p in data["plugins"])


def test_extensions_names_plugins_hillab_plugins_left_out(tmp_path, monkeypatch):
    monkeypatch.setenv("HILLAB_PLUGINS", "none")
    data = _extensions("--home", str(tmp_path))
    assert data["plugins"] == []
    from importlib.metadata import entry_points

    assert data["plugins_skipped"] == sorted(ep.name for ep in entry_points(group=plugins.GROUP))


def test_lab_drivers_is_unchanged():
    r = CliRunner().invoke(app, ["lab", "drivers", "--json"])
    assert r.exit_code == 0
    out = json.loads(r.stdout)
    assert out["schema"] == "hillab.cli.lab.drivers/1"
    assert set(out["data"]) == {"drivers", "failed"}
    assert set(out["data"]["drivers"][0]) == {"slot", "name", "maturity", "source"}
