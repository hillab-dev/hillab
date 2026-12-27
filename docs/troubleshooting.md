---
description: What each failure code means, whether your code, your test or the lab is at fault, and what to try.
keywords: error codes, diagnosis codes, debug a failed run, why a run is broken, incomplete, console_silent, agent_unreachable, bad_config, bad_settings
---

# Troubleshooting

When a job doesn't pass, HIL Lab usually records a code, such as `flash_failed`, that says what went
wrong and whose fault it is. `hil status` (`hil` is an alias for `hillab`) lists a run's jobs, builds
included, with their codes and job ids. Then get the evidence for one job:

```sh
hil status <run-id>
hil explain <job-id>
```

`hil history --failures` lists the last week's failed tests with their run ids. `hil explain` shows the
failing phase, the measurements, the console around the failure, the last pass it can be compared with,
and what changed since. `hil logs <job-id>` prints the full logs. Then look the code up below.

| Status | At fault | Start with |
| --- | --- | --- |
| `failed` | Your code | [Your code](#your-code) |
| `broken` | The lab. HIL Lab usually retries these | [The lab](#the-lab) |
| `broken` | The test, the plan or the setup. These aren't retried | [The test, the plan or the setup](#the-test-the-plan-or-the-setup) |

A job can have several codes. `hil explain` lists them in the order they happened, and the first is
usually the cause: a board that drops off USB often adds `teardown_failed` after `device_gone`. A
failure with no code is a test case or a phase that failed itself, and `hil explain` names it.

To test a fix, start a new run. `hil repro <job-id>` rebuilds the commit that failed, without
your uncommitted changes, to see whether the failure repeats.

A run that is `incomplete` had no failure in your code, but some job was `broken` or never ran. See
[how HIL Lab decides](concepts.md#your-code-or-the-lab).

Below, the plan is `hillab.yaml`, and the inventory is the file that lists your boards, such as
`lab/stations.yaml`.

## Your code

| Code | What happened | What to try |
| --- | --- | --- |
| `assertion_failed` | An `assert` in the test was false | Read the message, and compare with the last pass in `hil explain` |
| `limit_exceeded` | A measurement was outside its limits | Look at its history with `hil history <test> -m <phase.name>`. If the limit is wrong, change it in the plan or the test |
| `expect_timeout` | The console was talking, but the expected text didn't come in time | Compare the pattern in the test with the console log. A message may have changed, or the timeout may be short |
| `edge_timeout` | An expected edge on a GPIO line didn't come in time | Check that the firmware drives the pin, then the wiring, and the line's number and `active_low` in the inventory |
| `boot_failure_confirmed` | The expected boot text didn't come, twice, on stations that then passed their canary | Read the console log first. If the firmware did boot, fix the test's pattern or the UART it prints to. If not, debug the image on a board |
| `hang_confirmed` | The same, but the console went quiet partway through a test | Check that the firmware got the command and should print something: idle firmware looks the same. Then look for a deadlock, or a fault with no output |
| `timeout` | The test, or one of its phases, didn't finish within its `timeout` | Find where the console log stops. Raise the `timeout`, in the plan or on the phase, only if the work really takes longer |
| `command_failed` | A command exited with an error: a `command` test that wrote no JUnit, or `run_ok` on a Linux board | Read its output with `hil logs` |
| `shell_timeout` | A command on a Linux board didn't finish | Look for a crash or a reboot in the console log. Otherwise give the command a longer timeout, or find out why it hangs |
| `guardrail_refused` | The image would lock the chip's debug access or burn its eFuses, so it wasn't flashed | Take the setting or the data named in the message out of the build. [Flash guardrails](security.md#flash-guardrails) says when to allow it |
| `bad_image` | The image doesn't fit the chip's memory | Check the build's target, then the `chip` in the station's flash settings |
| `build_failed` | The build ended with an error | Read the build log with `hil logs`. If it builds elsewhere, compare the tools and the memory on this machine |
| `build_timeout` | The build didn't finish within its `timeout` | Raise the build's `timeout` in the plan. A first build with nothing cached takes much longer |

## The test, the plan or the setup

These say nothing about your code, so the job is `broken`. They aren't retried, since they would
usually fail the same way again. `hil check` finds many of them before a run.

| Code | What happened | What to try |
| --- | --- | --- |
| `test_error` | The test's own code raised an exception | Read the traceback in the message |
| `entry_error` | The test's `entry` couldn't be loaded | Check the path and the name in the plan, and that the file imports |
| `collection_error` | pytest couldn't collect the tests | Usually an import error or a missing package. Read `pytest.log` |
| `no_tests` | pytest found no tests | Check `entry`, and any `-k` in `args` |
| `pytest_usage_error` | pytest couldn't start with these arguments or this configuration | Read `pytest.log`. Check `args`, the test named in `entry`, that `conftest.py` imports, and that the plugins `addopts` needs are installed |
| `pytest_error` | pytest ended with an error of its own | Read `pytest.log` |
| `invalid_limit` | A limit can't be used, such as one in another unit | Give it in a unit that [matches the measurement's](writing-tests.md#units) |
| `invalid_measurements` | An entry in a `command` test's `measurements.json` has no name, an unknown unit, or a limit in another unit | Write entries like `{"name": "boot", "value": 0.4, "unit": "s", "max": "1s"}`, and check the plan's `limits` |
| `no_results`, `bad_junit` | The test wrote no results, or a JUnit file that can't be read | A `command` test must write JUnit XML to `$HILLAB_OUT`. For Twister, ptest and oeqa, read the log: usually nothing was built or installed to run |
| `image_changed` | The Yocto image changed between the build and its oeqa tests | See [oeqa tests](plan-format.md#oeqa-tests) |
| `imported_error` | An imported JUnit file has an `<error>` for this test | Look at the job in the CI that ran it |
| `monitor_error` | A monitor's sampling function raised an exception | Read the message. It may be using something the test is using too |
| `diagnoser_error` | One of the project's own diagnosers raised an exception | Fix the [diagnoser](writing-tests.md#diagnosers) |
| `timeout` | The test ran past its `timeout` and didn't stop when told to | Look for an `except Exception:` that swallows the stop, a teardown that takes too long, or a call into C code that blocks |
| `no_console`, `no_gpio`, `no_meter`, `no_shell` | The test used something its station doesn't have | Ask for it in the variant's `requires`, or add it to the [inventory](inventory-format.md). A simulated node has no GPIO or meter |
| `bad_config`, `bad_settings` | A setting is wrong or missing in the inventory or under `with:` in the plan, or the test asked a driver for something it isn't set up for | The message names it. `hil check` checks the plan, and `hil lab check <station>` the inventory |
| `unknown_driver` | The inventory names a driver that isn't installed or didn't load | Check the spelling. `hil extensions` lists what's installed, and why something didn't load |
| `unsupported_driver_call` | The driver or provider can't do what was asked, or the provider isn't installed | Read the message. Install the provider, flash a simulated node before powering it on, or leave that step out |
| `unsupported_runner` | The plan's runner isn't installed on the machine that runs the test | Install the package that provides it |
| `build_tool_missing` | The build's command wasn't found | Install the tool, or put it on `PATH`. A service doesn't read your shell profile |
| `runtime_unavailable` | The container runtime or image that the plan asks for can't be used on this machine | Read the message. Check that Podman or Docker is running, and that the image can be pulled |
| `build_interrupted` | Something stopped a Yocto build twice | Check whether the machine ran out of memory or restarted |
| `no_artifacts` | The build worked but produced none of the files the plan lists | Check that `artifacts` in the plan is relative to the build directory. A build with its own `command` must write to `$HILLAB_BUILD_DIR` |
| `license_not_accepted` | The build needs a license that this machine's owner hasn't accepted | See [accepting build licenses](operating.md#accepting-build-licenses) |
| `environment_failed` | A worker couldn't set up the build's environment | Read the message, and check the plan's [environments](plan-format.md#environments) |
| `runner_error` | The runner raised an error it didn't expect | Read the message. For a `command` test, check that the script is executable and `measurements.json` is valid JSON. Otherwise report it to whoever provides the runner |
| `engine_error` | HIL Lab itself raised an error it didn't expect | [Report it](https://github.com/hillab-dev/hillab/issues) with the message |

## The lab

HIL Lab retries these on another matching station if there is one, or on the same one, and sends the
station to its [canary](concepts.md#keeping-the-lab-healthy).

If one keeps coming back, run `hil lab check <station>` on the bench. It power-cycles the board and
flashes the station's canary, so name the station: without a name, it does this to every station.
Without a canary, it can't tell whether the board runs or prints anything.

!!! warning "Before you unplug anything on a shared bench"

    Run `hil lab drain <station>`, and wait until `hil lab list` shows it `drained`: a job that is
    running finishes first. A USB hub cuts off every board behind it, so
    [drain the hub](operating.md#shared-equipment) instead. Afterwards, `hil lab requalify <station>`
    tests a station and returns it, and `hil lab undrain <hub>` returns a hub.

### The board, its cable and its power

| Code | What happened | What to try |
| --- | --- | --- |
| `device_gone` | The board, its probe or its serial port wasn't found, dropped off USB, or didn't answer the flash tool | Check the cable and the power, and close any other program that uses the port. Compare the serial number in the inventory with what `uvx --from pyserial pyserial-ports -v` lists |
| `port_not_enumerating` | The board's console port didn't appear after its power came on. HIL Lab then tried to switch the power off | Check the console port in the inventory, and the cable. If they're right, try another USB port, **and change the hub port in the inventory**, or HIL Lab will switch the wrong one. For a slow board, raise [`port_timeout`](inventory-format.md) |
| `power_failed` | The board's power couldn't be switched | Check that the switch or plug answers, and its address in the inventory |
| `hub_failed` | `uhubctl` couldn't switch a port of the USB hub | Read the message. Often a missing [udev rule](bench-guide.md#let-hil-lab-switch-ports-without-root), or the wrong hub or port in the inventory |
| `hub_stuck` | `uhubctl` hung on the USB hub | Drain the hub, wait for its jobs to finish, and replug it |
| `flash_failed` | The flash tool reported an error, or the build has no file for this board | Read the tool's output in `hil explain`. Check the build's target, the cable, and that nothing else uses the probe. If the chip is locked, [unlocking it](bench-guide.md#nrf-dks) **erases everything on it** |
| `reset_failed` | The board couldn't be reset | Read the message, then check the probe or the console port that resets it. A locked chip may need a power cycle instead |
| `teardown_failed` | After the job, the board couldn't be switched off, or reset if its power can't be switched | Look at the code before it, which is usually the cause. If it's the only one, read its message. The board may still be powered |

A fault in a hub or a network plug can also be recorded on that piece, as `hub_gone` or
`equipment_gone`. `hil lab show <piece>` shows its history. See
[shared equipment](concepts.md#shared-equipment).

### The console

| Code | What happened | What to try |
| --- | --- | --- |
| `console_silent` | Nothing at all arrived on the console | If the board has several serial ports, check that the inventory [names the right one](first-board.md#name-the-console-port). Then check that the board has power, that no terminal has the port open, and that the firmware prints to that UART and doesn't crash first |
| `boot_banner_missing` | The console printed something, but not the text that the test's setup waits for | Read the console log. Garbled text means the wrong baud rate. If it stops early, or shows only the previous firmware, the new image crashed or never started. Otherwise compare the `expect()` in the test's setup with it |
| `console_went_silent` | The console had worked, but nothing more arrived while the test waited | See where the console log stops. The firmware hung, the board lost power, or the firmware doesn't take commands on this console. If the text is there in another form, fix the pattern |
| `console_open_failed` | The serial port couldn't be opened, or an RTT console took no input | Close any program that has the port open, such as an IDE's serial monitor, then replug the board. On Linux, check the `dialout` group and ModemManager ([set up the host](bench-guide.md#set-up-the-host)). On RTT, check that the firmware's shell uses RTT |
| `no_rtt_block` | The station's console is RTT, and HIL Lab found no RTT in the running firmware | Check that the image is built with an [RTT console](inventory-format.md#rtt), and that the console's `target` in the inventory is right. Firmware that crashes before RTT starts looks the same |

Bad firmware and a bad board look the same here, so the first `console_silent`, `boot_banner_missing`
or `console_went_silent` counts against the lab. If a second try ends the same way and the stations
then pass their canaries, the job becomes `failed`, with `boot_failure_confirmed` or `hang_confirmed`.

If the reason says `can't tell the board from the firmware: no canary on ...`, those stations have no
canary, so nothing checked their boards, and the job stays `broken`. Give each one a
[canary](concepts.md#keeping-the-lab-healthy). To find out now, flash an image that you know works, such
as `hello_world`: if it boots, the fault is in your firmware or your test.

With only one matching station, the job can stay `broken` even with a canary, because two such faults in
a row can quarantine the station.

A test that ran in a [sandbox](remote-agent.md#the-sandbox) gets no second try and no canary for these
three codes: the job stays `broken`. It's the test that notices the missing text, and the coordinator
acts only on faults that it saw itself. The code's message then ends with `reported from the sandbox; the
coordinator didn't see it`. Tests of fork PRs always run in a sandbox, and trusted ones do on a worker with
`sandbox.trusted: true`. The fault can be in your firmware, so check it with an image that you know works,
as above.

### Instruments and Linux boards

| Code | What happened | What to try |
| --- | --- | --- |
| `gpio_failed` | A GPIO line couldn't be read or set | Check `chip` and the line numbers in the inventory, and that the user is in the `gpio` group. `gpioinfo` shows whether another program holds a line |
| `meter_failed` | The current meter wasn't found, or stopped answering | For a PPK2, check its cable and power, and close other programs that use it. For an INA219, check the [wiring](instruments.md#wiring), that I2C is on, and the `i2c` group |
| `ssh_unreachable` | SSH to a Linux board failed, or the connection dropped | Check that the image runs an SSH server and lets `root` in without a password, then that the board didn't reset |
| `network_setup_failed` | The network link to the board, or between simulated nodes, couldn't be set up | For a board, see [the USB network link](linux-boards.md#the-usb-network-link). For simulated nodes, run `hil netns check` and see [simulated networks](simulation.md#simulated-networks) |
| `image_write_failed`, `recovery_timeout` | Writing or checking the image failed, or the recovery Linux or its USB network link didn't come up | Read the message. Check [the recovery Linux](linux-boards.md#writing-the-recovery-linux-the-first-time) and [the USB network link](linux-boards.md#the-usb-network-link) |
| `bootloader_timeout`, `kernel_timeout`, `kernel_panic`, `login_timeout`, `shell_timeout`, `unexpected_reset`, `boot_failed` | A Linux board, or QEMU, didn't boot to a shell. The code names the step | Read the console log. If the canary boots, suspect the image: these never become `failed`. A test in a sandbox isn't retried after them, as with [the console](#the-console). For another prompt or a slower boot, add [boot settings](inventory-format.md#boot-settings). See [how a board boots](linux-boards.md#how-a-board-boots) |

### The machines and the network

`unschedulable` and `no_worker` aren't retried, because nothing could run the job.

| Code | What happened | What to try |
| --- | --- | --- |
| `unschedulable` | No station can run the test | The message says why. For a label, make the station's `labels` match the variant's `requires`. Otherwise check the target, the number of stations, the lab's allowed projects, or the agent's drivers |
| `tool_missing` | A tool or Python package that the job needs isn't installed on the machine that ran it, or isn't on `PATH` | Install what the message names, on that machine, and open a new terminal. A service doesn't read your shell profile |
| `tool_timeout` | A tool on the bench host, usually the flash tool, didn't finish in time | Check the probe and its cable. If a large image was still being written, raise the flash driver's `timeout` in the [inventory](inventory-format.md) |
| `tool_killed` | Something other than HIL Lab stopped a tool | Check whether the host ran out of memory, or the service was stopped |
| `agent_unreachable`, `agent_stopping` | The coordinator lost its agent, or the agent was shutting down | Check that the bench host is awake and online, then the agent's log |
| `agent_error` | An agent or worker reported an error, stopped answering, or couldn't be sent the job | Read the message, then that machine's log. If the plan's directory is too large, raise [`limits.source_mb`](config-format.md) or have git ignore the large files |
| `station_busy` | Another process on the bench host was using the station | The message gives its process id on that host. It's usually a `hil lab lease`, a `hil run` or a second daemon |
| `lease_revoked` | The job lost its hold on the station | Check whether the agent restarted, the network dropped, or the coordinator's machine went to sleep |
| `no_worker` | No connected worker could take the job | Check with `hil status` that a worker is connected, then that it takes this work (`--runs`, `--builds`) and has a `--sandbox` if the run is untrusted. See [workers](remote-agent.md#workers) |
| `sim_setup_failed` | A simulator or emulator couldn't start | Read the message. Often a missing tool, or a build for another target |
| `sim_cleanup_failed` | A simulator was still running after the test | HIL Lab tries once more to stop it. If this keeps happening, look for leftover simulators or containers on that machine |
| `timeout` | A step that sets the board up ran out of time | See which step was slow in `hil explain`. If it's a long flash, raise the test's `timeout` |
| `executor_lost` | The process that ran the test ended without a result | Read the job's `runner.log`. The machine may have run out of memory |
| `driver_error` | A driver failed without a code of its own | Read the message |

A job with the reason `no_healthy_station` has no code: every station that matches is out of service.
See `hil lab list`, then fix and [requalify](operating.md#quarantine-and-requalify) one.

## Jobs that weren't allowed to run

These end the job `broken`, without a retry. Neither your code nor a board is at fault.

| Code | What happened | What to try |
| --- | --- | --- |
| `secret_unknown`, `secret_not_bound`, `secret_missing`, `secrets_not_configured` | The job asked for a secret it can't have | The message names the secret and says why. See [when a secret is refused](secrets.md#when-a-secret-is-refused) |
| `secrets_refused` | The worker doesn't take secrets | Use a worker that does: one without `--no-secrets`, and allowed to have this secret. See [secrets](secrets.md#when-a-secret-is-refused) |
| `audit_unavailable` | The audit log couldn't be written, so the job wasn't given its secrets | Check the coordinator's disk space and log, then run it again |
| `no_worker` | No worker that may run this job was connected, or it went away before the job started | See `no_worker` in [the machines and the network](#the-machines-and-the-network) |

## Notes that aren't failures

These codes add information. None of them makes a job `failed` or `broken`.

| Code | What it says |
| --- | --- |
| `cancelled` | Someone cancelled the run, or HIL Lab was stopped while it ran. The job is `skipped` and the run `incomplete` |
| `exit_stuck` | The test finished and its result stands, but its process had to be stopped |
| `orphans_killed` | The test left processes running, and they were stopped |
| `link_jitter` | The network to the agent was uneven, so timings may be less exact |
| `secret_in_artifact` | A build artifact contains a secret, and HIL Lab left it there. Take it out of the build, and replace the secret if others can download the artifact |

## A code that isn't here

An installed driver or a project's own [diagnosers](writing-tests.md#diagnosers) can add codes. The
message says what happened, and the package that added the code should document it.

## Before a run starts

For messages from setting up, see the pitfalls in the guide you followed:
[no hardware](quickstart.md#pitfalls), [a first board](first-board.md#pitfalls) or
[a bench](desk-bench.md#pitfalls).
