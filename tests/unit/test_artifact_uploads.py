"""Streamed, resumable uploads to an agent (decision 0022, section 5)."""

from __future__ import annotations

import asyncio
import hashlib
import os
import socket
import time
import urllib.parse
from pathlib import Path

import pytest

from jigworks.remote import artifacts
from jigworks.remote.artifacts import Store, UploadError, file_digest, parse_range, upload
from jigworks.remote.client import AgentClient
from tests.helpers.agent import loopback_agent


async def _chunks(*parts: bytes):
    for p in parts:
        yield p


def _receive(store: Store, digest: str, start: int, total: int | None, *parts: bytes):
    return asyncio.run(store.receive(digest, start, total, _chunks(*parts)))


def test_the_store_takes_an_upload_in_pieces_and_checks_it(tmp_path):
    data = os.urandom(3000)
    digest = hashlib.sha256(data).hexdigest()
    store = Store(tmp_path)
    assert store.offset(digest) == 0
    assert _receive(store, digest, 0, 3000, data[:1000], data[1000:1200]) == 1200  # stopped early
    assert store.offset(digest) == 1200
    with pytest.raises(UploadError) as e:  # not where it stopped
        _receive(store, digest, 0, 3000, data)
    assert (e.value.status, e.value.offset) == (409, 1200)
    assert _receive(store, digest, 1200, 3000, data[1200:]) is None
    assert store.offset(digest) is None and store.path(digest).read_bytes() == data
    assert not store.part(digest).exists()


def test_a_wrong_digest_is_refused_and_its_part_dropped(tmp_path):
    store = Store(tmp_path)
    digest = "0" * 64
    with pytest.raises(UploadError) as e:
        _receive(store, digest, 0, 3, b"abc")
    assert e.value.status == 400 and store.offset(digest) == 0


def test_old_parts_are_pruned(tmp_path):
    store = Store(tmp_path)
    digest = hashlib.sha256(b"abcdef").hexdigest()
    _receive(store, digest, 0, 6, b"abc")
    store.prune(now=time.time() + artifacts.PART_KEEP_S + 1)
    assert store.offset(digest) == 0


def test_content_range():
    assert parse_range(None, 10) == (0, 10)
    assert parse_range("bytes 5-9/10", 5) == (5, 10)
    for bad in ("bytes 9-5/10", "bytes 0-10/10", "5-9/10"):
        with pytest.raises(UploadError):
            parse_range(bad, None)


def _client(lb) -> AgentClient:
    ref = lb.inventory.stations[0].agent
    assert ref is not None
    return AgentClient(ref)


def test_an_upload_streams_and_resumes_where_it_stopped(fake_lab, tmp_path, monkeypatch):
    image = tmp_path / "image.bin"
    image.write_bytes(os.urandom(3 * artifacts.CHUNK + 123))
    digest, size = file_digest(image)
    with loopback_agent(fake_lab, tmp_path / "lb") as lb:
        client = _client(lb)
        # a link that dropped earlier left the first 2 MiB on the agent
        part = lb.agent.store.part(digest)
        part.parent.mkdir(parents=True, exist_ok=True)
        part.write_bytes(image.read_bytes()[: 2 * artifacts.CHUNK])
        sent: list[dict] = []
        real = client.request

        def spy(method, path, *a, **kw):
            if method == "PUT":
                sent.append(dict(kw.get("headers") or {}))
            return real(method, path, *a, **kw)

        monkeypatch.setattr(client, "request", spy)
        assert upload(client, image, None) == digest
        assert lb.agent.store.path(digest).read_bytes() == image.read_bytes()
        # only the rest went
        assert sent == [
            {
                "Content-Type": "application/octet-stream",
                "Content-Length": str(size - 2 * artifacts.CHUNK),
                "Content-Range": f"bytes {2 * artifacts.CHUNK}-{size - 1}/{size}",
            }
        ]
        sent.clear()
        assert upload(client, image, None) == digest and sent == []  # it has it: nothing sent


def test_a_sender_that_disconnects_leaves_a_part_to_resume(fake_lab, tmp_path):
    data = os.urandom(200_000)
    digest = hashlib.sha256(data).hexdigest()
    with loopback_agent(fake_lab, tmp_path / "lb", tunnel=False) as lb:
        u = urllib.parse.urlsplit(lb.url)
        with socket.create_connection((u.hostname, u.port)) as s:
            s.sendall(
                (
                    f"PUT /artifacts/{digest} HTTP/1.1\r\nHost: x\r\n"
                    f"Authorization: Bearer {lb.agent.key}\r\n"
                    f"Content-Length: {len(data)}\r\n\r\n"
                ).encode()
                + data[:120_000]
            )
            time.sleep(0.3)
        deadline = time.monotonic() + 5
        while lb.agent.store.offset(digest) != 120_000 and time.monotonic() < deadline:
            time.sleep(0.05)
        assert lb.agent.store.offset(digest) == 120_000
        client = _client(lb)
        assert client.artifact_offset(digest, None) == 120_000
        image = tmp_path / "image.bin"
        image.write_bytes(data)
        assert upload(client, image, None) == digest
        assert lb.agent.store.path(digest).read_bytes() == data


