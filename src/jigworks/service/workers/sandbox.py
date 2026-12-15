"""The sandbox (decision 0015, section 4): a worker runs an untrusted attempt in a container.

One rootless container per attempt, removed when it ends: no network (``--network none``), no
capabilities, a read-only root, tmpfs for ``HOME`` and ``/tmp``, limits on CPU, memory and
processes. Its only way out is a Unix socket the worker relays to the coordinator's station
proxy for this attempt alone (``relay.py``), adding the attempt's token itself: the sandbox
never holds a token, a key or a secret.

The image is the job's runtime image (or the worker's ``sandbox.default_image``) with the
worker's own Jigworks installed, from a wheel of the running package (so a dev build works as a
release does), through the runtime's derived-image mechanism (decision 0008).
"""

from __future__ import annotations

import base64
import hashlib
import importlib.metadata
import os
import tempfile
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol

from jigworks.home import SandboxConfig
from jigworks.plan.models import ContainerRuntime
from jigworks.station.container import DERIVED_HOME, ContainerEngine, RuntimeUnavailable

INSIDE_SOCKET_DIR = "/run/jigworks"  # the relay's socket, as the sandbox sees it
INSIDE_HOME = "/tmp/home"


class SandboxError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def own_wheel(dest: Path) -> Path:
    """A wheel of the running Jigworks (pure Python): its package directory and its metadata,
    so the sandbox gets exactly this version, an editable or a dev install included."""
    import jigworks

    dist = importlib.metadata.distribution("jigworks")
    version = dist.version
    name = f"jigworks-{version}-py3-none-any.whl"
    pkg = Path(next(iter(jigworks.__path__)))
    files: list[tuple[str, bytes]] = []
    for p in sorted(pkg.rglob("*")):
        if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc":
            files.append((f"jigworks/{p.relative_to(pkg).as_posix()}", p.read_bytes()))
    info = f"jigworks-{version}.dist-info"
    metadata = (
        dist.read_text("METADATA") or f"Metadata-Version: 2.1\nName: jigworks\nVersion: {version}\n"
    )
    entry_points = dist.read_text("entry_points.txt")
    files.append((f"{info}/METADATA", metadata.encode()))
    files.append(
        (
            f"{info}/WHEEL",
            b"Wheel-Version: 1.0\nGenerator: jigworks-sandbox\nRoot-Is-Purelib: true\n"
            b"Tag: py3-none-any\n",
        )
    )
    if entry_points:
        files.append((f"{info}/entry_points.txt", entry_points.encode()))
    record = []
    for arc, data in files:
        h = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
        record.append(f"{arc},sha256={h},{len(data)}")
    record.append(f"{info}/RECORD,,")
    files.append((f"{info}/RECORD", ("\n".join(record) + "\n").encode()))
    dest.mkdir(parents=True, exist_ok=True)
    out = dest / name
    # a temporary name of this writer's own: two sandboxes starting at once on a worker each
    # write the wheel, and the same name would let one move the other's file away mid-write
    fd, tmp_name = tempfile.mkstemp(prefix=f".{name}.", suffix=".tmp", dir=dest)
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
            for arc, data in files:
                # fixed timestamps: the same package makes the same wheel (and derived image)
                zi = zipfile.ZipInfo(arc, date_time=(2020, 1, 1, 0, 0, 0))
                zi.external_attr = 0o644 << 16
                z.writestr(zi, data)
        os.chmod(tmp, 0o644)
        tmp.replace(out)  # atomic; the same bytes whoever wins
    finally:
        tmp.unlink(missing_ok=True)
    return out


@dataclass
class Prepared:
    """A job's root filesystem, ready to run in (``Backend.prepare``)."""

    image: str  # what the backend runs: for ``oci``, the derived image's id
    base: str  # the plan's (or the worker's) image, as named
    engine: Any = None  # the backend's own handle (``oci``: its ContainerEngine)


