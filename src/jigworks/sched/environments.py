"""Environments a run's builds use (decision 0010): resolved, checked against images' SDKs, made,
pruned.

Functions of the engine (``eng``), split from ``engine.py`` (decision 0020, section 6)."""

from __future__ import annotations

import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from jigworks.build import provenance as prov
from jigworks.build.environments import Resolution
from jigworks.plan.models import Plan
from jigworks.records.models import (
    Provenance,
)
from jigworks.sched.runstate import (
    PreparedRun,
    RunError,
    RunRequest,
)

if TYPE_CHECKING:
    from jigworks.sched.engine import Engine


def sweep_container_orphans(eng: Engine, runtimes: list[Any]) -> None:
    """Containers left by a Jigworks process that died (decision 0008), on the engines this
    run uses: a build's container is in no ledger, and a ledger can be lost with its home."""
    from jigworks.station.container import ContainerEngine, RuntimeUnavailable

    removed: list[str] = []
    for cli in {r.engine for r in runtimes}:
        try:
            engine = ContainerEngine(next(r for r in runtimes if r.engine == cli))
        except RuntimeUnavailable:
            continue  # the run reports it where it's needed
        removed += [f"container:{n}" for n in engine.sweep_orphans()]
    if removed:
        eng.listener("orphans_killed", {"processes": removed})


def resolve(
    eng: Engine,
    lp: Any,
    plan: Plan,
    graph: Any,
    provenance: Provenance,
    host_builds: set[str],
    req: RunRequest,
) -> Resolution:
    """Decision 0010: choose the environment of each selected build (the ambient one, or
    an adopted one when the plan names an environment), record them with their locks
    (kept by key under ``<home>/envs/locks``)."""
    from jigworks.build import environments as envs
    from jigworks.build.systems import idf_path

    selected = {j.build_id for j in graph.jobs if j.kind == "build"}
    builds = [b for b in plan.builds if b.id in selected]
    if not any(envs.wanted(b, plan) for b in builds):
        return Resolution({}, {}, [])
    pins: dict[str, Any] = {}
    for build_id, key in (req.environments or {}).items():
        found = envs.find(eng.home.envs / "locks", key)
        if len(found) != 1:
            raise RunError(f"environment {key} (build {build_id}) isn't known here")
        pins[build_id] = found[0]
    maker = env_maker(eng, trusted=req.trust == "trusted")
    res = envs.resolve(
        plan,
        builds,
        lp.root,
        # untrusted source's own .west/ never chooses the workspace (decision 0015)
        zephyr_workspace=prov.west_workspace(lp.root if req.trust == "trusted" else None),
        west_freeze=provenance.west_lock,
        idf_root=idf_path(),
        ref_cache=eng.home.envs / "tags.json",
        envs_dir=eng.home.envs,
        host_builds=host_builds,
        sdk_dirs=[eng.home.toolchains],
        maker=maker,
        pins=pins,
        image_sdks=declared_image_sdks(eng, graph),
    )
    if res.problems:
        raise RunError("environment check failed: " + "; ".join(res.problems))
    provenance.environments = res.environments
    for env in res.environments.values():
        envs.remember(eng.home.envs / "locks", env)
    return res


def declared_image_sdks(eng: Engine, graph: Any) -> dict[str, tuple[str, str]]:
    """What each container build's image declares about its Zephyr SDK, read from its
    config (no container started, nothing pulled): for refusing a mismatch before an
    environment is built. Images that declare nothing are checked after resolution."""
    from jigworks.station.container import ContainerEngine, RuntimeUnavailable

    out: dict[str, tuple[str, str]] = {}
    seen: dict[str, tuple[str, str] | None] = {}
    for j in graph.jobs:
        if j.kind != "build" or j.runtime is None or j.build_id is None:
            continue
        image = j.runtime.image
        if image not in seen:
            try:
                seen[image] = ContainerEngine(j.runtime).declared_sdk()
            except RuntimeUnavailable:
                seen[image] = None
        if seen[image] is not None:
            out[j.build_id] = (seen[image][0], image)  # type: ignore[index]
    return out


