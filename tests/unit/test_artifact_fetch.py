"""The coordinator's copies of the files its workers built."""

from __future__ import annotations

import hashlib
import http.server
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from hillab.build.artifacts import ArtifactBlobs
from hillab.remote.workerclient import RemoteJobFailed, WorkerClient, _fetch_file

DATA = b"image" * 100_000
DIGEST = hashlib.sha256(DATA).hexdigest()


@pytest.fixture
def worker():
    both = threading.Barrier(2, timeout=10)

    class Files(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(DATA)))
            self.end_headers()
            self.wfile.write(DATA[:1000])
            if self.path.endswith(DIGEST):
                both.wait()  # neither ends before the other has begun
            self.wfile.write(DATA[1000:])

        def log_message(self, *args):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Files)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_port}"
    yield WorkerClient("w", url, "k", ["command"], [], ["tests"], None, False)
    srv.shutdown()
    srv.server_close()


def test_two_runs_fetch_the_same_file_at_once(worker, tmp_path):
    store = ArtifactBlobs(tmp_path)
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda _: _fetch_file(worker, DIGEST, store), range(2)))
    assert store.path(DIGEST).read_bytes() == DATA
    assert [p.name for p in store.path(DIGEST).parent.iterdir()] == [DIGEST]


def test_a_file_that_isnt_what_it_should_be_leaves_nothing(worker, tmp_path):
    store = ArtifactBlobs(tmp_path)
    with pytest.raises(RemoteJobFailed, match="corrupted"):
        _fetch_file(worker, "0" * 64, store)
    assert not list(store.path("0" * 64).parent.iterdir())
