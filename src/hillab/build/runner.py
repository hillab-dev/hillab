"""Run one build job and write its build record."""

from __future__ import annotations

import glob
import hashlib
import os
import re
import shlex
import shutil
import subprocess
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any

from hillab.build import size
from hillab.build.artifacts import ArtifactBlobs
from hillab.build.systems import environment_kind_of, idf_command, system_for, zephyr_path_maps
from hillab.plan.models import Build, ContainerRuntime, Plan
from hillab.records.models import (
    DiagnosisRecord,
    MeasurementRecord,
    PhaseRecord,
    TestRecord,
)
from hillab.util import hostos
from hillab.util.timefmt import iso

if TYPE_CHECKING:
    from hillab.station.container import ContainerEngine


@dataclass
class BuildContext:
    plan: Plan
    plan_root: Path
    store: ArtifactBlobs
    work: Path  # home/work
    run_id: str
    job_id: str
    attempt: int
    attempt_dir: Path
    environment: dict[str, str]
    timeout_s: float
    base_env: dict[str, str] | None = None  # util/env.run_env; None: this process's environment
    runtime: ContainerRuntime | None = None  # None: on the host (decision 0008)
    workspace: Path | None = None  # Zephyr: the chosen environment's west workspace (0010)
    home_root: Path | None = None  # Yocto's caches live under it (default: work's parent)
    cpus: float | None = None  # this machine's share for a build (config.yaml builds:)
    memory: str | None = None
    accept_licenses: tuple[str, ...] = ()  # config.yaml builds.accept_licenses (decision 0012)
    source: str | None = None  # the plan's name when its path isn't one (yocto.work_dir)
    # an untrusted build on a sandboxed worker (decision 0015): with ``runtime``, its command
    # in the sandbox: a remote.sandbox.BuildSandbox, (image, argv, cwd, env, rw, ro, name,
    # **kw) -> (command, what ran it), and its egress(log) for a fetch step
    sandbox: Any = None
    # an untrusted Yocto build's mirrors: the trusted downloads/ and sstate/ (their parent)
    yocto_mirrors: Path | None = None
    # a trusted build's secrets (decision 0016): secrets.deliver.Delivered, never a sandbox's.
    # On the host their variables; in a container -e NAME and the files read-only
    secrets: Any = None


def _secret_env(ctx: BuildContext, container: bool) -> dict[str, str]:
    """The variables a build's secrets add to its client process (values included)."""
    sec = ctx.secrets
    if sec is None or ctx.sandbox is not None:
        return {}
    from hillab.secrets.deliver import CONTAINER_DIR, ENV_DIR

    env = dict(sec.env)
    if container and sec.dir is not None:
        env[ENV_DIR] = CONTAINER_DIR
    return env


def _secret_mounts(ctx: BuildContext) -> dict[str, Any]:
    """For ``run_argv``: the secrets' names (-e NAME) and their files, read-only."""
    sec = ctx.secrets
    if sec is None or ctx.sandbox is not None or not sec.names:
        return {}
    from hillab.secrets.deliver import mount_args

    return mount_args(sec)


def _preexec(ctx: BuildContext) -> Any:
    from hillab.secrets.deliver import preexec

    return preexec(ctx.secrets is not None and bool(ctx.secrets.names))


def build_command(
    build: Build,
    target: str,
    build_dir: Path,
    source: Path,
    plan_root: Path | None = None,
    workspace: Path | None = None,
    settings: Any = None,
) -> list[str] | str:
    """The build system's command for the target, or the plan's ``build.command`` (run through
    the shell). ``settings``: the build's ``with:``, checked (``build_settings``)."""
    if build.command is not None:
        return build.command
    return system_for(build).command(
        build,
        target,
        build_dir,
        source,
        plan_root=plan_root,
        workspace=workspace,
        settings=settings,
    )


def build_settings(build: Build) -> tuple[Any, str | None]:
    """(settings, problem): the build's ``with:`` checked against its system's ``Settings``
    here, where it builds (decision 0032). ``hillab check`` reported any error before the run;
    a worker whose system differs from the coordinator's finds it here."""
    from hillab.plan import extension_settings as ext

    if build.command is not None:
        return None, None
    checked = ext.check(system_for(build), build.with_)
    if not checked.ok:
        loc, msg = checked.errors[0]
        return None, f"build system {build.system!r}: {ext.describe(loc, msg)}"
    return checked.settings, None


def artifact_patterns(build: Build) -> list[str]:
    return (
        list(build.artifacts)
        if build.artifacts is not None
        else [*system_for(build).default_artifacts]
    )


