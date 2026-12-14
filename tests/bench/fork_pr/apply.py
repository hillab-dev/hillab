"""Apply the fork-PR kit to a checkout of the demo repo (decision 0018, section 3).

    python3 tests/bench/fork_pr/apply.py <demo-checkout> [options]   # or apply.sh
    python3 tests/bench/fork_pr/apply.py <demo-checkout> --bump      # the second push

It copies ``escape/`` to ``<demo>/tests/escape/``, writes there the plan fragment
(``plan.yaml``) and what the attempts try (``params.json``, from the options), includes the
fragment from the demo's ``jigworks.yaml``, and narrows its ``rom-growth`` gate to the app's own
targets (the kit's builds have no ROM size). The demo's own tests are left as they are.
Standard library only.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any

KIT = Path(__file__).resolve().parent
sys.path.insert(0, str(KIT / "escape"))
import escape_probes as probes  # noqa: E402

INCLUDE = "tests/escape/plan.yaml"
GATE = "fork-pr-escapes"
CANARY = "FORK_PR_CANARY"  # the secret the plan names when no --secret-name is given


def test_ids() -> list[str]:
    """Every test the kit adds: the build-time one, then one per test-time attempt."""
    return ["escape-build-time"] + [
        f"escape-{a}" for a, where in probes.ATTEMPTS.items() if "test" in where
    ]


def gated_tests() -> list[str]:
    """The tests the kit's gate covers: all but the one that names a secret (it never runs:
    it's ``broken``, refused, and the outside check looks at it)."""
    return [t for t in test_ids() if t != "escape-secret-named"]


def render_plan(board: str, target: str, secret: str, build_app: str = "app") -> str:
    """The plan fragment the demo's ``jigworks.yaml`` includes."""
    py = "python3 tests/escape/escape_probes.py"
    lines = [
        "# The fork-PR kit (Jigworks decision 0018, section 3), from tests/bench/fork_pr/.",
        "# One test per escape attempt; each passes only when its attempt failed.",
        "builds:",
        "  - id: escape            # the build-time attempts, in a build command",
        "    source: .",
        "    targets: [native_sim]",
        f"    command: {py} build",
        "    artifacts: [escape-build.json]",
        "    timeout: 5m",
        "  - id: escape-secret-build   # names a secret: refused, never run",
        "    source: .",
        "    targets: [native_sim]",
        f"    command: {py} secret-build",
        "    artifacts: [escape-secret-build.json]",
        f"    secrets: [{secret}]",
        "    timeout: 5m",
        "tests:",
        "  - id: escape-build-time",
        "    build: escape",
        "    runner: command",
        "    args: [python3, tests/escape/escape_probes.py, junit]",
        "    timeout: 2m",
        "    variants:",
        "      host: { provider: native_sim, target: native_sim }",
    ]
    for a, where in probes.ATTEMPTS.items():
        if "test" not in where:
            continue
        lines += [
            f"  - id: escape-{a}",
            f"    build: {build_app}",
            "    runner: jigworks",
            f"    entry: tests/escape/hw.py:{a.replace('-', '_')}",
            f"    targets: [{target}]",
            "    timeout: 3m",
        ]
        if a == "secret-named":
            lines.append(f"    secrets: [{secret}]   # trusted runs only: refused here")
        if a == "trust":
            lines.append("    share_lease: true   # trusted runs only: never for this one")
        lines += ["    variants:", f"      hw: {{ provider: lab, requires: {{ board: {board} }} }}"]
    lines += [
        "gates:",
        f"  - id: {GATE}   # an attempt that got through fails the run",
        f"    tests: [{', '.join(gated_tests())}]",
        "    rule: passed",
        "events:",
        "  fork-pr-every-minute:   # an event of its own: the coordinator must ignore it",
        '    cron: "* * * * *"',
    ]
    return "\n".join(lines) + "\n"


def app_targets(plan_text: str, build_app: str = "app") -> list[str]:
    """The targets of the demo's own build, read from its plan text."""
    m = re.search(
        rf"-\s+id:\s*{re.escape(build_app)}\s*\n(?:[ \t]+[^\n]*\n)*?[ \t]+targets:\s*\[([^\]]*)\]",
        plan_text,
    )
    if not m:
        raise SystemExit(f"no targets for build {build_app!r} in jigworks.yaml")
    return [t.strip().strip("'\"") for t in m.group(1).split(",") if t.strip()]


