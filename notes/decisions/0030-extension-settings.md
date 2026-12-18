# 0030 · Extension settings in plans (`with:`)

Status: proposed (Dec 18 2026), for the maintainer's review. Item 3 of "Candidates for
refactoring" in the [extensibility audit](../audits/2026-12-18-extensibility.md).

## 1. The problem

A plan is strict pydantic (`extra="forbid"`), so a runner from a plug-in (decision 0025,
section 6) had nowhere to take options of its own. It could only read `args`, `entry` and
`params`, which mean other things. Providers and build systems will have the same problem once
they open up.

## 2. The shape

A `with:` mapping beside the key that names the extension. Each block of a plan names at most
one extension, so `with:` always belongs to that one:

| Block | Names | Its `with:` is for |
| --- | --- | --- |
| a test | `runner:` | the runner (built now) |
| a variant | `provider:` | the simulation provider (later) |
| a build | `system:` | the build system (later) |

Rejected: `runner: { name: tap, with: {...} }`. It changes `runner` from a string to a
string-or-mapping for one feature, and every reader of `test.runner` with it. Also rejected:
reusing `params`. Those are the test's values, merged per variant and put on the record; a
runner's settings configure the runner and are not test inputs.

The field is `Test.with_` (alias `with`; `with` is a Python keyword). The JSON schema says only
that it is an object, since its keys belong to the runner.

## 3. Validation

The extension declares an optional `Settings` pydantic model, as a driver does for its
inventory settings (decision 0021, section 3). `hillab.plan.extension_settings.check(ext,
given)` returns the model or a list of `(path under with:, message)`:

* no `Settings` and a non-empty `with:`: an error ("takes no settings"). The built-in runners
  have none, so `with:` on them is an error;
* a key the model doesn't have: an error, unless the model sets `extra="allow"`. A driver's
  unknown setting is only a warning, since an inventory carries notes such as a port's `label`;
  a plan's `with:` has no such use, and a typo that silently falls back to a default is worse;
* otherwise pydantic's own errors.

`hillab check` (`_check_runner_settings`) reports each as `runner_settings`, located at
`tests.<i>.with.<key>`: `test 'x': runner 'tap': with.todo: ...`. An unknown runner is still
`unknown_runner`, and its `with:` isn't checked.

## 4. Getting to the runner

`AttemptSpec.settings` carries the checked settings with defaults filled in, dumped in JSON mode
by alias, where the run is planned. The `with` key is left out of `spec.test`, whose dump the
built-in runners validate as `Test` with field names (an aliased key would not load back). A
runner reads them with `spec.settings_as(self.Settings)`, which validates in JSON mode so a
strict model still takes a path or a date as a string.

The coordinator may not have a runner that only a worker has. Then it passes `with:` as
written, and `attempt.execute` checks it again with the worker's runner before it runs; an
attempt it refuses is `broken`, `bad_settings` (kind `test`). That check also catches a worker
with another version of the runner.

## 5. For providers and build systems

The helper takes any object with an optional `Settings`. Opening providers would add
`Variant.with_`, check it in `hillab check` against the provider's class (code
`provider_settings`, located at `tests.<i>.variants.<name>.with`), and carry it in the spec
beside `settings`. A build system would add `Build.with_`, checked against the system's class,
and pass `check(...).as_json()` to the build step. Neither needs a change to the helper.

## 6. Not done

* A variant can't override a runner's settings. `params` already varies per variant; if a
  runner setting needs to, a variant's `with:` would then be ambiguous with the provider's
  (section 2). Wait for a case.
* No CLI lists installed runners or their settings; `hillab check` names the installed ones when
  a runner is missing.
