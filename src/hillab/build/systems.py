"""Build systems: what differs between building Zephyr, ESP-IDF, Yocto, or a plug-in's system.

The build runner (``runner.py``) owns everything the systems share: the work directory, the
log, timeouts, diagnoses, the artifact store and the build record. A system supplies the rest:

* ``command``: the argv for one target, run in ``cwd`` with ``environment`` added;
* ``default_artifacts`` (globs in the build dir) and ``extra_files``: what is stored;
* ``sizes``: ROM and RAM for the size gates;
* ``tool_versions`` and ``check_toolchain``: provenance and the plan's ``toolchain`` pin;
* ``preflight``: a reason the system can't build here at all, checked once per run;
* optionally ``Settings``: a pydantic model for the build's ``with:`` (decision 0030), passed
  to ``command`` as ``settings``;
* optionally ``environment_kind``: how the system's environments are found, checked and keyed
  (``environments.EnvironmentKind``, decision 0010). A system without one has none.

Every system, the built-in ones too, registers in the ``hillab.build_systems`` entry-point
group under its ``name`` (decision 0032). ``BaseBuildSystem`` gives the optional methods a
default, so a plug-in can start from ``name``, ``runner`` and ``command``.

Written with Yocto in view (bitbake through kas) so the seam doesn't fix an MCU-only shape:
an image is many files, found by globs; per-build provenance (``dependencies.lock``, the kas
lock) is kept as artifacts, content-addressed like the binaries; a build may take hours, so
timeouts stay the plan's; ``target`` is whatever the system builds for (a board, a chip, a
``MACHINE``).
"""

from __future__ import annotations

import functools
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from hillab import extensions
from hillab.build import eim, size
from hillab.placement import Requirement
from hillab.util import hostos
from hillab.util.registry import Registry
from hillab.util.tools import tool

if TYPE_CHECKING:
    from hillab.build.environments import EnvironmentKind
    from hillab.build.provenance import ToolchainCheck
    from hillab.plan.models import Build


class BuildSystem(Protocol):
    name: str  # the plan's ``system``
    runner: str  # the build record's ``runner``
    tool_name: str  # named when the build command isn't found
    default_artifacts: tuple[str, ...]
    # optional: ``Settings`` (a pydantic model for the build's ``with:``) and
    # ``environment_kind`` (an ``environments.EnvironmentKind``); see ``settings_of`` and
    # ``environment_kind_of``

    def command(
        self,
        build: Build,
        target: str,
        build_dir: Path,
        source: Path,
        plan_root: Path | None = None,
        workspace: Path | None = None,
        settings: Any = None,
    ) -> list[str]:
        """The argv. ``settings``: the build's ``with:``, validated by ``Settings`` with its
        defaults filled in; None for a system without ``Settings``."""
        ...

    def extra_files(self, build_dir: Path, source: Path) -> dict[str, Path]:
        """Files stored beyond the plan's ``artifacts``, by their name in the artifact."""
        ...

    def cwd(self, plan_root: Path, source: Path) -> Path: ...
    def environment(self, env: dict[str, str]) -> dict[str, str]: ...
    def sizes(
        self, log_text: str, build_dir: Path, files: dict[str, Path]
    ) -> tuple[int | None, int | None, str]: ...
    def tool_versions(self) -> dict[str, str]: ...
    def check_toolchain(self, name: str, want: str, versions: dict[str, str]) -> ToolchainCheck: ...
    def toolchain_names(self) -> tuple[str, ...]: ...
    def preflight(self, plan_root: Path) -> str | None: ...
    def requirements(self, target: str | None, in_container: bool) -> list[Requirement]: ...


def _elf_sizes(log_text: str, files: dict[str, Path]) -> tuple[int | None, int | None, str]:
    elf = next((p for rel, p in files.items() if rel.endswith(".elf")), None)
    return size.measure(log_text, elf)


