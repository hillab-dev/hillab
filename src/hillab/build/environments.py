"""Environments (decision 0010): what a build's framework resolves to, and its key.

An environment's *lock* is what a build of it depends on: for Zephyr, every project of the west
workspace at a commit, Zephyr's version, the SDK and the Python requirements; for ESP-IDF, its
version and commit, the tool versions ``tools.json`` names and its Python requirements. The
*key* is a hash of the lock, so two machines (or two runs) with the same key built against the
same thing.

Environments belong to build systems (decision 0032): a system that has them gives an
``environment_kind`` (``EnvironmentKind`` below), which says how one is found on this machine,
read from a path, checked against what the plan names, and what a build of it runs with. The
resolver here is the same for every kind; Zephyr's and ESP-IDF's kinds are at the end of this
module. A system without an ``environment_kind`` (Yocto) has no environments.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from ruamel.yaml import YAML

from hillab.plan.models import Build, Plan, ZephyrEnv, zephyr_env
from hillab.records.models import EnvironmentRecord
from hillab.util.tools import tool

if TYPE_CHECKING:
    from hillab.records.models import Provenance


def _sha(text: str | bytes) -> str:
    data = text.encode() if isinstance(text, str) else text
    return hashlib.sha256(data).hexdigest()


def _file_sha(path: Path) -> str | None:
    try:
        return _sha(path.read_bytes())[:16]
    except OSError:
        return None


def key_of(kind: str, lock: dict[str, Any]) -> str:
    return _sha(json.dumps({"kind": kind, **lock}, sort_keys=True))[:16]


def _git(repo: Path | None, *args: str, timeout: float = 30) -> str | None:
    from hillab.build.provenance import run_quiet

    where = ["-C", str(repo)] if repo is not None and repo.is_dir() else []
    return run_quiet(["git", *where, *args], timeout=timeout)


# ------------------------------------------------------------------------------------- Zephyr


def zephyr_version(zephyr: Path) -> str | None:
    """``4.5.0`` from Zephyr's ``VERSION`` file."""
    try:
        text = (zephyr / "VERSION").read_text(encoding="utf-8")
    except OSError:
        return None
    fields = {k.strip(): v.strip() for k, _, v in (ln.partition("=") for ln in text.splitlines())}
    try:
        version = f"{fields['VERSION_MAJOR']}.{fields['VERSION_MINOR']}.{fields['PATCHLEVEL']}"
    except KeyError:
        return None
    extra = fields.get("EXTRAVERSION")
    return f"{version}-{extra}" if extra else version


def parse_freeze(text: str, topdir: Path | None = None) -> dict[str, dict[str, str]]:
    """``west manifest --freeze`` output as ``{name: {url, revision, path}}``. With ``topdir``,
    only projects checked out there (inactive projects aren't part of what a build sees)."""
    data = YAML(typ="safe", pure=True).load(text) or {}
    projects: dict[str, dict[str, str]] = {}
    for p in (data.get("manifest") or {}).get("projects") or []:
        name = p.get("name")
        if not name:
            continue
        path = p.get("path") or name
        if topdir is not None and not (topdir / path).exists():
            continue
        projects[name] = {
            "url": p.get("url") or "",
            "revision": str(p.get("revision") or ""),
            "path": path,
        }
    return projects


@dataclass
class Ambient:
    """An environment on this machine: found through the environment (``ZEPHYR_BASE``,
    ``IDF_PATH``), or adopted (``hillab env adopt``). HIL Lab never changes either."""

    kind: str
    path: Path
    lock: dict[str, Any]
    freeze: str | None = None  # Zephyr: the frozen manifest, for the record's west_lock
    source: str = "ambient"  # ambient (found through the environment), adopted or built

    @property
    def zephyr_dir(self) -> Path:
        """Zephyr's checkout in this workspace (``ZEPHYR_BASE``)."""
        for name, p in parse_freeze(self.freeze or "", self.path).items():
            if name == "zephyr":
                return self.path / p["path"]
        return self.path / "zephyr"

    @property
    def key(self) -> str:
        return key_of(self.kind, self.lock)

    def record(self, wanted: str | None = None) -> EnvironmentRecord:
        return EnvironmentRecord(
            kind=self.kind,
            key=self.key,
            source=self.source,  # type: ignore[arg-type]
            path=str(self.path),
            wanted=wanted,
            lock=self.lock,
        )


