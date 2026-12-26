# AI assistants (MCP)

`hil mcp` (`hil` is an alias for `hillab`) lets an AI assistant such as Claude Code or an IDE
assistant start runs, wait for them and read why a test failed. It serves the coordinator's API as
[MCP](https://modelcontextprotocol.io) tools over stdio. Each tool makes one API call. The server
keeps no state of its own apart from the station leases it takes.

It needs the `mcp` extra. With uv, the assistant can start it straight from `uvx`, with nothing
to install; with pip, install the extra first:

=== "uv"

    Nothing to install: the configurations below use `uvx --from "hillab[mcp]" hillab mcp`.

=== "pip"

    ```sh
    pipx install "hillab[mcp]"
    ```

## Connect an assistant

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
| `lab` | `repro_job`, `lease_station` and `end_lease` |

## Tools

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
| `lease_station` | Reserve a station for someone at the bench; held while the server runs |
| `end_lease` | Give a leased station back |
| `test_history` | A test's results across runs, per project, variant and target, with pass rate, retries, durations and measurements; filters `since`, `until`, `project`, `variant`, `target`, `lab`, `station`, `limit`. With `case`, one case of the test, by its path or the end of it (see [history and the timeline](history.md)) |
| `station_timeline` | The stations' use over a window: attempts, states (held, restoring, quarantined...) and busy and held time; filters `since`, `until`, `lab`, `station`, `project` |

The read tools are marked read-only.

Logs, messages and test names come from the firmware and the tests, and a pull request can change
both. `explain_job` labels that text as data rather than instructions, but a label can't stop an
assistant from being misled. Give an assistant that reads logs from code you don't trust a token
with only the `read` scope.

Outcomes mean the same as in the CLI. `failed` is the fault of the code or the test, and
`incomplete` is the lab's. Each diagnosis carries a `kind` (`code`, `test`, `station` or
`info`) that says which.

## Leases

The MCP server sends heartbeats for every lease it took through `lease_station`, and ends those
leases when it exits, so a lease the assistant forgets about ends with its session.