class Backend(Protocol):
    """A way to sandbox (decision 0015, section 6). The worker and the build runner use only
    this; what it promises is the contract there, checked by the conformance suite."""

    name: str

    def check(self) -> None:
        """At the worker's start: it works here, unprivileged; else ``SandboxError``."""
        ...

    def prepare(self, image: str, *, jigworks: bool) -> Prepared:
        """``image``'s root, ready (with this Jigworks in it if ``jigworks``)."""
        ...

    def command(
        self,
        prep: Prepared,
        name: str,
        inner: list[str],
        *,
        rw: list[Path],
        ro: list[Path],
        socket_dir: Path | None,
        env: dict[str, str],
        labels: dict[str, str],
        network: Network = "none",
        network_admin: bool = False,
        workdir: Path | None = None,
        egress_dir: Path | None = None,
        as_user: bool = False,
    ) -> list[str]:
        """A host command that runs ``inner`` in the sandbox ``name`` and exits with it. With
        ``network="egress"``, its way out is the proxy socket in ``egress_dir`` (egress.py).
        ``as_user``: as the worker's own uid, not the sandbox's root (bitbake refuses root)."""
        ...

    def adopt(self, image: str) -> Prepared:
        """An image the build runner already has (it pulls a build's as for a trusted one)."""
        ...

    def register(self, name: str, ledger: Path) -> None:
        """Note sandbox ``name`` in an attempt's ledger before it starts, so the ledger's
        sweep removes it even if the worker is killed."""
        ...

    def describe(self, prep: Prepared) -> dict[str, Any]:
        """What the record says ran it (``environment.sandbox``)."""
        ...


Network = Literal["none", "egress"]


