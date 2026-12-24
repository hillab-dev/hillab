# 0042 · Local runs on Windows

Status: accepted by the maintainer (Dec 24 2026). Issue #38. Changes D71 and D79 of decision 0038;
the rest of it stands.

## 1. The question

D71 left `hillab run` out on Windows and pointed at WSL. Many embedded developers work on Windows,
and their first use of HIL Lab is one laptop with a board plugged into it. WSL adds a distribution,
USB pass-through and a second filesystem before the first test.

## 2. What runs

| On Windows | |
| --- | --- |
| Yes | `hillab run`: builds by the plan's command, host tests, `lab` (boards), QEMU, reports |
| Later in issue #38 | Zephyr and ESP-IDF from `hillab init` to a green run |
| No | `daemon`, workers, sandboxes, `native_sim`, BabbleSim, `netns`, Yocto, uhubctl |

The refusals of D71 stay for the "no" row.

## 3. How a test is stopped

A test process must run its teardown after a timeout or Ctrl-C. POSIX uses SIGALRM and SIGTERM.
On Windows neither exists, CTRL_BREAK needs a console both processes share, and only SIGINT wakes
`time.sleep`. So:

- **A timeout** is a timer thread that raises SIGINT in its own process. The handler, in the main
  thread, runs what the thread left for it. A real Ctrl-C reaches the handler that was there.
- **A stop from the parent** is a file, `stop`, beside the attempt's spec. A thread polls for it
  every 0.1 s and does the same.
- **A process that ignores it** is ended with its Job Object after the usual grace, which takes what
  it started with it. There are then no orphans to report.

Both live in `hillab.util.hostos` (`alarm`, `on_stop_request`, `request_stop`).

## 4. Smaller choices

- Attachment and artifact names in records use `/` on every system.
- Report file names are shorter on Windows, where a path has 260 characters.
- QEMU's console is a pair of pipes, not a PTY.
- Python 3.12's monotonic clock ticks every ~16 ms on Windows; 3.13's doesn't. HIL Lab doesn't
  replace the clock, since tests read it too. The docs recommend 3.13 for millisecond measurements.

## 5. CI

`windows.yml` gets a second job for the local-run tests, on Python 3.13. The agent's job stays on
3.12, so both clocks are tested. Tests that measure milliseconds are marked `fine_clock`.