class BaseBuildSystem:
    """Defaults for a build system's optional methods: no extra files, built in the source
    directory with the environment as it is, sizes from the first ``.elf``, no tool versions
    or toolchain pins, nothing to check first and nothing to place it by. A plug-in subclasses
    it and writes ``name``, ``runner`` and ``command``, and whatever else it needs."""

    name: str
    runner: str
    tool_name: str = ""
    default_artifacts: tuple[str, ...] = ()

    def command(
        self,
        build: Build,
        target: str,
        build_dir: Path,
        source: Path,
        plan_root: Path | None = None,
        workspace: Path | None = None,
        settings: Any = None,
    ) -> list[str]:
        raise NotImplementedError

    def extra_files(self, build_dir: Path, source: Path) -> dict[str, Path]:
        return {}

    def cwd(self, plan_root: Path, source: Path) -> Path:
        return source

    def environment(self, env: dict[str, str]) -> dict[str, str]:
        return env

    def sizes(
        self, log_text: str, build_dir: Path, files: dict[str, Path]
    ) -> tuple[int | None, int | None, str]:
        return _elf_sizes(log_text, files)

    def tool_versions(self) -> dict[str, str]:
        return {}

    def toolchain_names(self) -> tuple[str, ...]:
        return ()

    def check_toolchain(self, name: str, want: str, versions: dict[str, str]) -> ToolchainCheck:
        from hillab.build.provenance import ToolchainCheck

        return ToolchainCheck(False, f"{self.name} has no toolchain {name!r}", f"{name}@{want}")

    def preflight(self, plan_root: Path) -> str | None:
        return None

    def requirements(self, target: str | None, in_container: bool) -> list[Requirement]:
        return []


PATH_MAP_ROOT = "/hillab"


def zephyr_path_maps(
    build_dir: Path, source: Path, plan_root: Path | None = None, workspace: Path | None = None
) -> dict[str, str]:
    """Where the paths a build writes into its binaries (debug info, ``__FILE__``) are mapped
    to, so the artifact doesn't depend on where the project is checked out or built: a rerun
    from another checkout (``hillab repro``) gives the same bytes. Ordered general to
    specific: GCC applies the last map that matches.

    A debugger finds the sources again with ``set substitute-path /hillab/src <source>``
    (and the same for the others)."""
    from hillab.build.provenance import west_workspace

    paths: dict[Path, str] = {}
    # the environment the build was given (decision 0010), else the one around the source
    workspace = (
        workspace
        or west_workspace(source)
        or (Path(os.environ["ZEPHYR_BASE"]).parent if os.environ.get("ZEPHYR_BASE") else None)
    )
    if workspace is not None:
        paths[workspace.resolve()] = f"{PATH_MAP_ROOT}/ws"
    if plan_root is not None:
        paths[plan_root.resolve()] = f"{PATH_MAP_ROOT}/plan"
    paths[source.resolve()] = f"{PATH_MAP_ROOT}/src"
    paths[build_dir.resolve()] = f"{PATH_MAP_ROOT}/build"
    return {str(p): to for p, to in sorted(paths.items(), key=lambda kv: len(str(kv[0])))}


