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
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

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
    tmp = out.with_suffix(".tmp")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        for arc, data in files:
            # fixed timestamps: the same package makes the same wheel (and derived image)
            zi = zipfile.ZipInfo(arc, date_time=(2020, 1, 1, 0, 0, 0))
            zi.external_attr = 0o644 << 16
            z.writestr(zi, data)
    tmp.replace(out)
    return out


@dataclass
class Prepared:
    engine: ContainerEngine
    image: str  # the derived image's id
    base: str  # the plan's (or the worker's default) image


class Sandbox:
    def __init__(self, engine: str, cfg: SandboxConfig, home: Path):
        self.engine_name = engine
        self.cfg = cfg
        self.home = home  # the worker's home: wheels are kept under it

    def socket_inside(self, relay_dir: Path) -> str:
        """The relay's socket as the sandbox sees it (``relay_dir`` is mounted there)."""
        return f"{INSIDE_SOCKET_DIR}/coordinator.sock"

    def check(self) -> None:
        """At the worker's start: the engine is there, and rootless."""
        probe = ContainerEngine(ContainerRuntime(image="probe", engine=self.engine_name))  # type: ignore[arg-type]
        if not probe.rootless and not self.cfg.allow_rootful:
            raise SandboxError(
                "sandbox_not_rootless",
                f"{self.engine_name} runs as root here: a sandbox needs a rootless engine "
                "(rootless Podman or Docker)",
            )

    def _allowed(self, image: str) -> None:
        if self.cfg.registries and not any(image.startswith(r) for r in self.cfg.registries):
            raise SandboxError(
                "sandbox_image_refused",
                f"image {image} isn't from a registry this worker allows "
                f"({', '.join(self.cfg.registries)})",
            )

    def prepare(self, runtime_image: str | None) -> Prepared:
        base = runtime_image or self.cfg.default_image
        if not base:
            raise SandboxError(
                "sandbox_needs_image",
                "this job has no runtime image and the worker no sandbox.default_image",
            )
        self._allowed(base)
        try:
            engine = ContainerEngine(ContainerRuntime(image=base, engine=self.engine_name))  # type: ignore[arg-type]
            wheel = own_wheel(self.home / "sandbox")
            image = engine.derive(wheel=wheel)
        except (RuntimeUnavailable, OSError) as e:
            raise SandboxError("sandbox_setup_failed", str(e)) from e
        return Prepared(engine, image, base)

    def argv(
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
        network_admin: bool = False,
        workdir: Path | None = None,
    ) -> list[str]:
        """The engine's command that runs ``inner`` in this attempt's sandbox."""
        from jigworks.station.container import LABEL

        cfg = self.cfg
        e = prep.engine
        argv = [e.cli, "run", "--rm", "--name", name, "--init", "--network", "none"]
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
        if e.maps_user:  # rootful: run as the worker's user, so the mounts stay its own
            argv += ["--user", f"{os.getuid()}:{os.getgid()}"]
        for k, v in sorted(labels.items()):
            argv += ["--label", f"{LABEL}.{k}={v}"]
        for m in sorted({p.resolve() for p in ro} - {p.resolve() for p in rw}):
            argv += ["-v", f"{m}:{m}:ro"]
        for m in sorted({p.resolve() for p in rw}):
            argv += ["-v", f"{m}:{m}"]
        if socket_dir is not None:
            argv += ["-v", f"{socket_dir.resolve()}:{INSIDE_SOCKET_DIR}"]
        for k, v in sorted({"HOME": INSIDE_HOME, **env}.items()):
            argv += ["-e", f"{k}={v}"]
        if workdir is not None:
            argv += ["-w", str(workdir)]
        # HOME is an empty tmpfs, so it's writable on a read-only root: it starts as a copy of
        # the image's own home (a derived image's: the Zephyr SDK's CMake registration), with
        # a ~/.cache (Zephyr caches there only if it exists, else in the read-only ZEPHYR_BASE)
        seed = (
            f'if [ -d {DERIVED_HOME} ]; then cp -a {DERIVED_HOME}/. "$HOME"/ 2>/dev/null; fi; '
            'mkdir -p "$HOME/.cache"; exec "$@"'
        )
        return [*argv, "--entrypoint", "", prep.image, "sh", "-c", seed, "jw-sandbox", *inner]

    def runtime_for(self, runtime: Any) -> Any:
        """An untrusted build's runtime (decision 0015): the plan's image, or this worker's
        default, on the sandbox's engine; ``SandboxError`` if there is none or it's refused."""
        base = runtime.image if runtime is not None else self.cfg.default_image
        if not base:
            raise SandboxError(
                "sandbox_needs_image",
                "this build has no runtime image and the worker no sandbox.default_image",
            )
        self._allowed(base)
        if runtime is not None:
            return runtime.model_copy(update={"engine": self.engine_name})
        return ContainerRuntime(image=base, engine=self.engine_name)  # type: ignore[arg-type]

    def build_wrap(self, labels: dict[str, str]) -> Any:
        """The runner's hook (``BuildContext.sandbox``): a build's command in a sandbox, its
        build dir the only writable mount."""

        def wrap(
            engine: Any,
            image: str,
            argv: list[str],
            cwd: Path,
            env: dict[str, str],
            rw: list[Path],
            ro: list[Path],
            name: str,
        ) -> list[str]:
            return self.argv(
                Prepared(engine, image, image),
                name,
                argv,
                rw=rw,
                ro=[*ro, cwd],
                socket_dir=None,
                env=env,
                labels={**labels, "sandbox": "1"},
                workdir=cwd,
            )

        return wrap