def _collect_artifacts(build: Build, build_dir: Path, source: Path) -> dict[str, Path]:
    files: dict[str, Path] = {}
    for pattern in artifact_patterns(build):
        for match in sorted(glob.glob(str(build_dir / pattern), recursive=True)):
            p = Path(match)
            if p.is_file():
                files[p.relative_to(build_dir).as_posix()] = p
    if build.command is None:
        for name, p in system_for(build).extra_files(build_dir, source).items():
            files.setdefault(name, p)
    return files


def _measurement(name: str, value: float | int | None, unit: str) -> MeasurementRecord:
    return MeasurementRecord(
        name=name,
        value=value,
        unit=unit,
        display_unit=unit,
        outcome="pass" if value is not None else "unset",
    )


def retained_build_dir(work: Path, artifact: str) -> Path:
    return work / "builds" / artifact.removeprefix("sha256:")[:16]


def prune_build_dirs(work: Path, keep: int) -> None:
    root = work / "builds"
    if not root.exists():
        return
    dirs = sorted(
        (d for d in root.iterdir() if d.is_dir() and not d.name.startswith("tmp-")),
        key=lambda d: d.stat().st_mtime,
        reverse=True,
    )
    for d in dirs[keep:]:
        shutil.rmtree(d, ignore_errors=True)


def run_build(ctx: BuildContext, build: Build, target: str) -> TestRecord:
    started = iso()
    t0 = time.monotonic()
    attachments_dir = ctx.attempt_dir / "attachments"
    attachments_dir.mkdir(parents=True, exist_ok=True)
    log_path = attachments_dir / "build.log"
    source = (ctx.plan_root / build.source).resolve()
    if build.system == "yocto" and build.command is None:
        from hillab.build import yocto

        # an untrusted build (decision 0015): a work dir apart from the trusted ones, and its
        # old ones go after a few days
        root = ctx.work
        if ctx.sandbox is not None:
            root = ctx.work / "untrusted"
            yocto.prune_untrusted(ctx.work)
        d = yocto.work_dir(root, ctx.plan_root, build.id, target, ctx.source)
        with yocto.locked(d):
            return _run_yocto(ctx, build, target, d, started, t0, log_path)
    with _build_dir(ctx, build, target, source) as tmp_dir:
        return _run_build(ctx, build, target, source, tmp_dir, started, t0, log_path)


@contextmanager
def _build_dir(ctx: BuildContext, build: Build, target: str, source: Path) -> Iterator[Path]:
    """Where the build runs. Compilers write the build directory's path into the binary (debug
    info, generated include paths), so the same source built in a new directory each time gives
    a different artifact, and a seeded simulation could never replay. The directory is stable
    for a (plan, build, target), locked while in use; when another job holds it, the job's own."""
    root = ctx.work / "builds"
    root.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(f"{ctx.plan_root.resolve()}\0{build.id}\0{target}".encode()).hexdigest()
    lock = (root / f"tmp-{key[:16]}.lock").open("a", encoding="utf-8")
    try:
        if hostos.lock(lock.fileno(), blocking=False):
            tmp_dir = root / f"tmp-{key[:16]}"
        else:
            lock.close()
            lock = None
            tmp_dir = root / f"tmp-{ctx.job_id}-{ctx.attempt}"
        shutil.rmtree(tmp_dir, ignore_errors=True)
        tmp_dir.mkdir(parents=True)
        try:
            yield tmp_dir
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)  # gone already when it was kept
    finally:
        if lock is not None:
            lock.close()


