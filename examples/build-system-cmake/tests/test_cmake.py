"""The CMake build system: its command, its settings, and a build through HIL Lab. Run from the
repository's root, with the package installed:

    uv pip install -e examples/build-system-cmake
    uv run --no-sync pytest examples/build-system-cmake/tests
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from hillab_cmake import CMake, CMakeSettings

from hillab.build import systems
from hillab.build.artifacts import ArtifactBlobs
from hillab.home import Config, HealthConfig, Home
from hillab.plan import extension_settings
from hillab.plan.compile import Filters
from hillab.plan.models import Build
from hillab.records.writer import ResultsTree
from hillab.sched.engine import Engine, RunRequest

# A project that needs CMake and a build tool, but no compiler: its "firmware" says what it was
# built with.
CMAKELISTS = """\
cmake_minimum_required(VERSION 3.21)
project(demo LANGUAGES NONE)
if(NOT BOARD STREQUAL "board-a")
  message(FATAL_ERROR "no such board: ${BOARD}")
endif()
file(WRITE ${CMAKE_BINARY_DIR}/CMakeFiles/internal.bin "CMake's own")
add_custom_command(OUTPUT app.bin
  COMMAND ${CMAKE_COMMAND} -E echo "${BOARD} ${FLAVOUR}" > app.bin)
add_custom_target(app ALL DEPENDS app.bin)
"""
PRESETS = {
    "version": 3,
    "configurePresets": [
        {
            "name": "release",
            "binaryDir": "${sourceDir}/build",
            "cacheVariables": {"FLAVOUR": "release"},
        }
    ],
}


def command(build: dict | None = None, **settings) -> str:
    b = Build.model_validate({"id": "app", "system": "cmake", "targets": ["x"], **(build or {})})
    argv = CMake().command(b, "x", Path("/b"), Path("/my src"), settings=CMakeSettings(**settings))
    assert argv[:2] == ["sh", "-c"]
    return argv[2]


def test_command_configures_then_builds():
    assert command() == "cmake -S '/my src' -B /b -DBOARD=x && cmake --build /b"


def test_settings_and_extra_args_reach_the_command():
    got = command({"extra_args": ["-DNAME=a b"]}, preset="release", target_variable="MCU", jobs=4)
    assert got == (
        "cmake -S '/my src' -B /b --preset release -DMCU=x '-DNAME=a b' "
        "&& cmake --build /b --parallel 4"
    )


def test_settings_are_checked():
    assert extension_settings.check(CMake(), {"preset": "release"}).ok
    bad = extension_settings.check(CMake(), {"jobs": 0, "presett": "x", "target_variable": "a b"})
    assert {loc for loc, _ in bad.errors} == {("jobs",), ("presett",), ("target_variable",)}


def test_a_machine_without_cmake_says_so(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))
    assert CMake().preflight(tmp_path) == "cmake isn't on PATH"
    assert CMake().tool_versions() == {}


@pytest.fixture
def installed():
    systems.clear()
    if systems.get("cmake") is None:
        pytest.skip("the package isn't installed (uv pip install -e examples/build-system-cmake)")


def test_installed_system_registers_under_its_name(installed):
    assert isinstance(systems.get("cmake"), CMake)


def build(tmp_path: Path, target: str):
    """One build of the project through HIL Lab's scheduler: its job, record and home."""
    root = tmp_path / "proj"
    root.mkdir()
    (root / "CMakeLists.txt").write_text(CMAKELISTS, encoding="utf-8")
    (root / "CMakePresets.json").write_text(json.dumps(PRESETS), encoding="utf-8")
    (root / "hillab.yaml").write_text(
        'schema_version: "1"\nname: demo\nbuilds:\n'
        f"  - id: app\n    system: cmake\n    targets: [{target}]\n"
        "    with: { preset: release, jobs: 2 }\n",
        encoding="utf-8",
    )
    home = Home.resolve(tmp_path / "home").ensure()
    engine = Engine(home, Config(health=HealthConfig(canary_idle=None)))
    run = engine.execute(
        engine.prepare(RunRequest(plan_root=root, filters=Filters(builds_only=True)))
    )
    tree = ResultsTree(home.results)
    (record,) = [tree.read_record(p) for p in tree.records(run.run_id)]
    return run.jobs[0], record, home


needs_cmake = pytest.mark.skipif(shutil.which("cmake") is None, reason="needs cmake")


@needs_cmake
def test_builds_through_hil_lab(installed, tmp_path):
    job, record, home = build(tmp_path, "board-a")
    assert job.status == "passed", (job.reason, record.diagnoses)
    assert record.runner == "cmake" and record.artifact
    blobs = ArtifactBlobs(home.artifacts)
    image = blobs.file(record.artifact, "app.bin").read_text(encoding="utf-8")
    assert image.split() == ["board-a", "release"]
    with pytest.raises(KeyError):  # only the top of the build directory is kept
        blobs.file(record.artifact, "CMakeFiles/internal.bin")
    assert not (tmp_path / "proj" / "build").exists()  # the preset's binaryDir isn't used


@needs_cmake
def test_a_cmake_error_fails_the_build(installed, tmp_path):
    job, record, _ = build(tmp_path, "board-b")
    assert job.status == "failed"
    assert record.diagnoses[0].code == "build_failed"
