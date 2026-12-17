# The demo

One commit on GitHub, and every board family on the reference bench builds and
tests it: Zephyr on nRF52840 and nRF5340 DKs, an ESP32-C3 and an FRDM-MCXA153; ESP-IDF on the
ESP32-C3; a Yocto image on the FRDM-IMX93. Mid-run someone pulls a board's power, and Jigworks
says it was the lab, not the code, and runs the test again on its sibling. A flaky test is
muted, so the gate stays green. Then a console is opened on a bench board from a laptop.

The repository is [jigworks-demo](https://github.com/jigworks-dev/jigworks-demo); the script
that runs and checks it is `tests/bench/demo.py` ([decision 0027](decisions/0027-the-demo.md)).

## Before

- [ ] The coordinator is up and reachable at its public address, with `auth.public_url` set to
      that address and `jigworks-demo` in its `repos:` ([Exposing the whole
      API](deploying.md#exposing-the-whole-api)).
- [ ] The demo repository has `JIGWORKS_URL` (a variable) and `JIGWORKS_TOKEN` (a secret: a
      token with `submit` and `read` for the project, `jigworks token create`), and its
      workflow can be started by hand (`workflow_dispatch:`).
- [ ] The script knows the reference bench: the nRF52840 stations it may cut, their hosts and
      hub ports (`CUTTABLE`), and the tests that must pass (`MUST_PASS`). On another bench, edit
      those first; `--repo`, `--workflow` and `--console-station` cover the rest.
- [ ] Every station is `ready` (the dashboard's lab view, or `jigworks lab list` on the
      coordinator); requalify any that isn't.
- [ ] On the laptop: `jigworks login --url <address>`, `gh auth status`, and SSH to the hosts
      whose hub ports the script cuts (`--jump` if they're behind one).
- [ ] The dashboard open on the lab view, on a second screen.

## Run it

```sh
python tests/bench/demo.py --url https://<address> --out demo-1.json
```

It takes about as long as the FRDM-IMX93's Yocto build when the build is cached (minutes),
an hour or more when it isn't. Exit 0 is a demo that showed everything; the JSON says what
it saw.

## What to point at

1. **The workflow.** The script starts the demo repository's `hil.yml`, as a push would.
   GitHub Actions runs `jigworks submit`: it hands the commit to the
   coordinator, which fetches and builds it. Actions only waits and reports.
2. **The lab view.** Builds run on the workers; each test leases a station. The live graph
   shows which board runs which job.
3. **The pull.** About 15 seconds into an nRF52840's `stability` test the script cuts its hub
   port. The attempt is `broken` (a station diagnosis: the board went away), not `failed`; the
   station turns `suspect` and gets a canary, which makes it `ready` again or `quarantined`;
   the test runs again on the other nRF52840 and passes. To do it by hand, run with
   `--delay 9999`: the script says which board started `stability`, and you pull that one's
   USB cable.
4. **The flaky test.** `link` fails about half the time. The plan's `known_issues:` mutes it,
   with an owner and an expiry: its failure is recorded and shown as flaky, and the gate stays
   green.
5. **Linux.** The FRDM-IMX93 gets the image written to its eMMC, boots through U-Boot, and
   runs ptest; then a pytest test boots it again and checks the running system over
   `dut.shell`.
6. **The result.** The Actions job passes because the gate did. The run's report links every
   attempt, its console and its measurements; the history shows each test over time.
7. **A console from the laptop.** The script leases a free ESP32-C3, opens its console through
   the coordinator and resets the board: its boot log comes back over the internet. By hand:
   `jigworks lab lease my-bench/esp32c3-b --hold --url ...` in one terminal, then
   `jigworks lab console my-bench/esp32c3-b --url ...` in another.

## After

- [ ] The script requalifies the station it cut; check every station is `ready` again.
- [ ] Turn the public address off when it isn't needed: on the reference bench,
      `sudo tailscale funnel reset` then `sudo tailscale serve --bg 8780`.
