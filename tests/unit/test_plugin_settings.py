"""A plug-in's own settings under ``plugins:`` in config.yaml (decision 0036)."""

from __future__ import annotations

import json
import re

import pytest
from pydantic import BaseModel, ConfigDict, ValidationError
from typer.testing import CliRunner

from hillab import plugins
from hillab.cli import app
from hillab.home import Config, Home


class Pager:
    """A plug-in from another package, with settings."""

    name = "pager"

    class Settings(BaseModel):
        model_config = ConfigDict(extra="forbid")
        url: str
        token: str | None = None
        retries: int = 3

    def configured(self, config: Config) -> bool:
        return "pager" in config.plugins

    def after_run(self, config, root, run) -> None:
        pass


class Plain:
    """A plug-in without settings: an empty entry turns it on."""

    name = "plain"

    def configured(self, config: Config) -> bool:
        return "plain" in config.plugins


@pytest.fixture(autouse=True)
def _installed(monkeypatch):
    plugins.reset()
    monkeypatch.delenv("HILLAB_PLUGINS", raising=False)
    monkeypatch.setattr(plugins, "_installed", [Pager(), Plain()])
    yield
    plugins.reset()


def test_a_plugin_gets_its_checked_settings_and_is_active_from_its_entry(tmp_path):
    (tmp_path / "config.yaml").write_text(
        "plugins:\n  pager: { url: https://pager.lan, token: env:PAGER_TOKEN }\n  plain:\n"
    )
    config = Home(tmp_path).config()
    settings = config.plugin_settings("pager")
    assert isinstance(settings, Pager.Settings)
    assert (settings.url, settings.token, settings.retries) == (
        "https://pager.lan",
        "env:PAGER_TOKEN",
        3,
    )
    assert config.plugins["plain"] == {} and config.plugin_settings("plain") is None
    assert [p.name for p in plugins.active(config)] == ["pager", "plain"]


def test_without_an_entry_a_plugin_is_off_and_has_no_settings():
    config = Config()
    assert config.plugins == {} and config.plugin_settings("pager") is None
    assert plugins.active(config) == []


def test_settings_survive_a_copy():
    config = Config.model_validate({"plugins": {"pager": {"url": "u"}}})
    assert config.model_copy().plugin_settings("pager").url == "u"


@pytest.mark.parametrize(
    ("entry", "error"),
    [
        ({"url": "u", "retries": "many"}, "plugins.pager.retries: Input should be a valid integer"),
        ({"url": "u", "retry": 2}, "plugins.pager.retry: not a setting (settings: retries, "),
        ({}, "plugins.pager.url: Field required"),
    ],
)
def test_a_bad_entry_is_a_config_error_at_its_setting(entry, error):
    with pytest.raises(ValidationError, match=re.escape(error)):
        Config.model_validate({"plugins": {"pager": entry}})


def test_an_entry_for_a_plugin_that_is_not_installed_lists_the_installed_ones():
    with pytest.raises(
        ValidationError,
        match=r"plugins\.pagr: no plug-in of that name is installed \(installed: pager, plain\)",
    ):
        Config.model_validate({"plugins": {"pagr": {}}})


def test_settings_for_a_plugin_without_settings_are_an_error():
    with pytest.raises(ValidationError, match=r"plugins\.plain: takes no settings"):
        Config.model_validate({"plugins": {"plain": {"loud": True}}})


def test_an_entry_hillab_plugins_leaves_out_is_kept_unchecked(monkeypatch):
    """The same config.yaml loads with and without the plug-in."""
    monkeypatch.setenv("HILLAB_PLUGINS", "plain")
    monkeypatch.setattr(plugins, "_installed", [Plain()])  # what loads with that limit
    config = Config.model_validate({"plugins": {"pager": {"anything": 1}, "plain": {}}})
    assert config.plugins["pager"] == {"anything": 1}
    assert config.plugin_settings("pager") is None
    monkeypatch.setenv("HILLAB_PLUGINS", "none")
    monkeypatch.setattr(plugins, "_installed", [])
    Config.model_validate({"plugins": {"pager": {"anything": 1}}})


def test_an_entry_for_a_plugin_that_failed_to_load_is_kept_unchecked(monkeypatch):
    monkeypatch.setitem(plugins._failed, "broken", "ImportError: no")
    config = Config.model_validate({"plugins": {"broken": {"x": 1}}})
    assert config.plugins["broken"] == {"x": 1}


def test_a_builtin_plugins_sections_are_unchanged():
    """HIL Lab's own plug-ins keep their top-level sections; plugins: is empty."""
    plugins.reset()
    raw = {
        "audit": {"keep_days": 30},
        "scheduling": {"fair_share": False},
        "secret_store": {"backend": "files"},
        "notify": [{"kind": "slack", "url": "env:SLACK"}],
    }
    config = Config.model_validate(raw)
    assert config.plugins == {}
    assert config.audit.keep_days == 30 and not config.scheduling.fair_share
    assert config.model_dump(exclude={"plugins"}) == Config.model_validate(raw).model_dump(
        exclude={"plugins"}
    )


def test_settings_is_not_reported_as_an_unknown_hook():
    from hillab.extensions import unknown_hooks

    assert unknown_hooks(Pager()) == []


def test_extensions_shows_settings_and_entries(tmp_path):
    (tmp_path / "config.yaml").write_text("plugins:\n  pager: { url: u }\n")
    r = CliRunner().invoke(app, ["extensions", "--json", "--home", str(tmp_path)])
    assert r.exit_code == 0, r.output
    data = {p["name"]: p for p in json.loads(r.stdout)["data"]["plugins"]}
    assert (data["pager"]["settings"], data["pager"]["entry"]) == (True, True)
    assert (data["plain"]["settings"], data["plain"]["entry"]) == (False, False)
