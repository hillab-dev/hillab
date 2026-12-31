---
description: The ways to use HIL Lab with an AI assistant such as Claude Code, from the command line and Markdown docs to an MCP server and the HTTP API.
---

# AI tools

You don't need AI to use HIL Lab. By default it calls no model, and
[fixed rules decide results](concepts.md#what-decides-a-result). If you use an AI assistant, it
works with HIL Lab from outside, in the ways below. Use whichever suits it.

| Way in | Good for |
| --- | --- |
| [The command line](#the-command-line) | An assistant that can run commands in your shell |
| [The docs as Markdown](#the-docs-as-markdown) | Teaching an assistant how HIL Lab works |
| [The MCP server](#mcp-server) | An assistant that calls tools: runs, records and leased boards |
| [The HTTP API](#http-api-and-schemas) | Your own agents and integrations |

## The command line

An assistant that can run commands can use `hil` (an alias for `hillab`) as you do. Commands
that report results take `--json` and print a [versioned envelope](commands.md):

```sh
hil check --json                 # is the plan valid, and what would run?
hil run --json                   # build, flash and test
hil status --json                # the queue and recent runs
hil explain <job-id> --json      # why one job didn't pass
```

The [exit codes](commands.md#exit-codes) of `hil run` and `hil submit` tell a failure in the code
from one in the lab without reading any output.

An assistant in your shell can do what you can, including `hil override` and `hil approve`. Its
client's own permission settings are what limit it. To limit it on the coordinator's side, run it
somewhere that reaches the coordinator only over TCP, with a
[scoped token](operating.md#the-api-tokens-and-tls).

## The docs as Markdown

[llms.txt](https://hillab.run/llms.txt) lists every page of these docs with a description, and
each page has a Markdown copy beside it, such as
[this one](https://hillab.run/docs/ai-tools/index.md). Point an assistant at the list, and it can
read the pages it needs.

## MCP server

`hil mcp` serves the coordinator's API as [MCP](https://modelcontextprotocol.io) tools over
stdio, so an assistant can start runs, wait for them, read why a test failed and try firmware on
a board. Each tool makes one API call. The server keeps no state of its own apart from the
station leases it takes.

The assistant is limited by the token you give it. None of the tools below changes a result or
approves fork code. A token with the `lab` scope can do both through the API itself, so
[give it only the scopes it needs](#connect-an-assistant).

It needs the `mcp` extra. With uv, the assistant can start it straight from `uvx`, with nothing
to install; with pip, install the extra first:

=== "uv"

    Nothing to install: the configurations below use `uvx --from "hillab[mcp]" hillab mcp`.

=== "pip"

    ```sh
    pipx install "hillab[mcp]"
    ```

### Connect an assistant

On the coordinator's own machine, the server talks to the daemon over its Unix socket, the same
way the CLI does:

=== "uv"

    ```json
    { "mcpServers": { "hillab": { "command": "uvx", "args": ["--from", "hillab[mcp]", "hillab", "mcp"] } } }
    ```

=== "pip"

    ```json
    { "mcpServers": { "hillab": { "command": "hillab", "args": ["mcp"] } } }
    ```

From another machine, point it at the daemon's TCP API, behind your
[TLS proxy](deploying.md#https-and-webhooks), and give it a token:

=== "uv"

    ```json
    {
      "mcpServers": {
        "hillab": {
          "command": "uvx",
          "args": ["--from", "hillab[mcp]", "hillab", "mcp", "--url", "https://ci.example.com"],
          "env": { "HILLAB_TOKEN": "..." }
        }
      }
    }
    ```

=== "pip"

    ```json
    {
      "mcpServers": {
        "hillab": {
          "command": "hillab",
          "args": ["mcp", "--url", "https://ci.example.com"],
          "env": { "HILLAB_TOKEN": "..." }
        }
      }
    }
    ```

Create the token with:

```sh
hil token create assistant --scope read --scope submit
```

Over TCP the daemon's usual rules apply. The assistant can only start runs of repos in the
coordinator's config, not of local plan directories. The token's
[scopes](operating.md#the-api-tokens-and-tls) decide which tools work:

| Scope | Tools |
| --- | --- |
| `read` | The read tools |
| `submit` | `start_run` |
| `lab` | `repro_job`, `lease_station`, `end_lease` and the [board tools](#drive-a-board). `flash_station` with a job needs `read` too |

### Tools

| Tool | What it does |
| --- | --- |
| `status` | Queue, running jobs, stations, leases, agents |
| `list_stations` | Stations with state, health and labels |
| `list_runs` | Recent runs, newest first |
| `get_run` | A run with its jobs and gates |
| `start_run` | Run a local plan directory, or a repo at a ref or commit; filters for tests, targets, kinds (`host`, `emulated`, `hardware`), variants; optionally wait |
| `wait_for_run` | Wait (up to 30 minutes) for a run to finish |
| `explain_job` | The evidence behind a job that didn't pass, in one answer: what failed, the diagnoses, the logs around the failure, the last pass and what changed since (see [explain a job](history.md#explain-a-job)) |
| `get_test_record` | A job's test record: phases, measurements and limits, cases, diagnoses |
| `list_attachments` | A job attempt's files (console logs, runner logs, series CSVs) |
| `read_attachment` | An attachment's text, the end by default (`max_bytes`) |
| `repro_job` | Rebuild a job's commit and rerun it on the same station |
| `lease_station` | Reserve a station, for someone at the bench or for the board tools; held while the server runs |
| `end_lease` | Give a leased station back |
| `flash_station` | Flash a leased station with a job's build (`job_id`), or an image file (`path`) |
| `reset_station` | Reset a leased station's device |
| `power_station` | Switch a leased station's device `on`, `off`, or off and on (`cycle`) |
| `read_console` | What a leased station's console printed since the last read; waits for a text (`until`) or a time (`seconds`) |
| `send_console` | Send text to a leased station's console |
| `test_history` | A test's results across runs, per project, variant and target, with pass rate, retries, durations and measurements; filters `since`, `until`, `project`, `variant`, `target`, `lab`, `station`, `limit`. With `case`, one case of the test, by its path or the end of it (see [history and the timeline](history.md)) |
| `station_timeline` | The stations' use over a window: attempts, states (held, restoring, quarantined...) and busy and held time; filters `since`, `until`, `lab`, `station`, `project` |

The read tools are marked read-only. `flash_station`, `reset_station`, `power_station` and
`send_console` are marked destructive, so an assistant's client can ask you before each one.

Logs, messages and test names come from the firmware and the tests, and a pull request can change
both. `explain_job` and `read_console` label that text as data rather than instructions, but a label can't stop an
assistant from being misled. Give an assistant that reads logs from code you don't trust a token
with only the `read` scope.

Outcomes mean the same as in the CLI. `failed` is the fault of the code or the test, and
`incomplete` is the lab's. Each diagnosis carries a `kind` (`code`, `test`, `station` or
`info`) that says which.

### Leases

The MCP server sends heartbeats for every lease it took through `lease_station`, and ends those
leases when it exits, so a lease the assistant forgets about ends with its session.

### Drive a board

With a lease, the assistant can try firmware on a real board. It leases a station, flashes it,
reads and writes the console, resets or power-cycles the board, and ends the lease. The tools only
work on a station that this MCP server leased itself, never on someone else's lease, and stop
working when the lease ends.

`flash_station` takes its firmware from one of two places:

- `job_id`: what a job built, or what a test job ran. The commit is known, and it works from any
  machine. The firmware of a pull request from a fork is refused until someone
  [approves the commit](security.md#approving-fork-code). It's also refused once the
  [artifact has been removed](storage.md#old-build-artifacts).
- `path`: an image file on the machine that `hil mcp` runs on.

The [flash guardrails](security.md#flash-guardrails) apply to both. A station with several devices
takes a `role`.

The console is followed from the first board tool used on the station, so what the board prints
while it's being flashed or reset is in the next `read_console`. If switching a board off also takes
its console's USB port away, what it prints before the port is back is lost: use `reset_station` to
see it boot.

A station that the coordinator serves itself, with no agent, can only be driven by an MCP server on
the coordinator's own host.

When the lease ends, the station's teardown and canary run as after any lease
([working from your laptop](remote-access.md)), so the next job starts from known firmware.

On an agent's station, the [audit log](audit-log.md#what-else-is-recorded) records each flash,
reset and power switch under the token's name.

A token with the `lab` scope can do more than drive boards: it can also drain stations, override
results and approve commits. Limit the assistant's token to a lab, and leave out the `lab` scope if
it only needs to read results.

## HTTP API and schemas

Your own agents and integrations can call the [HTTP API](api.md) with a token. It's described by
an [OpenAPI spec](https://github.com/hillab-dev/hillab/blob/main/schemas/openapi.json), and the
[same folder](https://github.com/hillab-dev/hillab/tree/main/schemas) holds JSON schemas for the
plan, the inventory, the config and the records. An assistant that writes a `hillab.yaml` can
check it against the schema, or with `hil check`.

## Logs are untrusted input

Logs, messages and test names come from the firmware and the tests, so however an assistant reads
them, a pull request can put text in them that's written to mislead it. See
[AI models and assistants](security.md#ai-models-and-assistants).
