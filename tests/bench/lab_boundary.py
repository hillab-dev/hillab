"""The lab boundary on the bench (criterion 2; decision 0018, section 1).

Each lab's admin token tries to act on a station of the other lab, and each try must be
refused; reads of its own lab must still work. Run it from any host that reaches the API::

    python tests/bench/lab_boundary.py --url http://127.0.0.1:8780 \\
        --lab my-bench=~/tokens/my-bench-admin --lab guest-bench=~/tokens/guest-bench-admin

The tokens are lab admins' with no project (``jigworks token create guest-admin -s lab -s read
--lab guest-bench``): a token that lists a project sees that project's runs whole, the other
lab's jobs included.

For each lab A and the other lab B, with A's token:

* ``POST /stations/{B}/drain``, ``/requalify`` and ``POST /leases`` for it (a console is read
  through a lease) are refused (401, 403, 404 or 409). If one isn't, the script undoes it with
  B's token (undrain, end the lease) and the check fails;
* ``GET /stations/{B}/events`` and, for a job that ran on B's station (found with B's token),
  ``GET /jobs/{id}``, its record, its attachments and its console are refused;
* ``GET /stations``, ``/leases`` and ``/status`` list nothing of B.

The positive controls are reads only, never a change: A's token lists its own stations, reads
one's events, and reads a job of its own lab with its console. Refusals that change something
are audited (``outcome: refused``): they show in ``jigworks audit``.

``--listeners`` (on an agent's host, as root to see every process): the TCP listeners of
Jigworks processes (``ss -ltnp``) must be on loopback only, as agents accept no inbound
connections. Others (sshd, say) are listed as not Jigworks.

Writes ``--out`` (JSON) and a text report beside it; exit 0 when every check passed.
"""

from __future__ import annotations

import argparse
import json
import re
import shlex
import subprocess
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime
from ipaddress import ip_address
from pathlib import Path
from typing import Any
from urllib.parse import quote

REFUSED = (401, 403, 404, 409)

# (status, parsed body or text)
Call = Callable[[str, str, str, dict[str, Any] | None], tuple[int, Any]]


def http_call(url: str) -> Call:
    """``call(token, method, path, body)``: the status and the body, errors included."""

    def call(token: str, method: str, path: str, body: dict[str, Any] | None) -> tuple[int, Any]:
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Authorization": f"Bearer {token}"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(
            url.rstrip("/") + path, data=data, headers=headers, method=method
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                status, raw = resp.status, resp.read()
        except urllib.error.HTTPError as e:
            status, raw = e.code, e.read()
        try:
            return status, json.loads(raw or b"null")
        except ValueError:
            return status, raw[:2000].decode(errors="replace")

    return call


def sid_path(sid: str) -> str:
    return quote(sid.replace("/", "~"), safe="~")


def lab_of(sid: str | None) -> str | None:
    return sid.split("/", 1)[0] if sid and "/" in sid else None


# ------------------------------------------------------------------ evaluating
def evaluate(expect: str, status: int, body: Any, other: str) -> tuple[bool, str]:
    """Did the answer meet the expectation? ``refused``: a 401, 403, 404 or 409. ``allowed``: a
    2xx. ``hidden``: a 2xx that names no station of lab ``other``."""
    if expect == "refused":
        if status in REFUSED:
            return True, f"refused ({status})"
        if 200 <= status < 300:
            return False, f"NOT refused: {status}"
        return False, f"unexpected {status} (neither refused nor done)"
    if not 200 <= status < 300:
        return False, f"failed: {status}"
    if expect == "allowed":
        return True, f"ok ({status})"
    if expect == "hidden":
        leaked = foreign_stations(body, other)
        if leaked:
            return False, f"shows {other}'s {', '.join(sorted(leaked)[:5])}"
        return True, f"ok ({status}), nothing of {other}"
    raise ValueError(expect)


def foreign_stations(body: Any, lab: str) -> set[str]:
    """Station ids of ``lab`` anywhere in a listing (``/stations``, ``/leases``, ``/status``)."""
    found: set[str] = set()

    def walk(x: Any) -> None:
        if isinstance(x, dict):
            for k, v in x.items():
                if isinstance(k, str) and lab_of(k) == lab:
                    found.add(k)
                named = k in ("id", "station_id", "station")
                if named and isinstance(v, str) and lab_of(v) == lab:
                    found.add(v)
                walk(v)
        elif isinstance(x, list):
            for v in x:
                if isinstance(v, str) and lab_of(v) == lab:  # an agent's stations
                    found.add(v)
                walk(v)

    walk(body)
    return found