def _run_build(
    ctx: BuildContext,
    build: Build,
    target: str,
    source: Path,
    tmp_dir: Path,
    started: str,
    t0: float,
    log_path: Path,
) -> TestRecord:
    settings, bad_settings = build_settings(build)
    cmd: list[str] | str = (
        []
        if bad_settings
        else build_command(build, target, tmp_dir, source, ctx.plan_root, ctx.workspace, settings)
    )
    base = dict(os.environ if ctx.base_env is None else ctx.base_env)
    if isinstance(cmd, list) and base.get("HILLAB_WEST") and Path(cmd[0]).name == "west":
        cmd = [base["HILLAB_WEST"], *cmd[1:]]  # a built environment's own west (decision 0010)
    own = {
        **ctx.plan.defaults.env,
        "HILLAB_TARGET": target,
        "HILLAB_BUILD_DIR": str(tmp_dir),
        "HILLAB_SOURCE": str(source),
        "HILLAB_BUILD_ID": build.id,
    }
    system = system_for(build) if build.command is None else None
    if system is not None:
        # what the build system adds, on top of what's already set
        added = system.environment(dict(base) | own)
        own |= {k: v for k, v in added.items() if base.get(k) != v or k in own}
        if system.name == "zephyr":
            # the path maps of its command, for what EXTRA_CFLAGS doesn't reach: native_sim's
            # runner, built by its own Makefile, which takes this from the environment
            maps = zephyr_path_maps(tmp_dir, source, ctx.plan_root, ctx.workspace)
            own["NSI_BUILD_C_OPTIONS"] = " ".join(
                [base.get("NSI_BUILD_C_OPTIONS", "")]
                + [f"-ffile-prefix-map={p}={to}" for p, to in maps.items()]
            ).strip()
    env = base | own | _secret_env(ctx, container=False)
    record = TestRecord(
        kind="build",
        test_id=f"{ctx.plan.name}/build:{build.id}",
        job_id=ctx.job_id,
        attempt=ctx.attempt,
        run_id=ctx.run_id,
        target=target,
        runner=system.runner if system is not None else "command",
        status="passed",
        started_at=started,
        environment=dict(ctx.environment),
        attachments=["attachments/build.log"],
    )
    phase = PhaseRecord(name="build", started_at=started)
    record.phases.append(phase)
    if bad_settings:
        return _broken(record, phase, bad_settings, "bad_settings", t0)

    cwd = ctx.plan_root if system is None else system.cwd(ctx.plan_root, source)
    kind = environment_kind_of(system)
    if kind is not None and kind.runs_in_workspace and ctx.workspace is not None:
        cwd = ctx.workspace  # it runs in the chosen environment's workspace (west)
    container = None
    if ctx.runtime is not None:
        from hillab.station.container import ContainerEngine, RuntimeUnavailable, owner_labels

        try:
            engine = ContainerEngine(ctx.runtime)
        except RuntimeUnavailable as e:
            return _broken(record, phase, str(e), "runtime_unavailable", t0)
        container = f"hl-build-{ctx.job_id}-{ctx.attempt}".lower()
        record.environment["runtime"] = ctx.runtime.image
        requirements = _workspace_requirements(build, base, cwd)
        if requirements is not None:
            # the workspace's Python packages (decision 0008): the consumer adds them
            try:
                record.environment["runtime.image"] = engine.with_requirements(requirements)
            except RuntimeUnavailable as e:
                return _broken(record, phase, str(e), "runtime_unavailable", t0)
        # inside: only the build's own variables (the host's PATH or HOME mean nothing there);
        # the tool by name, as the image has it; the paths it touches mounted where they are
        inner = dict(own)
        if base.get("ZEPHYR_BASE"):
            inner["ZEPHYR_BASE"] = base["ZEPHYR_BASE"]
        argv = ["sh", "-c", cmd] if isinstance(cmd, str) else [Path(cmd[0]).name, *cmd[1:]]
        mounts = {ctx.plan_root, source, tmp_dir, cwd}
        if is_bsim_target(target):
            # BabbleSim, built in the runtime from the workspace's sources (decision 0008)
            components = bsim_components(base, cwd)
            if components is None:
                return _broken(record, phase, NO_BSIM_SOURCES, "runtime_unavailable", t0)
            try:
                out = engine.babblesim(components, bsim_runtime_root(components, ctx.work))
            except RuntimeUnavailable as e:
                return _broken(record, phase, str(e), "runtime_unavailable", t0)
            inner["BSIM_OUT_PATH"] = str(out)
            inner["BSIM_COMPONENTS_PATH"] = str(components)
            mounts.add(out)
            record.environment["runtime.bsim"] = out.name
        if inner.get("ZEPHYR_BASE"):
            mounts.add(Path(inner["ZEPHYR_BASE"]).parent)  # the west workspace
        if ctx.sandbox is not None:
            # no network, no capabilities, a read-only root; writable: its build dir only
            if argv[0] == "west" and inner.get("ZEPHYR_BASE"):
                # the workspace is read-only: told where Zephyr is, west doesn't try to
                # remember it in .west/config (it does the first time it builds there)
                argv = ["west", "-z", inner["ZEPHYR_BASE"], *argv[1:]]
            cmd, ran = ctx.sandbox(
                record.environment.get("runtime.image") or ctx.runtime.image,
                argv,
                cwd,
                inner,
                [tmp_dir],
                sorted(m for m in mounts if m != tmp_dir),
                container,
            )
            record.environment["sandbox"] = {**ran, "image": ctx.runtime.image}
        else:
            sec = _secret_mounts(ctx)
            cmd = engine.run_argv(
                argv,
                cwd=cwd,
                env=[*inner, *sec.get("env", [])],
                mounts=mounts,
                labels={**owner_labels(), "job": ctx.job_id},
                name=container,
                ro_mounts=sec.get("ro_mounts"),
            )
        # the client passes them on (-e NAME)
        env = base | inner | _secret_env(ctx, container=True)
    elif isinstance(cmd, list):
        cmd = idf_command(cmd, env)
    shell = isinstance(cmd, str)
    printable = cmd if shell else shlex.join(cmd)
    with log_path.open("w", encoding="utf-8") as log:
        log.write(f"$ {printable}\n")
        log.flush()
        try:
            proc = subprocess.run(
                cmd,
                shell=shell,
                cwd=cwd,
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
                timeout=ctx.timeout_s,
                check=False,
                preexec_fn=_preexec(ctx),
            )
            rc: int | None = proc.returncode
        except subprocess.TimeoutExpired:
            rc = None
        except FileNotFoundError as e:
            log.write(f"\n{e}\n")
            rc = 127
        finally:
            if container is not None:
                # a client killed by the timeout leaves its container running
                engine.remove(container)  # pyright: ignore[reportPossiblyUnboundVariable]
    elapsed = time.monotonic() - t0
    log_text = log_path.read_text(errors="replace", encoding="utf-8")

    if rc != 0:
        if rc is None:
            msg = f"build timed out after {ctx.timeout_s:.0f}s"
            diag = DiagnosisRecord(code="build_timeout", kind="code", message=msg, phase="build")
        elif rc == 127:
            msg = (
                "build command not found"
                if system is None or not system.tool_name
                else f"build command not found (is {system.tool_name} on PATH?)"
            )
            diag = DiagnosisRecord(
                code="build_tool_missing", kind="test", message=msg, phase="build"
            )
        else:
            msg = f"build failed with exit code {rc}"
            reason = _error_line(log_text)
            if reason:
                msg += f": {reason}"
            diag = DiagnosisRecord(code="build_failed", kind="code", message=msg, phase="build")
        record.status = "broken" if diag.kind == "test" else "failed"
        record.message = msg
        record.diagnoses.append(diag)
        phase.result = "fail"
        phase.message = msg
        phase.duration_ms = int(elapsed * 1000)
        phase.measurements.append(_measurement("build_time", elapsed, "s"))
        record.duration_ms = phase.duration_ms
        shutil.rmtree(tmp_dir, ignore_errors=True)
        return record

    files = _collect_artifacts(build, tmp_dir, source)
    if system is not None:
        rom, ram, source_kind = system.sizes(log_text, tmp_dir, files)
    else:
        elf = next((p for rel, p in files.items() if rel.endswith(".elf")), None)
        rom, ram, source_kind = size.measure(log_text, elf)
    meta: dict[str, object] = {"build": build.id, "target": target, "size_source": source_kind}
    if target.startswith("qemu") or (tmp_dir / "qemu-command.json").exists():
        from hillab.station.providers.qemu import capture_qemu_command

        qemu_cmd = capture_qemu_command(tmp_dir)
        if qemu_cmd:
            meta["qemu_command"] = qemu_cmd
    if not files:
        msg = f"build produced none of the declared artifacts {artifact_patterns(build)}"
        record.status = "broken"
        record.message = msg
        record.diagnoses.append(
            DiagnosisRecord(code="no_artifacts", kind="test", message=msg, phase="build")
        )
        phase.result = "fail"
        phase.message = msg
    else:
        artifact, manifest = ctx.store.put_build(files, meta)
        record.artifact = artifact
        record.artifacts = manifest
        keep = retained_build_dir(ctx.work, artifact)
        _keep_build_dir(tmp_dir, keep)
        record.environment["build_dir"] = str(keep)
    phase.measurements += [
        _measurement("rom_bytes", rom, "B"),
        _measurement("ram_bytes", ram, "B"),
        _measurement("build_time", round(elapsed, 3), "s"),
    ]
    phase.duration_ms = int(elapsed * 1000)
    record.duration_ms = phase.duration_ms
    return record


