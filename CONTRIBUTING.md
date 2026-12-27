# Contributing to HIL Lab

Thanks for your interest in HIL Lab. Bug reports, questions, documentation fixes, new drivers
and pull requests are all welcome.

<!-- --8<-- [start:body] -->

## Reporting a problem

Open an issue at [github.com/hillab-dev/hillab/issues](https://github.com/hillab-dev/hillab/issues).
The most useful reports include:

- the HIL Lab version (`hil --version`; `hil` is an alias for `hillab`), your OS, and the boards and
  tools involved;
- what you ran, what you expected, and what happened;
- for a wrong verdict, meaning a run marked `failed` that was really the lab, or `broken` when
  it was really the code, the run id and, if you can share it, the run's directory under
  `results/runs/<id>/`.

HIL Lab keeps results on your machine and sends nothing anywhere except what you configure,
such as your forge and chat room, so nothing reaches us unless you send it. Console logs and
attachments contain whatever your firmware printed. Check them for anything
confidential before you attach them. If a report can't be public, or you've found a security
problem, contact the maintainer directly instead of opening an issue.

We'd also like to hear how setup went: how long it took to get a first hardware run passing,
where you got stuck, and which boards, drivers or plan features you had to work around.

## Setting up a development environment

HIL Lab uses [uv](https://docs.astral.sh/uv/).

```sh
uv sync --group dev
uv run pytest -n auto         # unit and integration tests, on fake boards and a fake QEMU
uv run pytest -m e2e_qemu     # real west and QEMU (needs ZEPHYR_BASE and the Zephyr SDK)
uv run ruff check . && uv run pyright
```

`-n auto` runs the tests in parallel, one worker per CPU; leave it out to debug a single test.

A pull request that changes only documentation runs the linters and the tests that check the
docs. Other changes also run the full suite on Linux. The macOS suite runs nightly, when the
dependencies change, and on every release. To run it on a pull request sooner, add the `macos`
label and push again. These runs use an Apple silicon Mac, except a release's, which uses an Intel
Mac when GitHub has one free.

Changes to the code also run the Windows suite, which covers what runs on Windows: the agent,
the drivers and the CLI's client commands. It doesn't block a merge, but it must pass for a
release. A test that needs Linux or macOS (a pty, sysfs, a Unix socket, file modes, uhubctl)
takes `@pytest.mark.posix_only`, which skips it on Windows.

You don't need any hardware to work on HIL Lab. Its tests use fake drivers (`driver: fake` in
an inventory) that keep their state in files, so tests can inject faults such as an unplugged
board, a failed flash or a silent console.

## Making a change

- Keep pull requests focused on one change, and add tests for new behaviour.
- If you change a plan, inventory or record model, regenerate the JSON Schemas with
  `python -m hillab.plan.schema`. If you change the HTTP API, also regenerate its reference
  with `python -m hillab.api.reference > docs/api.md`. A test checks that both are fresh.
- If someone might need to change a timeout, retry count or limit for their lab, repo or board, make
  it a setting. `tests/unit/limits.yaml` lists the hard-coded ones, each with its setting or the
  reason it's fixed, and a test fails for one that isn't there.
- Add a line under "Unreleased" in [CHANGELOG.md](https://github.com/hillab-dev/hillab/blob/main/CHANGELOG.md) for anything a user would notice.
- New drivers, runners, providers, build systems and plug-ins can live in your own package;
  see [extending HIL Lab](https://hillab.run/docs/extending/).

### Adding a driver slot

A package can't add a slot, so a new kind of capability is a change to HIL Lab itself. Each slot
is one entry in the table in `hillab.station.drivers.slots`: its Protocol, the methods an agent
may run for it, the attribute a test reaches it by, and where the inventory names it. Adding a
slot means adding its Protocol and its entry there. A slot that a device names in the inventory
also needs its field on the inventory's device and its attribute on the node.

## Documentation

The site at [hillab.run/docs](https://hillab.run/docs/) is built with MkDocs from `docs/`. To preview it:

```sh
uv run --only-group docs mkdocs serve
```

Search works only in the whole site, below: its index is made from the built pages.

The landing page at the root of hillab.run is plain HTML and CSS in `website/`. To preview the
whole site as it's published:

```sh
uv run --only-group docs mkdocs build && uv run --only-group docs python -m pagefind
python website/build.py && python -m http.server -d site
```

The search is [Pagefind](https://pagefind.app/), set up in `pagefind.yml` and `docs/javascripts/`.
`node scripts/docs_search.mjs` checks that common searches find the right page. If one doesn't, add
it there, then use the reader's words on the page, or in a `keywords` line under its `description`.

Each page starts with a `description` in its front matter, which search results, link previews and
the index for AI assistants, [llms.txt](https://hillab.run/llms.txt), show. A new page goes in
`mkdocs.yml` twice: in `nav`, and in the same place in the `llmstxt` sections.

The docs name only commands and drivers that exist; `tests/unit/test_docs_claims.py` checks
this. The versions they pin, and those in `deploy/` and `examples/`, are the newest release's: in a
release's commit, run `python scripts/version_pins.py` after adding its section to the changelog.

### Diagrams

A diagram is [Mermaid](https://mermaid.js.org/) text in `docs/diagrams/<name>.mmd`, drawn as SVG by
[Pele](https://pele.run/) in the colours and fonts of DESIGN.md. After you change one:

```sh
npm ci --ignore-scripts --prefix scripts/diagrams
node scripts/diagrams/render.mjs
```

Commit the `.html` it writes too, so that building the docs doesn't need Node. The `docs` workflow
checks that it's current. A page includes that file in a `<figure class="diagram">`, as `docs/ci-submit.md` does,
with a `<figcaption>` if there's something to add.

Each diagram needs an `accTitle` and an `accDescr` that says everything the picture does. The top of
`scripts/diagrams/render.mjs` explains headings, code and status glyphs in labels. If it refuses a
diagram as too wide for a phone, draw a simpler one in `<name>-narrow.mmd`.

### What's supported and what's been tested

[`support.yaml`](https://github.com/hillab-dev/hillab/blob/main/support.yaml) is the only place
that says which boards, drivers, host systems and tool versions are tested, untested or not
supported. The tables on the [platform support](https://hillab.run/docs/platform-support/) page
are made from it. After you change it:

```sh
uv run python scripts/support_tables.py
```

When you've run HIL Lab on something new, change its status there and add the run to `evidence`,
with its date, machine and versions. Other pages say how to use a feature and link to the tables.
Leave out of them:

- what has or hasn't been tested, and on whose bench;
- times and sizes from one run. Say what the reader can plan with: "the first Yocto build takes
  hours", not "2 h 21 min";
- the release that added or fixed something, unless readers still meet the old behaviour when they
  upgrade.

Do tag an experimental driver, meaning one that has never run on real hardware, where a page
introduces it: `[Experimental](platform-support.md#drivers)`. The CLI and the records use the same
word. Defaults, timeouts and limits that HIL Lab sets are fine, and so are versions in example files.

`python scripts/docs_unverified.py` lists sentences on other pages that say something is untested.
The `docs` workflow puts the list in its summary, and comments on a pull request that adds or
removes any. It never fails the check. If it lists a sentence that isn't about testing, add that
to `IGNORED` in the script.

## Design

The web UI, the static report, the docs site and the logo follow the design language in
[DESIGN.md](https://github.com/hillab-dev/hillab/blob/main/DESIGN.md). Its tokens are in
`design/tokens.css`, and `design/specimen.html` renders all of them. Check changes with
`npx @google/design.md lint DESIGN.md`.

The repository also keeps design notes on the reasoning behind larger choices.

<!-- --8<-- [end:body] -->

They are in [`notes/`](notes), and the source code cites them as "decision 00NN".

## License

By contributing, you agree that your contributions are licensed under the
[Apache-2.0 license](LICENSE).
