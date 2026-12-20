# Your path

HIL Lab grows with you in five levels. Each one adds a piece, and you can stop at any of them.
Most people stop at the level that solves their problem.

| Level | What you add | Where people stop | Time |
| --- | --- | --- | --- |
| [1. Try it, no hardware](quickstart.md) | Install HIL Lab and run your tests in an emulator on your laptop | You wanted to see it work, or emulation is enough | Varies: the toolchain install dominates. A first Yocto build takes hours |
| [2. Add your first board](level-2-first-board.md) | One board on USB on the same laptop, and a run that flashes and tests it | One developer, one board, run by hand | Varies |
| [3. A bench on your desk](level-3-desk-bench.md) | A bench host that stays on, a hub, more than one board, a canary, and leasing from your laptop | A small team sharing one bench | Varies |
| [4. Your bench in CI](level-4-ci.md) | A coordinator that your CI submits to with `hillab submit` | Every push is tested on real hardware | Varies |
| [5. A team or multi-site lab](level-5-team-lab.md) | Labs, TLS, a database, roles, secrets, an audit log, backups and a dashboard | Several teams or sites share the hardware | Varies |

## What changes at each step

- **Level 1 to 2.** The plan gains a board. You write down what's plugged in, in an
  inventory, and the plan asks for it by label.
- **Level 2 to 3.** The boards move to a machine that stays on, the bench host, and your
  laptop becomes a client of it. With two boards of one kind, a lab failure (an unplugged
  board, a failed flash, a console that goes silent) is retried on the other one: the attempt
  is `broken`, not `failed`.
- **Level 3 to 4.** A coordinator takes work from CI and hands it to stations. You choose
  where it runs: on the bench host, a VM on your network, or a VPS.
- **Level 4 to 5.** You add the parts a shared lab needs: who can run what, what they can see,
  and what you can prove afterwards.

## Which machine can do what

Each level depends on what your operating system can do. Linux is the reference platform;
macOS and Windows 11 have gaps, and some parts are written but unverified. The
[platform support](platform-support.md) page has the table, and each level guide links to
the rows it depends on.

## Not sure where you are

- You have no board: start at [Level 1](quickstart.md).
- You have one board and you run tests by hand: [Level 2](level-2-first-board.md), then
  [Level 3](level-3-desk-bench.md) when you want the board to stay plugged in.
- Your CI can't reach the hardware: [Level 4](level-4-ci.md).
- You already run a coordinator and need to share it: [Level 5](level-5-team-lab.md).

The ideas behind all five levels are in [How HIL Lab works](concepts.md).
