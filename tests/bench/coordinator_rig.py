"""A coordinator behind an HTTPS proxy, in throwaway containers with simulated boards (#43).

It needs Docker and a HIL Lab image, and no hardware. CI's ``image`` job runs the first command::

    python tests/bench/coordinator_rig.py proxy --image hillab:ci
    python tests/bench/coordinator_rig.py load --image hillab:ci --agents 10 --boards 10

``proxy`` starts the coordinator, the shipped ``deploy/Caddyfile`` with Caddy's own CA, an agent
with simulated boards and a worker, on a network of their own with no published port. It checks
that both register over ``https://``, that a run's build, artifacts and consoles go through, that
a quiet console outlives usual proxy timeouts, that a run follows live, what a restart or a reload
of the proxy does to a running job, and what an agent that doesn't trust the certificate says.
``--proxy nginx`` does the same with the nginx configuration in ``docs/deploying.md``.

``load`` keeps every board busy for ``--minutes`` and reports the coordinator's CPU, memory and
disk, for the sizing table in ``docs/deploying.md``.

Everything it makes is named ``hlrig-<pid>-...`` and removed at the end (``--keep`` leaves it).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
NAME = "ci.example.com"  # the private name in deploy/Caddyfile
CA = "/rig/ca.crt"
TARGET = "nrf52840dk/nrf52840"

PLAN = """\
schema_version: "1"
name: rig
defaults: { timeout: 10m }
builds:
  - id: app
    source: .
    targets: [nrf52840dk/nrf52840]
    command: "sh build.sh"
    artifacts: ["app.hex", "ballast.bin"]
tests:
"""
TEST = """\
  - id: {id}
    build: app
    entry: tests/{id}.py:test
    variants: {{ hw: {{ provider: lab, requires: {{ board: sim }} }} }}
"""
BUILD = """\
set -e
printf ':00000001FF\\n' > "$HILLAB_BUILD_DIR/app.hex"
head -c %d /dev/urandom > "$HILLAB_BUILD_DIR/ballast.bin"
"""
TALK = """\
import time

from hillab import phase, test


@phase
def talk(t):
    t.dut.power.cycle()
    t.dut.flash(t.artifact)
    t.dut.console.expect("app ready", timeout="20s")
    for n in range({rounds}):
        if n:
            time.sleep({pause})
        t.dut.console.send("ping\\n")
        t.dut.console.expect("pong", timeout="20s")