def zephyr_ambient(workspace: Path, freeze: str | None) -> Ambient | None:
    """The lock of the west workspace at ``workspace``."""
    if freeze is None:
        return None
    projects = parse_freeze(freeze, workspace)
    zephyr = workspace / (projects.get("zephyr", {}).get("path") or "zephyr")
    if "zephyr" not in projects:
        # the workspace's manifest repository is Zephyr itself (west init's default layout)
        commit = _git(zephyr, "rev-parse", "HEAD")
        if commit:
            projects["zephyr"] = {
                "url": _git(zephyr, "remote", "get-url", "origin") or "",
                "revision": commit,
                "path": str(zephyr.relative_to(workspace))
                if zephyr.is_relative_to(workspace)
                else "zephyr",
            }
    lock = {
        "version": zephyr_version(zephyr),
        # the SDK this Zephyr asks for; the one a build used is in its tools (host) or its
        # image (container): the key is about the sources, the place is recorded apart
        "sdk": _read(zephyr / "SDK_VERSION"),
        "requirements": _file_sha(zephyr / "scripts" / "requirements-base.txt"),
        # with paths, a lock is enough to rebuild the workspace (decision 0010: repro)
        "projects": {
            n: {"url": p["url"], "revision": p["revision"], "path": p["path"]}
            for n, p in projects.items()
        },
    }
    return Ambient("zephyr", workspace, lock, freeze)


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def resolve_ref(zephyr: Path | None, url: str, ref: str, cache: Path | None = None) -> str | None:
    """The commit a Zephyr ref names: a local tag or commit first, else the remote (a branch,
    or a tag not fetched here; west fetches by commit, so usually). Tags found remotely are
    kept in ``cache`` (tags don't move; branches do, so they're always asked)."""
    tags: dict[str, str] = {}
    if cache is not None:
        try:
            tags = json.loads(cache.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            tags = {}
        if f"{url} {ref}" in tags:
            return tags[f"{url} {ref}"]
    local_repo = zephyr is not None and (zephyr / ".git").exists()
    if local_repo and re.fullmatch(r"[0-9a-f]{7,40}", ref):
        full = _git(zephyr, "rev-parse", "--verify", "-q", f"{ref}^{{commit}}")
        if full:
            return full
    if re.fullmatch(r"[0-9a-f]{40}", ref):
        return ref  # a full commit needs no asking (the build fetches it)
    local = (
        _git(zephyr, "rev-parse", "--verify", "-q", f"refs/tags/{ref}^{{commit}}")
        if local_repo
        else None
    )
    if local:
        return local
    if not url:
        return None
    out = _git(zephyr, "ls-remote", url, ref, f"{ref}^{{}}", timeout=60)
    if not out:
        return None
    found: dict[str, str] = {}
    for line in out.splitlines():
        sha, _, name = line.partition("\t")
        found[name] = sha
    for name in (f"refs/tags/{ref}^{{}}", f"refs/tags/{ref}"):
        if name in found:
            if cache is not None:
                tags[f"{url} {ref}"] = found[name]
                cache.parent.mkdir(parents=True, exist_ok=True)
                tmp = cache.with_suffix(".tmp")
                tmp.write_text(json.dumps(tags, indent=1, sort_keys=True), encoding="utf-8")
                tmp.replace(cache)
            return found[name]
    if f"refs/heads/{ref}" in found:
        return found[f"refs/heads/{ref}"]
    return next(iter(found.values()), None)


def zephyr_problem(
    want: ZephyrEnv, env: Ambient, project_root: Path, ref_cache: Path | None = None
) -> str | None:
    """Why this workspace isn't the Zephyr the plan names, or None when it is."""
    if want.manifest is not None:
        wanted = (project_root / want.manifest).resolve()
        from hillab.build.provenance import run_quiet

        mpath = run_quiet([tool("west"), "config", "manifest.path"], cwd=env.path)
        mfile = run_quiet([tool("west"), "config", "manifest.file"], cwd=env.path) or "west.yml"
        actual = (env.path / mpath / mfile).resolve() if mpath else None
        if actual != wanted:
            return (
                f"the plan names manifest {want.manifest}, but the west workspace at {env.path} "
                f"uses {actual or 'another manifest'}"
            )
        return None
    zephyr = env.lock["projects"].get("zephyr") or {}
    have = zephyr.get("revision", "")
    zpath = env.zephyr_dir
    if have and want.version in (_git(zpath, "tag", "--points-at", have) or "").split():
        commit: str | None = have  # a tag of the checked-out commit: no need to ask the remote
    else:
        commit = resolve_ref(zpath, zephyr.get("url", ""), want.version or "", ref_cache)
    if commit is None:
        return f"can't resolve Zephyr {want.version!r} (not a tag, branch or commit of {zephyr.get('url') or 'zephyr'})"
    if commit != have:
        return (
            f"the plan wants Zephyr {want.version} ({commit[:12]}), but the west workspace at "
            f"{env.path} has {env.lock.get('version')} ({have[:12]})"
        )
    missing = [p for p in want.projects or [] if p not in env.lock["projects"]]
    if missing:
        return f"the west workspace at {env.path} doesn't have {', '.join(missing)}"
    return None


# ------------------------------------------------------------------------------------ ESP-IDF


def idf_ambient(root: Path) -> Ambient:
    from hillab.build.systems import idf_version

    lock = {
        "version": idf_version(root),
        "commit": _git(root, "rev-parse", "HEAD"),
        "tools": _file_sha(root / "tools" / "tools.json"),
        "requirements": _file_sha(root / "tools" / "requirements" / "requirements.core.txt"),
    }
    return Ambient("esp-idf", root, lock)


def idf_problem(want: str, env: Ambient) -> str | None:
    have = env.lock.get("version") or ""
    w = want.removeprefix("v")
    if have == w or have.startswith(w + "."):
        return None
    return f"the plan wants ESP-IDF {want}, but the one at {env.path} is v{have or '?'}"


# ---------------------------------------------------------------------------- instances


ADOPTED = "adopted.json"


def kinds() -> dict[str, EnvironmentKind]:
    """Every environment kind, by name: the ``environment_kind`` of each build system that has
    one (decision 0032)."""
    from hillab.build import systems

    out: dict[str, EnvironmentKind] = {}
    for system in systems.systems().values():
        ek = systems.environment_kind_of(system)
        if ek is not None:
            out.setdefault(ek.kind, ek)
    return out


def kind_for(build: Build) -> EnvironmentKind | None:
    """The kind of environment a build uses: its system's; None for a build with its own
    ``command``, or a system that has no environments."""
    from hillab.build import systems

    if build.command is not None:
        return None
    system = systems.get(build.system)
    return systems.environment_kind_of(system) if system is not None else None


def adopted(envs_dir: Path) -> list[dict[str, str]]:
    """Workspaces registered with ``hillab env adopt``: ``[{kind, path}]``. An entry of a kind
    no installed build system has stays in the file, unused, until that system is back."""
    try:
        data = json.loads((envs_dir / ADOPTED).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [e for e in data if isinstance(e, dict) and e.get("kind") and e.get("path")]


def _save_adopted(envs_dir: Path, entries: list[dict[str, str]]) -> None:
    envs_dir.mkdir(parents=True, exist_ok=True)
    tmp = envs_dir / f"{ADOPTED}.tmp"
    tmp.write_text(json.dumps(entries, indent=1), encoding="utf-8")
    tmp.replace(envs_dir / ADOPTED)


def kind_of(path: Path) -> str | None:
    """The kind of environment at ``path`` (``zephyr`` for a west workspace, ``esp-idf`` for an
    ESP-IDF checkout), or None."""
    return next((k for k, ek in kinds().items() if ek.claims(path)), None)


def instance(kind: str, path: Path, source: str = "adopted") -> Ambient | None:
    """The environment at ``path`` as it is now (its key is recomputed each time: an adopted
    workspace someone updates by hand is simply a different environment). None when it can't
    be read, or no installed build system has environments of this kind."""
    ek = kinds().get(kind)
    if ek is None:
        return None
    try:
        amb = ek.read(path)
    except ValueError:
        return None
    amb.source = source
    return amb


def _either(things: list[str]) -> str:
    if len(things) == 2:
        return f"neither {things[0]} nor {things[1]}"
    return "not " + (" or ".join(things) if things else "an environment any build system has")


def adopt(envs_dir: Path, path: Path) -> Ambient:
    path = path.expanduser().resolve()
    kind = kind_of(path)
    if kind is None:
        raise ValueError(f"{path} is {_either([ek.describes for ek in kinds().values()])}")
    inst = kinds()[kind].read(path)  # a ValueError says why it can't be read
    inst.source = "adopted"
    entries = [e for e in adopted(envs_dir) if Path(e["path"]) != path]
    _save_adopted(envs_dir, [*entries, {"kind": kind, "path": str(path)}])
    return inst


def forget(envs_dir: Path, what: str) -> list[str]:
    """Stop using adopted environments, by path or key prefix. Returns the paths forgotten
    (their files are left alone: HIL Lab didn't make them)."""
    keep, gone = [], []
    target = Path(what).expanduser().resolve() if "/" in what or what.startswith(".") else None
    for e in adopted(envs_dir):
        hit = Path(e["path"]) == target
        if not hit and target is None:
            inst = instance(e["kind"], Path(e["path"]))
            hit = inst is not None and inst.key.startswith(what)
        (gone if hit else keep).append(e)
    _save_adopted(envs_dir, keep)
    return [e["path"] for e in gone]


# ----------------------------------------------------------------------------------- SDKs


def _vtuple(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", v)[:3])


def image_sdk_problem(zephyr: str | None, wants: str, has: str | None, image: str) -> str | None:
    """Why a container image's SDK can't build a Zephyr that asks for ``wants`` (decision 0010:
    the image supplies the toolchain), or None: the same major version will do."""
    if has is None:
        return f"the image {image} has no Zephyr SDK"
    if _vtuple(has)[:1] != _vtuple(wants)[:1]:
        return (
            f"Zephyr {zephyr or '?'} asks for SDK {wants} and the image {image} carries SDK "
            f"{has}: use an image with SDK {_vtuple(wants)[0]}.x, or name a Zephyr that takes "
            f"SDK {has}"
        )
    return None


def zephyr_sdks(extra: list[Path] | None = None) -> list[tuple[str, Path]]:
    """Every Zephyr SDK this machine has: ``(version, dir)``, ``extra`` directories first
    (``<home>/toolchains``), then where the SDK's own setup puts them."""
    import contextlib
    import os

    dirs: list[Path] = []
    for base in [*(extra or []), Path.home(), Path("/opt"), Path("/usr/local")]:
        if base.is_dir():
            dirs += sorted(base.glob("zephyr-sdk-*"))
    if os.environ.get("ZEPHYR_SDK_INSTALL_DIR"):
        dirs.append(Path(os.environ["ZEPHYR_SDK_INSTALL_DIR"]))
    reg = Path.home() / ".cmake" / "packages" / "Zephyr-sdk"
    if reg.is_dir():
        for entry in reg.iterdir():
            with contextlib.suppress(OSError):
                dirs.append(Path(entry.read_text(encoding="utf-8").strip()).parent.parent)
    found: dict[Path, str] = {}
    for d in dirs:
        version = _read(d / "sdk_version")
        if version and d.resolve() not in found:
            found[d.resolve()] = version
    return [(v, d) for d, v in found.items()]


def pick_sdk(wanted: str | None, sdks: list[tuple[str, Path]]) -> tuple[str, Path] | None:
    """The SDK for a Zephyr that asks for ``wanted``: that version, else the newest with the same
    major (Zephyr refuses another major)."""
    if not wanted:
        return None
    exact = [s for s in sdks if s[0] == wanted]
    if exact:
        return exact[0]
    same = [s for s in sdks if _vtuple(s[0])[:1] == _vtuple(wanted)[:1]]
    return max(same, key=lambda s: _vtuple(s[0])) if same else None


# --------------------------------------------------------------------------------- per plan


class EnvironmentProblem(Exception):
    """Why an environment can't be used for a build: reported against the build, and the run
    doesn't start. A kind's hooks raise it (or ``instances.InstanceError``)."""


@dataclass
class Resolving:
    """What a kind's hooks are given while a run's environments are resolved."""

    plan: Plan
    project_root: Path
    ref_cache: Path | None = None
    maker: Maker | None = None  # builds what's missing; None when environments.build is off
    host_builds: set[str] | None = None  # builds on this host (None: all of them)
    sdk_dirs: list[Path] | None = None  # where installed toolchains are (<home>/toolchains)
    # build id -> (the toolchain its image declares, the image)
    image_sdks: dict[str, tuple[str, str]] = field(default_factory=dict)
    cache: dict[str, Any] = field(default_factory=dict)  # a kind's own, for this resolution


class EnvironmentKind(Protocol):
    """The environments of a build system: its ``environment_kind`` (decision 0032).

    ``kind`` is the record's ``kind`` and part of every key. ``wanted`` reads what the plan
    names for a build (``zephyr:``, ``esp-idf:``, or the build's ``with:`` for a plug-in);
    ``ambient`` finds the one this machine has without being told; ``claims`` and ``read``
    take an adopted or built one from its path. ``problem`` says why an environment isn't the
    one the plan names, and ``variables`` what a build of it runs with.

    Optional methods, looked up with ``getattr``:

    * ``make(want, build, ctx, seeds) -> Ambient``: build one that's missing, with
      ``ctx.maker``. Without it, a missing environment is a problem to adopt one.
    * ``remake(record, build, ctx, seeds) -> Ambient``: rebuild a pinned one from its lock
      (``hillab repro``).
    * ``prepare(want, env, build, ctx)``: finish a built one for this build (ESP-IDF's tools
      for another chip).
    * ``toolchain(env, build, named, ctx) -> (version, dir) | None``: the toolchain a host
      build of it gets (the Zephyr SDK the lock asks for).
    * ``check_image(record, runtime, plan) -> (problem, toolchain version)``: whether a
      container build's image carries the toolchain the lock asks for.
    """

    kind: str
    describes: str  # what ``hillab env adopt`` takes: "a west workspace (.west/)"
    found_by: str  # what ``hillab env show`` says when none is found: "set ZEPHYR_BASE"
    runs_in_workspace: bool  # the build runs in the environment's directory (west)

    def wanted(self, build: Build, plan: Plan) -> tuple[Any, str | None]:
        """(what the plan names, as the kind reads it; a description for the record). The
        first is None when the plan names nothing: the ambient one is used."""
        ...

    def ambient(self, source: Path | None, provenance: Provenance | None) -> Ambient | None:
        """The one this machine has without being told. ``source``: the plan's directory, None
        for untrusted source (which mustn't choose it); ``provenance``: the run's, when the
        run has collected it already."""
        ...

    def claims(self, path: Path) -> bool: ...

    def read(self, path: Path) -> Ambient:
        """The environment at ``path``; a ValueError says why it can't be read."""
        ...

    def problem(self, want: Any, env: Ambient, build: Build, ctx: Resolving) -> str | None: ...

    def variables(self, env: Ambient, toolchain: Path | None, ctx: Resolving) -> dict[str, str]:
        """The variables a build of ``env`` runs with (``toolchain``: from ``toolchain()``)."""
        ...

    def summary(self, lock: dict[str, Any]) -> str: ...


def wanted(build: Build, plan: Plan) -> tuple[str, str | None] | None:
    """(kind, what the plan names) for a build whose system has environments, None for others."""
    ek = kind_for(build)
    if ek is None:
        return None
    return ek.kind, ek.wanted(build, plan)[1]


@dataclass
class Resolution:
    environments: dict[str, EnvironmentRecord]  # key -> what this run builds against
    by_build: dict[str, str]  # build id -> key
    problems: list[str]
    unfound: dict[str, list[str]] = field(default_factory=dict)  # kind -> builds, none found
    # build id -> what the build runs with: variables (ZEPHYR_BASE, the SDK, BabbleSim, IDF_PATH)
    # and the west workspace to run west in; empty for builds that keep the ambient one as is
    env_vars: dict[str, dict[str, str]] = field(default_factory=dict)
    workspaces: dict[str, Path] = field(default_factory=dict)
    sdks: dict[str, str] = field(default_factory=dict)  # build id -> SDK version picked


def build_vars(
    ek: EnvironmentKind, inst: Ambient, toolchain: Path | None, ctx: Resolving
) -> dict[str, str]:
    """What a build of this environment runs with."""
    venv = inst.path / ".hillab" / "venv"
    out: dict[str, str] = {}
    if (venv / "bin" / "python").exists():
        # a built environment's own Python (its requirements, its west): Zephyr's CMake uses
        # the interpreter west runs in. The engine puts venv/bin first on PATH.
        out["HILLAB_VENV"] = str(venv)
    return out | ek.variables(inst, toolchain, ctx)


class Maker(Protocol):
    """Builds what's missing (``instances.Maker``); resolution works without one too."""

    def zephyr(
        self, want: ZephyrEnv, project_root: Path, bsim: bool, seeds: list[Path]
    ) -> Ambient: ...
    def zephyr_lock(self, rec: EnvironmentRecord, bsim: bool, seeds: list[Path]) -> Ambient: ...
    def esp_idf(self, want: str, chips: set[str]) -> Ambient: ...
    def sdk(self, version: str, inst: Ambient, targets: list[str]) -> Path: ...
    def toolchains_ok(self, sdk: Path, inst: Ambient, targets: list[str]) -> None: ...
    def built(self) -> list[Ambient]: ...
    def idf_tools(self) -> Path: ...


def _is_bsim(target: str) -> bool:
    return "bsim" in target.split("/")[0]


def resolve(
    plan: Plan,
    builds: list[Build],
    project_root: Path,
    *,
    ambient: Mapping[str, Ambient | None] | None = None,
    source: Path | None = None,
    provenance: Provenance | None = None,
    ref_cache: Path | None = None,
    envs_dir: Path | None = None,
    host_builds: set[str] | None = None,
    sdk_dirs: list[Path] | None = None,
    maker: Maker | None = None,
    pins: dict[str, EnvironmentRecord] | None = None,
    image_sdks: dict[str, tuple[str, str]] | None = None,
) -> Resolution:
    """Choose each selected build's environment.

    - The plan names none: the ambient one, as before environments; with none, the last one
      adopted.
    - It names one: the first match among the ambient, the adopted (``envs_dir``) and the
      built ones; with a ``maker``, one is built when none matches.
    - ``pins`` (repro): exactly that environment, by key; rebuilt from its lock if it's gone.

    ``ambient``: kind -> this machine's ambient environment, given; kinds it leaves out have
    none. Without it, each kind finds its own (``EnvironmentKind.ambient``, from ``source`` and
    ``provenance``).

    What a build then runs with is its kind's: a host build of a named Zephyr gets the SDK
    that Zephyr asks for (``sdk_dirs`` first; installed by the ``maker`` if none of that major
    is there), a container build its image's. ``image_sdks`` (build id -> the SDK its image
    declares, and the image): a Zephyr that asks for another SDK is refused before the
    ``maker`` builds it, when the SDK it asks for is known beforehand (a pin's lock, or the
    git store)."""
    from hillab.build.instances import InstanceError

    res = Resolution({}, {}, [])
    problems: dict[str, list[str]] = {}  # problem -> builds
    ctx = Resolving(
        plan=plan,
        project_root=project_root,
        ref_cache=ref_cache,
        maker=maker,
        host_builds=host_builds,
        sdk_dirs=sdk_dirs,
        image_sdks=image_sdks or {},
    )
    pools: dict[str, list[Ambient]] = {}
    pins = pins or {}

    def pool(ek: EnvironmentKind) -> list[Ambient]:
        kind = ek.kind
        if kind not in pools:
            amb = ek.ambient(source, provenance) if ambient is None else ambient.get(kind)
            found: list[Ambient] = [amb] if amb is not None else []
            seen = {a.path.resolve() for a in found}
            for e in adopted(envs_dir) if envs_dir is not None else []:
                p = Path(e["path"])
                if e["kind"] == kind and p.resolve() not in seen and p.exists():
                    inst = instance(kind, p)
                    if inst is not None:
                        found.append(inst)
                        seen.add(p.resolve())
            for inst in maker.built() if maker is not None else []:
                if inst.kind == kind and inst.path.resolve() not in seen:
                    found.append(inst)
            pools[kind] = found
        return pools[kind]

    for b in builds:
        ek = kind_for(b)
        if ek is None:
            continue
        kind = ek.kind
        want, described = ek.wanted(b, plan)
        cands = pool(ek)
        chosen: Ambient | None = None
        try:
            if b.id in pins:
                key = pins[b.id].key
                chosen = next((c for c in cands if c.key == key), None)
                if chosen is None:
                    remake = getattr(ek, "remake", None)
                    if maker is None or remake is None:
                        raise InstanceError(f"environment {key} isn't on this machine")
                    remade: Ambient = remake(pins[b.id], b, ctx, [c.path for c in cands])
                    cands.append(remade)
                    if remade.key != key:
                        raise InstanceError(
                            f"rebuilt environment {key} from its lock, but it came out as "
                            f"{remade.key}"
                        )
                    chosen = remade
                described = described or pins[b.id].wanted
            elif want is None:
                # the ambient one; else the last one adopted (a worker in a container, whose
                # workspace isn't where west or $ZEPHYR_BASE would find it). Never a built one.
                chosen = next((c for c in cands if c.source == "ambient"), None) or next(
                    (c for c in reversed(cands) if c.source == "adopted"), None
                )
                if chosen is None:
                    res.unfound.setdefault(kind, []).append(b.id)
                    continue
            else:
                why: list[str] = []
                for c in cands:
                    problem = ek.problem(want, c, b, ctx)
                    if problem is None:
                        chosen = c
                        break
                    why.append(problem)
                make = getattr(ek, "make", None)
                if chosen is None and maker is not None and make is not None:
                    made: Ambient = make(want, b, ctx, [c.path for c in cands])
                    problem = ek.problem(want, made, b, ctx)
                    if problem is not None:
                        raise InstanceError(f"built {made.path}, but {problem}")
                    cands.append(made)
                    chosen = made
                if chosen is None:
                    if not cands:
                        msg = f"wants {kind} {described}, but none was found here"
                        res.unfound.setdefault(kind, []).append(b.id)
                    else:
                        msg = why[0] + (
                            f" (and {len(why) - 1} other environments don't match either)"
                            if len(why) > 1
                            else ""
                        )
                    problems.setdefault(
                        msg + "; adopt one that does (hillab env adopt <path>) or let "
                        "HIL Lab build it (environments.build: auto)",
                        [],
                    ).append(b.id)
                    continue
            prepare = getattr(ek, "prepare", None)
            if prepare is not None and chosen.source == "built" and maker is not None:
                prepare(want, chosen, b, ctx)
            toolchain_dir: Path | None = None
            pick = getattr(ek, "toolchain", None)
            picked = pick(chosen, b, want is not None or b.id in pins, ctx) if pick else None
            if picked is not None:
                res.sdks[b.id], toolchain_dir = picked
        except (InstanceError, EnvironmentProblem) as e:
            problems.setdefault(str(e), []).append(b.id)
            continue
        res.by_build[b.id] = chosen.key
        if chosen.source == "built":
            from hillab.build.instances import touch

            touch(chosen.path)  # in use: retention counts from here
        if want is not None or chosen.source != "ambient" or b.id in pins:
            res.env_vars[b.id] = build_vars(ek, chosen, toolchain_dir, ctx)
            if ek.runs_in_workspace:
                res.workspaces[b.id] = chosen.path
        rec = res.environments.get(chosen.key)
        if rec is None or (rec.wanted is None and described is not None):
            res.environments[chosen.key] = chosen.record(described)
    res.problems = [
        f"{'build' if len(ids) == 1 else 'builds'} {', '.join(ids)}: {problem}"
        for problem, ids in problems.items()
    ]
    return res


# ------------------------------------------------------------------------------- the store


def remember(locks_dir: Path, env: EnvironmentRecord) -> Path:
    """Keep the lock under ``<home>/envs/locks/<key>.json`` so ``env diff`` finds it by key."""
    locks_dir.mkdir(parents=True, exist_ok=True)
    path = locks_dir / f"{env.key}.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(env.model_dump_json(indent=2), encoding="utf-8")
    tmp.replace(path)
    return path


def known(locks_dir: Path) -> list[EnvironmentRecord]:
    out = []
    for p in sorted(locks_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            out.append(EnvironmentRecord.model_validate_json(p.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    return out


def find(locks_dir: Path, prefix: str) -> list[EnvironmentRecord]:
    return [e for e in known(locks_dir) if e.key.startswith(prefix)]


def summary(env: EnvironmentRecord) -> str:
    ek = kinds().get(env.kind)
    if ek is None:  # recorded by a build system that isn't installed here
        return f"{env.kind} {env.lock.get('version') or ''}".strip()
    return ek.summary(env.lock)


def diff(a: EnvironmentRecord, b: EnvironmentRecord) -> list[str]:
    """What changed from ``a`` to ``b``, one line each."""
    if a.kind != b.kind:
        return [f"different kinds: {a.kind} and {b.kind}"]
    lines: list[str] = []
    la, lb = a.lock, b.lock
    for name in ("version", "commit", "sdk", "tools", "requirements"):
        va, vb = la.get(name), lb.get(name)
        if va != vb:
            label = {"sdk": "SDK", "tools": "tools.json"}.get(name, name)
            if name in ("requirements", "tools"):
                lines.append(f"{label}: changed")
            else:
                lines.append(f"{label}: {va} -> {vb}")
    pa, pb = la.get("projects") or {}, lb.get("projects") or {}
    for name in sorted(set(pa) | set(pb)):
        if name not in pa:
            lines.append(f"+ {name} {pb[name]['revision'][:12]}")
        elif name not in pb:
            lines.append(f"- {name} {pa[name]['revision'][:12]}")
        elif pa[name]["revision"] != pb[name]["revision"]:
            lines.append(f"~ {name} {pa[name]['revision'][:12]} -> {pb[name]['revision'][:12]}")
        elif pa[name]["url"] != pb[name]["url"]:
            lines.append(f"~ {name} url {pa[name]['url']} -> {pb[name]['url']}")
    return lines


# ------------------------------------------------------------------------------ the kinds


def _refuse_early(ctx: Resolving, build_id: str, zephyr: str | None, wants: str | None) -> None:
    """A container build's image can't build a Zephyr whose SDK it doesn't carry: refused
    before the environment is built, when the SDK it asks for is known."""
    from hillab.build.instances import InstanceError

    if build_id in ctx.image_sdks and wants:
        has, image = ctx.image_sdks[build_id]
        problem = image_sdk_problem(zephyr, wants, has, image)
        if problem is not None:
            raise InstanceError(problem + " (found before building the environment)")


class ZephyrKind:
    """A west workspace: Zephyr and the modules its manifest names."""

    kind = "zephyr"
    describes = "a west workspace (.west/)"
    found_by = "no west workspace (set ZEPHYR_BASE)"
    runs_in_workspace = True

    def wanted(self, build: Build, plan: Plan) -> tuple[ZephyrEnv | None, str | None]:
        z = zephyr_env(build.zephyr if build.zephyr is not None else plan.defaults.zephyr)
        return z, z.describe() if z else None

    def ambient(self, source: Path | None, provenance: Provenance | None) -> Ambient | None:
        from hillab.build.provenance import west_lock, west_workspace

        ws = west_workspace(source)
        if ws is None:
            return None
        # the run's provenance froze this workspace already; without it, freeze it here
        freeze = provenance.west_lock if provenance is not None else west_lock(ws)
        return zephyr_ambient(ws, freeze)

    def claims(self, path: Path) -> bool:
        return (path / ".west" / "config").is_file()

    def read(self, path: Path) -> Ambient:
        from hillab.build.provenance import west_lock

        amb = zephyr_ambient(path, west_lock(path))
        if amb is None:
            import shutil

            if shutil.which(tool("west")) is None:
                raise ValueError(
                    "west isn't on PATH: it reads the workspace (west manifest --freeze)"
                )
            raise ValueError(
                f"couldn't read the zephyr environment at {path} (west manifest --freeze)"
            )
        return amb

    def problem(self, want: Any, env: Ambient, build: Build, ctx: Resolving) -> str | None:
        problem = zephyr_problem(want, env, ctx.project_root, ctx.ref_cache)
        bsim = any(_is_bsim(t) for t in build.targets)
        if problem is None and bsim and not (env.path / "tools" / "bsim" / "components").is_dir():
            problem = f"the west workspace at {env.path} has no BabbleSim (tools/bsim)"
        return problem

    def make(self, want: ZephyrEnv, build: Build, ctx: Resolving, seeds: list[Path]) -> Ambient:
        assert ctx.maker is not None
        if build.id in ctx.image_sdks:
            wanted_sdk = getattr(ctx.maker, "wanted_sdk", None)
            _refuse_early(ctx, build.id, want.version, wanted_sdk(want) if wanted_sdk else None)
        bsim = any(_is_bsim(t) for t in build.targets)
        return ctx.maker.zephyr(want, ctx.project_root, bsim, seeds)

    def remake(
        self, rec: EnvironmentRecord, build: Build, ctx: Resolving, seeds: list[Path]
    ) -> Ambient:
        assert ctx.maker is not None
        _refuse_early(ctx, build.id, rec.lock.get("version"), rec.lock.get("sdk"))
        bsim = any(_is_bsim(t) for t in build.targets)
        return ctx.maker.zephyr_lock(rec, bsim, seeds)

    def toolchain(
        self, env: Ambient, build: Build, named: bool, ctx: Resolving
    ) -> tuple[str, Path] | None:
        """The Zephyr SDK for a host build of a named (or pinned) Zephyr: the one its lock asks
        for, installed by the maker if none of that major is here."""
        wants = env.lock.get("sdk")
        host = ctx.host_builds is None or build.id in ctx.host_builds
        if not (named and host and wants):
            return None
        sdks = ctx.cache.get("zephyr-sdks")
        if sdks is None:
            sdks = ctx.cache["zephyr-sdks"] = zephyr_sdks(ctx.sdk_dirs)
        picked = pick_sdk(wants, sdks)
        if picked is None and ctx.maker is not None:
            picked = (wants, ctx.maker.sdk(wants, env, build.targets))
            sdks.append(picked)
        if picked is None:
            raise EnvironmentProblem(
                f"Zephyr {env.lock.get('version')} asks for SDK {wants} and no SDK of that "
                f"major version is installed: west sdk install --version {wants} -b <dir>"
            )
        pin = (ctx.plan.defaults.toolchain or "").partition("@")
        if pin[0] == "zephyr-sdk" and pin[2] and pin[2] != picked[0]:
            raise EnvironmentProblem(
                f"toolchain zephyr-sdk@{pin[2]} pinned, but Zephyr {env.lock.get('version')} "
                f"gets SDK {picked[0]}"
            )
        if ctx.maker is not None:
            ctx.maker.toolchains_ok(picked[1], env, build.targets)
        return picked

    def check_image(
        self, env: EnvironmentRecord, runtime: Any, plan: Plan
    ) -> tuple[str | None, str | None]:
        """A container build gets its sources from the environment and its toolchain from the
        image (decision 0010), so the image's SDK must be the major the lock asks for, and the
        plan's ``zephyr-sdk@`` pin. (problem, the image's SDK)."""
        from hillab.station.container import ContainerEngine

        wants = env.lock.get("sdk")
        if not wants:
            return None, None
        has = ContainerEngine(runtime).zephyr_sdk()
        image = runtime.image
        problem = image_sdk_problem(env.lock.get("version"), wants, has, image)
        pin = (plan.defaults.toolchain or "").partition("@")
        if problem is None and pin[0] == "zephyr-sdk" and pin[2] and pin[2] != has:
            problem = (
                f"toolchain zephyr-sdk@{pin[2]} pinned, but the image {image} carries SDK {has}"
            )
        return problem, has

    def variables(self, env: Ambient, toolchain: Path | None, ctx: Resolving) -> dict[str, str]:
        out = {"ZEPHYR_BASE": str(env.zephyr_dir)}
        if toolchain is not None:
            out["ZEPHYR_SDK_INSTALL_DIR"] = str(toolchain)
        bsim = env.path / "tools" / "bsim"
        if (bsim / "components" / "common" / "Makefile").is_file():
            out["BSIM_COMPONENTS_PATH"] = str(bsim / "components")
            out["BSIM_OUT_PATH"] = str(bsim)
        return out

    def summary(self, lock: dict[str, Any]) -> str:
        n = len(lock.get("projects") or {})
        return f"Zephyr {lock.get('version') or '?'}, SDK {lock.get('sdk') or '?'}, {n} projects"


class EspIdfKind:
    """An ESP-IDF checkout, with the tools its ``install.sh`` installed."""

    kind = "esp-idf"
    describes = "an ESP-IDF checkout"
    found_by = "no ESP-IDF (set IDF_PATH)"
    runs_in_workspace = False

    def wanted(self, build: Build, plan: Plan) -> tuple[str | None, str | None]:
        want = build.esp_idf or plan.defaults.esp_idf
        return want, want

    def ambient(self, source: Path | None, provenance: Provenance | None) -> Ambient | None:
        from hillab.build.systems import idf_path

        root = idf_path()
        return idf_ambient(root) if root is not None else None

    def claims(self, path: Path) -> bool:
        return (path / "tools" / "idf.py").is_file()

    def read(self, path: Path) -> Ambient:
        if not self.claims(path):
            raise ValueError(f"{path} is not an ESP-IDF checkout (no tools/idf.py)")
        return idf_ambient(path)

    def problem(self, want: Any, env: Ambient, build: Build, ctx: Resolving) -> str | None:
        return idf_problem(want, env)

    def make(self, want: str, build: Build, ctx: Resolving, seeds: list[Path]) -> Ambient:
        assert ctx.maker is not None
        return ctx.maker.esp_idf(want, set(build.targets))

    def prepare(self, want: str | None, env: Ambient, build: Build, ctx: Resolving) -> None:
        """A built ESP-IDF has the tools of the chips it was built for: these targets' too."""
        assert ctx.maker is not None
        ctx.maker.esp_idf(want or str(env.lock.get("version") or ""), set(build.targets))

    def variables(self, env: Ambient, toolchain: Path | None, ctx: Resolving) -> dict[str, str]:
        out = {"IDF_PATH": str(env.path)}
        if ctx.maker is not None and env.source == "built":
            out["IDF_TOOLS_PATH"] = str(ctx.maker.idf_tools())
        return out

    def summary(self, lock: dict[str, Any]) -> str:
        return f"ESP-IDF v{lock.get('version') or '?'} ({(lock.get('commit') or '?')[:12]})"


ZEPHYR = ZephyrKind()
ESP_IDF = EspIdfKind()
