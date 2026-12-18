"""The ``with:`` helper (decision 0030): any extension with an optional ``Settings`` model."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from hillab.plan import extension_settings as ext


class Strict(BaseModel):
    model_config = ConfigDict(strict=True)
    path: Path
    level: int = 3
    mode: str = Field(default="fast", alias="run-mode")


class Open(BaseModel):
    model_config = ConfigDict(extra="allow")
    level: int = 1


class WithStrict:
    Settings = Strict


class WithOpen:
    Settings = Open


class Without:
    pass


def test_no_settings_model_takes_nothing():
    assert ext.check(Without(), None).ok
    assert ext.check(Without, {}).as_json() == {}
    got = ext.check(Without(), {"x": 1})
    assert got.errors == [((), "takes no settings (it has no Settings model)")]
    assert ext.describe(*got.errors[0]) == "with: takes no settings (it has no Settings model)"


def test_a_missing_runner_or_a_non_model_settings_counts_as_none():
    class NotAModel:
        Settings = dict

    assert not ext.check(None, {"x": 1}).ok
    assert ext.settings_class(NotAModel) is None


def test_values_are_checked_and_defaults_filled():
    got = ext.check(WithStrict(), {"path": Path("/tmp/x")})
    assert got.ok
    assert got.as_json() == {"path": "/tmp/x", "level": 3, "run-mode": "fast"}
    bad = ext.check(WithStrict(), {"path": Path("/x"), "level": "high"})
    assert [loc for loc, _ in bad.errors] == [("level",)]
    missing = ext.check(WithStrict(), {})
    assert [loc for loc, _ in missing.errors] == [("path",)]


def test_unknown_keys_are_errors_unless_the_model_allows_them():
    got = ext.check(WithStrict(), {"path": Path("/x"), "levle": 2, "run-mode": "slow"})
    assert got.errors == [(("levle",), "not a setting (settings: level, path, run-mode)")]
    assert got.settings is None
    assert ext.check(WithOpen(), {"colour": "red"}).ok


def test_json_round_trip_keeps_strict_models_happy():
    as_json = ext.check(WithStrict(), {"path": Path("/x")}).as_json()
    assert ext.check(WithStrict(), as_json, from_json=True).ok
    assert ext.load(Strict, as_json).path == Path("/x")
    assert not ext.check(WithStrict(), as_json).ok  # a str is not a Path in strict Python mode