class OciBackend:
    """Section 4's sandbox: a rootless OCI container per job through the Podman or Docker
    CLI, on the engine's default runtime or ``sandbox.runtime`` (``runsc``, ``kata``)."""

    name = "oci"

    def __init__(self, engine: str, cfg: SandboxConfig, home: Path):
        self.engine_name = engine
        self.cfg = cfg
        self.home = home  # the worker's home: wheels are kept under it

    def check(self) -> None:
        probe = ContainerEngine(ContainerRuntime(image="probe", engine=self.engine_name))  # type: ignore[arg-type]
        if not probe.rootless and not self.cfg.allow_rootful:
            raise SandboxError(
                "sandbox_not_rootless",
                f"{self.engine_name} runs as root here: a sandbox needs a rootless engine "
                "(rootless Podman or Docker)",
            )

    def engine(self, image: str) -> ContainerEngine:
        return ContainerEngine(ContainerRuntime(image=image, engine=self.engine_name))  # type: ignore[arg-type]

    def prepare(self, image: str, *, jigworks: bool) -> Prepared:
        try:
            engine = self.engine(image)
            # without Jigworks the engine pulls the image as it starts the container
            derived = engine.derive(wheel=own_wheel(self.home / "sandbox")) if jigworks else image
        except (RuntimeUnavailable, OSError) as e:
            raise SandboxError("sandbox_setup_failed", str(e)) from e
        return Prepared(derived, image, engine)

    def command(
        self,
        prep: Prepared,
        name: str,
        inner: list[str],
        *,
        rw: list[Path],
        ro: list[Path],
        socket_dir: Path | None,
        env: dict[str, str],
        labels: dict[str, str],
        network: Network = "none",
        network_admin: bool = False,
        workdir: Path | None = None,
        egress_dir: Path | None = None,
        as_user: bool = False,
    ) -> list[str]:
        from jigworks.service.workers import egress
        from jigworks.station.container import LABEL

        cfg = self.cfg
        e = prep.engine
        cli = e.cli if e is not None else self.engine_name
        argv = [cli, "run", "--rm", "--name", name, "--init"]
        if cfg.runtime:
            argv += ["--runtime", cfg.runtime]
        # egress too: no network of its own, only the worker's proxy, through its socket
        argv += ["--network", "none"]
        if network == "egress":
            if egress_dir is None:
                raise SandboxError("sandbox_setup_failed", "network egress needs its proxy")
            env = {**env, **egress.proxy_env()}
        argv += ["--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--read-only"]
        if network_admin:  # a simulated ip medium: in the sandbox's own network namespace
            argv += ["--cap-add", "NET_ADMIN", "--device", "/dev/net/tun"]
        argv += ["--pids-limit", str(cfg.pids)]
        if cfg.cpus:
            argv += ["--cpus", f"{cfg.cpus:g}"]
        if cfg.memory:
            argv += ["--memory", cfg.memory, "--memory-swap", cfg.memory]
        for t in ("/tmp", INSIDE_HOME):
            argv += ["--tmpfs", f"{t}:rw,size={cfg.tmpfs},mode=1777"]
        if as_user and cli.endswith("podman") and not (e is not None and e.maps_user):
            # the worker's uid inside too (its mounts writable), with no capability to change it
            argv += ["--userns", "keep-id", "--user", f"{os.getuid()}:{os.getgid()}"]
        elif as_user and not (e is not None and e.maps_user):
            raise SandboxError(
                "sandbox_unsupported",
                f"{e.name if e is not None else cli} can't run a sandbox as the worker's own user "
                "(rootless Docker has no keep-id): an untrusted Yocto build needs Podman",
            )
        elif e is not None and e.maps_user:  # rootful: as the worker's user, so mounts stay its
            argv += ["--user", f"{os.getuid()}:{os.getgid()}"]
        for k, v in sorted(labels.items()):
            argv += ["--label", f"{LABEL}.{k}={v}"]
        writable = {p.resolve() for p in rw}
        # read-only, unless it is or lies in a writable mount (which wins)
        for m in sorted(
            p for p in {p.resolve() for p in ro} if not any(p.is_relative_to(w) for w in writable)
        ):
            argv += ["-v", f"{m}:{m}:ro"]
        for m in sorted({p.resolve() for p in rw}):
            argv += ["-v", f"{m}:{m}"]
        if socket_dir is not None:
            argv += ["-v", f"{socket_dir.resolve()}:{INSIDE_SOCKET_DIR}"]
        if network == "egress" and egress_dir is not None:
            argv += ["-v", f"{egress_dir.resolve()}:{egress.INSIDE_DIR}"]
        for k, v in sorted({"HOME": INSIDE_HOME, **env}.items()):
            argv += ["-e", f"{k}={v}"]
        if workdir is not None:
            argv += ["-w", str(workdir)]
        # HOME is an empty tmpfs, so it's writable on a read-only root: it starts as a copy of
        # the image's own home (a derived image's: the Zephyr SDK's CMake registration), with
        # a ~/.cache (Zephyr caches there only if it exists, else in the read-only ZEPHYR_BASE).
        # The image's entrypoint stays, as for a trusted container build: the ESP-IDF image's
        # sets up idf.py, then runs this. (Images come only from registries the worker allows.)
        seed = (
            f'if [ -d {DERIVED_HOME} ]; then cp -a {DERIVED_HOME}/. "$HOME"/ 2>/dev/null; fi; '
            'mkdir -p "$HOME/.cache"; '
        )
        if network == "egress":
            # the forwarder to the proxy's socket, listening before the job starts
            sock = f"{egress.INSIDE_DIR}/egress.sock"
            seed += (
                f"python3 {egress.INSIDE_DIR}/{egress.FORWARDER} {sock} {egress.INSIDE_PORT} & "
                "i=0; while [ $i -lt 50 ] && ! python3 -c 'import socket; "
                f'socket.create_connection(("127.0.0.1", {egress.INSIDE_PORT}), 1)'
                "' 2>/dev/null; do i=$((i+1)); sleep 0.1; done; "
            )
        seed += 'exec "$@"'
        return [*argv, prep.image, "sh", "-c", seed, "jw-sandbox", *inner]

    def adopt(self, image: str) -> Prepared:
        try:
            return Prepared(image, image, self.engine(image))
        except RuntimeUnavailable as e:
            raise SandboxError("sandbox_setup_failed", str(e)) from e

    def register(self, name: str, ledger: Path) -> None:
        from jigworks.station import children

        children.register_container(name, self.engine("probe").cli, ledger)

    def describe(self, prep: Prepared) -> dict[str, Any]:
        out = {"backend": self.name, "image": prep.base, "id": prep.image}
        if prep.engine is not None:
            out["engine"] = prep.engine.name
        if self.cfg.runtime:
            out["runtime"] = self.cfg.runtime
        return out