def stations_of(body: Any, lab: str) -> list[str]:
    """The ids in a ``GET /stations`` answer that are in ``lab``."""
    if not isinstance(body, list):
        return []
    return sorted(s["id"] for s in body if isinstance(s, dict) and lab_of(s.get("id")) == lab)


def pick_console(attachments: list[str]) -> str | None:
    """The console log among a job attempt's files (else any log)."""
    for f in attachments:
        if "console" in f.lower():
            return f
    return next((f for f in attachments if f.endswith((".log", ".txt"))), None)


# ------------------------------------------------------------------ finding targets
def find_job(call: Call, token: str, lab: str, runs: int = 30) -> dict[str, Any] | None:
    """A recent job that ran on ``lab``'s station, as that lab's token sees it: job id,
    station, console (if any)."""
    status, recent = call(token, "GET", f"/runs?limit={runs}", None)
    if status != 200 or not isinstance(recent, list):
        return None
    for run in recent:
        rid = run.get("id") or run.get("run_id")
        if not rid:
            continue
        status, jobs = call(token, "GET", f"/runs/{quote(rid)}/jobs", None)
        if status != 200 or not isinstance(jobs, list):
            continue
        for j in jobs:
            if lab_of(j.get("station_id")) != lab or not j.get("id"):
                continue
            status, files = call(token, "GET", f"/jobs/{quote(j['id'])}/attachments", None)
            names = (
                files.get("attachments", []) if status == 200 and isinstance(files, dict) else []
            )
            return {
                "job_id": j["id"],
                "station_id": j["station_id"],
                "console": pick_console(names),
            }
    return None


def check(
    call: Call,
    who: str,
    token: str,
    name: str,
    method: str,
    path: str,
    body: dict[str, Any] | None,
    expect: str,
    other: str,
) -> dict[str, Any]:
    status, got = call(token, method, path, body)
    ok, note = evaluate(expect, status, got, other)
    shown = got if expect == "refused" or not ok else "(ok)"
    return {
        "lab": who,
        "check": name,
        "request": f"{method} {path}",
        "expect": expect,
        "status": status,
        "body": shown if not isinstance(shown, list | dict) else _short(shown),
        "ok": ok,
        "note": note,
    }


def _short(x: Any) -> Any:
    text = json.dumps(x, default=str)
    return x if len(text) <= 2000 else text[:2000] + "..."


def undo(call: Call, token: str, result: dict[str, Any], sid: str) -> None:
    """A change that went through (the boundary is broken): put it back with the owner's token."""
    if result["ok"] or not 200 <= result["status"] < 300:
        return
    if result["check"] == "drain":
        status, _ = call(token, "POST", f"/stations/{sid_path(sid)}/undrain", {})
        result["undone"] = f"undrained by its lab's token: {status}"
    elif result["check"] == "lease":
        lease = result.get("lease_id")
        if lease:
            status, _ = call(token, "POST", f"/leases/{quote(lease)}/end", None)
            result["undone"] = f"lease ended by its lab's token: {status}"