def _keep_build_dir(tmp_dir: Path, keep: Path) -> None:
    """Move a finished build directory to the place its artifact hash names. The same artifact
    means the same contents, so when another build of it got there first (even at the same
    moment, between our check and our rename) its directory is kept and ours removed."""
    if not keep.exists():
        try:
            tmp_dir.rename(keep)
            return
        except OSError:
            if not keep.is_dir():
                raise
    shutil.rmtree(tmp_dir, ignore_errors=True)
    os.utime(keep)


def _new_record(
    ctx: BuildContext, build: Build, target: str, started: str, runner: str
) -> tuple[TestRecord, PhaseRecord]:
    record = TestRecord(
        kind="build",
        test_id=f"{ctx.plan.name}/build:{build.id}",
        job_id=ctx.job_id,
        attempt=ctx.attempt,
        run_id=ctx.run_id,
        target=target,
        runner=runner,
        status="passed",
        started_at=started,
        environment=dict(ctx.environment),
        attachments=["attachments/build.log"],
    )
    phase = PhaseRecord(name="build", started_at=started)
    record.phases.append(phase)
    return record, phase


def _run_yocto(
    ctx: BuildContext,
    build: Build,
    target: str,
    work: Path,
    started: str,
    t0: float,
    log_path: Path,
) -> TestRecord:
    """A kas build in its persistent work dir (decision 0011; see ``build/yocto.py``)."""
    from hillab.build import yocto

    system = yocto.Yocto()
    record, phase = _new_record(ctx, build, target, started, system.runner)
    home_root = ctx.home_root or ctx.work.parent
    sandbox = ctx.sandbox
    downloads, sstate = yocto.caches(home_root, untrusted=sandbox is not None)
    trusted_caches = (
        (ctx.yocto_mirrors / "downloads", ctx.yocto_mirrors / "sstate")
        if ctx.yocto_mirrors is not None
        else yocto.caches(home_root)
    )
    for d in (downloads, sstate, work / "build"):
        d.mkdir(parents=True, exist_ok=True)
    # an untrusted build reads the trusted caches as mirrors, through read-only mounts
    mirrors = tuple(c for c in trusted_caches if c.is_dir()) if sandbox is not None else ()
    yocto.write_site_conf(
        work / "build",
        ctx.cpus,
        ctx.accept_licenses,
        mirrors=trusted_caches if len(mirrors) == 2 else None,
    )
    if ctx.accept_licenses:
        record.environment["accepted_licenses"] = ",".join(sorted(ctx.accept_licenses))
    kasfile = system.command(build, target, work, ctx.plan_root, ctx.plan_root)[2]
    own = {
        **ctx.plan.defaults.env,
        **system.kas_env(build, target, work, home_root),
        "HILLAB_TARGET": target,
        "HILLAB_BUILD_DIR": str(work / "build"),
        "HILLAB_BUILD_ID": build.id,
        # kas finds the kas file's own layers relative to the git repo holding it, or, outside
        # one, to the kas file's directory. A plan is built from its own directory (an agent
        # gets only that), so stop git at the plan root: always the kas file's directory.
        "GIT_CEILING_DIRECTORIES": str(ctx.plan_root),
    }
    if sandbox is not None:  # its own caches, never the ones trusted builds write
        own |= {"DL_DIR": str(downloads), "SSTATE_DIR": str(sstate)}
    base = dict(os.environ if ctx.base_env is None else ctx.base_env)
    engine = None
    if ctx.runtime is not None:
        from hillab.station.container import ContainerEngine, RuntimeUnavailable

        try:
            engine = ContainerEngine(ctx.runtime)
        except RuntimeUnavailable as e:
            return _broken(record, phase, str(e), "runtime_unavailable", t0)
        record.environment["runtime"] = ctx.runtime.image
    mounts = {ctx.plan_root, work, downloads, sstate}
    yocto.write_build_info(
        work,
        kas=kasfile,
        plan_root=ctx.plan_root,
        env=own,
        mounts=mounts,
        cpus=ctx.cpus,
        memory=ctx.memory,
    )

    def argv(kas_args: list[str], name: str, egress_dir: Path | None = None) -> list[str]:
        if sandbox is not None:
            assert ctx.runtime is not None
            # as the worker's own user (bitbake refuses root); the kas image's entrypoint
            # runs the command; writable: its work dir and the untrusted caches only
            cmd, ran = sandbox(
                ctx.runtime.image,
                ["kas", *kas_args] if kas_args[0] != "sh" else kas_args,
                ctx.plan_root,
                own,
                [work, downloads, sstate],
                list(mirrors),
                name,
                network="egress" if egress_dir is not None else "none",
                egress_dir=egress_dir,
                as_user=True,
            )
            record.environment["sandbox"] = {**ran, "image": ctx.runtime.image}
            return cmd
        if engine is None:
            return ["kas", *kas_args]
        # the kas image's entrypoint runs kas with these arguments
        from hillab.station.container import owner_labels

        sec = _secret_mounts(ctx)
        return engine.run_argv(
            kas_args,
            cwd=ctx.plan_root,
            env=[*own, *sec.get("env", [])],
            mounts=mounts,
            labels={**owner_labels(), "job": ctx.job_id},
            name=name,
            entry_user=True,
            cpus=ctx.cpus,
            memory=ctx.memory,
            ro_mounts=sec.get("ro_mounts"),
        )

    env = base | own | _secret_env(ctx, container=engine is not None)
    deadline = t0 + ctx.timeout_s
    name = f"hl-build-{ctx.job_id}-{ctx.attempt}".lower()
    rc: int | None = 0
    log_path.write_text("", encoding="utf-8")
    # append only: the egress proxy writes its lines into this log too
    with log_path.open("a", encoding="utf-8") as log:
        if sandbox is not None:
            # the layers and every source, through the egress proxy; then the build, offline
            log.write(
                "# an untrusted build: fetching through the egress proxy, then building "
                "with no network (decision 0015)\n"
            )
            log.flush()
            with sandbox.egress(log_path) as egress_dir:
                cmd = argv(
                    ["sh", "-c", yocto.FETCH, "hl-fetch", kasfile], f"{name}-fetch", egress_dir
                )
                log.write(f"$ {shlex.join(cmd)}\n")
                log.flush()
                rc = _run_logged(cmd, ctx.plan_root, env, log, deadline, engine, f"{name}-fetch")
            log.flush()
            if rc != 0:
                log.write(f"\n# fetching failed (exit {rc})\n")
    with log_path.open("a", encoding="utf-8") as log:
        for attempt in (1, 2) if rc == 0 else ():
            # what a build killed before this one left half-written goes first (yocto.py)
            marker = work / yocto.MARKER
            if marker.exists():
                last = work / yocto.LAST_LOG
                recipes = yocto.unfinished_recipes(
                    last.read_text(errors="replace", encoding="utf-8") if last.exists() else ""
                )
                if recipes:
                    log.write(
                        f"# the last build here was interrupted: cleaning {' '.join(recipes)}\n"
                    )
                    log.flush()
                    clean = argv(
                        ["shell", kasfile, "-c", f"bitbake -c clean {' '.join(recipes)}"],
                        f"{name}-clean",
                    )
                    rc = _run_logged(
                        clean, ctx.plan_root, env, log, deadline, engine, name, _preexec(ctx)
                    )
                    if rc != 0:
                        break
            marker.write_text(str(log_path), encoding="utf-8")
            start = log.tell()
            cmd = argv(["build", kasfile], name)
            log.write(f"$ {shlex.join(cmd)}\n")
            log.flush()
            rc = _run_logged(cmd, ctx.plan_root, env, log, deadline, engine, name, _preexec(ctx))
            log.flush()
            _save_last_log(log_path, start, work / yocto.LAST_LOG, _redactor(ctx))
            if rc == 0:
                marker.unlink(missing_ok=True)
                lock = _kas_lock(
                    argv(["dump", "--lock", kasfile], f"{name}-lock"),
                    ctx.plan_root,
                    env,
                    log,
                    engine,
                    f"{name}-lock",
                )
                if lock is not None:
                    (log_path.parent / "kas.lock.yml").write_text(lock, encoding="utf-8")
                    record.attachments.append("attachments/kas.lock.yml")
                    digest = hashlib.sha256(lock.encode()).hexdigest()
                    record.environment["kas.lock"] = f"sha256:{digest}"
                    for repo, commit in yocto.lock_commits(lock).items():
                        record.environment[f"layer.{repo}"] = commit
                break
            if rc in yocto.INTERRUPTED and attempt == 1 and time.monotonic() < deadline:
                log.write(f"\n# the build was interrupted (exit {rc}): retrying once\n")
                continue
            if rc not in yocto.INTERRUPTED and rc is not None:
                marker.unlink(missing_ok=True)  # it ended on its own: nothing half-written
            break
    elapsed = time.monotonic() - t0
    log_text = log_path.read_text(errors="replace", encoding="utf-8")
    record.environment["build_dir"] = str(work)
    if rc != 0:
        if rc is None:
            msg = f"build timed out after {ctx.timeout_s:.0f}s"
            diag = DiagnosisRecord(code="build_timeout", kind="code", message=msg, phase="build")
        elif rc == 127:
            msg = "build command not found (is kas on PATH?)"
            diag = DiagnosisRecord(
                code="build_tool_missing", kind="test", message=msg, phase="build"
            )
        elif rc in yocto.INTERRUPTED:
            msg = f"build interrupted twice (exit {rc})"
            diag = DiagnosisRecord(
                code="build_interrupted", kind="test", message=msg, phase="build"
            )
        elif lic := yocto.license_needed(log_text):
            msg = (
                f"the build needs {lic} accepted on this machine: its owner adds it to "
                f"config.yaml (builds: {{accept_licenses: [{lic}]}}) after reading it"
            )
            diag = DiagnosisRecord(
                code="license_not_accepted", kind="test", message=msg, phase="build"
            )
        else:
            msg = f"build failed with exit code {rc}"
            reason = _bitbake_error(log_text) or _error_line(log_text)
            if reason:
                msg += f": {reason}"
            diag = DiagnosisRecord(code="build_failed", kind="code", message=msg, phase="build")
        record.status = "broken" if diag.kind == "test" else "failed"
        record.message = phase.message = msg
        record.diagnoses.append(diag)
        phase.result = "fail"
        phase.duration_ms = record.duration_ms = int(elapsed * 1000)
        phase.measurements.append(_measurement("build_time", round(elapsed, 3), "s"))
        return record
    files = yocto.collect(system.deploy_dir(work, target), artifact_patterns(build))
    if not files:
        msg = f"build produced none of the declared artifacts {artifact_patterns(build)}"
        record.status = "broken"
        record.message = phase.message = msg
        record.diagnoses.append(
            DiagnosisRecord(code="no_artifacts", kind="test", message=msg, phase="build")
        )
        phase.result = "fail"
    else:
        meta: dict[str, object] = {"build": build.id, "target": target, "size_source": "none"}
        artifact, manifest = ctx.store.put_build(files, meta)
        record.artifact = artifact
        record.artifacts = manifest
    phase.measurements.append(_measurement("build_time", round(elapsed, 3), "s"))
    phase.duration_ms = record.duration_ms = int(elapsed * 1000)
    return record


