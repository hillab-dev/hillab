# 0032 · Build systems and their environments as an entry-point group

Status: proposed (Dec 18 2026), for the maintainer's review. Item 2 of "Candidates for
refactoring" in the [extensibility audit](../audits/2026-12-18-extensibility.md), on the
registry of [decision 0034](0034-service-backends.md) and the `with:` of
[decision 0030](0030-extension-settings.md).

## 1. What the code looked like

`build/systems.py` had a `BuildSystem` Protocol (Phase 2b D24) but a fixed `_systems()` dict,
and `Build.system` was `Literal["zephyr", "esp-idf", "yocto"]`. Environments (decision 0010)
were a second closed list: `environments.KINDS`, and `kind == "zephyr"` / `"esp-idf"` branches
in the resolver, `instance()`, `kind_of()`, `build_vars()`, `summary()`, `hillab env list` and
`show`, and `sched/environments.check_image_sdks`. The worker's `--builds` had its own list.

## 2. The group

`hillab.build_systems`, in `extensions.KINDS` (attribute `name`; every Protocol method is
required). Zephyr, ESP-IDF and Yocto register in HIL Lab's `pyproject.toml`. An entry may be a
class (made once, without arguments) or an object. `systems.systems()`, `get()`, `names()` and
`system_for()` replace `SYSTEMS`; `system_for`'s error names the installed systems.
`BaseBuildSystem` gives every method but `command` a default, so a plug-in starts from three
lines. `hillab extensions` lists the group with the others.

`Build.system` is a string with the name pattern. `hillab check` reports one that isn't
installed (`unknown_build_system`, at `builds.<i>.system`) and `compile_plan` raises. A build
with its own `command` doesn't run its system, so neither checks it. `hillab worker --builds`
offers `command` and the installed systems.

## 3. Settings

`Build.with_` (alias `with`). `hillab check` validates it with `extension_settings.check`
against the system's optional `Settings` (`build_settings`, at `builds.<i>.with.<key>`); a
`with:` on a command build is a warning (`build_settings_unused`). The built-ins have no
`Settings`. `command()` gained a `settings=` keyword: the model instance, defaults filled in,
or None. The build runner checks `with:` again where it builds; a build it refuses is
`broken`, `bad_settings`, as a runner's attempt is (0030, section 4). Unlike a test, a build
needs no spec field: the builder loads the plan itself.

## 4. Environments in the contract

A system may have an `environment_kind` (Protocol `environments.EnvironmentKind`): `kind`,
`describes`, `found_by`, `runs_in_workspace`, and `wanted`, `ambient`, `claims`, `read`,
`problem`, `variables`, `summary`. Optional, by `getattr`: `make`, `remake`, `prepare`,
`toolchain` and `check_image`. `ZephyrKind` and `EspIdfKind` hold what the branches did, moved
as it was; the resolver loop is the same for every kind, with a `Resolving` context for the
hooks (maker, SDK dirs, image SDKs, a per-run cache). Yocto has no `environment_kind`.

`resolve()` takes `ambient=` (kind -> environment, complete when given) or else asks each
kind with `source` (the plan root, None when untrusted) and the run's `provenance`, so Zephyr
reuses the `west manifest --freeze` the provenance already ran. That replaces the
`zephyr_workspace`, `west_freeze` and `idf_root` arguments.

The `Maker` (`instances.py`) stays Zephyr- and ESP-IDF-shaped: HIL Lab builds only those, and
a plug-in kind without `make` must be adopted. `instances.built()` still looks in
`envs/zephyr` and `envs/esp-idf`.

## 5. What didn't change

Lock contents, `key_of` and the record are the same, so no cached environment or recorded key
moves; two tests pin a Zephyr and an ESP-IDF key and a record's JSON (written before the
change). `EnvironmentRecord.kind` is now `str` (its JSON is the same; the provenance schema
drops the enum). `adopted.json` keeps entries of a kind no installed system has, rather than
dropping them on the next write. `hillab env adopt`'s error for an unknown path lists each
kind's `describes`, now in registry order ("neither an ESP-IDF checkout nor a west
workspace").

## 6. Not done

* Yocto's own branches stay: `Plan.build_runtime` (the kas image), `build_timeout` (6h),
  `Build._targets_required` (kas, machine), `run_build`'s `_run_yocto` path and
  `plan/check._check_yocto`. They are the system's, but moving them needs hooks on the plan
  model (a default runtime, a default timeout, validation), and Yocto is the only user.
* Zephyr's branches in `build/runner.py` (`NSI_BUILD_C_OPTIONS`, `HILLAB_WEST`, BabbleSim in a
  container) and `cli/check.py`'s `zephyr_python_problem` stay where they are.
* `zephyr:` and `esp-idf:` remain plan keys of their own; a plug-in kind reads what it wants
  from `with:`.