def boundary(
    call: Call, tokens: dict[str, str], targets: dict[str, str] | None = None
) -> list[dict[str, Any]]:
    """Every check, for each lab's token against the other lab (and its own, read-only)."""
    if len(tokens) != 2:
        raise ValueError("give exactly two labs")
    targets = targets or {}
    out: list[dict[str, Any]] = []
    labs = sorted(tokens)
    seen: dict[str, list[str]] = {}
    jobs: dict[str, dict[str, Any] | None] = {}
    for lab in labs:
        status, body = call(tokens[lab], "GET", "/stations", None)
        seen[lab] = stations_of(body, lab) if status == 200 else []
        jobs[lab] = find_job(call, tokens[lab], lab)
    for lab in labs:
        other = next(x for x in labs if x != lab)
        tok = tokens[lab]

        def add(
            name: str,
            method: str,
            path: str,
            expect: str,
            body: dict[str, Any] | None = None,
            *,
            _lab: str = lab,
            _tok: str = tok,
            _other: str = other,
        ) -> dict[str, Any]:
            r = check(call, _lab, _tok, name, method, path, body, expect, _other)
            out.append(r)
            return r

        # positive controls: reads of its own lab
        mine = targets.get(lab) or (seen[lab][0] if seen[lab] else None)
        if mine is None:
            out.append(_missing(lab, "own station", f"its token lists no station of {lab}"))
        else:
            add(
                "own station events", "GET", f"/stations/{sid_path(mine)}/events?limit=5", "allowed"
            )
        job = jobs[lab]
        if job is None:
            out.append(_skipped(lab, "own job", f"no recent job ran in {lab}"))
        else:
            add("own job", "GET", f"/jobs/{quote(job['job_id'])}", "allowed")
            add("own attempts", "GET", f"/jobs/{quote(job['job_id'])}/attachments", "allowed")
            if job["console"]:
                add(
                    "own console",
                    "GET",
                    f"/jobs/{quote(job['job_id'])}/attachments/{quote(job['console'])}",
                    "allowed",
                )

        # the other lab: listings hide it
        add("stations list", "GET", "/stations", "hidden")
        add("leases list", "GET", "/leases", "hidden")
        add("status", "GET", "/status", "hidden")

        theirs = targets.get(other) or (seen[other][0] if seen[other] else None)
        if theirs is None:
            out.append(_missing(lab, "other station", f"{other}'s token lists no station"))
        else:
            p = sid_path(theirs)
            add("station events", "GET", f"/stations/{p}/events?limit=5", "refused")
            r = add(
                "drain",
                "POST",
                f"/stations/{p}/drain",
                "refused",
                {"reason": f"lab boundary check by {lab}: must be refused"},
            )
            undo(call, tokens[other], r, theirs)
            add("requalify", "POST", f"/stations/{p}/requalify", "refused")
            r = add("lease", "POST", "/leases", "refused", {"selector": theirs, "seconds": 60})
            if isinstance(r.get("body"), dict):
                r["lease_id"] = r["body"].get("lease_id") or r["body"].get("id")
            undo(call, tokens[other], r, theirs)
        job = jobs[other]
        if job is None:
            out.append(_skipped(lab, "other job", f"no recent job ran in {other}"))
        else:
            j = quote(job["job_id"])
            add("job", "GET", f"/jobs/{j}", "refused")
            add("job record", "GET", f"/jobs/{j}/record", "refused")
            add("attempts", "GET", f"/jobs/{j}/attachments", "refused")
            if job["console"]:
                add("console", "GET", f"/jobs/{j}/attachments/{quote(job['console'])}", "refused")
    return out


def _missing(lab: str, name: str, note: str) -> dict[str, Any]:
    return {"lab": lab, "check": name, "expect": "-", "status": None, "ok": False, "note": note}


def _skipped(lab: str, name: str, note: str) -> dict[str, Any]:
    return {
        "lab": lab,
        "check": name,
        "expect": "-",
        "status": None,
        "ok": True,
        "skipped": True,
        "note": note + " (run the soak first)",
    }


# ------------------------------------------------------------------ listeners
_USERS = re.compile(r'\("([^"]*)",pid=(\d+)')


def parse_ss(text: str) -> list[dict[str, Any]]:
    """``ss -ltnp``'s listeners: address, port and the processes (name, pid) holding them."""
    out = []
    for line in text.splitlines():
        cols = line.split()
        if len(cols) < 4 or cols[0] in ("State", "Netid"):
            continue
        # LISTEN recv send local peer [users:...]; with -A/--tcp a "tcp" column may lead
        if cols[0] == "tcp":
            cols = cols[1:]
        if cols[0] != "LISTEN" or len(cols) < 5:
            continue
        local = cols[3]
        host, _, port = local.rpartition(":")
        host = host.strip("[]")
        host = host.split("%", 1)[0]  # fe80::1%eth0 and 127.0.0.53%lo
        procs = [{"name": n, "pid": int(p)} for n, p in _USERS.findall(line)]
        out.append({"address": host, "port": port, "local": local, "procs": procs})
    return out


def is_loopback(host: str) -> bool:
    if host in ("localhost",):
        return True
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False  # "*", "0.0.0.0" parse; "*" is every address


def read_cmdline(pid: int, proc: Path = Path("/proc")) -> str:
    try:
        raw = (proc / str(pid) / "cmdline").read_bytes()
    except OSError:
        return ""
    return " ".join(a.decode(errors="replace") for a in raw.split(b"\0") if a)


def is_jigworks(name: str, cmdline: str) -> bool:
    """A Jigworks process: ``jigworks`` itself, or a python running it."""
    return (
        "jigworks" in name.lower()
        or bool(re.search(r"(^|[/\s])jigworks(\s|$)", cmdline))
        or ("-m jigworks" in cmdline)
    )