def _run_logged(
    cmd: list[str],
    cwd: Path,
    env: dict[str, str],
    log: IO[str],
    deadline: float,
    engine: ContainerEngine | None,
    name: str,
    preexec: Any = None,
) -> int | None:
    """Run ``cmd`` into ``log`` until ``deadline``: its exit code, None on timeout.
    ``preexec``: a build with secrets gets no core dumps."""
    try:
        proc = subprocess.run(
            cmd,
            cwd=cwd,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            timeout=max(1.0, deadline - time.monotonic()),
            check=False,
            preexec_fn=preexec,
        )
        return proc.returncode
    except subprocess.TimeoutExpired:
        return None
    except FileNotFoundError as e:
        log.write(f"\n{e}\n")
        return 127
    finally:
        if engine is not None:
            engine.remove(name)  # a client killed by the timeout leaves its container running
            engine.remove(f"{name}-clean")


def _kas_lock(
    cmd: list[str],
    cwd: Path,
    env: dict[str, str],
    log: IO[str],
    engine: ContainerEngine | None,
    name: str,
) -> str | None:
    """What ``kas dump --lock`` prints: the commit each repo was built at (provenance)."""
    log.write(f"$ {shlex.join(cmd)}\n")
    log.flush()
    try:
        proc = subprocess.run(
            cmd, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=log, text=True, timeout=300
        )
    except (subprocess.TimeoutExpired, FileNotFoundError) as e:
        log.write(f"# no kas lock: {e}\n")
        return None
    finally:
        if engine is not None:
            engine.remove(name)
    if proc.returncode != 0 or not proc.stdout.strip():
        log.write(f"# no kas lock: kas dump exited {proc.returncode}\n")
        return None
    return proc.stdout