BACKENDS = {"podman": "oci", "docker": "oci"}  # --sandbox NAME -> backend


def backend(name: str, cfg: SandboxConfig, home: Path) -> Backend:
    if BACKENDS.get(name) == "oci":
        return OciBackend(name, cfg, home)
    raise SandboxError("sandbox_unknown", f"no sandbox backend {name!r} (podman, docker)")


class Sandbox:
    """A worker's sandbox: which image a job gets, and its backend that runs it."""

    def __init__(self, name: str, cfg: SandboxConfig, home: Path, backend_: Backend | None = None):
        self.cfg = cfg
        self.backend: Backend = backend_ or backend(name, cfg, home)
        self.engine_name = name

    def socket_inside(self, relay_dir: Path) -> str:
        """The relay's socket as the sandbox sees it (``relay_dir`` is mounted there)."""
        return f"{INSIDE_SOCKET_DIR}/coordinator.sock"

    def check(self) -> None:
        self.backend.check()

    def image_for(self, runtime_image: str | None, system: str | None = None) -> str:
        """The plan's runtime image, else this worker's for the build's system, else its
        default; refused unless from an allowed registry."""
        image = runtime_image or (self.cfg.images.get(system) if system else None)
        image = image or self.cfg.default_image
        if not image:
            raise SandboxError(
                "sandbox_needs_image",
                "this job has no runtime image and the worker no sandbox image for it "
                f"(sandbox.images{'.' + system if system else ''} or sandbox.default_image)",
            )
        if self.cfg.registries and not any(image.startswith(r) for r in self.cfg.registries):
            raise SandboxError(
                "sandbox_image_refused",
                f"image {image} isn't from a registry this worker allows "
                f"({', '.join(self.cfg.registries)})",
            )
        return image

    def prepare(self, runtime_image: str | None) -> Prepared:
        """A test attempt's root: the image, with this Jigworks in it."""
        return self.backend.prepare(self.image_for(runtime_image), jigworks=True)

    def argv(self, prep: Prepared, name: str, inner: list[str], **kw: Any) -> list[str]:
        return self.backend.command(prep, name, inner, **kw)

    def runtime_for(self, runtime: Any, system: str | None = None) -> Any:
        """An untrusted build's runtime (decision 0015): the plan's image, or this worker's
        for the system; ``SandboxError`` if there is none or it's refused. The build runner
        pulls it as for a trusted container build."""
        image = self.image_for(runtime.image if runtime is not None else None, system)
        if runtime is not None:
            return runtime.model_copy(update={"engine": self.engine_name})
        return ContainerRuntime(image=image, engine=self.engine_name)  # type: ignore[arg-type]

    def build_wrap(self, labels: dict[str, str], coordinator: str | None = None) -> BuildSandbox:
        """The runner's hook (``BuildContext.sandbox``): a build's command in a sandbox, its
        build dir the only writable mount."""
        return BuildSandbox(self, labels, coordinator)


