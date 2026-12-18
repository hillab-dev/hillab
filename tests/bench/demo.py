"""The demo, run and checked end to end (decision 0027, section 4; success criterion 8).

Run from the maintainer's laptop, logged in to the coordinator (``hillab login --url``), with
``gh`` logged in and SSH to the bench hosts. One run:

1. starts the demo repository's workflow (``gh workflow run``) and finds the coordinator run it
   submits;
2. when an nRF52840 ``stability`` attempt starts, waits until its pings are under way and cuts
   that station's hub port over SSH, as a pulled cable would (``power_drill.py``); checks the
   attempt is ``broken`` with a station diagnosis and the job passes on a retry elsewhere;
3. checks the flaky test is recorded, and muted when it failed;
4. checks the FRDM-IMX93 ptest and ``dut.shell`` tests passed, and every other test;
5. checks the run's gates passed and the Actions job did;
6. opens a station's console from here through the coordinator (``hillab lab console``
   without a terminal) and checks the board answers after a reset;
7. requalifies the station it cut, so the next run starts clean.

It exits non-zero on any miss, and writes the run's facts to ``--out`` (JSON).

    python tests/bench/demo.py --url https://coordinator.example --out demo-1.json
"""

from __future__ import annotations

import argparse
import json
import shlex
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from hillab.cli.submit import Coordinator, Unreachable
from hillab.sched.client import credential_for

HILLAB = shutil.which("hillab") or str(Path(sys.executable).with_name("hillab"))

# The reference bench: where each nRF52840 DK's power is (host, uhubctl hub, port).
CUTTABLE = {
    "my-bench/nrf52840dk-a": ("rpi4.local", "1-1.2", 1),
    "my-bench/nrf52840dk-b": ("rpi4.local", "1-1.2.4", 3),
}
CONSOLE_STATION = "my-bench/esp32c3-a"  # the bench's one C3 since Dec 18 2026
MUST_PASS = ("smoke", "stability", "tick", "idf-smoke", "idf-unit", "ptest", "linux")
FLAKY = "link"


class Miss(Exception):
    """A check that failed: the demo didn't show what it should."""