class Zephyr:
    name = "zephyr"
    runner = "west"
    tool_name = "west"
    default_artifacts: tuple[str, ...] = (
        "zephyr/zephyr.elf",
        "zephyr/zephyr.hex",
        "zephyr/zephyr.bin",
        "zephyr/zephyr.exe",  # native_sim
    )

    @property
    def environment_kind(self) -> EnvironmentKind:
        from hillab.build.environments import ZEPHYR

        return ZEPHYR

    def command(
        self,
        build: Build,
        target: str,
        build_dir: Path,
        source: Path,
        plan_root: Path | None = None,
        workspace: Path | None = None,
        settings: Any = None,
    ) -> list[str]:
        argv = [tool("west"), "build", "-b", target, "-d", str(build_dir), "--pristine", "auto"]
        for s in build.snippets:
            argv += ["-S", s]
        argv.append(str(source))
        maps = " ".join(
            f"-ffile-prefix-map={p}={to}"
            for p, to in zephyr_path_maps(build_dir, source, plan_root, workspace).items()
        )
        extra = list(build.extra_args)
        for var in ("EXTRA_CFLAGS", "EXTRA_CXXFLAGS", "EXTRA_AFLAGS"):
            # the plan's own value, if it sets one, keeps its flags (ours after them)
            i = next((i for i, a in enumerate(extra) if a.startswith(f"-D{var}=")), None)
            if i is None:
                extra.append(f"-D{var}={maps}")
            else:
                extra[i] = f"{extra[i]} {maps}"
        return [*argv, "--", *extra]

    def extra_files(self, build_dir: Path, source: Path) -> dict[str, Path]:
        # what flashing and QEMU need beyond the binaries (decision D5)
        names = ("zephyr/runners.yaml", "zephyr/.config")
        return {n: build_dir / n for n in names if (build_dir / n).is_file()}

    def cwd(self, plan_root: Path, source: Path) -> Path:
        from hillab.build.provenance import west_workspace

        return west_workspace(plan_root) or plan_root

    def environment(self, env: dict[str, str]) -> dict[str, str]:
        """Zephyr's own default, spelled out: with CMake 4 (Homebrew's, on macOS) Zephyr 4.2's
        SDK lookup fails when ``ZEPHYR_TOOLCHAIN_VARIANT`` is unset ("if given arguments ...
        Unknown arguments specified" in FindZephyr-sdk.cmake)."""
        env.setdefault("ZEPHYR_TOOLCHAIN_VARIANT", "zephyr")
        return env

    def sizes(
        self, log_text: str, build_dir: Path, files: dict[str, Path]
    ) -> tuple[int | None, int | None, str]:
        return _elf_sizes(log_text, files)

    def tool_versions(self) -> dict[str, str]:
        from hillab.build import provenance as prov

        versions: dict[str, str] = {}
        for name, argv in {
            "west": [tool("west"), "--version"],
            "cmake": ["cmake", "--version"],
            "ninja": ["ninja", "--version"],
            "dtc": ["dtc", "--version"],
        }.items():
            v = prov.first_version(prov.run_quiet(argv))
            if v:
                versions[name] = v
        sdk, _ = prov.find_zephyr_sdk()
        if sdk:
            versions["zephyr-sdk"] = sdk
        return versions

    def toolchain_names(self) -> tuple[str, ...]:
        return ("zephyr-sdk",)

    def check_toolchain(self, name: str, want: str, versions: dict[str, str]) -> ToolchainCheck:
        from hillab.build.provenance import ToolchainCheck

        spec = f"{name}@{want}"
        found = versions.get("zephyr-sdk")
        if found is None:
            return ToolchainCheck(
                False, f"toolchain {spec} required but no Zephyr SDK was found", spec
            )
        if found != want:
            return ToolchainCheck(
                False, f"toolchain {spec} required but zephyr-sdk {found} is installed", spec, found
            )
        return ToolchainCheck(True, f"zephyr-sdk {found}", spec, found)

    def requirements(self, target: str | None, in_container: bool) -> list[Requirement]:
        """west on the host (a container runtime's image has its own), and what the target's
        simulator needs to be built: a native_sim or ``*_bsim`` build is one (decision 0009)."""
        reqs = (
            []
            if in_container
            else [Requirement("tool", "west", "a Zephyr build", hint="pip install west")]
        )
        board = (target or "").split("/")[0]
        if board.endswith("_bsim"):
            from hillab.station.providers.bsim import requirements as bsim

            reqs += bsim(target)
        elif board in ("native_sim", "native_posix"):
            from hillab.station.providers.native_sim import requirements as native_sim

            reqs += native_sim(target)
        return reqs

    def preflight(self, plan_root: Path) -> str | None:
        from hillab.build.provenance import NO_WORKSPACE_HELP, west_workspace

        if west_workspace(plan_root) is None:
            return NO_WORKSPACE_HELP.format(root=plan_root)
        return None


