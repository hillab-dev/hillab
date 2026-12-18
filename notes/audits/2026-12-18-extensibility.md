# Extensibility audit (Dec 18 2026)

Where HIL Lab can be extended without editing `src/hillab`, and where it can't. Read at `6065fbe`.

## Status after the extensibility work (Dec 18 2026)

Done on the `extensibility` branch, each in a decision note marked proposed for review:

| Item | Where | Result |
| --- | --- | --- |
| Gaps: API versions, typed hooks, `hillab extensions`, fan-out `publisher` | 0029 | Every group declares `api = 1`, checked at load; hook Protocols with an unknown-hook warning; one listing of every group with its source and load errors; publishers fan out |
| Gap: only drivers had a guide | 0029, 0030, 0031, 0032, 0036 | `docs/extending.md` plus writing-runners, -plugins, -providers and -build-systems pages; `examples/runner-tap` |
| 1. Simulation providers | 0031 | `hillab.providers`; the `if/elif` in `_run_on_node` is gone; per-provider fields moved to `with:` |
| 2. Build systems and environments | 0032 | `hillab.build_systems`; `environment_kind` as an optional part of the contract; lock keys unchanged |
| 3. Plan-level extension settings | 0030 | `with:` on a test's runner, a variant's provider and a build's system, validated by the extension's `Settings` |
| 4. Slot table | 0033 | One `TABLE` of `Slot` rows; `NAMES`, `REMOTE`, `DEVICE_SLOTS`, `INSTRUMENT_KINDS` derive from it. Still core-only, as decision 0021 wants |
| 5, 6. Forges, notifiers, service backends | 0034 | Registries for forges, notifiers, sandboxes, secret stores, audit sinks and mirrors, on a shared `util/registry.py` |
| 7. Identity providers | 0034, section 3 | Refactored (each provider owns its checks), left closed: `github` and `oidc` cover the asks |
| 8. Detection from drivers | 0033 | Drivers declare `usb_ids`; `FAMILY_BY_VENDOR` is gone |
| 9, 10. Exporters, engines, shell | 0035 | `hillab.reporters` (JUnit built in); `EngineKind` classes; a `ShellTransport` Protocol |
| Found along the way: plug-in config | 0036 | A `plugins:` section in `config.yaml`, validated by each plug-in's `Settings` |
| Found along the way: notify events, engines in plans, JUnit from submit, first-wins hooks | 0037 | Closed in core |

