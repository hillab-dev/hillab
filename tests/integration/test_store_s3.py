"""The mirror and ``store pull`` against a real S3 server (RustFS in CI's postgres job; any S3
by hand), when ``JIGWORKS_TEST_S3_URL`` is set: ``http://ACCESS:SECRET@host:port/bucket``."""

from __future__ import annotations

import os
import uuid
from urllib.parse import unquote, urlsplit

import pytest

from jigworks.home import Home, MirrorConfig
from jigworks.records.index import Index
from jigworks.service.store.mirror import MANIFEST, S3Mirror
from jigworks.service.store.pull import pull
from jigworks.service.store.s3 import S3, S3Error
from tests.unit.test_store_mirror import all_files, make_run

URL = os.environ.get("JIGWORKS_TEST_S3_URL")
pytestmark = pytest.mark.skipif(not URL, reason="JIGWORKS_TEST_S3_URL isn't set (CI: an S3 server)")


@pytest.fixture
def s3_env(monkeypatch):
    assert URL
    u = urlsplit(URL)
    monkeypatch.setenv("TEST_S3_ACCESS", unquote(u.username or ""))
    monkeypatch.setenv("TEST_S3_SECRET", unquote(u.password or ""))
    endpoint = f"{u.scheme}://{u.hostname}:{u.port}"
    bucket = u.path.strip("/") or "jigworks-test"
    cfg = MirrorConfig(
        url=f"s3://{bucket}/t-{uuid.uuid4().hex[:8]}",  # each test its own prefix
        endpoint=endpoint,
        access_key="env:TEST_S3_ACCESS",
        secret_key="env:TEST_S3_SECRET",
    )
    client = S3.from_config(cfg)
    try:
        client._request("PUT", "")  # make the bucket
    except S3Error as e:
        if e.status != 409:  # it's there
            raise
    return cfg


def test_mirror_and_pull_against_an_s3_server(home, tmp_path, s3_env):
    for i in range(3):
        make_run(home, f"r_{i}")
    big = home.runs / "r_0" / "big.bin"
    big.write_bytes(os.urandom(3 * 1024 * 1024))
    home.audit.mkdir()
    (home.audit / "audit-2026-12.jsonl").write_text('{"id": "e1"}\n')
    m = S3Mirror(home, s3_env)
    assert m.sweep(histories=True), m.status()
    client = S3.from_config(s3_env)
    keys = [o.key for o in client.list(client.key("results", "runs", "r_0") + "/")]
    assert client.key("results", "runs", "r_0", MANIFEST) in keys
    assert client.head(client.key("results", "runs", "r_0", "big.bin"))

    other = Home.resolve(tmp_path / "restored").ensure()
    report = pull(other, client)
    assert report.runs == ["r_0", "r_1", "r_2"] and not report.skipped
    assert all_files(other.runs) == all_files(home.runs)
    assert other.ensure_store_id() == home.ensure_store_id()
    a = Index.rebuild(tmp_path / "a.db", home.results).counts()
    assert Index.rebuild(tmp_path / "b.db", other.results).counts() == a
