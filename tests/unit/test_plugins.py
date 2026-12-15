"""The plug-in loader (decision 0020): entry points, JIGWORKS_PLUGINS, configured or not."""

from __future__ import annotations

import pytest

from jigworks import plugins
from jigworks.audit import NullSink
from jigworks.home import Config


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    plugins.reset()
    yield
    plugins.reset()


def test_the_built_in_plugins_are_installed(monkeypatch):
    monkeypatch.delenv("JIGWORKS_PLUGINS", raising=False)
    assert "audit" in [p.name for p in plugins.installed()]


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
