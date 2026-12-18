# 0031 · Simulation providers as an entry point group

Status: proposed (Dec 18 2026), for the maintainer's review. Phase 3 of the extensibility plan,
item 1 of "Candidates for refactoring" in the [extensibility audit](../audits/2026-12-18-extensibility.md).
Builds on [decision 0029](0029-extension-contract.md) (API versions),
[decision 0030](0030-extension-settings.md) (`with:`, section 5) and
[decision 0034](0034-service-backends.md) (the shared `Registry`).

## 1. What the code looked like

At `84ff39b`:

* **An `if/elif` per provider.** `sched/attempt.py:_run_on_node` opened `lab` (one station or
  several), `qemu`, `native_sim` and `bsim` in four branches, each with its own teardown in
  the `finally`. native_sim and bsim both started the attempt's container and removed it if
  opening failed, in two copies.
* **Facts about providers in seven places.** `Provider` was a `Literal` in `plan/models.py`,
  with `PROVIDER_KIND` beside it. `plan/check.py` had `SUPPORTED_PROVIDERS`,
  `BUILT_BINARY_PROVIDERS`, `MULTI_NODE_PROVIDERS` and `RUNNABLE_MEDIA`.
  `plan/compile.py:provider_can_realize` matched target names. `placement.provider_requirements`,
  `runstate.sim_seed` and two checks in `sched/engine.py` named `native_sim` and `bsim`.
* **Provider options on the spec.** `AttemptSpec.sim_length_s` was bsim's, `qemu_command` QEMU's.

## 2. The Protocol

`station/providers/base.py`:

```python
class Provider(Protocol):
    name: str
    kind: Literal["host", "emulated", "hardware"]

    def requires(self, target: str | None) -> list[Requirement]: ...
    def open(self, ctx: Opening) -> Opened: ...
```

`Opening` carries the spec, the attachments directory, the checked settings, `roles`,
`workdir(name)` and `container(extra_mounts)`. `Opened` is the `StationHandle` and a
`stop() -> list[str]`, which returns what outlived teardown.

Why this shape, after reading the four branches:

* Every branch produced a handle and something to stop. `lab` has nothing to stop beyond the
  handle; the simulators' stop-then-verify differed only in what they return (a list of roles
  for native_sim and bsim, a bool for QEMU). One `stop()` returning a list covers all four, and
  `_run_on_node` turns a non-empty list into `sim_cleanup_failed` once.
* A context object, not positional arguments, so the next thing a provider needs is a new
  attribute, not an API version.
* The container is the attempt's, not the provider's, so `Opening.container()` starts it and
  remembers it. If `open()` raises, `_run_on_node` calls `ctx.discard()`, which removes it.
  That is the cleanup both simulators repeated. After a successful `open()` the provider's
  `stop()` owns it, as before.

The facts core used to list are optional attributes, read with defaults in
`station/providers/registry.py`: `realizes(target)`, `multi_node`, `media`, `seeded`,
`runs_in_runtime`, plus `api` and `Settings`. Core asks the registry, never a name.

The group is `hillab.providers`, in `extensions.KINDS`, so it loads through the shared
`Registry` (API check, load failures) and `hillab extensions` lists it with no change of its
own. The four built-ins are classes in `station/providers/builtin.py`, registered in
`pyproject.toml`. The modules that do the work (`qemu.py`, `native_sim.py`, `bsim.py`) are
unchanged and imported only when an attempt opens.

## 3. Plans

`Provider` is a string with the name pattern. `hillab check` reports one that isn't installed
as `unknown_provider`, listing the installed ones, at the variant's `provider` key. The
compiler raises `CompileError` with the same message, since it needs the provider's kind.

A variant takes `with:` (`Variant.with_`), checked by `extension_settings.check` against the
provider's `Settings`, reported as `provider_settings` at `tests.<i>.variants.<name>.with.<key>`.
The attempt spec carries it as `provider_settings`, beside `settings`, and the attempt checks it
again against the worker's provider (`bad_settings`, as for runners). The variants dumped into
`spec.test` leave `with` out, as the test's own `with` already was.

## 4. What moved off `AttemptSpec`, and what stayed

| Field | Now | Why |
| --- | --- | --- |
| `sim_length_s` | bsim's `sim_length` setting | A provider option |
| `qemu_command` | read from the first node's image (`NodeImage.qemu_command`) | It is build metadata, not a setting; the node already had it |
| `medium`, `seed`, `nodes` | stay | A topology's or an attempt's, used by more than one provider and by the sandbox |

Both old fields are still written, and still read as a fallback, because the spec crosses to
workers. A worker a version behind ignores `provider_settings` (the spec ignores unknown keys)
and reads `sim_length_s` and `qemu_command` as before. A new worker given a spec by an older
coordinator finds no `provider_settings`, so bsim falls back to `sim_length_s` and QEMU to
`qemu_command`. They can go at the next protocol bump.

Older plans: `sim_length` stays a variant key. `registry.given()` passes it as the setting of the
same name when the provider has one (bsim), and drops it otherwise, as before. Setting it in
both places is a `provider_settings` error.

## 5. Behaviour that changed

* An unknown provider was a schema error; now it is `unknown_provider`.
* QEMU that won't stop was `sim_cleanup_failed: QEMU did not stop`; now it is
  `still running after teardown: QEMU`, the simulators' wording.
* A worker without the attempt's provider records `broken` (`not_supported`), where the
  `if/elif` said the provider "can't run the test kit yet".
* `_sim_nodes` (worker slots per job) counts nodes for any non-hardware provider, not only
  native_sim and bsim. QEMU is single-node, so nothing changes today.

## 6. Not done

* A per-node provider in a topology (`TopologyNode.provider`) stays reserved and refused.
* Checks that pair a runner with a provider (`twister` on native_sim only; `ptest` and `oeqa`
  on qemu or lab) and the `lab` provider's own rules (leases, selectors, inventory expansion)
  still name `lab`, `qemu` and `native_sim`. They are about those runners and the lab, not
  about providers in general.
* The engine's "only native_sim and bsim run in a container runtime yet" message names them;
  the check itself asks `runs_in_runtime`.