def _redactor(ctx: BuildContext) -> Any:
    """The build's secrets' redactor (decision 0016), or None: what it leaves in its work dir,
    shared with the next build there, goes redacted."""
    sec = ctx.secrets
    return sec.redactor() if sec is not None else None


def _save_last_log(log_path: Path, start: int, dest: Path, redactor: Any = None) -> None:
    with log_path.open("rb") as f:
        f.seek(start)
        data = f.read()
    if redactor is not None:
        data, _ = redactor.bytes(data)
    dest.write_bytes(data)


_BB_ERROR_RX = re.compile(r"ERROR: (\S+ do_\w+: .+|Nothing PROVIDES .+|ParseError.+)")


# a bbappend whose recipe no layer has: bitbake names it on the next line (after kas's prefix)
_BB_DANGLING_RX = re.compile(
    r"ERROR: No recipes in \S+ available for:\s*\n(?:.* - ERROR +- )?\s*(\S+)"
)


def _bitbake_error(log_text: str) -> str | None:
    """bitbake's own first error: the failed task, what it couldn't find, or a bbappend whose
    recipe is in a layer the kas file doesn't have."""
    text = _ANSI_RX.sub("", log_text)
    m = _BB_ERROR_RX.search(text)
    if m:
        return m.group(1)[:200]
    m = _BB_DANGLING_RX.search(text)
    if m:
        return f"no layer has the recipe {Path(m.group(1)).name} extends (a missing layer?)"
    return None


