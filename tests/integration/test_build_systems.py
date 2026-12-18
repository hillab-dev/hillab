"""Build systems from the ``hillab.build_systems`` entry-point group (decision 0032): a plug-in's
system is checked by ``hillab check``, takes its ``with:`` settings, has environments of its own,
and builds end to end; an unknown system is refused with the installed ones named."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from hillab.build import environments as envs
from hillab.build import systems
from hillab.build.artifacts import ArtifactBlobs
from hillab.build.runner import BuildContext, run_build
from hillab.home import Config, HealthConfig
from hillab.plan.check import check_plan
from hillab.plan.compile import CompileError, Filters, compile_plan
from hillab.plan.loader import load_plan
from hillab.plan.models import Build, Plan
from hillab.records.writer import ResultsTree
from hillab.sched.engine import Engine, RunError, RunRequest
from hillab.sched.repro import read_provenance

SYSTEM = '''
import sys
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from hillab.build.environments import Ambient
from hillab.build.systems import BaseBuildSystem

# what the build runs: writes the image, with what it was given, into the build directory
SCRIPT = """
import json, os, sys
from pathlib import Path
out = Path(sys.argv[1])
(out / "image.bin").write_text(json.dumps({
    "greeting": sys.argv[2],
    "times": int(sys.argv[3]),
    "target": os.environ["HILLAB_TARGET"],
    "fakeos": os.environ.get("FAKEOS_HOME"),
}))
(out / "notes.txt").write_text("not an artifact")
print("built image.bin")
"""


class FakeSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    greeting: str = "hello"
    times: int = 1
    fakeos: str | None = None  # the FakeOS release the build needs, if any


class FakeOS:
    """A FakeOS install: a directory with a VERSION file, found through FAKEOS_HOME."""

    kind = "fakeos"
    describes = "a FakeOS install (VERSION)"
    found_by = "no FakeOS (set FAKEOS_HOME)"
    runs_in_workspace = False

    def wanted(self, build, plan):
        want = build.with_.get("fakeos")
        return want, want

    def ambient(self, source, provenance):
        import os

        home = os.environ.get("FAKEOS_HOME")
        return self.read(Path(home)) if home else None

    def claims(self, path):
        return (path / "VERSION").is_file() and (path / "fakeos").is_dir()

    def read(self, path):
        try:
            version = (path / "VERSION").read_text().strip()
        except OSError as e:
            raise ValueError(f"no FakeOS at {path}") from e
        return Ambient(self.kind, path, {"version": version})

    def problem(self, want, env, build, ctx):
        have = env.lock["version"]
        return None if have == want else f"the plan wants FakeOS {want}, {env.path} has {have}"

    def variables(self, env, toolchain, ctx):
        return {"FAKEOS_HOME": str(env.path)}

    def summary(self, lock):
        return f"FakeOS {lock.get('version')}"


class FakeBuild(BaseBuildSystem):
    name = "fakebuild"
    runner = "fakebuild"
    tool_name = "python"
    default_artifacts = ("image.bin",)
    Settings = FakeSettings
    environment_kind = FakeOS()

    def command(self, build, target, build_dir, source, plan_root=None, workspace=None,
                settings=None):
        return [sys.executable, "-c", SCRIPT, str(build_dir), settings.greeting,
                str(settings.times)]


class Plain(BaseBuildSystem):
    name = "plain"
    runner = "plain"

    def command(self, build, target, build_dir, source, plan_root=None, workspace=None,
                settings=None):
        return [sys.executable, "-c", "pass"]
'''


@pytest.fixture
def plugin(tmp_path, monkeypatch):
    """A package installed as pip would: a module and a dist-info with its entry points."""
    site = tmp_path / "site"
    (site / "fake_build-0.1.dist-info").mkdir(parents=True)
    (site / "fake_build.py").write_text(SYSTEM)
    (site / "fake_build-0.1.dist-info" / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: fake-build\nVersion: 0.1\n"
    )
    (site / "fake_build-0.1.dist-info" / "entry_points.txt").write_text(
        "[hillab.build_systems]\nfakebuild = fake_build:FakeBuild\nplain = fake_build:Plain\n"
    )
    monkeypatch.syspath_prepend(str(site))
    monkeypatch.delenv("FAKEOS_HOME", raising=False)
    systems.clear()
    yield site
    sys.modules.pop("fake_build", None)
    systems.clear()


def fakeos(path: Path, version: str) -> Path:
    (path / "fakeos").mkdir(parents=True)
    (path / "VERSION").write_text(version + "\n")
    return path


def write_plan(root: Path, build: str) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "hillab.yaml").write_text(
        f'schema_version: "1"\nname: demo\ndefaults:\n  timeout: 60s\nbuilds:\n{build}'
    )
    return root


def diags(root: Path, code: str) -> list:
    lp = load_plan(root / "hillab.yaml")
    assert lp.plan is not None, lp.diagnostics
    check_plan(lp)
    return [d for d in lp.diagnostics if d.code == code]


# --------------------------------------------------------------------------- the registry


def test_the_built_in_systems_come_from_the_entry_point_group():
    assert {"zephyr", "esp-idf", "yocto"} <= set(systems.names())
    zephyr = systems.get("zephyr")
    assert zephyr is not None and zephyr.runner == "west"
    assert systems.get("zephyr") is zephyr  # made once
    assert systems.environment_kind_of(zephyr) is envs.ZEPHYR
    assert systems.environment_kind_of(systems.get("esp-idf")) is envs.ESP_IDF
    assert systems.environment_kind_of(systems.get("yocto")) is None  # no environments
    assert set(envs.kinds()) == {"zephyr", "esp-idf"}


def test_an_unknown_system_is_refused_with_the_installed_ones_named(plugin, tmp_path):
    b = Build.model_validate({"id": "app", "system": "cmake", "targets": ["x"]})
    with pytest.raises(ValueError) as e:
        systems.system_for(b)
    assert "build 'app': build system 'cmake' is not installed" in str(e.value)
    assert "installed: esp-idf, fakebuild, plain, yocto, zephyr" in str(e.value)
    assert "hillab.build_systems" in str(e.value)

    root = write_plan(tmp_path / "p", "  - id: app\n    system: cmake\n    targets: [x]\n")
    (err,) = diags(root, "unknown_build_system")
    assert err.severity == "error" and "build system 'cmake' is not installed" in err.message
    text = (root / "hillab.yaml").read_text().splitlines()
    assert err.line is not None and "system: cmake" in text[err.line - 1]

    plan = Plan.model_validate(
        {"schema_version": "1", "name": "p", "builds": [b.model_dump(by_alias=True)]}
    )
    with pytest.raises(CompileError, match="build system 'cmake' is not installed"):
        compile_plan(plan, "manual")


def test_a_build_with_its_own_command_needs_no_system(tmp_path):
    root = write_plan(
        tmp_path / "p", "  - id: app\n    system: cmake\n    command: make\n    targets: [x]\n"
    )
    assert diags(root, "unknown_build_system") == []


def test_a_system_name_must_look_like_one():
    with pytest.raises(ValueError):
        Build.model_validate({"id": "a", "system": "Not A Name", "targets": ["x"]})


# --------------------------------------------------------------------------------- with:


@pytest.mark.parametrize(
    ("given", "message"),
    [
        ("{ greeting: hi, times: twice }", "system 'fakebuild': with.times: "),
        ("{ greting: hi }", "with.greting: not a setting (settings: fakeos, greeting, times)"),
    ],
)
def test_check_validates_with_against_the_systems_settings(plugin, tmp_path, given, message):
    root = write_plan(
        tmp_path / "p",
        f"  - id: app\n    system: fakebuild\n    targets: [x]\n    with: {given}\n",
    )
    (err,) = diags(root, "build_settings")
    assert err.severity == "error" and message in err.message
    assert err.message.startswith("build 'app': ")


def test_check_accepts_good_settings_and_none(plugin, tmp_path):
    root = write_plan(
        tmp_path / "p",
        "  - id: a\n    system: fakebuild\n    targets: [x]\n    with: { greeting: hi }\n"
        "  - id: b\n    system: fakebuild\n    targets: [x]\n",
    )
    assert diags(root, "build_settings") == []


def test_the_built_in_systems_take_no_settings(tmp_path):
    root = write_plan(
        tmp_path / "p", "  - id: app\n    targets: [native_sim]\n    with: { pristine: always }\n"
    )
    (err,) = diags(root, "build_settings")
    assert "system 'zephyr': with: takes no settings" in err.message


def test_with_on_a_command_build_is_a_warning(plugin, tmp_path):
    root = write_plan(
        tmp_path / "p",
        "  - id: app\n    system: fakebuild\n    command: make\n    targets: [x]\n"
        "    with: { greeting: hi }\n",
    )
    (warn,) = diags(root, "build_settings_unused")
    assert warn.severity == "warning"


def test_a_builder_whose_system_refuses_the_settings_records_broken(plugin, tmp_path):
    """A worker's system may differ from the coordinator's: it checks ``with:`` again."""
    build = Build.model_validate(
        {"id": "app", "system": "fakebuild", "targets": ["x"], "with": {"times": "many"}}
    )
    plan = Plan.model_validate(
        {"schema_version": "1", "name": "p", "builds": [build.model_dump(by_alias=True)]}
    )
    ctx = BuildContext(
        plan=plan,
        plan_root=tmp_path,
        store=ArtifactBlobs(tmp_path / "artifacts"),
        work=tmp_path / "work",
        run_id="r_1",
        job_id="j_1",
        attempt=1,
        attempt_dir=tmp_path / "attempt",
        environment={},
        timeout_s=30,
    )
    rec = run_build(ctx, build, "x")
    assert rec.status == "broken"
    (d,) = rec.diagnoses
    assert d.code == "bad_settings" and d.message.startswith("build system 'fakebuild': with.times")


# ------------------------------------------------------------------------------ end to end


def test_a_plug_in_system_builds_with_its_settings_and_environment(
    plugin, tmp_path, home, monkeypatch
):
    os_dir = fakeos(tmp_path / "fakeos-2.1", "2.1")
    envs_dir = home.envs
    monkeypatch.setenv("FAKEOS_HOME", str(fakeos(tmp_path / "fakeos-1.0", "1.0")))
    # the ambient FakeOS is 1.0; the plan wants 2.1, adopted
    assert envs.adopt(envs_dir, os_dir).kind == "fakeos"
    root = write_plan(
        tmp_path / "proj",
        "  - id: app\n    system: fakebuild\n    targets: [board-a]\n"
        "    with: { greeting: hi, times: 3, fakeos: '2.1' }\n",
    )
    engine = Engine(home, Config(health=HealthConfig(canary_idle=None)))
    run = engine.execute(
        engine.prepare(RunRequest(plan_root=root, filters=Filters(builds_only=True)))
    )
    (job,) = run.jobs
    assert job.status == "passed", (job.reason, job.diagnoses)

    tree = ResultsTree(home.results)
    (rec,) = [tree.read_record(p) for p in tree.records(run.run_id)]
    assert rec.runner == "fakebuild" and rec.artifact
    image = json.loads(ArtifactBlobs(home.artifacts).file(rec.artifact, "image.bin").read_text())
    assert image == {"greeting": "hi", "times": 3, "target": "board-a", "fakeos": str(os_dir)}
    with pytest.raises(KeyError):
        ArtifactBlobs(home.artifacts).file(rec.artifact, "notes.txt")

    prov = read_provenance(tree, run.run_id)
    assert prov is not None
    (env,) = prov.environments.values()
    assert env.kind == "fakeos" and env.source == "adopted" and env.wanted == "2.1"
    assert env.key == envs.key_of("fakeos", {"version": "2.1"})
    assert envs.summary(env) == "FakeOS 2.1"


def test_a_plug_in_systems_environment_that_isnt_here_stops_the_run(
    plugin, tmp_path, home, monkeypatch
):
    monkeypatch.setenv("FAKEOS_HOME", str(fakeos(tmp_path / "fakeos-1.0", "1.0")))
    root = write_plan(
        tmp_path / "proj",
        "  - id: app\n    system: fakebuild\n    targets: [board-a]\n    with: { fakeos: '2.1' }\n",
    )
    engine = Engine(home, Config(health=HealthConfig(canary_idle=None)))
    with pytest.raises(RunError) as e:
        engine.prepare(RunRequest(plan_root=root, filters=Filters(builds_only=True)))
    assert "the plan wants FakeOS 2.1" in str(e.value) and "hillab env adopt" in str(e.value)


def test_a_system_without_environments_resolves_none(plugin, tmp_path, home):
    root = write_plan(tmp_path / "proj", "  - id: app\n    system: plain\n    targets: [x]\n")
    lp = load_plan(root / "hillab.yaml")
    assert lp.plan is not None
    assert envs.wanted(lp.plan.builds[0], lp.plan) is None
    res = envs.resolve(lp.plan, lp.plan.builds, root, ambient={})
    assert res.environments == {} and res.problems == []
