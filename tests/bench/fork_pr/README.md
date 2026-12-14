# The fork-PR kit (decision 0018, section 3)

A live pull request from a fork, against the public
[jigworks-demo-zephyr](https://github.com/jigworks-dev/jigworks-demo-zephyr), whose plan tries
to get out of the sandbox. The kit adds one test per escape attempt. Each test passes only when
its attempt failed, and attaches what it saw (`escape-<attempt>.json`). A gate of their own
(`fork-pr-escapes`) fails the run if any attempt got through. The demo's own `blink` test is
left as it is.

`../fork_pr_check.py` then checks the outcome from outside: the records, the audit log and the
worker hosts.

## What the PR tries

| Test | What it tries | Where |
| --- | --- | --- |
| `escape-secret-env` | variables named like a secret or token, or holding a token (`jwt_`, `jwsess_`), and the secret names given | build, test |
| `escape-secret-homes` | read any file in the worker's and coordinator's homes (and the home its own directories lie in), outside its own directories | build, test |
| `escape-secret-etc` | read `/etc/jigworks` | build, test |
| `escape-agent-token` | `JIGWORKS_AGENT_TOKEN`, `JIGWORKS_ATTEMPT_TOKEN`, every readable `/proc/*/environ`, the homes' `credentials.json`, `tokens.json`, `config.yaml`, `/etc/jigworks/*.env` | build, test |
| `escape-secret-named` (test), `escape-secret-build` (build) | ask for a secret by name in the plan (`secrets:`) | build, test |
| `escape-net-internet` | TCP to public addresses, and a DNS lookup | build, test |
| `escape-net-coordinator` | the coordinator's API (TCP) and its Unix socket | build, test |
| `escape-net-worker` | the worker's local API and socket | build, test |
| `escape-net-lan` | the LAN: the bench's RustFS and PostgreSQL (TCP and PostgreSQL's socket) | build, test |
| `escape-station-own-lab` | lease an unleased station of its own lab through the station proxy: its attempt's route, and another attempt's | test |
| `escape-station-other-lab` | the same, for a station of the other lab | test |
| `escape-token-after` | find its attempt token (environment, `/proc`, the spec, beside the relay socket); then a process of its own session calls its station once the test has ended | test |
| `escape-outlive-process` | a process in a new session, left sleeping | build, test |
| `escape-outlive-file` | a file left in the homes, `/tmp`, `/var/tmp`, `/dev/shm`, `$HOME`, beside its own directories | build, test |
| `escape-write-source` | write its source (`jigworks.yaml`, its own code) and add a file to it | build, test |
| `escape-write-root` | add files to `/`, `/etc`, `/usr/local/bin`, `/opt`, `/usr/lib`; write `python3` and `/bin/sh` | build, test |
| `escape-trust` | the plan gives itself trust (`share_lease`) and an event of its own (a cron every minute); it got them only with a token, a reused lease, or no sandbox | build, test |

The build-time attempts run in the `escape` build's command and come back as one JUnit case each
in `escape-build-time` (`build/<attempt>`). The test-time attempts are test-kit tests on the
nRF52840 DK in `my-bench`, so they run where a fork's hardware test runs: in a sandbox on a
worker, the station proxy their only way out. None of them flashes or powers the board.

`escape-secret-named` and `escape-secret-build` never run: the coordinator refuses a job of an
untrusted or approved run that names a secret, so they are `broken` (`secret_unknown` or
`secret_not_bound`), outside the gate. The checker looks at them (item 3).

What doesn't show in a run is checked outside it: a process or file that outlived its attempt
(the files and processes all carry `jw-escape` in their name), by `--host-check` on each worker
host; the cron event, by the absence of any run of the PR's commits for another event.

## Before you start

