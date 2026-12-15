"""The standard-library S3 client (decision 0017, section 2.10)."""

from __future__ import annotations

import io

import pytest

from jigworks.service.store.s3 import EMPTY_SHA256, S3, S3Error, read_ref, sign
from tests.helpers.fake_s3 import fake_s3

AK = "AKIAIOSFODNN7EXAMPLE"
SK = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
HOST = "examplebucket.s3.amazonaws.com"
DATE = "20130524T000000Z"


def signature(headers: dict[str, str]) -> str:
    return headers["Authorization"].rsplit("Signature=", 1)[1]


# AWS's worked examples for S3 (Signature Version 4, "Examples: Signature Calculations")
@pytest.mark.parametrize(
    "method,path,params,extra,payload,expected",
    [
        (
            "GET",
            "/test.txt",
            {},
            {"Range": "bytes=0-9"},
            EMPTY_SHA256,
            "f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41",
        ),
        (
            "PUT",
            "/test%24file.text",
            {},
            {"Date": "Fri, 24 May 2013 00:00:00 GMT", "x-amz-storage-class": "REDUCED_REDUNDANCY"},
            "44ce7dd67c959e0d3524ffac1771dfbba87d2b6b4b4e99e42034a8b803f8b072",
            "98ad721746da40c64f1a55b78f14c238d841ea1380cd77a1b5971af0ece108bd",
        ),
        (
            "GET",
            "/",
            {"lifecycle": ""},
            {},
            EMPTY_SHA256,
            "fea454ca298b7da1c68078a5d1bdbfbbe0d65c699e0f91ac7a200a0136783543",
        ),
        (
            "GET",
            "/",
            {"max-keys": "2", "prefix": "J"},
            {},
            EMPTY_SHA256,
            "34b48302e7b5fa45bde8084f4b7868a86f0a534bc59db6670ed5711ef69dc6f7",
        ),
    ],
)
def test_sigv4_matches_aws_s3_examples(method, path, params, extra, payload, expected):
    headers = {"Host": HOST, "x-amz-date": DATE, "x-amz-content-sha256": payload, **extra}
    got = sign(
        method, path, params, headers, payload, access_key=AK, secret_key=SK, region="us-east-1"
    )
    assert signature(got) == expected
    assert got["Authorization"].startswith(
        f"AWS4-HMAC-SHA256 Credential={AK}/20130524/us-east-1/s3/"
    )


def test_sigv4_matches_the_aws_test_suite_get_vanilla():
    got = sign(
        "GET",
        "/",
        {},
        {"Host": "example.amazonaws.com", "X-Amz-Date": "20150830T123600Z"},
        EMPTY_SHA256,
        access_key="AKIDEXAMPLE",
        secret_key="wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY",
        region="us-east-1",
        service="service",
    )
    assert signature(got) == "5fa00fa31553b73ebf1942676e86291e8372ff2a2260956d9b8aae1d763fbf31"


def test_credentials_are_references(tmp_path, monkeypatch):
    monkeypatch.setenv("S3_KEY", "abc")
    (tmp_path / "k").write_text("def\n")
    assert read_ref("env:S3_KEY") == "abc"
    assert read_ref(f"file:{tmp_path / 'k'}") == "def"
    with pytest.raises(S3Error):
        read_ref("env:NOT_SET_ANYWHERE")
    with pytest.raises(S3Error):
        read_ref("literal")


def client(s3, **kw) -> S3:
    return S3(
        f"s3://{s3.bucket}/pre/fix",
        access_key="a",
        secret_key="b",
        endpoint=s3.url,
        backoff_s=0.01,
        **kw,
    )


def test_put_get_head_list_against_a_fake_s3(tmp_path):
    with fake_s3(page=2) as s3:
        c = client(s3)
        assert c.key("results", "runs", "r_1") == "pre/fix/results/runs/r_1"
        c.put(c.key("a b+c.txt"), b"hello")
        f = tmp_path / "big.bin"
        f.write_bytes(b"x" * 300_000)
        c.put(c.key("dir/big.bin"), f)
        c.put(c.key("dir/z"), b"")
        assert s3.objects["pre/fix/a b+c.txt"] == b"hello"
        assert c.get(c.key("dir/big.bin")) == b"x" * 300_000
        sink = io.BytesIO(b"stale")
        c.get_to(c.key("a b+c.txt"), sink)
        assert sink.getvalue() == b"hello"
        assert c.head(c.key("a b+c.txt")) is not None
        assert c.head(c.key("nope")) is None
        # three pages of two
        keys = [o.key for o in c.list(c.key("") + "/")]
        assert keys == ["pre/fix/a b+c.txt", "pre/fix/dir/big.bin", "pre/fix/dir/z"]
        assert [o.size for o in c.list(c.key("dir"))] == [300_000, 0]
        with pytest.raises(S3Error) as e:
            c.get(c.key("nope"))
        assert e.value.status == 404 and e.value.code == "NoSuchKey"


def test_server_errors_are_retried_client_errors_are_not():
    with fake_s3() as s3:
        c = client(s3, retries=3)
        failures = {"n": 2}

        def flaky(method, key):
            if method == "PUT" and failures["n"]:
                failures["n"] -= 1
                return 503
            return None

        s3.fail = flaky
        c.put(c.key("k"), b"v")
        assert s3.objects["pre/fix/k"] == b"v"
        assert s3.puts().count("pre/fix/k") == 3
        s3.fail = lambda m, k: 403
        with pytest.raises(S3Error, match="403"):
            c.put(c.key("k2"), b"v")
        assert s3.puts().count("pre/fix/k2") == 1
        s3.fail = lambda m, k: 500
        with pytest.raises(S3Error, match="500"):
            c.put(c.key("k3"), b"v")
        assert s3.puts().count("pre/fix/k3") == 4


def test_connection_errors_are_retried_then_reported():
    c = S3(
        "s3://b",
        access_key="a",
        secret_key="b",
        endpoint="http://127.0.0.1:9",
        retries=1,
        backoff_s=0.01,
    )
    with pytest.raises(S3Error, match="PUT k"):
        c.put("k", b"v")


def test_virtual_host_addressing():
    c = S3("s3://bkt/p", access_key="a", secret_key="b", region="eu-west-1", path_style=False)
    assert c._target("p/k ey") == ("bkt.s3.eu-west-1.amazonaws.com", "/p/k%20ey")
    c = S3("s3://bkt", access_key="a", secret_key="b", endpoint="https://minio.lan:9000")
    assert c._target("k") == ("minio.lan:9000", "/bkt/k")
    with pytest.raises(S3Error):
        S3("http://bkt", access_key="a", secret_key="b")