NO_BSIM_SOURCES = (
    "a *_bsim build in a container runtime builds BabbleSim from the west workspace's sources "
    "(tools/bsim/components), and this workspace has none: add the babblesim group "
    "(west config manifest.group-filter -- +babblesim; west update), or set BSIM_COMPONENTS_PATH"
)


def is_bsim_target(target: str) -> bool:
    """A BabbleSim board (``nrf52_bsim``, ``nrf5340bsim/nrf5340/cpunet``...)."""
    return "bsim" in target.split("/")[0]


def bsim_runtime_root(components: Path, work: Path) -> Path:
    """Where BabbleSim built in a runtime goes (decision 0010): under the environment when
    HIL Lab built it, so it's pruned with it; else (a workspace that isn't HIL Lab's to write
    to) ``<work>/bsim``. Keyed inside by image and sources (``ContainerEngine.babblesim``)."""
    from hillab.build.instances import MARKER

    ws = components.resolve().parents[2]  # <ws>/tools/bsim/components
    if (ws / MARKER).is_file():
        return ws / ".hillab" / "bsim"
    return work / "bsim"


def bsim_components(env: Mapping[str, str], cwd: Path) -> Path | None:
    """BabbleSim's sources: ``$BSIM_COMPONENTS_PATH``, else the west workspace's."""
    if env.get("BSIM_COMPONENTS_PATH"):
        p = Path(env["BSIM_COMPONENTS_PATH"])
        return p if (p / "common" / "Makefile").is_file() else None
    roots = [Path(env["ZEPHYR_BASE"]).parent] if env.get("ZEPHYR_BASE") else []
    from hillab.build.provenance import west_workspace

    ws = west_workspace(cwd)
    roots += [ws] if ws else []
    for r in roots:
        p = r / "tools" / "bsim" / "components"
        if (p / "common" / "Makefile").is_file():
            return p
    return None