def say(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def gh(args: argparse.Namespace, *argv: str) -> str:
    return subprocess.run(
        ["gh", *argv, "-R", args.repo], check=True, capture_output=True, text=True, timeout=120
    ).stdout


def ssh(args: argparse.Namespace, host: str, command: str) -> None:
    jump = ["-J", args.jump] if args.jump else []
    subprocess.run(["ssh", *jump, host, command], check=True, capture_output=True, timeout=60)


def set_power(args: argparse.Namespace, sid: str, on: bool) -> None:
    host, hub, port = CUTTABLE[sid]
    action = "on" if on else "off"
    ssh(
        args,
        host,
        f"PATH=$PATH:/usr/sbin uhubctl -l {shlex.quote(hub)} -p {int(port)} -a {action} -r 10",
    )


# ------------------------------------------------------------------ 1. the run
def start_run(args: argparse.Namespace, co: Coordinator) -> tuple[str, str]:
    """Dispatch the workflow; return (Actions run id, coordinator run id)."""
    before_gh = {r["databaseId"] for r in json.loads(gh_runs(args))}
    before = {r["id"] for r in co.call("GET", "/runs?limit=50")}
    gh(args, "workflow", "run", args.workflow, "--ref", args.ref)
    say(f"started {args.workflow} on {args.repo}")
    deadline = time.monotonic() + args.find_timeout
    gh_id = run_id = None
    while time.monotonic() < deadline and not (gh_id and run_id):
        time.sleep(5)
        if gh_id is None:
            new = [r for r in json.loads(gh_runs(args)) if r["databaseId"] not in before_gh]
            gh_id = str(new[0]["databaseId"]) if new else None
        if run_id is None:
            new = [
                r
                for r in co.call("GET", "/runs?limit=50")
                if r["id"] not in before and "hillab-demo" in (r.get("repo") or "")
            ]
            run_id = new[0]["id"] if new else None
    if not (gh_id and run_id):
        raise Miss(f"no run within {args.find_timeout}s (Actions {gh_id}, coordinator {run_id})")
    say(f"Actions run {gh_id}, coordinator run {run_id}")
    return gh_id, run_id


def gh_runs(args: argparse.Namespace) -> str:
    return gh(
        args, "run", "list", "--workflow", args.workflow, "--limit", "10",
        "--json", "databaseId,status,conclusion,createdAt",
    )  # fmt: skip


# ------------------------------------------------------------------ 2. the pull
def follow(args: argparse.Namespace, co: Coordinator, run_id: str, facts: dict) -> None:
    """Follow the run's events to its end; cut the first nRF52840 stability attempt's power."""
    after, cut = 0, None
    deadline = time.monotonic() + args.run_timeout
    while time.monotonic() < deadline:
        try:
            page = co.call("GET", f"/runs/{run_id}/events?after={after}&wait=25", timeout=40)
        except Unreachable as e:
            # One lost long-poll (the public endpoint stalls now and then) isn't the demo's
            # failure: note it and ask again from the same point.
            facts["lost_reads"] = facts.get("lost_reads", 0) + 1
            say(f"lost an event read ({e}); asking again")
            time.sleep(5)
            continue
        after = page["next"]
        for ev in page["events"]:
            d = ev["data"]
            if ev["kind"] == "job_retry":
                say(f"retry {d.get('job')}: {d.get('why')}")
            if (
                cut is None
                and ev["kind"] == "job_started"
                and "stability" in d.get("job", "")
                and d.get("station") in CUTTABLE
            ):
                cut = d["station"]
                say(f"stability started on {cut}: its power goes off in {args.delay:g}s")
                threading.Thread(target=pull, args=(args, cut, facts), daemon=True).start()
        if page["done"]:
            facts["cut_station"] = cut
            return
    raise Miss(f"the run didn't finish within {args.run_timeout}s")


def pull(args: argparse.Namespace, sid: str, facts: dict) -> None:
    time.sleep(args.delay)  # flashed and booted: the pings are under way
    say(f"pulling the power on {sid}")
    try:
        set_power(args, sid, False)
        facts["cut_at"] = time.time()
        time.sleep(args.off)
    finally:
        set_power(args, sid, True)
    say(f"power back on {sid}")


# ------------------------------------------------------------------ 3-5. the checks
def check_run(co: Coordinator, run_id: str, facts: dict) -> None:
    jobs = co.call("GET", f"/runs/{run_id}/jobs")
    tests = [j for j in jobs if j["kind"] == "test"]
    facts["jobs"] = {
        j["key"]: {
            k: j[k] for k in ("status", "station_id", "attempts", "flaky", "muted", "retried_pass")
        }
        for j in tests
    }
    misses = []
    for t in MUST_PASS:
        mine = [j for j in tests if j["test_id"] == t]
        if not mine:
            misses.append(f"{t}: no job")
        misses += [f"{j['key']}: {j['status']}" for j in mine if j["status"] != "passed"]

    cut = facts.get("cut_station")
    if cut is None:
        misses.append("no nRF52840 stability attempt to cut")
    else:
        pulled = [j for j in tests if j["test_id"] == "stability" and (j.get("attempts") or 0) > 1]
        if not pulled:
            misses.append(f"the stability job cut on {cut} wasn't retried")
        for j in pulled:
            first = co.call("GET", f"/jobs/{j['id']}/record?attempt=1")
            diags = [d.get("kind") for d in first.get("diagnoses", [])]
            facts["pulled"] = {
                "job": j["key"],
                "attempt_1": first.get("status"),
                "diagnoses": diags,
                "passed_on": j["station_id"],
            }
            if first.get("status") != "broken" or "station" not in diags:
                misses.append(f"attempt 1 of {j['key']} was {first.get('status')} ({diags})")

    flaky = [j for j in tests if j["test_id"] == FLAKY]
    facts["flaky"] = [{"status": j["status"], "muted": j["muted"]} for j in flaky]
    if not flaky:
        misses.append(f"{FLAKY}: no job")
    misses += [
        f"{FLAKY} failed and wasn't muted"
        for j in flaky
        if j["status"] == "failed" and not j["muted"]
    ]

    run = co.call("GET", f"/runs/{run_id}")
    facts["outcome"] = run.get("outcome")
    facts["gates"] = {g.get("id"): g.get("result") for g in run.get("gates", [])}
    if run.get("outcome") != "passed":
        misses.append(f"run outcome {run.get('outcome')}")
    if misses:
        raise Miss("; ".join(misses))


def check_actions(args: argparse.Namespace, gh_id: str, facts: dict) -> None:
    deadline = time.monotonic() + 600
    while time.monotonic() < deadline:
        r = json.loads(gh(args, "run", "view", gh_id, "--json", "status,conclusion,url"))
        if r["status"] == "completed":
            facts["actions"] = r
            if r["conclusion"] != "success":
                raise Miss(f"Actions run {gh_id}: {r['conclusion']}")
            say(f"Actions passed: {r['url']}")
            return
        time.sleep(10)
    raise Miss(f"Actions run {gh_id} hadn't finished 10 minutes after the coordinator's run")


# ------------------------------------------------------------------ 6. a console from here
def console(args: argparse.Namespace, facts: dict) -> None:
    """Hold a lease on a station, open its console from this machine, reset the board, and
    check it prints something (its boot banner)."""
    sid, url = args.console_station, ["--url", args.url]
    hold = subprocess.Popen(
        [HILLAB, "lab", "lease", sid, "--hold", "--for", "5m", *url],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )  # fmt: skip
    try:
        assert hold.stdout is not None
        for line in hold.stdout:  # the banner says it's held
            if "is yours until" in line:
                break
        con = subprocess.Popen(
            [HILLAB, "lab", "console", sid, *url],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )  # fmt: skip
        # the console opens the station through the coordinator; a reset that comes while it
        # is still opening finds the station locked, so try again for a while
        for tries in range(10, 0, -1):
            time.sleep(3)
            r = subprocess.run(
                [HILLAB, "lab", "reset", sid, *url], capture_output=True, text=True, timeout=120
            )
            if r.returncode == 0:
                break
            if tries == 1 or "station lock" not in r.stdout + r.stderr:
                raise Miss(f"lab reset {sid}: {(r.stdout + r.stderr).strip()[-300:]}")
        time.sleep(5)
        # no more input: the console leaves a second after its input ends
        out, _ = con.communicate(input=b"", timeout=60)
        text = out.decode(errors="replace")
        facts["console"] = {"station": sid, "bytes": len(out), "tail": text[-300:]}
        if len(text.strip()) < 10:
            raise Miss(f"the console of {sid} showed nothing after a reset")
        say(f"console of {sid}: {len(out)} bytes after the reset")
    finally:
        hold.terminate()
        hold.wait(timeout=60)


# ------------------------------------------------------------------ 7. clean up
def requalify(co: Coordinator, sid: str | None, facts: dict) -> None:
    if sid is None:
        return
    state = {s["id"]: s["state"] for s in co.call("GET", "/stations")}.get(sid)
    facts["cut_station_state"] = state
    if state != "ready":
        say(f"requalifying {sid} ({state})")
        # station ids go in a path with ~ for / (the API's form)
        co.call("POST", f"/stations/{sid.replace('/', '~')}/requalify", {}, timeout=600)


def main() -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--url", required=True, help="the coordinator's public address")
    ap.add_argument("--repo", default="hillab-dev/hillab-demo")
    ap.add_argument("--workflow", default="hil.yml")
    ap.add_argument("--ref", default="main")
    ap.add_argument("--jump", help="SSH jump host to reach the bench hosts (ssh -J)")
    ap.add_argument("--delay", type=float, default=15.0, help="seconds after the start to cut")
    ap.add_argument("--off", type=float, default=5.0, help="seconds the power stays off")
    ap.add_argument("--console-station", default=CONSOLE_STATION)
    ap.add_argument("--find-timeout", type=float, default=300.0)
    ap.add_argument("--run-timeout", type=float, default=90 * 60.0)
    ap.add_argument("--out", type=Path, default=Path("demo.json"))
    args = ap.parse_args()

    credential = credential_for(args.url)
    if not credential:
        print(f"no credentials: run `hillab login --url {args.url}`", file=sys.stderr)
        return 2
    co = Coordinator(args.url, credential)
    facts: dict[str, Any] = {"started": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    try:
        gh_id, run_id = start_run(args, co)
        facts.update(
            actions_run=gh_id, run_id=run_id, report=f"{args.url.rstrip('/')}/runs/{run_id}"
        )
        try:
            follow(args, co, run_id, facts)
            say(f"run {run_id} finished")
            check_run(co, run_id, facts)
            check_actions(args, gh_id, facts)
            console(args, facts)
        finally:
            try:
                requalify(co, facts.get("cut_station"), facts)
            except Exception as e:  # never hide the step that failed before it
                facts["requalify_error"] = repr(e)
                say(f"couldn't requalify {facts.get('cut_station')}: {e!r}")
        facts["ok"] = True
        say(f"demo passed: {facts['report']}")
        return 0
    except Miss as e:
        facts.update(ok=False, miss=str(e))
        say(f"MISS: {e}")
        return 1
    finally:
        facts["finished"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        args.out.write_text(json.dumps(facts, indent=2) + "\n")
        say(f"facts in {args.out}")


if __name__ == "__main__":
    sys.exit(main())