_PYTHON_MINIMUM_RX = re.compile(r"^set\(PYTHON_MINIMUM_REQUIRED\s+([0-9]+(?:\.[0-9]+)*)\)", re.M)


def zephyr_python_minimum(zephyr: Path) -> tuple[int, ...] | None:
    """The oldest Python a Zephyr checkout's ``west build`` accepts: ``PYTHON_MINIMUM_REQUIRED``
    in its ``cmake/modules/python.cmake`` (3.12 for Zephyr 4.5). None if it can't be read."""
    try:
        text = (zephyr / "cmake" / "modules" / "python.cmake").read_text(encoding="utf-8")
    except OSError:
        return None
    m = _PYTHON_MINIMUM_RX.search(text)
    return tuple(int(x) for x in m.group(1).split(".")) if m else None


def zephyr_python_problem(
    plan_root: Path, running: tuple[int, ...] = tuple(sys.version_info[:3])
) -> str | None:
    """Why the Python running HIL Lab (the one west's environment gives it: the quickstart
    installs both together) is older than the Zephyr it would build with accepts, or None."""
    from hillab.build.provenance import west_workspace

    if os.environ.get("ZEPHYR_BASE"):
        zephyr = Path(os.environ["ZEPHYR_BASE"])
    elif (ws := west_workspace(plan_root)) is not None:
        zephyr = ws / "zephyr"
    else:
        return None  # no workspace: preflight says so
    need = zephyr_python_minimum(zephyr)
    if need is None or running[: len(need)] >= need:
        return None
    want = ".".join(map(str, need))
    have = ".".join(map(str, running[:2]))
    return (
        f"this Python is {have}, and the Zephyr at {zephyr} needs {want} or later "
        f"(PYTHON_MINIMUM_REQUIRED in cmake/modules/python.cmake): `west build` will refuse "
        f"it. Install HIL Lab and west together in a Python {want}+ environment"
    )


# ---------------------------------------------------------------------------------------- ESP-IDF


_VENV_PYTHON = "Scripts/python.exe" if hostos.WINDOWS else "bin/python"


def idf_path(env: Mapping[str, str] | None = None) -> Path | None:
    """The ESP-IDF to build with: ``env``'s ``IDF_PATH`` (a chosen environment, decision 0010),
    else this process's, else the install guide's ``~/esp/esp-idf``, else the one selected in
    Espressif's installer (``eim``)."""
    for candidate in (
        (env or {}).get("IDF_PATH"),
        os.environ.get("IDF_PATH"),
        str(Path.home() / "esp" / "esp-idf"),
        *(str(i.path) for i in eim.installed()),
    ):
        if candidate and (Path(candidate) / "tools" / "idf.py").is_file():
            return Path(candidate)
    return None


def idf_version(root: Path) -> str | None:
    """``6.1.1`` from ``tools/cmake/version.cmake``."""
    try:
        text = (root / "tools" / "cmake" / "version.cmake").read_text(encoding="utf-8")
    except OSError:
        return None
    parts = [re.search(rf"IDF_VERSION_{k}\s+(\d+)", text) for k in ("MAJOR", "MINOR", "PATCH")]
    return ".".join(m.group(1) for m in parts if m) if all(parts) else None


def _tools_dir(tools_path: str | None = None) -> Path:
    return Path(tools_path or os.environ.get("IDF_TOOLS_PATH") or Path.home() / ".espressif")


