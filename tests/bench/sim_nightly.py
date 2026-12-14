"""Nightly simulated examples on the Linux host (Phase 2b criteria 3 and 4).

GitHub's runners have neither Zephyr nor BabbleSim, so the simulated halves of the multi-node
examples run here instead, nightly::

    python tests/bench/sim_nightly.py --out ~/sim-nightly/$(date +%F).json

* ``examples/ble-link``, tests ``hr-link`` and ``throughput``, variant ``sim`` (BabbleSim): each
  runs twice with the same seed; the second must replay the first exactly (artifact, seed,
  outcome, measurements, consoles).
* ``examples/ip-ping``, variants ``clean`` and ``lossy`` (native_sim on a simulated network):
  both must pass. These talk to the host's network stack, so they aren't expected to replay
  byte for byte; their measurements are reported.
* With ``--lab-home`` (the coordinator's home): ``examples/ble-link``'s hardware variants too,
  submitted to that home's daemon, which leases the bench's two nRF52840 DKs. Both tests must
  pass; their stations and measurements are reported.
* A coordinator under the system unit (its home the service user's only) instead: ``--lab-admin
  jigworks-admin`` submits through that wrapper (``enqueue --plan-root``), and ``--lab-url`` with
  ``--lab-token-file`` (a read token) follows the run over HTTP. The daemon must be able to read
  this checkout (a ``BindReadOnlyPaths=`` drop-in; docs/deploying.md).

The environment needs what the examples' builds and simulators need: ZEPHYR_BASE, the Zephyr
SDK, BSIM_OUT_PATH and BSIM_COMPONENTS_PATH, and the network helper (``jigworks netns
install``). Exit code 0 when everything passed and replayed.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import shutil
import sys
import tempfile
from pathlib import Path

from jigworks.home import Home
from jigworks.plan.compile import Filters
from jigworks.records.writer import ResultsTree
from jigworks.sched.client import DaemonClient
from jigworks.sched.engine import Engine, RunRequest
from jigworks.sched.repro import last_attempt, replay_differences

REPO = Path(__file__).resolve().parents[2]


def run_test(home: Home, plan: Path, test: str, variant: str, seed: int | None):
    engine = Engine(home)
    filters = Filters(tests=[test], variants=[variant])
    run = engine.execute(engine.prepare(RunRequest(plan_root=plan, filters=filters, seed=seed)))
    job = next((j for j in run.jobs if j.kind == "test"), None)
    if job is None:
        return run, None
    return run, last_attempt(ResultsTree(home.results), run.run_id, job.job_id)


def summary(last) -> dict:
    if last is None:
        return {"status": "no test ran"}
    rec, _ = last
    return {
        "status": rec.status,
        "seed": rec.seed,
        "duration_ms": rec.duration_ms,
        "message": rec.message,
        "measurements": {f"{p.name}.{m.name}": m.value for p in rec.phases for m in p.measurements},
        "diagnoses": [d.code for d in rec.diagnoses],
    }


def run_on_lab(
    lab_home: Path | None,
    plan: Path,
    *,
    admin: str | None = None,
    url: str | None = None,
    token: str | None = None,
) -> tuple[dict, bool]:
    """Submit a plan's hardware tests to the coordinator's daemon and wait for the run: over its
    home's socket, or through ``admin`` (``jigworks-admin``) and followed at ``url``."""
    if admin is not None:
        import shlex
        import subprocess

        out = subprocess.run(
            [
                *shlex.split(admin),
                *("enqueue", "--plan-root", str(plan), "--only", "hardware"),
                *("--priority", "nightly", "--json"),
            ],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        run_id = json.loads(out)["data"]["run_id"]
        client = DaemonClient(None, url=url, token=token)
    else:
        assert lab_home is not None
        client = DaemonClient(Home.resolve(lab_home))
        run_id = client.submit(
            {
                "plan_root": str(plan),
                "event": "manual",
                "trigger": "manual",
                "priority": "nightly",
                "filters": {"kinds": ["hardware"]},
            }
        )
    run = client.follow(run_id, None)
    jobs = [j for j in run["jobs"] if j["kind"] == "test"]
    out: dict = {"run_id": run_id, "outcome": run.get("outcome")}
    for j in jobs:
        rec = client.get(f"/jobs/{j['job_id']}/record")
        out[j["test_id"]] = {
            "status": j["status"],
            "attempts": j.get("attempts"),
            "reason": j.get("reason"),
            "diagnoses": j.get("diagnoses"),
            "stations": (rec.get("environment") or {}).get("stations"),
            "measurements": {
                f"{ph['name']}.{m['name']}": m.get("value")
                for ph in rec.get("phases", [])
                for m in ph.get("measurements", [])
            },
        }
    ok = bool(jobs) and run.get("outcome") == "passed"
    return out, ok


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", type=Path, default=Path("sim-nightly.json"))
    ap.add_argument("--home", type=Path, help="results home (default: a scratch one)")
    ap.add_argument(
        "--lab-home", type=Path, help="the coordinator's home: also run ble-link on the bench"
    )
    ap.add_argument("--lab-admin", help="submit through this command, e.g. jigworks-admin")
    ap.add_argument("--lab-url", help="with --lab-admin: the coordinator's API, to follow the run")
    ap.add_argument("--lab-token-file", type=Path, help="with --lab-url: a read token's file")
    args = ap.parse_args()
    if args.lab_admin and not (args.lab_url and args.lab_token_file):
        sys.exit("--lab-admin needs --lab-url and --lab-token-file")
    for var in ("ZEPHYR_BASE", "BSIM_OUT_PATH"):
        if not os.environ.get(var):
            sys.exit(f"{var} is not set (see the docstring)")
    scratch = None
    if args.home is None:
        scratch = Path(tempfile.mkdtemp(prefix="jw-nightly-"))
    home = Home.resolve(args.home or scratch / "home").ensure()  # type: ignore[operator]
    report: dict = {"ok": True}

    ble = REPO / "examples" / "ble-link"
    for test in ("hr-link", "throughput"):
        seed = random.randrange(1, 2**31 - 1)
        _, first = run_test(home, ble, test, "sim", seed)
        _, again = run_test(home, ble, test, "sim", seed)
        diffs = replay_differences(first, again) if first and again else ["a run didn't happen"]
        report[f"ble-link:{test}:sim"] = {
            **summary(first),
            "replayed": not diffs,
            "replay_differences": diffs,
        }
        report["ok"] &= bool(first and first[0].status == "passed" and not diffs)

    ip = REPO / "examples" / "ip-ping"
    for variant in ("clean", "lossy"):
        _, last = run_test(home, ip, "ping", variant, None)
        report[f"ip-ping:{variant}"] = summary(last)
        report["ok"] &= bool(last and last[0].status == "passed")

    if args.lab_home is not None or args.lab_admin:
        try:
            token = args.lab_token_file.read_text().strip() if args.lab_token_file else None
            report["ble-link:hw"], ok = run_on_lab(
                args.lab_home, ble, admin=args.lab_admin, url=args.lab_url, token=token
            )
        except Exception as e:  # the daemon down, say: report it, don't lose the sim results
            report["ble-link:hw"], ok = {"error": f"{type(e).__name__}: {e}"}, False
        report["ok"] &= ok

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2, default=str))
    print(json.dumps(report, indent=2, default=str))
    if scratch is not None and report["ok"]:
        shutil.rmtree(scratch, ignore_errors=True)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
