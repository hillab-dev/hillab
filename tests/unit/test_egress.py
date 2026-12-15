"""Decision 0015, section 6: the egress sandbox an untrusted run prepares environments in."""

from __future__ import annotations

import json
import socket
import threading
from pathlib import Path

import pytest

from jigworks.sched import environments
from jigworks.service.workers.egress import EgressProxy, inside, public


def _listener() -> tuple[socket.socket, int]:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen()
    return s, s.getsockname()[1]


def _ask(sock: Path, request: bytes) -> tuple[bytes, socket.socket]:
    c = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    c.settimeout(5)
    c.connect(str(sock))
    c.sendall(request)
    head = b""
    while b"\r\n\r\n" not in head:
        chunk = c.recv(1)
        if not chunk:
            break
        head += chunk
    return head, c


@pytest.fixture
def short(tmp_path_factory) -> Path:
    import tempfile

    # a Unix socket's path is short (macOS: 104 bytes)
    return Path(tempfile.mkdtemp(prefix="jw-eg-", dir="/tmp"))


def test_only_public_addresses_are_the_internet():
    for addr in ("127.0.0.1", "10.0.0.5", "192.168.1.20", "172.16.0.1", "169.254.169.254"):
        assert not public(addr), addr
    assert not public("100.100.1.2")  # Tailscale (CGNAT)
    assert not public("::1") and not public("fd7a:115c:a1e0::1") and not public("::ffff:10.0.0.1")
    assert public("1.1.1.1") and public("2606:4700:4700::1111")


def test_the_proxy_refuses_the_lan_loopback_other_ports_and_plain_http(short, tmp_path):
    srv, port = _listener()
    log = tmp_path / "egress.log"
    with EgressProxy(short / "e.sock", log, ports=(443, port)):
        for req, code in (
            (f"CONNECT 127.0.0.1:{port} HTTP/1.1\r\n\r\n", b" 403 "),  # loopback
            (f"CONNECT localhost:{port} HTTP/1.1\r\n\r\n", b" 403 "),  # a name for it
            ("CONNECT 1.1.1.1:22 HTTP/1.1\r\n\r\n", b" 403 "),  # not 443
            ("GET http://example.com/ HTTP/1.1\r\nHost: example.com\r\n\r\n", b" 405 "),
        ):
            head, c = _ask(short / "e.sock", req.encode())
            c.close()
            assert code in head, (req, head)
        with socket.socket(socket.AF_UNIX) as empty:  # sends nothing, as a readiness check
            empty.connect(str(short / "e.sock"))
        import time

        time.sleep(0.3)  # its handler runs
    srv.close()
    text = log.read_text()
    assert " refused  :" not in text and "refused :" not in text  # nothing logged for it
    assert "refused 127.0.0.1" in text and "refused localhost" in text and "only CONNECT" in text


def test_the_proxy_refuses_the_coordinator_wherever_it_is(short, tmp_path):
    with EgressProxy(short / "e.sock", tmp_path / "log", deny=["1.1.1.1"]):
        head, c = _ask(short / "e.sock", b"CONNECT 1.1.1.1:443 HTTP/1.1\r\n\r\n")
        c.close()
    assert b" 403 " in head