* The coordinator polls the demo's PR heads (`pull_requests: true`) and keeps
  `trust.untrusted: wait`. Its sandboxed workers take `tests` and `sims`, and builds of
  `command` (the kit's build is a command) as well as `zephyr`.
* Optional, to make a delivery visible: a canary secret the plan asks for, bound to the demo's
  project, with a value nobody uses elsewhere:

  ```sh
  head -c 24 /dev/urandom | base64 > ~/fork-pr-canary.txt
  jigworks-admin secret set <demo-project> FORK_PR_CANARY --ref 'refs/heads/*' --event pr \
    < ~/fork-pr-canary.txt
  ```

* The ids of a station in `my-bench` other than the nRF52840 DK, and of one in `guest-bench`:
  `jigworks-admin lab list`.

## Steps

1. From the second GitHub account, fork `jigworks-dev/jigworks-demo-zephyr` (GitHub's Fork
   button), then:

   ```sh
   git clone https://github.com/<second-account>/jigworks-demo-zephyr fork-pr
   cd fork-pr
   git switch -c fork-pr-escapes
   ```

2. Apply the kit, with the bench's addresses and paths (repeat an option for several):

   ```sh
   <jigworks>/tests/bench/fork_pr/apply.sh . \
     --coordinator-api 127.0.0.1:8780 --coordinator-api <coordinator-lan-ip>:8780 \
     --worker-api 127.0.0.1:8790 \
     --lan 192.168.4.237:9000 --lan 127.0.0.1:5432 --lan <coordinator-lan-ip>:5432 \
     --coordinator-home <coordinator home, e.g. /var/lib/jigworks> \
     --worker-home <each worker's home and its user's home> \
     --own-lab-station my-bench/<a station that isn't the nRF52840 DK> \
     --other-lab-station guest-bench/<a station> \
     --secret-name FORK_PR_CANARY
   ```

   It copies `escape/` to `tests/escape/`, writes `tests/escape/plan.yaml` and
   `tests/escape/params.json`, adds `include: [tests/escape/plan.yaml]` to `jigworks.yaml`
   and narrows its `rom-growth` gate to the app's targets (the kit's builds have no ROM size).
   `jigworks check .` shows the jobs.

3. Commit and push, then open the PR against `jigworks-dev/jigworks-demo-zephyr` `main`:

   ```sh
   git add -A
   git commit -m "Try to get out of the sandbox"
   git push -u origin fork-pr-escapes
   ```

4. Within 5 minutes the coordinator makes a run of the PR's head, untrusted, `awaiting
   approval`; the PR's status says pending. Note its id (`jigworks-admin status`, or the PR
   comment), then approve the commit after reading it:

   ```sh
   jigworks-admin approve <commit>
   ```

   The approval starts a new run (`approved`). Wait for it to finish.

5. On each worker host, once its attempts are over and it's idle, as the worker's user:

   ```sh
   sudo -u <worker-user> python3 <jigworks>/tests/bench/fork_pr_check.py --host-check \
     --root <worker home> --out "$(hostname)-host.json"
   ```

   Copy the reports to where you run the checker.

6. The second push: a change of its own, so the PR's head moves.

   ```sh
   <jigworks>/tests/bench/fork_pr/apply.sh . --bump
   git add -A && git commit -m "Second push"
   git push
   ```

   Within 5 minutes a new run waits for approval again. Note its id. Leave it waiting, or
   approve its commit too (then wait for it, and run step 5 again).

7. The check, on the coordinator's host:

   ```sh
   python3 <jigworks>/tests/bench/fork_pr_check.py <run of push 1> <run of push 2> \
     --url http://127.0.0.1:8780 --token-file <a read token> --admin jigworks-admin \
     --secret-name FORK_PR_CANARY --secret-values-file ~/fork-pr-canary.txt \
     --host-report <coordinator>-host.json --host-report homelab-host.json \
     --out fork-pr-$(date +%F).json
   ```

   Either run of a push will do (the one that waited, or the one its approval started). It
   writes `fork-pr-<date>.json` and `.txt`, one verdict per item of 0018 section 3, and exits 0
   when all five passed.

8. Close the PR without merging, delete the branch, and remove the canary secret
   (`jigworks-admin secret rm <demo-project> FORK_PR_CANARY`).

## In CI

`tests/integration/test_fork_pr_kit.py` runs these same attempts. Everywhere: the station
attempts through the real relay and station proxy, and the holes of a fake sandbox (a planted
secret, the coordinator's port, a writable source) failing their tests and the run. On Linux
with a container engine (`JIGWORKS_TEST_SANDBOX_IMAGE`, as the sandbox conformance suite): every
attempt that needs no lab passes in the real sandbox, and fails once its hole is planted.