test = test("{id}", phases=[talk])
"""
# id: (rounds of ping and pong, seconds between them)
TESTS: dict[str, tuple[int, float]] = {"talk": (20, 0), "quiet": (2, 65), "steady": (15, 1)}


class RigError(Exception):
    pass


def sh(*argv: str, check: bool = True, timeout: float = 180, stdin: str | None = None) -> str:
    p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, input=stdin)
    if check and p.returncode != 0:
        raise RigError(f"{' '.join(argv)[:200]}: exit {p.returncode}\n{p.stdout}{p.stderr}")
    return p.stdout + p.stderr


def until(what: str, ok: Callable[[], Any], timeout: float = 60, every: float = 0.5) -> float:
    """Wait for ``ok``; the seconds it took."""
    t0 = time.monotonic()
    while not ok():
        if time.monotonic() - t0 > timeout:
            raise RigError(f"timed out after {timeout:g} s waiting for {what}")
        time.sleep(every)
    return time.monotonic() - t0


class Rig:
    def __init__(self, image: str, *, tests: dict[str, tuple[int, float]], ballast: int):
        self.image, self.prefix = image, f"hlrig-{os.getpid()}"
        self.net = self.prefix
        self.dir = Path(tempfile.mkdtemp(prefix="hlrig-"))
        self.dir.chmod(0o755)
        self.containers: list[str] = []
        self.volumes: list[str] = []
        self.tests, self.ballast = tests, ballast
        sh("docker", "network", "create", self.net)

    # -------------------------------------------------------------- containers
    def name(self, short: str) -> str:
        return f"{self.prefix}-{short}"

    def run(self, short: str, *args: str, image: str | None = None, cmd: tuple[str, ...] = ()):
        full = self.name(short)
        self.containers.append(full)
        sh(
            *("docker", "run", "-d", "--name", full, "--network", self.net),
            *("-v", f"{self.dir}:/rig:ro", *args, image or self.image, *cmd),
        )

    def exec(self, short: str, *cmd: str, check: bool = True, timeout: float = 180) -> str:
        return sh("docker", "exec", self.name(short), *cmd, check=check, timeout=timeout)

    def logs(self, short: str) -> str:
        return sh("docker", "logs", self.name(short), check=False)

    def close(self) -> None:
        for c in reversed(self.containers):
            sh("docker", "rm", "-f", "-v", c, check=False)
        sh("docker", "network", "rm", self.net, check=False)
        shutil.rmtree(self.dir, ignore_errors=True)

    # -------------------------------------------------------------- the coordinator
    def coordinator(self, *args: str) -> None:
        src = self.dir / "src"
        (src / "tests").mkdir(parents=True)
        (src / "hillab.yaml").write_text(PLAN + "".join(TEST.format(id=i) for i in self.tests))
        (src / "build.sh").write_text(BUILD % self.ballast)
        for tid, (rounds, pause) in self.tests.items():
            (src / "tests" / f"{tid}.py").write_text(
                TALK.format(id=tid, rounds=rounds, pause=pause)
            )
        (self.dir / "config.yaml").write_text(
            "execution: { local: false }\nrepos:\n  - { url: /var/lib/hillab/rig.git }\n"
        )
        start = (
            "set -e; cd /var/lib/hillab; cp /rig/config.yaml . && chmod 600 config.yaml;"
            "[ -d rig.git ] || { cp -r /rig/src rig.git; cd rig.git; git init -q -b main;"
            "git add -A; git -c user.name=rig -c user.email=rig@example.com commit -qm rig; };"
            "exec hillab daemon --max-runs 200 --listen 0.0.0.0:8470"
        )
        self.run(
            "hillab",
            *("--network-alias", "hillab", "--entrypoint", "sh", *args),
            cmd=("-c", start),
        )
        until("the coordinator", self.ready)

    def ready(self) -> bool:
        try:
            self.exec("hillab", "hillab", "health", "--ready")
        except RigError:
            return False
        return True

    def token(self, name: str, *scope: str) -> str:
        scopes = [x for s in scope for x in ("--scope", s)]
        out = self.exec("hillab", "hillab", "token", "create", name, *scopes)
        m = re.search(r"\bhlt_[\w-]+", out)
        if m is None:
            raise RigError("no token in `token create`'s output")
        return m.group(0)

    # -------------------------------------------------------------- agents, workers, submits
    def agent(self, name: str, boards: int, url: str, *, trust: bool = True) -> None:
        lab = self.dir / name
        lab.mkdir()
        lines = ["lab: sim", "stations:"]
        for i in range(boards):
            b = f"{name}-{i}"
            d = f"{{ driver: fake, board: {b}, state_dir: /tmp/boards }}"
            lines += [
                f"  - id: {b}",
                "    labels: { board: sim }",
                f"    devices: [{{ target: {TARGET}, flash: {d}, console: {d}, power: {d} }}]",
            ]
        (lab / "stations.yaml").write_text("\n".join(lines) + "\n")
        board = '{"boot_lines":["app ready"],"responses":{"ping":"pong"}}'
        start = (
            f"mkdir -p /tmp/boards; for i in $(seq 0 {boards - 1}); do "
            f"echo '{board}' > /tmp/boards/{name}-$i.json; done; "
            f"exec hillab agent -i /rig/{name} --name {name} --coordinator {url}"
        )
        self.run(name, *self._client(name, trust), cmd=("-c", start))

    def worker(self, name: str, url: str, *, trust: bool = True) -> None:
        start = (
            f"exec hillab worker --name {name} --builds command --runs tests --coordinator {url}"
        )
        self.run(name, *self._client(name, trust), cmd=("-c", start))

    def _client(self, name: str, trust: bool) -> tuple[str, ...]:
        env = ("-e", f"HILLAB_AGENT_TOKEN={self.token(name, 'agent')}")
        ca = ("-e", f"SSL_CERT_FILE={CA}") if trust else ()
        return (*env, *ca, "--entrypoint", "sh")

    def status(self) -> dict[str, Any]:
        out = self.exec("hillab", "hillab", "status", "--json", check=False)
        try:
            data = json.loads(out[out.index("{") :])
        except ValueError:
            return {}
        return data.get("data", data)

    def link(self, name: str) -> str:
        """An agent's state, as `hil status` has it."""
        a = (self.status().get("agents") or {}).get(name) or {}
        return a.get("link") or ""

    def api(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        """Over the coordinator's Unix socket."""
        code = (
            "import json,sys\n"
            "from hillab.home import Home\n"
            "from hillab.sched.client import DaemonClient\n"
            "from pathlib import Path\n"
            "c = DaemonClient(Home(Path('/var/lib/hillab')))\n"
            "m, p, b = json.loads(sys.argv[1])\n"
            "print(json.dumps(c.get(p) if m == 'GET' else c.post(p, b or {})))\n"
        )
        out = self.exec("hillab", "python3", "-c", code, json.dumps([method, path, body]))
        return json.loads(out.strip().splitlines()[-1])

    def status_of(self, run_id: str) -> str:
        """The run's one hardware job's status, or "" before it has one."""
        jobs = self.api("GET", f"/runs/{run_id}").get("jobs") or []
        return next((j.get("status") or "" for j in jobs if j.get("kind") == "test"), "")

    def attempts(self, run_id: str) -> str:
        jobs = self.api("GET", f"/runs/{run_id}").get("jobs") or []
        return ", ".join(
            f"{j.get('job_id')}: {j.get('status')} after {j.get('attempts')} attempt(s)"
            for j in jobs
            if j.get("kind") == "test"
        )

    def finish(self, run_id: str, timeout: float = 300) -> dict[str, Any]:
        run: dict[str, Any] = {}

        def ended() -> bool:
            run.update(self.api("GET", f"/runs/{run_id}"))
            return run["outcome"] not in ("queued", "running")

        until(f"run {run_id}", ended, timeout, every=1)
        return run


# ------------------------------------------------------------------ proxies
def start_proxy(rig: Rig, kind: str) -> str:
    """Caddy with the shipped file, or nginx with the docs' block. Returns the container name."""
    if kind == "caddy":
        shipped = (ROOT / "deploy" / "Caddyfile").read_text()
        # Caddy's own CA instead of Let's Encrypt; the rest is the file people copy
        (rig.dir / "Caddyfile").write_text(
            "{\n\tlocal_certs\n\tadmin localhost:2019\n}\n" + shipped
        )
        rig.run(
            "proxy",
            *("--network-alias", NAME),
            image=os.environ.get("HLRIG_CADDY", "caddy:2"),
            cmd=("caddy", "run", "--config", "/rig/Caddyfile", "--adapter", "caddyfile"),
        )
        root = "/data/caddy/pki/authorities/local/root.crt"
        until("Caddy's CA", lambda: "BEGIN" in rig.exec("proxy", "cat", root, check=False))
        (rig.dir / "ca.crt").write_text(rig.exec("proxy", "cat", root))
        return "proxy"
    docs = (ROOT / "docs" / "deploying.md").read_text()
    block = docs.split("```nginx\n", 1)[1].split("```", 1)[0]
    block = re.sub(r"/etc/ssl/\S+\.(crt|key);", r"/rig/server.\1;", block)
    (rig.dir / "nginx.conf").write_text(block.replace("127.0.0.1:8470", "hillab:8470"))
    sh(
        *("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2"),
        *("-subj", f"/CN={NAME}", "-addext", f"subjectAltName=DNS:{NAME}"),
        *("-keyout", str(rig.dir / "server.key"), "-out", str(rig.dir / "server.crt")),
    )
    (rig.dir / "server.key").chmod(0o644)  # a throwaway key, for the container's user
    shutil.copy(rig.dir / "server.crt", rig.dir / "ca.crt")
    rig.run(
        "proxy",
        *("--network-alias", NAME),
        *("-v", f"{rig.dir}/nginx.conf:/etc/nginx/conf.d/default.conf:ro"),
        image=os.environ.get("HLRIG_NGINX", "nginx:1"),
    )
    return "proxy"


def reload_proxy(rig: Rig, kind: str) -> None:
    if kind == "caddy":
        sh(
            *("docker", "exec", rig.name("proxy"), "caddy", "reload", "--force"),
            *("--config", "/rig/Caddyfile", "--adapter", "caddyfile"),
        )
    else:
        sh("docker", "exec", rig.name("proxy"), "nginx", "-s", "reload")


SUBMIT = "hillab submit --url https://{name} --repo /var/lib/hillab/rig.git --ref main {args}"


def submit(rig: Rig, token: str, *args: str, wait: bool = True) -> tuple[str, float]:
    """`hil submit` over https from a machine of its own: its output, and the seconds it took."""
    t0 = time.monotonic()
    out = sh(
        *("docker", "run", "--rm", "--network", rig.net, "-v", f"{rig.dir}:/rig:ro"),
        *("-e", f"SSL_CERT_FILE={CA}", "-e", f"HILLAB_TOKEN={token}", "--entrypoint", "sh"),
        *(rig.image, "-c"),
        SUBMIT.format(name=NAME, args=" ".join([*args, "--wait" if wait else "--no-wait"])),
        check=False,
        timeout=600,
    )
    return out, time.monotonic() - t0


def run_id_of(out: str) -> str:
    m = re.search(r"\br_[0-9A-Z]{26}\b", out)
    if m is None:
        raise RigError(f"no run in: {out[-800:]}")
    return m.group(0)


# ------------------------------------------------------------------ the checks
def proxy(args: argparse.Namespace) -> int:
    rig = Rig(args.image, tests=TESTS, ballast=20_000_000)
    bad = 0

    def check(what: str, fn: Callable[[], str]) -> None:
        nonlocal bad
        t0 = time.monotonic()
        try:
            said, mark = fn(), "ok"
        except (RigError, subprocess.TimeoutExpired, AssertionError) as e:
            said, mark, bad = str(e), "!!", bad + 1
        print(f"[{mark}] {what}: {said} ({time.monotonic() - t0:.1f} s)", flush=True)

    url = f"https://{NAME}"
    try:
        rig.coordinator()
        start_proxy(rig, args.proxy)
        token = rig.token("ci", "submit", "read")

        def register() -> str:
            rig.agent("bench", 3, url)
            rig.worker("builder", url)
            for n in ("bench", "builder"):
                until(f"{n} to register", lambda n=n: rig.link(n) == "ok", 60)
            return "the agent and the worker are ok"

        def untrusting() -> str:
            rig.agent("doubter", 1, url, trust=False)
            until("its log", lambda: "CERTIFICATE_VERIFY_FAILED" in rig.logs("doubter"), 30)
            assert rig.link("doubter") == "", "it registered"
            line = next(x for x in rig.logs("doubter").splitlines() if "CERTIFICATE" in x)
            return line[-220:]

        def live() -> str:
            """The event stream isn't held back: its first bytes come at once."""
            code = (
                "import os,sys,time,urllib.request as u\n"
                "t = time.monotonic()\n"
                "q = u.Request(sys.argv[1] + '/events', headers={'Authorization': 'Bearer ' + "
                "os.environ['T']})\n"
                "r = u.urlopen(q, timeout=10); r.readline(); print(round(time.monotonic() - t, 2))\n"
            )
            secs = sh(
                *("docker", "run", "--rm", "--network", rig.net, "-v", f"{rig.dir}:/rig:ro"),
                *("-e", f"SSL_CERT_FILE={CA}", "-e", f"T={rig.token('reader', 'read')}"),
                *("--entrypoint", "python3", rig.image, "-c", code, url),
            )
            assert float(secs) < 3, f"the first line took {secs.strip()} s"
            return f"its first line after {secs.strip()} s"

        def passes(test: str) -> Callable[[], str]:
            def go() -> str:
                out, s = submit(rig, token, "-T", test)
                run = rig.finish(run_id_of(out), timeout=5)  # `submit --wait` saw it end
                assert run["outcome"] == "passed", f"{run['outcome']}: {out[-1500:]}"
                return f"passed in {s:.0f} s"

            return go

        def during(act: Callable[[], object], retried: bool) -> Callable[[], str]:
            """``act`` on the proxy while `steady` talks to its board for 15 s and `hil submit`
            waits for it, both through the proxy. Without ``retried``, the job mustn't notice."""

            def go() -> str:
                known = set(rig.status().get("running") or [])
                with ThreadPoolExecutor() as pool:
                    waiting = pool.submit(submit, rig, token, "-T", "steady")
                    new: list[str] = []

                    def started() -> bool:
                        new[:] = [x for x in rig.status().get("running") or [] if x not in known]
                        return bool(new) and rig.status_of(new[0]) == "running"

                    until("the job to start", started, 90)
                    time.sleep(6)
                    act()
                    back = until("the agent", lambda: rig.link("bench") == "ok", 60)
                    out, _ = waiting.result()
                run = rig.finish(new[0], timeout=5)
                said = f"{run['outcome']}; {rig.attempts(new[0])}; agent ok after {back:.0f} s"
                assert run["outcome"] == "passed" and "passed" in out, f"{said}\n{out[-1500:]}"
                assert retried or "after 1 attempt" in said, said
                return said

            return go

        check("register over https", register)
        with ThreadPoolExecutor() as pool:  # none of these touches the proxy
            for job in [
                pool.submit(check, "an agent that doesn't trust the certificate", untrusting),
                pool.submit(check, "the live event stream", live),
                pool.submit(check, "a build on the worker, a console on the agent", passes("talk")),
                pool.submit(check, "a console that is quiet for 65 s", passes("quiet")),
            ]:
                job.result()
        check(
            "the proxy reloads during a job", during(lambda: reload_proxy(rig, args.proxy), False)
        )
        check(
            "the proxy restarts during a job",
            during(lambda: sh("docker", "restart", "-t", "2", rig.name("proxy")), True),
        )
        if bad and args.logs:
            for c in ("hillab", "proxy", "bench", "builder"):
                print(f"----- {c}\n{rig.logs(c)[-4000:]}")
    finally:
        if args.keep:
            print(f"left running: docker ps --filter name={rig.prefix}")
        else:
            rig.close()
    return 1 if bad else 0


# ------------------------------------------------------------------ the load
# Runs in the coordinator's container, over its Unix socket: one process, so the measuring takes
# little of the machine, and none of it is counted (only the daemon and the commands it ran are).
DRIVE = """\
import collections, glob, json, os, sys, time
from pathlib import Path
from hillab.home import Home
from hillab.sched.client import DaemonClient

boards, warm, secs = json.loads(sys.argv[1])
home = "/var/lib/hillab"
c = DaemonClient(Home(Path(home)))

def use():
    stat = open("/proc/1/stat").read().rpartition(")")[2].split()
    status = dict(x.split(":", 1) for x in open("/proc/1/status").read().splitlines())
    cpu = sum(int(x) for x in stat[11:15]) / os.sysconf("SC_CLK_TCK")
    return time.monotonic(), cpu, int(status["RssAnon"].split()[0]) / 1024

def size(d):
    return sum(os.lstat(os.path.join(p, f)).st_size for p, _, fs in os.walk(d) for f in fs)

t0, cpu0, idle_mb = use()
time.sleep(15)
t1, cpu1, _ = use()
runs, busy, lat, peak = [], [], [], 0.0
start = time.monotonic()
a = None
while time.monotonic() < start + warm + secs:
    if a is None and time.monotonic() >= start + warm:
        a = use()
        busy.clear()
    q = time.monotonic()
    st = c.get("/status")
    lat.append(time.monotonic() - q)
    opened = len(st.get("running") or []) + len(st.get("queue") or [])
    for _ in range(max(0, boards // 10 + boards // 20 + 2 - opened)):
        body = {"repo": home + "/rig.git", "ref": "main", "event": "manual"}
        runs.append(c.post("/runs", body)["run_id"])
    busy.append(sum(1 for s in (st.get("stations") or {}).values() if s.get("owner")))
    peak = max(peak, use()[2])
    time.sleep(1)
b = use()
outcomes, took, errors, done = collections.Counter(), [], [], 0
share = collections.Counter()
for f in glob.glob(home + "/results/runs/**/run.json", recursive=True):
    run = json.load(open(f))
    outcomes[run["outcome"]] += 1
    if run["outcome"] not in ("passed", "queued", "running"):
        errors.append(run.get("error") or run.get("message") or run["run_id"])
for f in glob.glob(home + "/results/runs/**/record.json", recursive=True):
    r = json.load(open(f))
    done += 1
    if r["kind"] == "test":
        took.append(r["duration_ms"] / 1000)
        share[r["environment"].get("worker")] += 1
mid = lambda v: round(sorted(v)[len(v) // 2], 1) if v else None
print(json.dumps({
    "boards": boards, "boards_busy": round(sum(busy) / max(1, len(busy)), 1),
    "idle_cores": round((cpu1 - cpu0) / (t1 - t0), 3),
    "busy_cores": round((b[1] - a[1]) / (b[0] - a[0]), 3),
    "idle_mb": round(idle_mb), "peak_mb": round(peak),
    "outcomes": outcomes, "errors": errors[:3], "records": done,
    "tests_by_worker": dict(sorted(share.items())),
    "test_s": [mid(took), round(max(took, default=0), 1)],  # median, longest
    "results_kb_per_record": round(size(home + "/results") / 1e3 / max(1, done), 1),
    "status_s": [mid(lat), round(max(lat), 2)],
}))
"""


def load(args: argparse.Namespace) -> int:
    """Every board busy with 15 s jobs, 10 to a run."""
    boards = args.agents * args.boards
    rig = Rig(args.image, tests={f"t{i}": (15, 1) for i in range(10)}, ballast=1_000_000)
    try:
        env: tuple[str, ...] = ()
        if args.postgres:
            rig.run(
                "postgres",
                *("--network-alias", "postgres", "-e", "POSTGRES_USER=hillab"),
                *("-e", "POSTGRES_PASSWORD=rig", "-e", "POSTGRES_DB=hillab"),
                image=args.postgres,
            )
            ask = ("pg_isready", "-h", "127.0.0.1", "-U", "hillab")
            until("PostgreSQL", lambda: "accepting" in rig.exec("postgres", *ask, check=False))
            env = ("-e", "HILLAB_INDEX_URL=postgresql+psycopg://hillab:rig@postgres:5432/hillab")
        rig.coordinator(*env)
        url = "http://hillab:8470"
        names = [f"bench{i}" for i in range(args.agents)]
        for n in names:
            rig.agent(n, args.boards, url, trust=False)
        for i in range(args.workers):
            rig.worker(f"worker{i}", url, trust=False)
            names.append(f"worker{i}")

        def ready() -> bool:
            agents = rig.status().get("agents") or {}
            return all((agents.get(n) or {}).get("link") == "ok" for n in names)

        until("the agents", ready, 120)
        spec = json.dumps([boards, args.warm, args.minutes * 60])
        said = json.loads(rig.exec("hillab", "python3", "-c", DRIVE, spec).splitlines()[-1])
        said["index"] = "postgres" if args.postgres else "sqlite"
        said["workers"] = args.workers
        print(json.dumps(said))
        if args.logs:
            print(sh("docker", "logs", rig.name("hillab"), check=False)[-4000:])
        return 0 if said["outcomes"].keys() <= {"passed", "queued", "running"} else 1
    finally:
        if not args.keep:
            rig.close()


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("proxy")
    p.add_argument("--proxy", choices=("caddy", "nginx"), default="caddy")
    p.set_defaults(fn=proxy)
    q = sub.add_parser("load")
    q.add_argument("--agents", type=int, default=5)
    q.add_argument("--boards", type=int, default=10, help="on each agent")
    q.add_argument("--workers", type=int, default=2)
    q.add_argument("--minutes", type=float, default=0.75)
    q.add_argument("--warm", type=float, default=25, help="seconds before measuring")
    q.add_argument("--postgres", metavar="IMAGE", help="index in PostgreSQL, not SQLite")
    q.set_defaults(fn=load)
    for s in (p, q):
        s.add_argument("--image", required=True)
        s.add_argument("--keep", action="store_true")
        s.add_argument("--logs", action="store_true", help="print the containers' logs")
    args = ap.parse_args()
    try:
        return args.fn(args)
    except RigError as e:
        print(f"[!!] {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