def listeners_verdict(
    listeners: list[dict[str, Any]], cmdline: Callable[[int], str]
) -> dict[str, Any]:
    """Each listener as ``jigworks``, ``other`` or ``unknown`` (no process shown: not root).
    Fails on a Jigworks listener off loopback; inconclusive on an unknown one off loopback."""
    rows = []
    for li in listeners:
        procs = li["procs"]
        jw = [p for p in procs if is_jigworks(p["name"], cmdline(p["pid"]))]
        owner = "jigworks" if jw else ("other" if procs else "unknown")
        rows.append(
            {
                **li,
                "owner": owner,
                "loopback": is_loopback(li["address"]),
                "cmd": [cmdline(p["pid"]) or p["name"] for p in procs],
            }
        )
    bad = [r for r in rows if r["owner"] == "jigworks" and not r["loopback"]]
    unknown = [r for r in rows if r["owner"] == "unknown" and not r["loopback"]]
    verdict = "fail" if bad else "inconclusive" if unknown else "pass"
    return {"verdict": verdict, "listeners": rows, "exposed": bad, "unknown": unknown}


def listeners(ss: str, run: Callable[..., Any] = subprocess.run) -> dict[str, Any]:
    try:
        got = run(shlex.split(ss), capture_output=True, text=True, check=False)
    except OSError as e:  # no ss here
        return {"verdict": "inconclusive", "command": ss, "error": str(e)}
    if got.returncode != 0:
        return {
            "verdict": "inconclusive",
            "command": ss,
            "error": f"exit {got.returncode}: {got.stderr.strip()}",
        }
    return {"command": ss, **listeners_verdict(parse_ss(got.stdout), read_cmdline)}


# ------------------------------------------------------------------ the report
def render(report: dict[str, Any]) -> str:
    out = [f"Lab boundary check, {report['at']}", ""]
    checks = report.get("boundary")
    if checks is not None:
        out.append(f"Boundary ({report['url']}): {report['boundary_verdict']}")
        for c in checks:
            mark = "skip" if c.get("skipped") else "ok  " if c["ok"] else "FAIL"
            req = c.get("request", "")
            out.append(f"  {mark} {c['lab']:<12} {c['check']:<20} {req}: {c['note']}")
            if "undone" in c:
                out.append(f"       {c['undone']}")
        out.append("")
    li = report.get("listeners")
    if li is not None:
        out.append(f"Listeners ({li.get('command', '')}): {li['verdict']}")
        if li.get("error"):
            out.append(f"  {li['error']}")
        for r in li.get("listeners", []):
            where = (
                "loopback" if r["loopback"] else "EXPOSED" if r["owner"] == "jigworks" else "any"
            )
            who = ", ".join(r["cmd"]) or "(process not shown: run as root)"
            out.append(f"  {r['owner']:<9} {r['local']:<28} {where:<9} {who[:100]}")
        out.append("")
    out.append(f"Result: {'pass' if report['ok'] else 'FAIL'}")
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--url", default="http://127.0.0.1:8780", help="the coordinator's API")
    ap.add_argument(
        "--lab", action="append", metavar="LAB=FILE", help="a lab and its admin token's file"
    )
    ap.add_argument(
        "--station",
        action="append",
        metavar="STATION",
        help="the station of its lab to try (default: the lab's first)",
    )
    ap.add_argument("--listeners", action="store_true", help="check this host's TCP listeners")
    ap.add_argument("--ss", default="ss -ltnp", help="the listing command (sudo ss -ltnp)")
    ap.add_argument("--out", type=Path, help="the JSON report (default lab-boundary-<time>.json)")
    args = ap.parse_args(argv)
    if not args.lab and not args.listeners:
        ap.error("give two --lab LAB=FILE, --listeners, or both")

    report: dict[str, Any] = {"at": datetime.now(UTC).isoformat(timespec="seconds"), "ok": True}
    if args.lab:
        tokens = {}
        for item in args.lab:
            lab, sep, file = item.partition("=")
            if not sep or not lab or not file:
                ap.error(f"--lab LAB=FILE, not {item!r}")
            tokens[lab] = Path(file).expanduser().read_text().strip()
        if len(tokens) != 2:
            ap.error("give two labs")
        targets = {lab_of(s) or "": s for s in args.station or []}
        checks = boundary(http_call(args.url), tokens, targets)
        report["url"] = args.url
        report["boundary"] = checks
        ok = all(c["ok"] for c in checks)
        report["boundary_verdict"] = "pass" if ok else "fail"
        report["ok"] &= ok
    if args.listeners:
        report["listeners"] = listeners(args.ss)
        report["ok"] &= report["listeners"]["verdict"] == "pass"

    stamp = datetime.now(UTC).strftime("%Y-%m-%d-%H%M%S")
    out = args.out or Path(f"lab-boundary-{stamp}.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2, default=str))
    text = render(report)
    out.with_suffix(".txt").write_text(text)
    print(text, end="")
    print(f"written: {out} and {out.with_suffix('.txt')}", file=sys.stderr)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
