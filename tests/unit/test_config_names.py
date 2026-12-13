"""Names config rules key on are unique, with or without ``auth:`` (submit review #5, roles
review's config gaps)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from jigworks.home import Config, LabConfig, RepoConfig


def test_two_repos_with_one_project_name_are_an_error_without_auth():
    with pytest.raises(ValidationError, match=r"repos\[1\]: project 'fw' is also repos\[0\]"):
        Config(repos=[RepoConfig(url="https://a.example/x/fw"), RepoConfig(url="https://b/fw")])
    with pytest.raises(ValidationError, match="project 'fw'"):
        Config(
            repos=[
                RepoConfig(url="https://a/one"),
                RepoConfig(url="https://b/two", name="fw"),
                RepoConfig(url="https://c/fw.git"),
            ]
        )
    Config(repos=[RepoConfig(url="https://a/fw"), RepoConfig(url="https://b/fw", name="fw-b")])


def test_two_labs_with_one_id_are_an_error():
    with pytest.raises(ValidationError, match=r"labs\[1\]: lab 'bench' is also labs\[0\]"):
        Config(labs=[LabConfig(id="bench"), LabConfig(id="bench", projects=["fw"])])
    Config(labs=[LabConfig(id="bench"), LabConfig(id="bench-2")])