def _workspace_requirements(build: Build, env: dict[str, str], cwd: Path) -> Path | None:
    """The Python requirements a Zephyr build of this workspace needs (None for other build
    systems and ``command:`` builds)."""
    if build.command is not None or build.system != "zephyr":
        return None
    zephyr = Path(env["ZEPHYR_BASE"]) if env.get("ZEPHYR_BASE") else cwd / "zephyr"
    req = zephyr / "scripts" / "requirements-base.txt"
    return req if req.is_file() else None


def _broken(record: TestRecord, phase: PhaseRecord, msg: str, code: str, t0: float) -> TestRecord:
    record.status = "broken"
    record.message = msg
    record.diagnoses.append(DiagnosisRecord(code=code, kind="test", message=msg, phase="build"))
    phase.result = "fail"
    phase.message = msg
    phase.duration_ms = record.duration_ms = int((time.monotonic() - t0) * 1000)
    return record


_ERROR_RX = re.compile(
    r"(error|fatal|unknown command|not found|No such file|FAILED)", re.IGNORECASE
)


_ANSI_RX = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
# A compiler's or CMake's own error: the first one is usually the cause, the rest follow from it.
_CAUSE_RX = re.compile(r"(?:^|\s)(?:fatal )?error: |^CMake Error\b|undefined reference to ")


def _error_line(log_text: str) -> str | None:
    """The most telling line of a failed build's log: the first compiler, linker or CMake
    error, else the last line that looks like an error."""
    text = _ANSI_RX.sub("", log_text)
    lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.startswith("$ ")]
    for i, ln in enumerate(lines):
        if _CAUSE_RX.search(ln):
            if ln.startswith("CMake Error") and i + 1 < len(lines):
                ln = f"{ln} {lines[i + 1]}"  # the reason is on the next line
            return ln[:200]
    for ln in reversed(lines):
        if _ERROR_RX.search(ln) and not ln.lower().startswith("usage:"):
            return ln[:200]
    return lines[-1][:200] if lines else None
