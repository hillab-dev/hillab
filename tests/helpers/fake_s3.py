"""An in-process S3 for tests: PUT, GET, HEAD and ListObjectsV2 on path-style URLs, objects
in a dict. ``fail`` makes requests fail (a key predicate -> HTTP status) to test retries and
half-done uploads; ``log`` records each request."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit
from xml.sax.saxutils import escape

from tests.helpers.ports import ThreadingLoopbackHTTPServer


class FakeS3:
    def __init__(self, bucket: str = "bkt", page: int = 1000):
        self.bucket = bucket
        self.page = page
        self.objects: dict[str, bytes] = {}
        self.log: list[tuple[str, str]] = []  # (method, key)
        self.fail: Callable[[str, str], int | None] = lambda method, key: None
        self.url = ""

    def puts(self) -> list[str]:
        return [k for m, k in self.log if m == "PUT"]


def _handler(s3: FakeS3) -> type[BaseHTTPRequestHandler]:
    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a: Any) -> None:
            pass

        def _key(self) -> tuple[str, dict[str, list[str]]]:
            parts = urlsplit(self.path)
            path = unquote(parts.path)
            prefix = f"/{s3.bucket}"
            assert path.startswith(prefix), path
            assert self.headers.get("Authorization", "").startswith("AWS4-HMAC-SHA256 ")
            return path[len(prefix) :].lstrip("/"), parse_qs(parts.query, keep_blank_values=True)

        def _send(self, status: int, body: bytes = b"", headers: dict[str, str] | None = None):
            self.send_response(status)
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _failed(self, key: str) -> bool:
            status = s3.fail(self.command, key)
            if status:
                self._send(status, b"<Error><Code>Injected</Code><Message>x</Message></Error>")
                return True
            return False

        def do_PUT(self) -> None:
            key, _ = self._key()
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            s3.log.append(("PUT", key))
            if self._failed(key):
                return
            s3.objects[key] = body
            self._send(200, headers={"ETag": '"x"'})

        def do_GET(self) -> None:
            key, q = self._key()
            s3.log.append(("GET", key))
            if self._failed(key):
                return
            if not key and q.get("list-type") == ["2"]:
                self._list(q)
                return
            if key not in s3.objects:
                self._send(404, b"<Error><Code>NoSuchKey</Code><Message>no</Message></Error>")
                return
            self._send(200, s3.objects[key])

        def do_HEAD(self) -> None:
            key, _ = self._key()
            s3.log.append(("HEAD", key))
            if key not in s3.objects:
                self._send(404)
                return
            self._send(200, headers={"X-Size": str(len(s3.objects[key]))})

        def _list(self, q: dict[str, list[str]]) -> None:
            prefix = (q.get("prefix") or [""])[0]
            after = (q.get("continuation-token") or [""])[0]
            keys = sorted(k for k in s3.objects if k.startswith(prefix) and k > after)
            page, more = keys[: s3.page], len(keys) > s3.page
            items = "".join(
                f"<Contents><Key>{escape(k)}</Key><Size>{len(s3.objects[k])}</Size>"
                f'<ETag>"x"</ETag></Contents>'
                for k in page
            )
            token = (
                f"<NextContinuationToken>{escape(page[-1])}</NextContinuationToken>" if more else ""
            )
            body = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
                f"<IsTruncated>{'true' if more else 'false'}</IsTruncated>{items}"
                f"{token}</ListBucketResult>"
            )
            self._send(200, body.encode(), {"Content-Type": "application/xml"})

    return H


@contextmanager
def fake_s3(bucket: str = "bkt", page: int = 1000) -> Iterator[FakeS3]:
    s3 = FakeS3(bucket, page)
    server = ThreadingLoopbackHTTPServer(("127.0.0.1", 0), _handler(s3))
    s3.url = f"http://127.0.0.1:{server.server_address[1]}"
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        yield s3
    finally:
        server.shutdown()
        server.server_close()
