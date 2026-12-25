"""Repo URLs as people see them."""

import pytest

from hillab.util.urls import public_url


@pytest.mark.parametrize(
    ("url", "shown"),
    [
        ("https://github.com/acme/fw.git", "https://github.com/acme/fw.git"),
        ("https://ci:s3cret@git.example:8443/fw.git", "https://git.example:8443/fw.git"),
        ("https://s3cret@git.example/fw.git", "https://git.example/fw.git"),
        ("https://git.example/fw.git?private_token=s3cret#s3cret", "https://git.example/fw.git"),
        ("ssh://git@git.example/fw.git", "ssh://git@git.example/fw.git"),
        ("ssh://git:s3cret@git.example/fw.git", "ssh://git@git.example/fw.git"),
        ("git@github.com:acme/fw.git", "git@github.com:acme/fw.git"),
        ("/srv/git/fw.git", "/srv/git/fw.git"),
        ("file:///srv/git/fw.git", "file:///srv/git/fw.git"),
        ("https://s3cret@[bad/fw.git", "https://..."),
    ],
)
def test_a_shown_url_has_no_secret(url: str, shown: str) -> None:
    assert public_url(url) == shown