def test_an_empty_file_uploads(fake_lab, tmp_path):
    empty = tmp_path / "empty.bin"
    empty.write_bytes(b"")
    with loopback_agent(fake_lab, tmp_path / "lb") as lb:
        digest = upload(_client(lb), empty, None)
        assert Path(lb.agent.store.path(digest)).read_bytes() == b""


def test_two_uploads_of_one_image_at_once_both_succeed(tmp_path):
    """Two attempts sending the same image to one agent at once (seen in test_fork_pr_kit):
    the second waits for the first, then finds it complete."""
    data = os.urandom(5000)
    digest = hashlib.sha256(data).hexdigest()
    store = Store(tmp_path)

    read: list[int] = []

    async def slow(*parts: bytes):
        for p in parts:
            await asyncio.sleep(0.05)
            read.append(len(p))
            yield p

    async def both():
        return await asyncio.gather(
            store.receive(digest, 0, 5000, slow(data[:2500], data[2500:])),
            store.receive(digest, 0, 5000, slow(data)),
        )

    assert asyncio.run(both()) == [None, None]
    assert store.path(digest).read_bytes() == data and not store._locks
    # the second body is read though it isn't needed: unread, its connection is reset
    assert read == [2500, 2500, 5000]


# ------------------------------------------------------------------ from the M3 review
def test_a_sender_cut_off_at_the_last_byte_still_finishes(tmp_path):
    from starlette.requests import ClientDisconnect

    data = os.urandom(2000)
    digest = hashlib.sha256(data).hexdigest()
    store = Store(tmp_path)

    async def then_cut():
        yield data
        raise ClientDisconnect()

    assert asyncio.run(store.receive(digest, 0, 2000, then_cut())) is None
    assert store.path(digest).read_bytes() == data


def test_a_full_part_left_unchecked_is_finished_by_an_empty_put(tmp_path):
    data = os.urandom(1500)
    digest = hashlib.sha256(data).hexdigest()
    store = Store(tmp_path)
    store.part(digest).parent.mkdir(parents=True)
    store.part(digest).write_bytes(data)  # every byte arrived; it was never checked
    assert store.offset(digest) == 1500
    start, total = parse_range("bytes */1500", 0)
    assert (start, total) == (1500, 1500)
    assert _receive(store, digest, start, total) is None
    assert store.path(digest).read_bytes() == data


def test_too_many_bytes_leave_no_part_behind(tmp_path):
    store = Store(tmp_path)
    digest = hashlib.sha256(b"abc").hexdigest()
    with pytest.raises(UploadError) as e:
        _receive(store, digest, 0, 3, b"abcdef")
    assert e.value.status == 400 and store.offset(digest) == 0
    # and a part longer than the file (left by an older agent) is started over
    store.part(digest).parent.mkdir(parents=True, exist_ok=True)
    store.part(digest).write_bytes(b"abcdef")
    with pytest.raises(UploadError) as e:
        _receive(store, digest, 6, 3, b"")
    assert (e.value.status, e.value.offset) == (409, 0)
    assert _receive(store, digest, 0, 3, b"abc") is None


def test_a_stalled_sender_frees_the_digest(tmp_path, monkeypatch):
    monkeypatch.setattr(artifacts, "STALL_S", 0.2)
    data = os.urandom(1000)
    digest = hashlib.sha256(data).hexdigest()
    store = Store(tmp_path)

    async def stalls():
        yield data[:400]
        await asyncio.sleep(5)
        yield data[400:]

    assert asyncio.run(store.receive(digest, 0, 1000, stalls())) == 400  # kept, for a resume
    assert not store._locks


def test_two_whole_file_puts_of_one_image_at_once_both_get_their_answer(fake_lab, tmp_path):
    """The coordinator sends a test's images to a worker with one PUT each (send_source); two
    attempts of one run sending the same image at once: the second's answer was a reset (its
    body unread), and the attempt broken as the station's fault (found on the bench, M6)."""
    import threading

    from jigworks.remote.workerclient import send_source

    data = os.urandom(4 * artifacts.CHUNK)
    digest = hashlib.sha256(data).hexdigest()
    with loopback_agent(fake_lab, tmp_path / "lb") as lb:
        worker = type("W", (), {"client": lambda self: _client(lb)})()
        errors: list[BaseException] = []

        def send():
            try:
                send_source(worker, data, digest)  # type: ignore[arg-type]
            except BaseException as e:
                errors.append(e)

        threads = [threading.Thread(target=send) for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)
        assert errors == []
        assert lb.agent.store.path(digest).read_bytes() == data
