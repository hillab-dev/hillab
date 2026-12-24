import pytest

from hillab.home import RepoConfig, repo_project


@pytest.mark.parametrize(
    ("url", "project"),
    [
        ("https://github.com/acme/thermostat.git", "thermostat"),
        ("git@github.com:acme/thermostat.git", "thermostat"),
        ("host:thermostat.git", "thermostat"),
        ("/home/me/thermostat", "thermostat"),
        ("C:\\work\\thermostat", "thermostat"),
        ("C:\\work\\thermostat\\", "thermostat"),
        ("C:/work/thermostat", "thermostat"),
    ],
)
def test_a_project_is_named_by_its_repo(url, project):
    assert repo_project(RepoConfig(url=url)) == project