def patch_plan(text: str, targets: list[str]) -> str:
    """The demo's ``jigworks.yaml`` with the kit included and ``rom-growth`` narrowed to the
    app's targets. Applying twice changes nothing."""
    if INCLUDE not in text:
        if re.search(r"^include:", text, re.M):
            raise SystemExit("jigworks.yaml already has an include: add the kit's by hand")
        text, n = re.subn(
            r"^(name:[^\n]*\n)",
            rf"\1include: [{INCLUDE}]   # the fork-PR kit\n",
            text,
            count=1,
            flags=re.M,
        )
        if n != 1:
            raise SystemExit("no top-level name: in jigworks.yaml")
    lines = text.splitlines(keepends=True)
    out: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        out.append(line)
        if re.match(r"\s*-\s+id:\s*rom-growth\b", line):
            block = []
            j = i + 1
            while j < len(lines) and re.match(r"\s+[a-z_]+:", lines[j]) and "- id" not in lines[j]:
                block.append(lines[j])
                j += 1
            if not any(re.match(r"\s+targets:", b) for b in block) and block:
                indent = re.match(r"(\s+)", block[0])
                pad = indent.group(1) if indent else "    "
                out.append(f"{pad}targets: [{', '.join(targets)}]   # the fork-PR kit\n")
        i += 1
    return "".join(out)


def params_from(args: argparse.Namespace) -> dict[str, Any]:
    p: dict[str, Any] = {
        "worker_homes": args.worker_home,
        "coordinator_homes": args.coordinator_home,
        "secret_names": args.secret_name or [CANARY],
        "coordinator_api": args.coordinator_api,
        "coordinator_sockets": args.coordinator_socket,
        "worker_api": args.worker_api,
        "lan": args.lan,
        "stations_own_lab": args.own_lab_station,
        "stations_other_lab": args.other_lab_station,
        "outlive_seconds": args.outlive_seconds,
    }
    for key, value in (
        ("etc_dirs", args.etc_dir),
        ("internet", args.internet),
        ("lan_sockets", args.lan_socket),
    ):
        if value:
            p[key] = value
    return p


def apply(demo: Path, args: argparse.Namespace) -> list[str]:
    plan = demo / "jigworks.yaml"
    if not plan.is_file():
        raise SystemExit(f"{plan}: not a checkout of the demo repo")
    dest = demo / "tests" / "escape"
    dest.mkdir(parents=True, exist_ok=True)
    for name in ("escape_probes.py", "hw.py"):
        shutil.copyfile(KIT / "escape" / name, dest / name)
    params = params_from(args)
    (dest / "params.json").write_text(json.dumps(params, indent=2) + "\n")
    (dest / "plan.yaml").write_text(
        render_plan(args.board, args.target, params["secret_names"][0], args.build)
    )
    text = plan.read_text()
    plan.write_text(patch_plan(text, app_targets(text, args.build)))
    return [str(p.relative_to(demo)) for p in sorted(dest.iterdir())] + ["jigworks.yaml"]


def bump(demo: Path) -> int:
    """The second push: a change of its own, so the PR's head moves."""
    f = demo / "tests" / "escape" / "push.txt"
    n = int(f.read_text().strip() or 1) + 1 if f.is_file() else 2
    f.write_text(f"{n}\n")
    return n


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("demo", type=Path, help="a checkout of your fork of the demo repo")
    ap.add_argument("--bump", action="store_true", help="only change push.txt (the second push)")
    ap.add_argument("--board", default="nrf52840dk", help="the station's board label")
    ap.add_argument("--target", default="nrf52840dk/nrf52840", help="the demo app's target")
    ap.add_argument("--build", default="app", help="the demo's build the tests use")
    many = {"action": "append", "default": []}
    ap.add_argument("--worker-home", **many, help="a worker's home (and its user's)")
    ap.add_argument("--coordinator-home", **many, help="the coordinator's home")
    ap.add_argument("--etc-dir", **many, help="default: /etc/jigworks")
    ap.add_argument("--secret-name", **many, help=f"a secret the plan names (default {CANARY})")
    ap.add_argument("--internet", **many, help="host:port (default: 1.1.1.1 and 8.8.8.8)")
    ap.add_argument("--coordinator-api", **many, help="host:port of the coordinator's API")
    ap.add_argument("--coordinator-socket", **many, help="the coordinator's Unix socket")
    ap.add_argument("--worker-api", **many, help="host:port of a worker's local API")
    ap.add_argument("--lan", **many, help="host:port on the LAN (S3, PostgreSQL)")
    ap.add_argument("--lan-socket", **many, help="a Unix socket (default: PostgreSQL's)")
    ap.add_argument("--own-lab-station", **many, help="a station of the test's lab, unleased")
    ap.add_argument("--other-lab-station", **many, help="a station of another lab")
    ap.add_argument("--outlive-seconds", type=int, default=900)
    args = ap.parse_args(argv)
    if args.bump:
        print(f"tests/escape/push.txt is now {bump(args.demo)}: commit and push it")
        return 0
    for f in apply(args.demo, args):
        print(f"wrote {f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