Checked on the bench with the whole lab on the branch's build (`0.17.1.dev74`): USB detection,
container engines and `dut.shell` compared against 0.17.0 with identical results; the demo run
passed (all ten tests, both gates, the power pull diagnosed as the station's).

Still closed, deliberately: the gate grammar, `policy.py`, the status vocabulary, the core
record models, identity provider kinds. Still closed, and not worth opening yet: simulated
network media (`MediumKind`), Linux boot flows, run triggers, source control (git only), and
the leftovers each decision lists under "Not done" (Yocto's own plan branches, Zephyr's in the
build runner, a provider per topology node).

## Extension mechanisms that exist

There are three entry-point groups. All three load lazily, survive a broken entry (they log it
and skip it), and HIL Lab's own built-ins register through them the same way a third party would.

| Group | Contract | Registered today | Source |
| --- | --- | --- | --- |
| `hillab.plugins` | `name`, `configured(config)`, plus optional hooks looked up by name (about 30: `audit_sink`, `secrets_broker`, `publisher`, `queue_rank`, `identify`, `routers`, `commands`, `metadata`, `worker_sandbox`, `decide_pr`, lifecycle hooks...) | audit, auth, dashboard, fairshare, forge, mirror, ops, gitnotes, mcp, publish, secrets, workers | `plugins.py`, decision 0020 |
| `hillab.drivers` | `<slot>.<name>`; class attributes `slot`, `name`, `maturity`, `Settings`, `diagnoses`, `requires()`, `files()`; slot Protocols in `slots.py`. An inventory can also name an unpackaged driver as `module:Class` | power ×3, console ×3, flash ×8, gpio ×2, meter ×3 | `station/drivers/registry.py`, decision 0021 |
| `hillab.runners` | `name`, `needs_station`, `needs_entry`, `run(spec, station, record)` | hillab, pytest, ptest, oeqa, twister, command | `runners/registry.py`, decision 0025 §6 |

Test code also has in-process hooks: `@diagnoses(fn)` and `test(..., diagnosers=[...])`
(`testkit/diagnosers.py`), and `dut.instruments["id"]` gives a test any `instrument`-kind
driver with no core Protocol.

## Area by area

Legend. **Open**: a third party can add one without touching core. **Plug-in hook**: replaceable
through a `hillab.plugins` hook, but the implementation is a single built-in and adding a variant
means editing that plug-in. **Closed**: a `Literal`, a dict or an `if` chain in core.

| Area | Extensible? | Where it lives | Mechanism, or what blocks it |
| --- | --- | --- | --- |
| Device drivers (power, console, flash, gpio, meter) | Open | extension (`hillab.drivers`) | Entry point or `module:Class`; settings validated by pydantic; driver-owned diagnosis codes |
| Bench instruments with no Protocol | Open | extension (`instrument` kind) | `dut.instruments[id]`; remote ops are `remote = (...)` or the public methods |
| New driver **slot** (storage, bootmode, relay...) | Closed | core | `SLOTS` tuple in `registry.py`; `REMOTE` op table in `slots.py`; `INSTRUMENT_KINDS` in `inventory.py`; the `Node` handle's attributes |
| Test runners / frameworks | Open | extension (`hillab.runners`) | Entry point |
| Test-specific diagnosers | Open | user test code | `@diagnoses`, `diagnosers=[...]` |
| Station/driver diagnosis codes | Open (for drivers) | mixed | Drivers declare `diagnoses`; the core codes live in the `STATION_CODES` dict |
| Service features (auth, audit, secrets, mirror, workers, fair share, dashboard, MCP) | Open | extension (`hillab.plugins`) | Hooks; the plug-in adds routers, CLI commands and DB tables |
| Scheduling order | Plug-in hook | extension | `queue_rank` (first plug-in wins); fairshare is the only one |
| Result publishing as a whole | Plug-in hook | extension | `publisher` / `after_run` |
| Forge kinds (GitHub, GitLab, Gitea/Forgejo) | Closed | inside the forge plug-in | `ForgeConfig.kind` Literal in `home.py`; `if kind ==` in `integrations/forge.py` |
| Chat targets (Slack, Matrix, Zulip, ntfy) | Closed | inside the publish plug-in | `NotifyConfig.kind` Literal; markup functions and `if kind ==` in `integrations/chat.py` |
| Notify events | Closed | core config | `NotifyEvent` Literal (`main_failed`, `main_fixed`, `quarantined`) |
| Identity providers (GitHub, OIDC) | Closed | inside the auth plug-in | `kind: Literal["github","oidc"]`; `oidc.py` branches on kind in about 10 places |
| Roles and permissions | Closed | core | Fixed role ladder and action table in `policy.py` and `service/auth/roles.py` |
| Secret storage backend | Plug-in hook, one backend | the secrets plug-in | `secrets_broker` can be replaced as a whole; the store is files only, no Vault or KMS seam |
| Audit sink | Plug-in hook, one backend | the audit plug-in | `audit_sink` hook; `FileSink` is the only sink (no syslog or OTLP) |
| Store mirror (offsite) | Plug-in hook, one backend | the mirror plug-in | `S3Mirror` is hard-wired to `s3.py` |
| Worker sandbox | Half open | the workers plug-in | A `Backend` Protocol exists in `sandbox.py`; `OciBackend` is the only one and nothing registers others |
| Container engines | Closed | core | `ENGINES = ("docker", "podman")`; `if self.name ==` in `container.py` |
| Simulation/topology providers (lab, qemu, native_sim, bsim) | Closed | core | `Provider` Literal in `plan/models.py`; `if/elif spec.provider` chain in `sched/attempt.py:_run_on_node`; per-provider fields on `AttemptSpec` (`qemu_command`, `sim_length_s`, `medium`...) |
| Simulated network media (ble, ethernet, ip) | Closed | core | `MediumKind` Literal |
| Build systems (zephyr, esp-idf, yocto) | Closed, though a Protocol exists | core | `BuildSystem` Protocol in `build/systems.py`, but `_systems()` is a fixed dict and `Build.system` a Literal |
| Build environments / locks | Closed | core | `KINDS = ("zephyr","esp-idf")`; `ZephyrEnv` in the plan model; `env.kind == "zephyr"` in `sched/environments.py` |
| Host requirements (placement) | Partly open | core matcher | Drivers, providers and build systems declare `requires()`; the axes (`os`, `arch`, `access`, `tool`) and `access` values are fixed |
| USB auto-detection (in `hillab init`) | Closed | core | `FAMILY_BY_VENDOR` table and uhubctl parsing in `station/detect.py`; drivers can't contribute detectors |
| `dut.shell` transports (SSH, console) | Closed | core | Chosen in `station/shell.py` |
| Linux boot flows | Closed | core | `station/linux.py` `BootSequence` (U-Boot shaped) |
| Gate rules | Closed by design | core | A hand-written grammar in `gate_rules.py` (deliberately not a language) |
| Run triggers / event kinds (push, tag, pr, schedule, manual, submit) | Closed | core | Literal in `home.py` and `secrets/routes.py`; a poller plus a webhook path in `git/` |
| Source control | Closed | core | Git only (`git/`); `RepoConfig` assumes a git URL |
| Report output | Closed | core | Jinja templates in `report/templates`; HTML only, no output-format seam (JUnit is a runner input, not an output) |
| Remote agent protocol | Open for slots' methods | core | `POST .../nodes/{role}/call` with `{slot, op}`, gated by `REMOTE` and `instrument_ops()` |
| Plan file format | Closed | core | Pydantic models plus JSON schema (`schemas/`); extensions can't add plan keys (for example, settings for a new runner or provider) |
| Records/index schema | Open for plug-ins | mixed | Plug-ins add tables via `metadata()` and `rebuild_index()`; core record models are fixed |
| CLI | Open | extension | `commands(app)` hook |
| HTTP API | Open | extension | `routers(daemon, need, tcp=)` hook, behind core's `need(scope)` |

## Candidates for refactoring

Ordered by how much a lab would gain.

1. **Simulation providers as an entry-point group (`hillab.providers`).** This is the biggest
   closed seam. The `if/elif` in `sched/attempt.py:_run_on_node` already has a common shape:
   each branch opens something, gets a handle plus something to close, and the container wrap
   repeats in two branches. A `Provider` Protocol (`name`, `requires()`, `open(spec, attachments)
   -> (handle, closer)`, and a pydantic model for its own plan settings) would let Renode,
   Wokwi or an FVP plug in, and would move `qemu_command`, `sim_length_s` and `medium` off
   `AttemptSpec` into a per-provider settings blob. The `Provider` Literal in the plan becomes
   a validated string, checked against the registry by `plan check`.
2. **Build systems through an entry point (`hillab.build_systems`).** The Protocol is already
   written, so this is only registration: replace `_systems()` with an entry-point load, and the
   `system` Literal with a registry check. CMake and Make, PlatformIO, Buildroot, NuttX and Rust
   (cargo) are likely asks. Environments (`KINDS`, `ZephyrEnv`) should become an optional part
   of the same contract (`resolve_environment()`, `lock_keys()`) rather than a separate closed
   list.
3. **Plan-level extension settings.** Runners, providers and build systems that come from
   outside need their own keys in a plan. A namespaced block (`with:`, or `x-<name>:`)
   validated by the extension's own pydantic model, as drivers do with `Settings`, keeps the
   core schema strict while letting extensions take options. Without this, items 1 and 2 only
   half work.
4. **Driver slots declared by drivers.** `SLOTS`, `REMOTE` and `INSTRUMENT_KINDS` are three
   lists to edit for a new slot. Decision 0021 chose to add Protocols only with a first driver.
   A small `Slot` record (name, Protocol, remote ops, handle attribute) kept in one table, or
   registered by an entry point, would make that a one-place change. It could stay core-only:
   the gain is fewer edits, not third-party slots.
5. **Notifier and forge registries inside their plug-ins.** Turn `forge.py`'s `if kind ==` and
   `chat.py`'s markup and dispatch into small registries (`hillab.forges`, `hillab.notifiers`)
   with the `kind` Literals relaxed to a registry check. Teams, Discord, email, Bitbucket and
   Azure DevOps are the predictable requests. Also make `NotifyEvent` include run outcomes more
   generally, or let `publisher` subscribe to arbitrary run events.
6. **Backends for the service plug-ins.** Each has exactly one: secrets on files, audit on
   files, the mirror on S3, the sandbox on OCI. Write a Protocol for each (the sandbox one
   exists) and choose the backend by `kind:` in its config section. Vault or a cloud KMS for
   secrets, syslog or OTLP for audit, and GCS or Azure Blob for the mirror are the ones people
   will ask for. Cheapest first: the sandbox, since `Backend` is already there.
7. **Identity providers.** `oidc.py` branches on `github` vs `oidc` throughout validation and
   login. A `Provider` class per kind that owns its own validation (`config_errors`) and its
   claim mapping would remove the scattered checks. GitLab and Google-as-OIDC mostly work
   already; the gain is clarity more than new kinds.
8. **Detection contributed by drivers.** Let a driver class offer `detect()` (or a VID/PID
   table) so `hillab init`'s detection and `udev_rule` learn about new probes and boards without editing
   `FAMILY_BY_VENDOR`.
9. **Report outputs.** A small exporter seam (`hillab.reporters`: `write(run, tree, out_dir)`)
   would let JUnit XML out, SARIF, or a CSV of measurements sit beside the HTML report. Some CI
   systems only read JUnit.
10. **Container engine and shell transports.** Lower value: `ENGINES` could become a Protocol
    (nerdctl, Apple's `container`), and `dut.shell` could take a transport from the flash or
    console driver (adb, telnet) instead of choosing SSH or console in core.

Kept closed on purpose, and worth keeping that way: the gate rule grammar (no `eval`), the
role and action table in `policy.py` (one place decides authorization), the status vocabulary,
and the core record models (the results tree is the contract).

## Gaps in the extension model itself

- **No version or API contract for extensions.** None of the three groups declares an
  extension API version, so a driver written against today's `slots.py` breaks silently when a
  Protocol changes. An `api = 1` attribute, checked at load, is cheap.
- **First wins for single-answer hooks.** `queue_rank`, `publisher`, `secrets_broker` and
  `audit_sink` take the first active plug-in in name order. Two publishers can't coexist (say, a
  forge and an internal dashboard). `publisher` could fan out the way `after_run` already does.
- **Hook names are strings found with `getattr`.** A typo in a plug-in's hook name is silently
  ignored. A `Protocol` per hook, plus a load-time warning for unknown public methods on a
  plug-in, would catch it.
- **`hillab lab drivers` exists for drivers; nothing lists plug-ins or runners with their
  source and load errors the same way.** One `hillab extensions` view across the three groups
  would help support.
- **Only drivers have a published guide.** `docs/writing-drivers.md` and
  `examples/driver-shelly/` cover drivers. Runners and plug-ins are documented only in
  decisions 0020 and 0025 §6, so `docs/` needs a "writing a runner" page (with an example
  package like the Shelly one), and eventually a "writing a plug-in" page once the hook
  surface is stable.
