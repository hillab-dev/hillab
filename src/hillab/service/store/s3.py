"""A small S3 client in the standard library (decision 0017, section 2.10): Signature Version 4,
PUT (one part, up to 5 GiB), GET, HEAD and ListObjectsV2, path-style or virtual-host, with a CA
file of its own, retrying server errors and dropped connections with backoff. No boto3.

The mirror's ``s3`` backend (``bucket.py``).
"""

from __future__ import annotations

import hashlib
import hmac
import http.client
import logging
import os
import ssl
import time
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO
from urllib.parse import quote, urlsplit

from hillab.service.store.bucket import BucketError, Object
from hillab.util.timefmt import parse_duration

if TYPE_CHECKING:
    from hillab.home import MirrorConfig

log = logging.getLogger("hillab.service.store.s3")

EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()
MAX_PUT = 5 * 1024**3  # one PUT's limit; larger objects need a multipart upload
CHUNK = 1 << 20
NS = "{http://s3.amazonaws.com/doc/2006-03-01/}"


class S3Error(BucketError):
    pass


def read_ref(ref: str) -> str:
    """A credential reference: ``env:NAME`` or ``file:/path`` (its first line)."""
    kind, _, rest = ref.partition(":")
    if kind == "env":
        value = os.environ.get(rest)
        if not value:
            raise S3Error(f"{ref}: the environment variable isn't set")
        return value
    if kind == "file":
        try:
            return Path(rest).expanduser().read_text(encoding="utf-8").strip()
        except OSError as e:
            raise S3Error(f"{ref}: {e}") from None
    raise S3Error(f"{ref}: use env:NAME or file:/path")


# ------------------------------------------------------------------ Signature Version 4
def _hmac(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode(), hashlib.sha256).digest()


def uri_encode(value: str, *, slash: bool = False) -> str:
    """RFC 3986 encoding as SigV4 wants it: unreserved characters stay, ``/`` too in paths. A
    file name that isn't UTF-8 (its bytes kept as surrogates) is encoded as those bytes."""
    return quote(value.encode("utf-8", "surrogateescape"), safe="-_.~/" if slash else "-_.~")


def canonical_query(params: dict[str, str]) -> str:
    return "&".join(
        f"{uri_encode(k)}={uri_encode(v)}" for k, v in sorted(params.items(), key=lambda kv: kv)
    )


