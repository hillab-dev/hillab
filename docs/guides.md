---
description: Choose a setup guide for HIL Lab, from trying it with no hardware to a lab shared by several teams or sites.
title: Hardware-in-the-loop setup guides
---

# Guides

Each guide gets you to one working setup, and you can start with any of them. The top of each
says what it assumes and links to the guide that sets that up.

| Guide | What you set up | Pick it if |
| --- | --- | --- |
| [Try it, no hardware](quickstart.md) | HIL Lab installed, and your tests running in an emulator on your laptop | You want to see it work, or emulation is enough |
| [Add your first board](first-board.md) | One board on USB on the same laptop, and a run that flashes and tests it | One developer, one board, run by hand |
| [A bench on your desk](desk-bench.md) | A bench host that stays on, a hub, more than one board, a canary, and leasing from your laptop | A small team shares one bench |
| [Your bench in CI](bench-in-ci.md) | A coordinator that your CI submits to with `hil submit` (`hil` is an alias for `hillab`) | You want every push tested on real hardware |
| [Bring results from your CI](import-results.md) | History, flaky detection, the report and a gate for tests your own CI matrix runs, with `hil import junit` | Your CI already runs the tests on its own runners and you want to keep it that way |
| [A team or multi-site lab](team-lab.md) | Labs, TLS, a database, roles, secrets, an audit log, backups and a dashboard | Several teams or sites share the hardware |

## Where to start

- You have no board: [Try it, no hardware](quickstart.md).
- You have one board and run tests by hand: [Add your first board](first-board.md). When you
  want the board to stay plugged in, see [A bench on your desk](desk-bench.md).
- Your CI can't reach the hardware: [Your bench in CI](bench-in-ci.md).
- You already run a coordinator and need to share it: [A team or multi-site lab](team-lab.md).
- Your CI already runs the hardware tests, and you want their history and flaky tests in one
  place: [Bring results from your CI](import-results.md).

## Where one guide picks up from another

- [Add your first board](first-board.md) takes the plan from the first guide and gives it a
  board. You list what's plugged in in an inventory, and the plan asks for it by label.
- [A bench on your desk](desk-bench.md) moves the boards to a machine that stays on, the bench
  host, and your laptop becomes a client of it. With two boards of one kind, a lab failure (an
  unplugged board, a failed flash, a console that goes silent) is retried on the other one, and
  the attempt is `broken`, not `failed`.
- [Your bench in CI](bench-in-ci.md) adds a coordinator that takes work from CI and hands it to
  stations. It can run on the bench host, a VM on your network, or a VPS.
- [Bring results from your CI](import-results.md) needs only a home to import into: a
  coordinator from [Your bench in CI](bench-in-ci.md), or one on your own machine. It works
  without stations, and alongside them.
- [A team or multi-site lab](team-lab.md) adds who can run what, what they can see, and what you
  can prove afterwards.

## Which machine can do what

What each guide can do depends on your operating system. Linux is the reference platform, and
macOS and Windows 11 can't do everything it can. [Platform support](platform-support.md) has the
tables.

The ideas behind all of them are in [How HIL Lab works](concepts.md).
