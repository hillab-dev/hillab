"""The coordinator's side of a worker (decision 0011, section 4): send a job, wait for it,
bring its record, attachments and artifacts home.

The record is the agent's, with its paths (``environment.build_dir`` is on the agent): a test
that needs the build's work dir runs on the same agent. Artifacts come into the coordinator's
store, checked against their hashes, so tests elsewhere, reports and ``repro`` work as for a
local build.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from hillab.build.artifacts import ArtifactBlobs, use
from hillab.remote.client import AgentClient
from hillab.remote.protocol import AgentUnreachable
from hillab.station.inventory import AgentRef

POLL_S = 5.0
# an agent that doesn't answer this long while it runs a job: the job is given up on (the agent
# keeps it, so a coordinator restarted within the time finds it again)
UNREACHABLE_S = 600.0


@dataclass
class WorkerClient:
    """A registered agent that runs builds: what the engine sees of it."""

    name: str
    url: str
    key: str
    builds: list[str] = field(default_factory=list)  # systems it builds
    holds: list[str] = field(default_factory=list)  # its Yocto work dirs (yocto.work_dir names)
    runs: list[str] = field(default_factory=list)  # a worker's other jobs: tests, sims
    sandbox: str | None = None  # its sandbox's engine: it takes untrusted attempts
    untrusted_only: bool = False  # and nothing else: trusted jobs never go to it
    # it registered with ``secrets: true`` (decision 0016): a trusted job's secrets may go to it
    secrets: bool = False

    def client(self) -> AgentClient:
        return AgentClient(AgentRef(name=self.name, url=self.url, key=self.key), timeout=60)


class RemoteJobFailed(Exception):
    """The agent couldn't be asked, or lost the job: a station-kind failure, not the build's."""


def send_source(agent: WorkerClient, blob: bytes, digest: str) -> None:
    c = agent.client()
    if c.request("HEAD", f"/artifacts/{digest}") is None:
        return  # sent before
    try:
        c.request("PUT", f"/artifacts/{digest}", raw=blob, timeout=600)
    except AgentUnreachable:
        # dropped mid-send: another attempt may have sent the same file meanwhile
        if c.request("HEAD", f"/artifacts/{digest}") is not None:
            raise


def run_job(
    agent: WorkerClient,
    body: dict[str, Any],
    limit_s: float,
    cancelled: threading.Event | None = None,
    on_poll: Any = None,
) -> dict[str, Any]:
    """Start the job (or find it again) and wait for its record. ``limit_s`` counts from when
    the worker says it's running: not the wait for another build there, nor the time its
    environment takes to prepare, which has limits of its own."""
    c = agent.client()
    started = c.request("POST", "/jobs", body)
    jid = started["id"]
    cancel_sent = False
    running_since: float | None = None
    trouble_since: float | None = None
    while True:
        if cancelled is not None and cancelled.is_set() and not cancel_sent:
            try:
                c.request("POST", f"/jobs/{jid}/cancel")
                cancel_sent = True
            except AgentUnreachable:
                pass
        try:
            job = c.request("GET", f"/jobs/{jid}")
            trouble_since = None
        except AgentUnreachable as e:
            now = time.monotonic()
            trouble_since = trouble_since or now
            if now - trouble_since > UNREACHABLE_S:
                raise RemoteJobFailed(f"{e} for {UNREACHABLE_S:.0f}s") from None
            job = {"state": "running"}
        record = job.get("record")
        if job.get("state") == "done" and isinstance(record, dict):
            return record
        if on_poll is not None:
            on_poll(job)
        now = time.monotonic()
        if job.get("state") != "running":
            running_since = None
        elif running_since is None:
            running_since = now
        if running_since is not None and now - running_since > limit_s:
            raise RemoteJobFailed(f"agent {agent.name} didn't finish job {jid} in time")
        time.sleep(POLL_S)


def fetch_attachments(agent: WorkerClient, jid: str, dest: Path) -> list[str]:
    """Unpack the job's attachments into ``dest``; returns their names."""
    data = _get_bytes(agent, f"/jobs/{jid}/attachments")
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        tar.extractall(dest, filter="data")
        return sorted(m.name for m in tar.getmembers() if m.isfile())


def fetch_artifact(agent: WorkerClient, artifact: str, store: ArtifactBlobs) -> None:
    """The build's manifest and every file it names, into ``store`` (verified by hash)."""
    manifest_digest = artifact.removeprefix("sha256:")
    if not use(store.path(manifest_digest)):
        _fetch_file(agent, manifest_digest, store)
    manifest = json.loads(store.path(manifest_digest).read_text(encoding="utf-8"))
    for digest in manifest.get("files", {}).values():
        h = str(digest).removeprefix("sha256:")
        if not use(store.path(h)):
            _fetch_file(agent, h, store)


def _fetch_file(agent: WorkerClient, digest: str, store: ArtifactBlobs) -> None:
    dst = store.path(digest)
    dst.parent.mkdir(parents=True, exist_ok=True)
    # a temporary name of its own: two runs of one commit can fetch the same file at once
    fd, name = tempfile.mkstemp(dir=dst.parent, prefix=f".{dst.name}.", suffix=".tmp")
    tmp = Path(name)
    h = hashlib.sha256()
    req = urllib.request.Request(
        agent.url.rstrip("/") + f"/artifacts/{digest}",
        headers={"Authorization": f"Bearer {agent.key}"},
    )
    try:
        with os.fdopen(fd, "wb") as f, urllib.request.urlopen(req, timeout=120) as resp:
            while chunk := resp.read(1 << 20):
                h.update(chunk)
                f.write(chunk)
        if h.hexdigest() != digest:
            raise RemoteJobFailed(f"agent {agent.name}: artifact {digest[:12]} arrived corrupted")
        tmp.chmod(0o444)
        tmp.replace(dst)
    except (urllib.error.URLError, OSError) as e:
        raise RemoteJobFailed(f"agent {agent.name}: can't fetch artifact {digest[:12]}: {e}") from e
    finally:
        tmp.unlink(missing_ok=True)


def _get_bytes(agent: WorkerClient, path: str) -> bytes:
    req = urllib.request.Request(
        agent.url.rstrip("/") + path, headers={"Authorization": f"Bearer {agent.key}"}
    )
    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            return resp.read()
    except (urllib.error.URLError, OSError) as e:
        raise RemoteJobFailed(f"agent {agent.name}: GET {path}: {e}") from e