def idf_python(root: Path, tools_path: str | None = None) -> Path | None:
    """The Python environment ``install.sh`` made for this ESP-IDF. ``idf_tools.py`` names the
    environment after the Python running it, so it has to run with this one, not ours."""
    env = os.environ.get("IDF_PYTHON_ENV_PATH")
    if env and (Path(env) / _VENV_PYTHON).exists():
        return Path(env) / _VENV_PYTHON
    by_eim = None if tools_path else eim.find(root)
    if by_eim is not None and by_eim.python.exists():
        return by_eim.python
    version = idf_version(root)
    if version is None:
        return None
    major_minor = ".".join(version.split(".")[:2])
    found = sorted(
        (_tools_dir(tools_path) / "python_env").glob(f"idf{major_minor}_py*_env/{_VENV_PYTHON}"),
        key=lambda p: [int(x) for x in re.findall(r"\d+", p.parent.parent.name.split("_py")[1])],
    )
    return found[-1] if found else None


def idf_environment(root: Path, tools_path: str | None = None) -> tuple[dict[str, str], str | None]:
    """(variables, problem): what ``export.sh`` would set, from ``idf_tools.py export``, or from
    the activation script when ``eim`` installed it.

    Kept per ESP-IDF and state of its tools directory: a toolchain installed later (``install.sh
    esp32s3`` on a machine set up for the C3) is seen at the next build, without a restart."""
    by_eim = None if tools_path else eim.find(root)
    tools = by_eim.tools if by_eim is not None else _tools_dir(tools_path)
    stamp = tuple(
        (p.name, p.stat().st_mtime_ns) if p.exists() else (p.name, 0)
        for p in (
            *(tools / "tools", tools / "python_env", tools / "idf-env.json"),
            *((by_eim.activation,) if by_eim is not None else ()),
        )
    )
    return _idf_environment(root, tools_path, stamp)