def check_image_sdks(eng: Engine, plan: Plan, graph: Any, res: Resolution) -> None:
    """Decision 0010: a container build gets its sources from the chosen environment and
    its toolchain from the image, so the two must agree. The image's SDK against the one
    that Zephyr asks for (same major) and the plan's ``zephyr-sdk@`` pin, refused before
    anything builds; the build's record names the image's SDK."""
    from jigworks.build.environments import image_sdk_problem
    from jigworks.station.container import ContainerEngine, RuntimeUnavailable

    pin = (plan.defaults.toolchain or "").partition("@")
    problems: dict[str, list[str]] = {}
    for j in graph.jobs:
        if j.kind != "build" or j.runtime is None or j.build_id not in res.by_build:
            continue
        env = res.environments.get(res.by_build[j.build_id])
        wants = env.lock.get("sdk") if env is not None and env.kind == "zephyr" else None
        if env is None or not wants:
            continue
        try:
            has = ContainerEngine(j.runtime).zephyr_sdk()
        except RuntimeUnavailable as e:
            raise RunError(str(e)) from e
        image = j.runtime.image
        problem = image_sdk_problem(env.lock.get("version"), wants, has, image)
        if problem is None and pin[0] == "zephyr-sdk" and pin[2] and pin[2] != has:
            problem = (
                f"toolchain zephyr-sdk@{pin[2]} pinned, but the image {image} carries SDK {has}"
            )
        if problem is None and has is not None:
            res.sdks[j.build_id] = has
            continue
        problem = problem or f"the image {image} has no Zephyr SDK"
        if j.build_id not in problems.setdefault(problem, []):
            problems[problem].append(j.build_id)
    if problems:
        raise RunError(
            "environment check failed: "
            + "; ".join(
                f"{'build' if len(ids) == 1 else 'builds'} {', '.join(ids)}: {p}"
                for p, ids in problems.items()
            )
        )


def env_maker(eng: Engine, trusted: bool = True) -> Any:
    """What builds missing environments (decision 0010), or None when it's off. Runs at most
    one age-based clean-up a day first. For an untrusted run, one that only finds them."""
    cfg = eng.config.environments
    if cfg.build == "off":
        return None
    from jigworks.build.instances import Builder, Maker

    if not trusted and eng.env_sandbox is not None:
        # its own directories; the trusted ones it may use, read-only, never prune
        builder = Builder(
            envs_dir=eng.home.envs_untrusted,
            toolchains=eng.home.toolchains_untrusted,
            min_free_gb=cfg.min_free_gb,
            progress=lambda msg: eng.listener("environment", {"message": msg}),
            may_build=False,
            sandboxed=eng.env_sandbox(),
            also=[eng.home.envs],
        )
        return Maker(builder, ref_cache=eng.home.envs_untrusted / "tags.json")
    prune(eng, daily=True)
    builder = Builder(
        envs_dir=eng.home.envs,
        toolchains=eng.home.toolchains,
        min_free_gb=cfg.min_free_gb,
        progress=lambda msg: eng.listener("environment", {"message": msg}),
        prune=lambda need: prune(eng, need_free_gb=need),
        may_build=trusted,
    )
    return Maker(builder, ref_cache=eng.home.envs / "tags.json")


def prune(eng: Engine, *, daily: bool = False, need_free_gb: float | None = None) -> list[Any]:
    from jigworks.build import instances

    stamp = eng.home.envs / ".last-prune"
    if daily and stamp.exists() and time.time() - stamp.stat().st_mtime < 86400:
        return []
    removals = instances.prune_plan(
        eng.home.envs,
        eng.home.toolchains,
        keep_days=eng.config.environments.keep_days,
        protected=protected(eng),
        in_use=set(),
        need_free_gb=need_free_gb,
    )
    for r in removals:
        eng.listener("environment", {"message": f"removing {r.path} ({r.why})"})
    instances.remove(removals)
    if daily:
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.touch()
    return removals


def protected(eng: Engine) -> set[Path]:
    """Built environments a release run (event ``tag``) still in the results built against:
    kept regardless of age, so a release can be rebuilt as it was."""
    from jigworks.build import instances
    from jigworks.sched.repro import read_provenance

    keys: set[str] = set()
    for rid in eng.results.run_ids():
        try:
            run = eng.results.read_run(rid)
        except (OSError, ValueError):
            continue
        if run.event != "tag":
            continue
        prov_ = read_provenance(eng.results, rid)
        keys |= set(prov_.environments) if prov_ else set()
    if not keys:
        return set()
    from jigworks.build import environments as envs

    out = set()
    for kind, path in instances.built(eng.home.envs):
        inst = envs.instance(kind, path, source="built")
        if inst is not None and inst.key in keys:
            out.add(path)
    return out


def build_env(eng: Engine, p: PreparedRun, build_ids: list[str]) -> dict[str, str]:
    """The base environment, with the variables of these builds' environments (a test gets
    its builds': BabbleSim's, say)."""
    return eng.env_with(p.envs, p.request.trust == "trusted", build_ids)