def sign(
    method: str,
    path: str,
    params: dict[str, str],
    headers: dict[str, str],
    payload_sha256: str,
    *,
    access_key: str,
    secret_key: str,
    region: str,
    service: str = "s3",
    now: datetime | None = None,
) -> dict[str, str]:
    """``headers`` with ``x-amz-date`` and ``Authorization`` added (SigV4). ``path`` is
    already URI-encoded; every header given is signed. ``x-amz-date`` given is kept (tests)."""
    out = dict(headers)
    amz_date = next((v for k, v in out.items() if k.lower() == "x-amz-date"), None)
    if amz_date is None:
        amz_date = (now or datetime.now(UTC)).strftime("%Y%m%dT%H%M%SZ")
        out["x-amz-date"] = amz_date
    day = amz_date[:8]
    canon = {k.lower().strip(): " ".join(str(v).strip().split()) for k, v in out.items()}
    signed = ";".join(sorted(canon))
    canonical = "\n".join(
        [
            method,
            path,
            canonical_query(params),
            "".join(f"{k}:{canon[k]}\n" for k in sorted(canon)),
            signed,
            payload_sha256,
        ]
    )
    scope = f"{day}/{region}/{service}/aws4_request"
    to_sign = "\n".join(
        ["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical.encode()).hexdigest()]
    )
    key = _hmac(
        _hmac(_hmac(_hmac(f"AWS4{secret_key}".encode(), day), region), service), "aws4_request"
    )
    signature = hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest()
    out["Authorization"] = (
        f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, SignedHeaders={signed}, "
        f"Signature={signature}"
    )
    return out


# ------------------------------------------------------------------ the client
class S3:
    """One bucket, keys under ``prefix``. ``endpoint`` None: AWS's for ``region``."""

    backend = "s3"
    max_put = MAX_PUT

    def __init__(
        self,
        url: str,
        *,
        access_key: str,
        secret_key: str,
        endpoint: str | None = None,
        region: str = "us-east-1",
        path_style: bool = True,
        ca_file: str | None = None,
        timeout: float = 60.0,
        retries: int = 4,
        backoff_s: float = 0.5,
    ):
        parts = urlsplit(url)
        if parts.scheme != "s3" or not parts.netloc:
            raise S3Error(f"{url}: not s3://bucket/prefix")
        self.bucket = parts.netloc
        self.prefix = parts.path.strip("/")
        ep = urlsplit(endpoint or f"https://s3.{region}.amazonaws.com")
        self.secure = ep.scheme == "https"
        self.host = ep.netloc
        self.base = ep.path.rstrip("/")
        self.region = region
        self.path_style = path_style
        self.access_key = access_key
        self.secret_key = secret_key
        self.timeout = timeout
        self.retries = retries
        self.backoff_s = backoff_s
        self._ssl = ssl.create_default_context(cafile=ca_file) if self.secure else None

    @classmethod
    def from_config(cls, cfg: MirrorConfig, url: str | None = None) -> S3:
        return cls(
            url or cfg.url,
            access_key=read_ref(cfg.access_key or ""),
            secret_key=read_ref(cfg.secret_key or ""),
            endpoint=cfg.endpoint,
            region=cfg.region,
            path_style=cfg.path_style,
            ca_file=cfg.ca_file,
            timeout=parse_duration(cfg.timeout),
            retries=cfg.retries,
        )

    def describe(self) -> str:
        return describe(self)

    def key(self, *parts: str) -> str:
        """A key under the prefix."""
        return "/".join(p.strip("/") for p in (self.prefix, *parts) if p.strip("/"))

    # -------------------------------------------------------------- requests
    def _target(self, key: str) -> tuple[str, str]:
        """(Host header, URI-encoded path) for ``key`` ("" for the bucket)."""
        if self.path_style:
            path = f"{self.base}/{self.bucket}" + (f"/{key}" if key else "/")
            return self.host, uri_encode(path, slash=True)
        return f"{self.bucket}.{self.host}", uri_encode(f"{self.base}/{key}", slash=True)

    def _connection(self, host: str) -> http.client.HTTPConnection:
        if self.secure:
            return http.client.HTTPSConnection(host, timeout=self.timeout, context=self._ssl)
        return http.client.HTTPConnection(host, timeout=self.timeout)

    def _request(
        self,
        method: str,
        key: str,
        *,
        params: dict[str, str] | None = None,
        body: bytes | Path | None = None,
        sha256: str | None = None,
        sink: BinaryIO | None = None,
        ok: tuple[int, ...] = (200,),
    ) -> tuple[int, dict[str, str], bytes]:
        params = params or {}
        host, path = self._target(key)
        size = 0 if body is None else body.stat().st_size if isinstance(body, Path) else len(body)
        if sha256 is None:
            if body is None:
                sha256 = EMPTY_SHA256
            elif isinstance(body, Path):
                from hillab.util.fs import sha256_file

                sha256 = sha256_file(body)
            else:
                sha256 = hashlib.sha256(body).hexdigest()
        query = canonical_query(params)
        target = path + (f"?{query}" if query else "")
        attempt = 0
        while True:
            headers = {"host": host, "x-amz-content-sha256": sha256}
            if body is not None:
                headers["content-length"] = str(size)
            headers = sign(
                method,
                path,
                params,
                headers,
                sha256,
                access_key=self.access_key,
                secret_key=self.secret_key,
                region=self.region,
            )
            conn = self._connection(host)
            try:
                fh = body.open("rb") if isinstance(body, Path) else None
                try:
                    data_out: Any = fh if fh is not None else body
                    conn.request(method, target, body=data_out, headers=headers)
                    resp = conn.getresponse()
                    status = resp.status
                    rheaders = {k.lower(): v for k, v in resp.getheaders()}
                    if sink is not None and status in ok and method == "GET":
                        sink.seek(0)
                        sink.truncate()
                        while chunk := resp.read(CHUNK):
                            sink.write(chunk)
                        data = b""
                    else:
                        data = resp.read()
                finally:
                    if fh is not None:
                        fh.close()
            except (OSError, http.client.HTTPException) as e:
                conn.close()
                if attempt >= self.retries:
                    raise S3Error(f"{method} {key}: {e}") from None
                log.info("%s %s: %s; retrying", method, key, e)
            else:
                conn.close()
                if status in ok:
                    return status, rheaders, data
                code, message = _error(data)
                if status < 500 or attempt >= self.retries:
                    raise S3Error(
                        f"{method} {key}: HTTP {status} {code} {message}".rstrip(), status, code
                    )
                log.info("%s %s: HTTP %s; retrying", method, key, status)
            time.sleep(self.backoff_s * 2**attempt)
            attempt += 1

    def put(self, key: str, body: bytes | Path, *, sha256: str | None = None) -> None:
        """One object; a file is streamed. Over :data:`MAX_PUT` is an error."""
        size = body.stat().st_size if isinstance(body, Path) else len(body)
        if size > MAX_PUT:
            raise S3Error(f"PUT {key}: {size} bytes is more than one PUT takes (5 GiB)")
        self._request("PUT", key, body=body, sha256=sha256)

    def get(self, key: str) -> bytes:
        return self._request("GET", key)[2]

    def get_to(self, key: str, sink: BinaryIO) -> None:
        """The object written to ``sink`` (from its start), without holding it in memory."""
        self._request("GET", key, sink=sink)

    def head(self, key: str) -> dict[str, str] | None:
        """The object's headers; None if there's none."""
        try:
            return self._request("HEAD", key)[1]
        except S3Error as e:
            if e.status == 404:
                return None
            raise

    def list(self, prefix: str = "") -> Iterator[Object]:
        """Every object whose key starts with ``prefix`` (a full key, see ``key``)."""
        token: str | None = None
        while True:
            params = {"list-type": "2", "prefix": prefix}
            if token:
                params["continuation-token"] = token
            _, _, data = self._request("GET", "", params=params)
            root = ET.fromstring(data)
            for c in root.iter(f"{NS}Contents"):
                yield Object(
                    key=c.findtext(f"{NS}Key") or "",
                    size=int(c.findtext(f"{NS}Size") or 0),
                    etag=(c.findtext(f"{NS}ETag") or "").strip('"'),
                )
            if (root.findtext(f"{NS}IsTruncated") or "false") != "true":
                return
            token = root.findtext(f"{NS}NextContinuationToken")
            if not token:
                return


def _error(data: bytes) -> tuple[str, str]:
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        return "", data[:200].decode(errors="replace")
    return root.findtext("Code") or "", root.findtext("Message") or ""


def describe(client: Any) -> str:
    """Where a client writes, without credentials."""
    return f"s3://{client.bucket}/{client.prefix}".rstrip("/")