@functools.cache
def _idf_environment(
    root: Path, tools_path: str | None, stamp: tuple[tuple[str, int], ...]
) -> tuple[dict[str, str], str | None]:
    by_eim = None if tools_path else eim.find(root)
    if by_eim is not None:
        try:
            return {**by_eim.variables(), "IDF_PATH": str(root)}, None
        except (OSError, subprocess.SubprocessError) as e:
            return {}, f"couldn't read ESP-IDF's environment ({by_eim.activation}): {e}"
    py = idf_python(root, tools_path)
    if py is None:
        how = "install.bat" if hostos.WINDOWS else "install.sh"
        return {}, f"ESP-IDF at {root} has no Python environment; run {root / how} <chip> first"
    try:
        out = subprocess.run(
            [str(py), str(root / "tools" / "idf_tools.py"), "export", "--format", "key-value"],
            env={
                **os.environ,
                "IDF_PATH": str(root),
                **({"IDF_TOOLS_PATH": tools_path} if tools_path else {}),
            },
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        return {}, f"couldn't read ESP-IDF's environment: {e}"
    if out.returncode != 0:
        tail = (out.stderr or out.stdout).strip().splitlines()[-1:] or [""]
        return {}, f"couldn't read ESP-IDF's environment (idf_tools.py export): {tail[0]}"
    env = {"IDF_PATH": str(root)}
    for line in out.stdout.splitlines():
        key, sep, value = line.partition("=")
        if sep and key.isidentifier():
            env[key] = value
    return env, None


def idf_command(cmd: list[str], env: Mapping[str, str]) -> list[str]:
    """``cmd`` with an ``idf.py`` that can be started: Windows doesn't run a ``.py`` file, and
    after ``eim`` it isn't on ``PATH``, but a function of the shell. Then ESP-IDF's Python runs it."""
    root, venv = env.get("IDF_PATH"), env.get("IDF_PYTHON_ENV_PATH")
    if cmd[0] != "idf.py" or not root or not venv:
        return cmd
    if not hostos.WINDOWS and shutil.which("idf.py", path=env.get("PATH")):
        return cmd
    return [str(Path(venv) / _VENV_PYTHON), str(Path(root) / "tools" / "idf.py"), *cmd[1:]]


def _in_front(added: str, path: str) -> str:
    """``PATH`` with ESP-IDF's folders: ``idf_tools.py`` says where the old one goes, ``eim``
    only what to put before it."""
    old = "%PATH%" if hostos.WINDOWS else "$PATH"
    return (
        added.replace(old, path) if old in added else os.pathsep.join(filter(None, (added, path)))
    )


def _sum_ram(layout: list[dict[str, object]]) -> int:
    """Used bytes of the chip's RAM regions: every memory type with a size, except flash."""
    total = 0
    for m in layout:
        name = str(m.get("name", ""))
        if not name.lower().startswith("flash") and int(m.get("total", 0) or 0) > 0:  # type: ignore[call-overload]
            total += int(m.get("used", 0) or 0)  # type: ignore[call-overload]
    return total


class EspIdf:
    name = "esp-idf"
    runner = "idf.py"
    tool_name = "idf.py"
    # flasher_args.json names the images and offsets (Phase 2b D27); the ELF is for decoding
    # backtraces. Everything flasher_args.json names is added by extra_files.
    default_artifacts: tuple[str, ...] = ("flasher_args.json", "*.elf", "*.bin")

    @property
    def environment_kind(self) -> EnvironmentKind:
        from hillab.build.environments import ESP_IDF

        return ESP_IDF

    def command(
        self,
        build: Build,
        target: str,
        build_dir: Path,
        source: Path,
        plan_root: Path | None = None,
        workspace: Path | None = None,
        settings: Any = None,
    ) -> list[str]:
        # sdkconfig in the build dir: ESP-IDF writes it into the project by default, which would
        # dirty the checkout and mix up builds for different chips.
        return [
            "idf.py",
            "-C",
            str(source),
            "-B",
            str(build_dir),
            f"-DIDF_TARGET={target}",
            f"-DSDKCONFIG={build_dir / 'sdkconfig'}",
            *build.extra_args,
            "build",
        ]

    def extra_files(self, build_dir: Path, source: Path) -> dict[str, Path]:
        files: dict[str, Path] = {}
        for name in ("sdkconfig",):
            if (build_dir / name).is_file():
                files[name] = build_dir / name
        if (source / "dependencies.lock").is_file():  # the component manager's lock
            files["dependencies.lock"] = source / "dependencies.lock"
        try:
            args = json.loads((build_dir / "flasher_args.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return files
        for rel in (args.get("flash_files") or {}).values():
            if (build_dir / rel).is_file():
                files[rel] = build_dir / rel
        return files

    def cwd(self, plan_root: Path, source: Path) -> Path:
        return source

    def environment(self, env: dict[str, str]) -> dict[str, str]:
        root = idf_path(env)  # the chosen environment's IDF_PATH (decision 0010), if any
        if root is None:
            return env
        extra, _ = idf_environment(root, env.get("IDF_TOOLS_PATH"))
        for key, value in extra.items():
            if key == "PATH":
                value = _in_front(value, env.get("PATH", ""))
            env[key] = value
        env.pop("IDF_DEACTIVATE_FILE_PATH", None)
        return env

    def sizes(
        self, log_text: str, build_dir: Path, files: dict[str, Path]
    ) -> tuple[int | None, int | None, str]:
        """ROM: the image's size in flash; RAM: the chip's RAM regions in use (esp_idf_size)."""
        root = idf_path()
        py = idf_python(root) if root else None
        maps = sorted(p for p in build_dir.glob("*.map") if p.is_file())
        if py is not None and maps:
            try:
                out = subprocess.run(
                    [str(py), "-m", "esp_idf_size", "--format", "json2", str(maps[0])],
                    capture_output=True,
                    text=True,
                    timeout=120,
                    check=False,
                )
                data = json.loads(out.stdout) if out.returncode == 0 else None
            except (OSError, subprocess.TimeoutExpired, ValueError):
                data = None
            if isinstance(data, dict) and "total_size" in data:
                return int(data["total_size"]), _sum_ram(data.get("layout") or []), "esp_idf_size"
        return _elf_sizes(log_text, files)

    def tool_versions(self) -> dict[str, str]:
        root = idf_path()
        version = idf_version(root) if root else None
        return {"esp-idf": version} if version else {}

    def toolchain_names(self) -> tuple[str, ...]:
        return ("esp-idf",)

    def check_toolchain(self, name: str, want: str, versions: dict[str, str]) -> ToolchainCheck:
        from hillab.build.provenance import ToolchainCheck

        spec = f"{name}@{want}"
        found = versions.get("esp-idf")
        if found is None:
            return ToolchainCheck(
                False, f"toolchain {spec} required but no ESP-IDF was found (set IDF_PATH)", spec
            )
        # "v6.1" pins the minor release, "v6.1.1" the patch
        want_parts = want.removeprefix("v").split(".")
        if found.split(".")[: len(want_parts)] != want_parts:
            return ToolchainCheck(
                False, f"toolchain {spec} required but ESP-IDF {found} is installed", spec, found
            )
        return ToolchainCheck(True, f"esp-idf {found}", spec, found)

    def requirements(self, target: str | None, in_container: bool) -> list[Requirement]:
        """ESP-IDF finds its tools through ``IDF_PATH`` (its preflight checks that)."""
        return []

    def preflight(self, plan_root: Path) -> str | None:
        root = idf_path()
        if root is None:
            return (
                "no ESP-IDF found: set IDF_PATH to your ESP-IDF checkout (e.g. ~/esp/esp-idf), "
                "installed with its install.sh, or install it with Espressif's installer (eim)"
            )
        _, problem = idf_environment(root)
        return problem


# ------------------------------------------------------------------------------- registry

_registry: Registry[Any] = Registry.of(extensions.BUILD_SYSTEMS)
_made: dict[str, tuple[Any, BuildSystem]] = {}  # name -> (what the entry point named, instance)


def _instance(name: str, obj: Any) -> BuildSystem:
    """The system an entry point names: a class is made once (with no arguments), an object
    is used as it is."""
    made = _made.get(name)
    if made is None or made[0] is not obj:
        made = (obj, obj() if isinstance(obj, type) else obj)
        _made[name] = made
    return made[1]


def systems() -> dict[str, BuildSystem]:
    """Every build system that loaded, by name."""
    return {name: _instance(name, obj) for name, obj in _registry.items()}


def names() -> list[str]:
    return _registry.names()


def get(name: str) -> BuildSystem | None:
    obj = _registry.get(name)
    return _instance(name, obj) if obj is not None else None


def failed() -> dict[str, str]:
    """Build systems registered that didn't load, with the reason."""
    return _registry.failed()


def unknown(name: str) -> str:
    """Why ``name`` isn't a build system here: the ones there are, or that it didn't load."""
    if name in failed():
        return f"build system {name!r} is registered but didn't load ({failed()[name]})"
    known = ", ".join(names()) or "none installed"
    return (
        f"build system {name!r} is not installed (installed: {known}); a plug-in adds one "
        "under the hillab.build_systems entry point group"
    )


def system_for(build: Build) -> BuildSystem:
    system = get(build.system)
    if system is None:
        raise ValueError(f"build {build.id!r}: {unknown(build.system)}")
    return system


def settings_of(system: object) -> type[Any] | None:
    """The system's ``Settings`` model for a build's ``with:``, or None."""
    from hillab.plan.extension_settings import settings_class

    return settings_class(system)


def environment_kind_of(system: object) -> EnvironmentKind | None:
    """The system's environments (``environment_kind``), or None when it has none."""
    return getattr(system, "environment_kind", None)


def clear() -> None:
    """Forget what was loaded (tests that register a build system)."""
    _registry.clear()
    _made.clear()
