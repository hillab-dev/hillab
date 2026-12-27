---
description: What each failure code means, whether your code, your test or the lab is at fault, and what to try.
keywords: error codes, diagnosis codes, debug a failed run, why a run is broken, incomplete, console_silent, agent_unreachable, bad_config, bad_settings
---

# Troubleshooting

When a job doesn't pass, HIL Lab records a code, such as `flash_failed`, that says what went wrong
and whose fault it is. Find the job and its code with `hil history --failures` (`hil` is an alias
for `hillab`), then get the evidence behind it:

```sh
hil explain <job-id>
```

It shows the failing phase, the measurements, the console around the failure, the last pass it can
be compared with, and what changed since. Then look the code up below.

| Status | At fault | Start with |
| --- | --- | --- |
| `failed` | Your code | [Your code](#your-code) |
| `broken`, not retried | The test, the plan or the setup | [The test, the plan or the setup](#the-test-the-plan-or-the-setup) |
| `broken`, after a retry on another station when there is one | The lab | [The lab](#the-lab) |

A job can have several codes, and the first is usually the cause: a board that drops off USB often
adds `teardown_failed` after `device_gone`. To run a failed job again on the same station, use
`hil repro <job-id>`.

A run that is `incomplete` had no failure in your code, but the lab kept some job from finishing. See
[how HIL Lab decides](concepts.md#your-code-or-the-lab).

## Your code

| Code | What happened | What to try |
| --- | --- | --- |
| `assertion_failed` | An `assert` in the test was false | Read the message, and compare with the last pass in `hil explain` |
| `limit_exceeded` | A measurement was outside its limits | Look at its history with `hil history <test> -m <phase.name>`. If the limit is wrong, change it in the plan or the test |
| `expect_timeout` | The console was talking, but the expected text didn't come in time | Compare the pattern with the console log. A boot message may have changed, or the timeout may be short |
| `edge_timeout` | An expected edge on a GPIO line didn't come in time | Check that the firmware drives the pin, then the wiring and the line's name in the inventory |
| `boot_failure_confirmed` | The image failed to boot repeatedly, on stations that then ran their known-good image | Run the image on a board you can debug. The boards are fine |
| `hang_confirmed` | The same, but the firmware went silent partway through a test | Look for a deadlock, a fault with no output, or a sleep that never ends |
| `timeout` | The test didn't finish within its `timeout` | Find where the console log stops. Raise the test's `timeout` in the plan only if the work really takes longer |
| `command_failed` | A command exited with an error: a `command` test, or `run_ok` on a Linux board | Read its output in the job's logs |
| `shell_timeout` | A command on a Linux board didn't finish | Give it a longer timeout, or find out why it hangs |
| `guardrail_refused` | The image would lock the chip's debug access or burn its eFuses, so it wasn't flashed | Take the setting named in the message out of the build. [Security](security.md) says when to allow it |
| `bad_image` | The image doesn't fit the chip's memory | Check the build's target: it's probably for another board |
| `build_failed` | The build ended with an error | Read the build log. The message has its first error line |
| `build_timeout` | The build didn't finish within its `timeout` | Raise the build's `timeout` in the plan. A first build with nothing cached takes much longer |

## The test, the plan or the setup

These say nothing about your code, so the job is `broken`. They aren't retried, since they would
fail the same way again. `hil check` finds many of them before a run.

| Code | What happened | What to try |
| --- | --- | --- |
| `test_error` | The test's own code raised an exception | Read the traceback in the message |
| `entry_error` | The test's `entry` couldn't be loaded | Check the path and the name in the plan, and that the file imports |
| `collection_error` | pytest couldn't collect the tests | Usually an import error or a missing package. Read `pytest.log` |
| `no_tests` | pytest found no tests | Check `entry`, and any `-k` in `args` |
| `pytest_usage_error` | pytest rejected its arguments | Check `args` in the plan |
| `pytest_error` | pytest ended with an error of its own | Read `pytest.log` |
| `invalid_limit` | A limit can't be used, such as one in another unit | Give it in a unit that [matches the measurement's](writing-tests.md#measurements-and-limits) |
| `invalid_measurements` | A `command` test wrote measurements that can't be read | Check the file against the [plan format](plan-format.md#tests) |
| `no_results`, `bad_junit` | The test wrote no results, or a JUnit file that can't be read | A `command` test writes JUnit XML to `$HILLAB_OUT` |
| `imported_error` | An imported JUnit file has an `<error>` for this test | Look at the job in the CI that ran it |
| `monitor_error` | A monitor's sampling function raised an exception | Read the message. It may be using something the test is using too |
| `diagnoser_error` | One of the project's own diagnosers raised an exception | Fix the [diagnoser](writing-tests.md#diagnosers) |
| `timeout` | The test ran past its `timeout`, and its process didn't stop | Look for a thread or a child process that ignores being stopped |
| `no_console`, `no_gpio`, `no_meter`, `no_shell` | The test used something its station doesn't have | Ask for it in the variant's `requires`, or add it to the [inventory](inventory-format.md) |
| `bad_config`, `bad_settings` | A setting is wrong or missing, in the inventory or under `with:` | The message names it. `hil lab check` checks the inventory |
| `unknown_driver` | The inventory names a driver that isn't installed or didn't load | Check the spelling. `hil extensions` lists what's installed, and why something didn't load |
| `unsupported_driver_call`, `not_supported` | The driver or provider can't do what was asked | Use another driver, or leave that step out for this station |
| `unsupported_runner` | The plan's runner isn't installed on the machine that runs the test | Install the package that provides it |
| `build_tool_missing` | The build's command wasn't found | Install the tool, or put it on `PATH`. A service doesn't read your shell profile |
| `build_interrupted` | Something stopped the build twice | Check whether the machine ran out of memory or restarted |
| `no_artifacts` | The build worked but produced none of the files the plan lists | Compare `artifacts` in the plan with the build folder |
| `license_not_accepted` | The build needs a license that this machine's owner hasn't accepted | See [accepting build licenses](operating.md#accepting-build-licenses) |
| `environment_failed` | A worker couldn't set up the build's environment | Read the message, and check the plan's [environments](plan-format.md#environments) |
| `runner_error`, `engine_error` | A runner, or HIL Lab itself, raised an error it didn't expect | [Report it](https://github.com/hillab-dev/hillab/issues) with the message |

## The lab

HIL Lab retries these on another station that matches, and sends the station to its
[canary](concepts.md#keeping-the-lab-healthy). If one keeps coming back, start with `hil lab check`
on the bench. Run `hil lab drain <station>` before you unplug anything.

### The board, its cable and its power

| Code | What happened | What to try |
| --- | --- | --- |
| `device_gone` | The board, its probe or its serial port wasn't on USB, or dropped off | Check the cable, the port and the power. Compare the serial number in the inventory with what's plugged in |
| `port_not_enumerating` | Nothing usable appeared on the USB port. HIL Lab switched the port off | Move the board to another port, then try another cable |
| `power_failed` | The board's power couldn't be switched | Check that the switch or plug answers, and its address in the inventory |
| `hub_stuck`, `hub_failed` | `uhubctl` hung on the USB hub, or couldn't switch it | Replug the hub. See [shared equipment](operating.md#shared-equipment) |
| `hub_gone`, `equipment_gone` | A hub dropped off USB, or a network plug stopped answering | Check its power and cable. The boards behind it wait until it's back |
| `flash_failed` | The flash tool reported an error, or the build has no file it can flash | Read the tool's output with `hil explain`. Check the cable, that nothing else is using the probe, and that the chip isn't locked |
| `reset_failed` | The board couldn't be reset | Check the probe or the console port that resets it |
| `teardown_failed` | The station couldn't be left in a safe state after the job | Look at the code before it, which is usually the cause |

### The console

| Code | What happened | What to try |
| --- | --- | --- |
| `console_silent` | Nothing at all arrived on the console | Check the port and the baud rate in the inventory, and that the firmware prints to that UART |
| `boot_banner_missing` | The console spoke, but the text that shows the board has booted didn't come | Compare the setup's pattern with the console log. Garbled text means the wrong baud rate |
| `console_went_silent` | The console stopped partway through the test | Either the firmware hung or the board lost power. If it's the firmware, a repeat becomes `hang_confirmed` |
| `console_open_failed` | The console port couldn't be opened | Close any terminal program that has it open. On Linux, check that the user is in the `dialout` group |
| `no_rtt_block` | The station's console is RTT, and the firmware has no RTT | Build with an RTT console, or use a station with a serial console |

If the firmware never boots, the first try looks like the lab's fault. When it happens again, and
the stations then pass their canaries, the job becomes `failed` with `boot_failure_confirmed` or
`hang_confirmed`. That needs stations with a canary.

### Instruments and Linux boards

| Code | What happened | What to try |
| --- | --- | --- |
| `gpio_failed` | A GPIO line couldn't be read or set | Check the line in the inventory, and that no other program holds it |
| `meter_failed` | The current meter wasn't found, or stopped answering | Check its USB cable and power, and close other programs that use it |
| `ssh_unreachable` | A Linux board didn't answer over SSH | Check its network link, then that the image runs an SSH server |
| `network_setup_failed` | The network link to the board, or between simulated nodes, couldn't be set up | See [the board's USB network link](bench-guide.md#a-linux-boards-usb-network-link) |
| `image_write_failed`, `recovery_timeout` | The image couldn't be written to the board's storage, or the system that writes it didn't start | See [Linux boards](linux-boards.md) |
| `bootloader_timeout`, `kernel_timeout`, `kernel_panic`, `login_timeout`, `shell_timeout`, `unexpected_reset` | A step of a Linux boot didn't happen | See [how a board boots](linux-boards.md#how-a-board-boots) |

### The machines and the network

| Code | What happened | What to try |
| --- | --- | --- |
| `unschedulable` | No station can run the test. The message says what it needs | Compare the variant's `requires` with the labels in `hil lab list` |
| `tool_missing` | A tool that the station needs isn't on its host's `PATH` | Install it there. A service doesn't read your shell profile |
| `tool_timeout` | A tool on the bench host didn't finish in time | Often a USB fault. Check the hub and the probe |
| `tool_killed` | Something other than HIL Lab stopped a tool | Check whether the host ran out of memory, or the service was stopped |
| `agent_unreachable`, `agent_stopping` | The coordinator lost its agent, or the agent was shutting down | Check that the bench host is awake and online, then the agent's log |
| `agent_error` | The agent answered with an error | Read the message and the agent's log. Run the same HIL Lab version on both |
| `station_busy` | Something else was using the station | See who has it with `hil lab list` |
| `lease_revoked` | The job lost its hold on the station | Check the network to the agent, and whether someone took the station back |
| `no_worker` | No connected worker could take the job | Start one, or check its labels. See [workers](remote-agent.md) |
| `sim_setup_failed` | A simulator or emulator couldn't start | Read the message. Often a missing tool, or a build for another target |
| `sim_cleanup_failed` | A simulator's processes were still running after the test | Stop the ones the message names |
| `timeout` | A step that sets the board up ran out of time | Look at the last thing in the console log |
| `test_timeout` | A test suite on a Linux board didn't finish | Raise the test's `timeout`, or see where its log stops |
| `executor_lost` | The process that ran the test ended without a result | Read the job's `runner.log`. The machine may have run out of memory |
| `driver_error` | A driver failed without a code of its own | Read the message |

## Notes that aren't failures

These codes add information, and none of them makes a job fail.

| Code | What it says |
| --- | --- |
| `cancelled` | Someone, or a newer push, stopped the run |
| `exit_stuck` | The test finished and its result stands, but its process had to be stopped |
| `orphans_killed` | The test left processes running, and they were stopped |
| `link_jitter` | The network to the agent was uneven, so timings may be less exact |
| `no_worker` | An untrusted job waits for a worker or an agent with a sandbox, or no worker took this attempt |
| `secret_in_artifact` | A file that the job kept contained a secret |
| `secrets_refused`, `audit_unavailable` | The job ran without its secrets, or didn't run, because they couldn't be delivered safely. See [secrets](secrets.md) |

## A code that isn't here

An installed driver or a project's own [diagnosers](writing-tests.md#diagnosers) can add codes. The
message says what happened, and the package that added the code should document it.

## Before a run starts

For messages from setting up, see the pitfalls in the guide you followed:
[no hardware](quickstart.md#pitfalls), [a first board](first-board.md#pitfalls) or
[a bench](desk-bench.md#pitfalls).