class BuildSandbox:
    """``BuildContext.sandbox``: ``(image, argv, cwd, env, rw, ro, name, **kw) -> (command,
    what ran it)``; ``egress(log)`` is the proxy a fetch step goes out through."""

    def __init__(self, sb: Sandbox, labels: dict[str, str], coordinator: str | None):
        self.sb = sb
        self.labels = labels
        self.coordinator = coordinator

    def __call__(
        self,
        image: str,
        argv: list[str],
        cwd: Path,
        env: dict[str, str],
        rw: list[Path],
        ro: list[Path],
        name: str,
        *,
        network: Network = "none",
        egress_dir: Path | None = None,
        as_user: bool = False,
    ) -> tuple[list[str], dict[str, Any]]:
        prep = self.sb.backend.adopt(image)
        cmd = self.sb.argv(
            prep,
            name,
            argv,
            rw=rw,
            ro=[*ro, cwd],
            socket_dir=None,
            env=env,
            labels={**self.labels, "sandbox": "1"},
            workdir=cwd,
            network=network,
            egress_dir=egress_dir,
            as_user=as_user,
        )
        return cmd, self.sb.backend.describe(prep)

    @contextmanager
    def egress(self, log: Path) -> Iterator[Path]:
        """The egress proxy for one step, logging to ``log``: yields its socket's directory."""
        import shutil
        import tempfile

        from jigworks.service.workers.egress import EgressProxy

        tmp = Path(tempfile.mkdtemp(prefix="jw-egress-", dir="/tmp"))  # a socket's path is short
        try:
            with EgressProxy(tmp / "egress.sock", log, deny=_host_addresses(self.coordinator)):
                yield tmp
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


def _host_addresses(url: str | None) -> list[str]:
    """The addresses ``url``'s host resolves to (the egress proxy refuses them)."""
    import socket
    from urllib.parse import urlsplit

    host = urlsplit(url).hostname if url else None
    if not host:
        return []
    try:
        return sorted({str(i[4][0]) for i in socket.getaddrinfo(host, None)})
    except OSError:
        return []


def preparer(
    sb: Sandbox, *, rw: list[Path], ro: list[Path], labels: dict[str, str], coordinator: str | None
) -> Any:
    """``Builder.sandboxed`` for an untrusted run (decision 0015): each command of an
    environment's preparation in its own sandbox, ``egress`` through a proxy of its own,
    writing only ``rw`` (the untrusted environments' directories), reading ``ro``."""
    import secrets
    import shutil
    import subprocess
    import tempfile

    from jigworks.service.workers.egress import EgressProxy
    from jigworks.station import children

    deny = _host_addresses(coordinator)

    def run(
        system: str, argv: list[str], cwd: Path, env: dict[str, str], log: Path, timeout: float
    ) -> int:
        prep = sb.backend.prepare(sb.image_for(None, system), jigworks=True)
        for d in rw:
            d.mkdir(parents=True, exist_ok=True)
        seen = [p for p in ro if p.exists()]
        tmp = Path(tempfile.mkdtemp(prefix="jw-egress-", dir="/tmp"))  # a socket's path is short
        name = f"jw-env-{secrets.token_hex(6)}"
        ledger = tmp / "ledger.jsonl"
        try:
            with EgressProxy(tmp / "egress.sock", log, deny=deny):
                cmd = sb.backend.command(
                    prep,
                    name,
                    argv,
                    rw=rw,
                    ro=[*seen, cwd],
                    socket_dir=None,
                    env=env,
                    labels={**labels, "sandbox": "1", "environment": "1"},
                    network="egress",
                    workdir=cwd,
                    egress_dir=tmp,
                )
                sb.backend.register(name, ledger)
                with log.open("a") as out:
                    return subprocess.run(
                        cmd, stdout=out, stderr=subprocess.STDOUT, timeout=timeout, check=False
                    ).returncode
        finally:
            children.sweep(ledger)  # on a timeout: the container too
            shutil.rmtree(tmp, ignore_errors=True)

    return run
