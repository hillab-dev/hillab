# 0029 · The extension contract

Status: proposed (Dec 18 2026), for the maintainer's review. Phase 1 of the extensibility
plan, from the [extensibility audit](../audits/2026-12-18-extensibility.md)'s "Gaps in the
extension model itself". Builds on [decision 0020](0020-core-and-plugins.md) (plug-ins),
[decision 0021](0021-open-drivers.md) (drivers) and [decision 0025](0025-pytest-first.md),
section 6 (runners).

## 1. What the code looked like

At `6065fbe`:

* **No API version.** None of the three entry-point groups said which contract an extension
  was written for. A driver written against today's `slots.py` would break without a word
  when a Protocol changed.
* **Hooks were strings.** `plugins.py` found each hook with `getattr`. A misspelled hook
  (`audit_snk`) was never called, and nothing said so.
* **One publisher.** `publisher()` took the first active plug-in that answered, so a forge
  and a second publisher couldn't both publish a run.
* **Load failures were uneven.** The driver registry kept why a driver didn't load
  (`registry.failed()`, shown by `hillab lab drivers`). Plug-ins and runners only logged it.

## 2. What changed

**`hillab.extensions`** is the contract, a core module that imports nothing from HIL Lab at run time:

* `SUPPORTED`: per group, the API versions this HIL Lab loads, current first. All three are
  `(1,)`.
* `api_of(group, ext)` and `api_refusal(group, ext)`. An extension's `api` attribute is its
  version; none means the current one, so no built-in needed editing. Anything not in
  `SUPPORTED`, including `"1"` and `True`, is refused.
* One Protocol per plug-in hook (`AfterRunHook`, `PublisherHook`, ...), the `Publisher`
  Protocol for what `publisher` returns, and `HOOKS`, name to Protocol.
* `unknown_hooks(plugin)`: public methods that are neither a hook nor `name`, `configured`
  or `api`.

**At load**, each registry checks the API version after it has loaded and checked the
object, and a refusal is a load failure with its reason: `drivers.registry._failed` as
before, and new `plugins.failed()` and `runners.registry.failed()`. A driver named by a
`module:Class` path is checked too (`unknown_driver`). The plug-in loader logs a warning for
unknown public methods but loads the plug-in: a helper method is not an error. HIL Lab's own
plug-ins have none.

**`publisher()` fans out** through `FanOutPublisher`, with `NullPublisher`'s interface. A
run goes to each publisher whose `wants(run)` says yes; `quarantined` goes to all. An
exception from one (or from making one) is caught; its message, prefixed with the plug-in's
name, follows the publishers' own `errors`. With no publisher, core still returns
`NullPublisher`.

**`hillab extensions`** lists all three groups: name, source (distribution and version, or
the entry's value), API version, a driver's maturity, a plug-in's state against the home's
`config.yaml` (`active`, `off`, or unknown when the config doesn't load), unknown hook names,
plug-ins `HILLAB_PLUGINS` left out, and load failures. `--json` is
`hillab.cli.extensions/1`. `hillab lab drivers` is unchanged.

Runners' `Found.source` is now the distribution and version, as drivers' is, instead of the
entry's value.

## 3. What stays first-wins, and why

These hooks keep one answer, from the first plug-in in name order that gives one. Each says
why in its docstring:

| Hook | Why one answer |
| --- | --- |
| `audit_sink` | The audit log is one hash chain, and a `required` write must succeed or the action is refused; two sinks could disagree |
| `secrets_broker` | A job's secrets come from one place, or a name could have two values |
| `queue_rank` | The queue has one order; combining ranks needs a policy core doesn't have |
| `identify` | A request has one sender, and a refusal must be final |
| `worker_sandbox`, `worker_jobs` | A worker takes each job once, from one loop, into one sandbox |

`decide_pr`, `stored_credential` and `mirror_status` are first-wins too, and were left as
they are.

## 4. Choices for the maintainer

* **Protocols are opt-in.** A plug-in may subclass the hook Protocols it implements, and then
  pyright checks it. Nothing requires it, and the built-ins don't (their signatures are
  checked by a test that compares parameters to the Protocols).
* **A version is an int, and a group supports a set.** No ranges or semver: the core either
  loads an extension's version or doesn't.
* **Unknown methods warn, never refuse.** Refusing would break a plug-in over a helper's name.
* **Errors keep their text.** A publisher's own `errors` are passed through unprefixed, so
  the publish plug-in's messages read as they did; only an exception the fan-out caught is
  prefixed with the plug-in's name.