def test_an_allowed_connection_goes_through_the_inside_forwarder(short, tmp_path):
    srv, port = _listener()

    def echo() -> None:
        conn, _ = srv.accept()
        with conn:
            conn.sendall(conn.recv(100).upper())

    threading.Thread(target=echo, daemon=True).start()
    log = tmp_path / "egress.log"
    # loopback stands in for the internet here
    with EgressProxy(short / "e.sock", log, ports=(port,), allowed=lambda a: True):
        assert (short / "forwarder.py").read_text().startswith("\nimport socket")
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            fwd_port = probe.getsockname()[1]
        threading.Thread(target=inside, args=(str(short / "e.sock"), fwd_port), daemon=True).start()
        for _ in range(50):
            try:
                c = socket.create_connection(("127.0.0.1", fwd_port), timeout=5)
                break
            except OSError:
                threading.Event().wait(0.05)
        with c:
            c.sendall(f"CONNECT 127.0.0.1:{port} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
            head = b""
            while b"\r\n\r\n" not in head:
                head += c.recv(1)
            assert b" 200 " in head
            c.sendall(b"hello")
            assert c.recv(100) == b"HELLO"
    assert f"allowed 127.0.0.1:{port}" in log.read_text()
    srv.close()


def test_an_untrusted_builder_prepares_in_the_sandbox_only(tmp_path):
    from jigworks.build.instances import Builder, InstanceError

    calls: list[tuple[str, list[str], dict]] = []

    def sandboxed(system, argv, cwd, env, log, timeout):
        calls.append((system, argv, env))
        return 0

    b = Builder(
        envs_dir=tmp_path / "envs-untrusted",
        toolchains=tmp_path / "tc-untrusted",
        may_build=False,
        sandboxed=sandboxed,
        min_free_gb=0,
    )
    b._run(["west", "update"], tmp_path, tmp_path / "log")
    b._venv(tmp_path, tmp_path / "log")
    assert calls[0][:2] == ("zephyr", ["west", "update"])
    venv_argv = [c[1] for c in calls[1:]]
    assert venv_argv[0][:3] == ["python3", "-m", "venv"]  # the sandbox's python, never this host's
    assert "(in a sandbox" in (tmp_path / "log").read_text()
    # without the sandbox an untrusted run still prepares nothing
    with pytest.raises(InstanceError, match="environment_needs_trust"):
        Builder(envs_dir=tmp_path / "e", toolchains=tmp_path / "t", may_build=False)._run(
            ["true"], tmp_path, tmp_path / "log2"
        )


def test_a_failed_preparation_shows_the_proxys_refusal(tmp_path):
    from jigworks.build.instances import Builder, InstanceError

    def sandboxed(system, argv, cwd, env, log, timeout):
        with log.open("a") as f:
            f.write("2026-12-13T00:00:00Z refused 192.168.1.5:443: not a public address\n")
        return 1

    b = Builder(
        envs_dir=tmp_path / "e", toolchains=tmp_path / "t", may_build=False, sandboxed=sandboxed
    )
    with pytest.raises(InstanceError, match=r"refused 192\.168\.1\.5"):
        b._run(["west", "update"], tmp_path, tmp_path / "log")


def _instance(root: Path, ident: str) -> Path:
    from jigworks.build.instances import MARKER

    inst = root / "zephyr" / ident
    (inst / ".west").mkdir(parents=True)
    (inst / MARKER).parent.mkdir(parents=True, exist_ok=True)
    (inst / MARKER).write_text(json.dumps({"kind": "zephyr", "spec": ident}))
    return inst


def test_untrusted_environments_stay_apart(tmp_path, monkeypatch):
    """A trusted run never uses what an untrusted one prepared; an untrusted run may use a
    trusted one, as it is."""
    from jigworks.build import instances
    from jigworks.home import Home
    from jigworks.sched.engine import Engine

    home = Home.resolve(tmp_path / "home").ensure()
    trusted = _instance(home.envs, "t1")
    untrusted = _instance(home.envs_untrusted, "u1")
    monkeypatch.setattr(
        "jigworks.build.environments.instance",
        lambda kind, path, source="adopted": type("I", (), {"kind": kind, "path": path})(),
    )
    engine = Engine(home)
    engine.env_sandbox = lambda: lambda *a: 0
    monkeypatch.setattr(environments, "prune", lambda *a, **k: [])
    seen_trusted = {i.path for i in environments.env_maker(engine, trusted=True).built()}
    seen_untrusted = {i.path for i in environments.env_maker(engine, trusted=False).built()}
    assert seen_trusted == {trusted}
    assert seen_untrusted == {trusted, untrusted}
    b = environments.env_maker(engine, trusted=False).builder
    assert b.envs_dir == home.envs_untrusted and b.toolchains == home.toolchains_untrusted
    assert b.inside and instances.built(b.envs_dir) == [("zephyr", untrusted)]


def test_the_oci_egress_sandbox_has_no_network_of_its_own(tmp_path):
    from types import SimpleNamespace

    from jigworks.home import SandboxConfig
    from jigworks.service.workers.sandbox import Prepared, Sandbox

    sb = Sandbox("podman", SandboxConfig(), tmp_path)
    prep = Prepared(
        "sha256:abc", "img", SimpleNamespace(cli="podman", name="podman", maps_user=False)
    )
    argv = sb.argv(
        prep,
        "jw-env-1",
        ["west", "update"],
        rw=[tmp_path / "envs-untrusted"],
        ro=[tmp_path / "envs-untrusted" / "zephyr" / "abc", tmp_path / "envs"],
        socket_dir=None,
        env={},
        labels={},
        network="egress",
        egress_dir=tmp_path / "eg",
        workdir=tmp_path,
    )
    assert argv[argv.index("--network") + 1] == "none"
    # its working directory is the new environment, in the writable envs-untrusted
    assert not any(a.endswith(":ro") and "envs-untrusted" in a for a in argv), argv
    assert f"{(tmp_path / 'eg').resolve()}:/run/jigworks-egress" in argv
    assert "HTTPS_PROXY=http://127.0.0.1:3128" in argv
    seed = argv[argv.index("sh") + 2]
    # its forwarder: a program of its own (an image without Jigworks), never in the log
    assert (
        "python3 /run/jigworks-egress/forwarder.py /run/jigworks-egress/egress.sock 3128 &" in seed
    )
    assert not any("socketserver" in a for a in argv)
    assert seed.rstrip().endswith('exec "$@"')
