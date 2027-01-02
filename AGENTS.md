# Notes for coding agents

## Product and design context

- **PRODUCT.md**: who HIL Lab is for, what it does, terminology and constraints. Read it before
  writing user-facing copy or designing anything.
- **DESIGN.md**: the visual design language ("Floor tape"), in the
  [google-labs-code/design.md](https://github.com/google-labs-code/design.md) format. Read it
  before any work on the web UI, the static report (`src/hillab/report/templates/`), the docs
  site (`mkdocs.yml`, `docs/`), the landing page (`website/`), coordinator HTML pages, the
  logo, or anything that picks a colour, font or icon. Its YAML front matter tokens are
  normative; the prose says how to use them.

Design assets live in `design/`:

| Path | What |
| --- | --- |
| `design/tokens.css` | The CSS form of DESIGN.md's tokens (light, dark, `data-theme` pinning). Keep it in step with DESIGN.md. |
| `design/specimen.html` | Every token, status, component and the logo, rendered. Open it to see the language. |
| `design/logo/` | Wordmark (light and dark), favicon, avatar. Use these files; never redraw or retype the logo. |
| `design/icons/status.svg` | Status glyph sprite (16 px grid, 2 px stroke). Use it instead of Unicode symbols or emoji. |
| `docs/diagrams/` | The docs' diagrams, as Mermaid text (`.mmd`) drawn with Pele by `scripts/diagrams/render.mjs`. Use them instead of ASCII drawings, and don't edit the `.html` files. CONTRIBUTING.md has the steps. |
| `design/fonts/` | Archivo, Atkinson Hyperlegible Next and Mono (SIL OFL 1.1), self-hosted. No font CDNs. |

## Open work

Open work is tracked in [GitHub issues](https://github.com/hillab-dev/hillab/issues), and nowhere
else. The plans in `notes/plans/` are retired: read them for history, don't take tasks from them or
add to them.

## Releasing

Ask before you tag or push a tag: a `v*` tag publishes to PyPI, which can't be overwritten.

1. On a branch `release/X.Y.Z`, rename CHANGELOG.md's "## Unreleased" to "## X.Y.Z (summary)".
2. Run `python scripts/version_pins.py`.
3. Commit as "Release X.Y.Z", open a pull request and merge it.
4. Tag the merge commit `vX.Y.Z` and push the tag. `.github/workflows/release.yml` does the rest.
5. Check that https://pypi.org/project/hillab/ shows the logo and that its links load, then
   publish the draft GitHub release.

## Documentation

- User documentation lives in `docs/` and is published at hillab.run/docs/. The landing page at
  the root of hillab.run is `website/` (plain HTML and CSS on the design tokens; it keeps the
  "used by" section as a comment until there are real users to cite). Design decisions, phase
  plans, the specification, audits and drill evidence live in `notes/`, which is not published.
  Pages in `docs/` don't link to `notes/` or mention decision numbers, phases or milestones.
- The README's intro section is included into `docs/index.md`, and `CONTRIBUTING.md` into
  `docs/developing.md`; edit those at the source.
- Tagline (README, docs): "Continuous verification infrastructure for embedded systems." The
  landing page uses "Open-source hardware-in-the-loop testing for embedded systems."

## Docs that stay true

`docs/`, the README and `website/` say what HIL Lab does and how to use it. They aren't a log of what
somebody ran. Before you add a sentence, ask whether it will still be true after the next release, on
another machine and on another run. If not, it goes elsewhere or it goes.

| Don't write | Do instead |
| --- | --- |
| Test diaries: "Not yet verified", "tested on our bench", "ran on a Lenovo laptop" | Set the status in `support.yaml`, add the run to its `evidence`, and link to `docs/platform-support.md` |
| Times, sizes or rates from one run: "2 h 21 min", "13 to 19 µA" | Say what the reader can plan with: "the first Yocto build takes hours" |
| The supported boards, probes, tools or systems, listed in prose | Say it in general and link to the table |
| Release history: "since 0.19", "older versions need" | Describe this release. Keep it only if readers meet the old behaviour when they upgrade |
| A third party's version as a fact: "SDK 1.0.1's QEMU doesn't start" | Name the symptom, or link to the tool versions table |
| "Yet", "today", "currently", "for now" about the product | State what it does or doesn't do. Plans go in GitHub issues |
| Our own bench's setup as an instruction | Say what any bench needs |
| The page about itself: "nothing here has a measured time" | Leave it out |

- **`support.yaml` is the only source for what's supported.** After you change it, run
  `uv run python scripts/support_tables.py`, which rewrites the tables in
  `docs/platform-support.md`. Never edit those tables by hand.
- **One status, one word.** Tested, Untested and Not supported, as that page defines them. A driver
  that has never run on real hardware is "experimental", the word the CLI prints and records store.
  Tag it where a page introduces it, `[Experimental](platform-support.md#drivers)`. If you remove a
  tag or change a word, fix the text that refers to it, on every page.
- **Keep real limits and cautions**: what can't work, what can damage a board, electrical values.
  Keep HIL Lab's own defaults, timeouts and limits, and versions in example files and sample output.
- **Never make a claim stronger by deleting its caveat.** Link to the status instead.
- `tests/unit/test_support_tables.py` checks the tables, the drivers' statuses and the tags against
  the code. `python scripts/docs_unverified.py --base origin/main` lists the "untested" and
  "experimental" statements that a branch adds or removes.

## Naming the CLI: `hil`, an alias for `hillab`

The package is `hillab`, and installing it puts two commands on `PATH` that run the same CLI:
`hillab` and its alias `hil` (`[project.scripts]` in `pyproject.toml`; CI checks both on Linux,
macOS and Windows). In `docs/`, the README, CONTRIBUTING.md and `website/`:

- Write `hil` for the command a person runs or copies: `hil run`, `hil lab check`, `hil --version`,
  and in prose ("run `hil submit`").
- On each page, at the first mention of the CLI, say once that it's an alias, for example
  "`hil init` (`hil` is an alias for `hillab`)" or "use `hil`, an alias for `hillab`". Once per
  page, not again further down. `tests/unit/test_docs_claims.py` fails a page that uses `hil`
  without this, says it twice, or says it after the first mention.
- Keep `hillab` where it names the package or something other than a typed command: `pip install
  hillab`, `uvx hillab ...` and `pipx run hillab ...` (they take a package name: `uvx hil` would
  fetch a different package), `uvx --from hillab hil ...`, the `hillab.*` modules and entry
  points, paths (`/opt/hillab/bin/hillab`, `~/.local/share/hillab`), the system user, systemd
  units, containers, the `hillab` runner and pytest fixture, and `hillab.yaml`.
- Keep what files really contain: a Containerfile, systemd unit or MCP config that runs `hillab`
  is quoted as it is. Quoted CLI output stays verbatim, `hillab` included.
- `docs/api.md` is generated: change the docstrings in `src/hillab/api/` and regenerate.

## Design rules that are easy to break

- Each status colour means one thing everywhere: red `failed` (your code), blue `broken` (the
  lab), green `passed`, orange `suspect`, red/white stripes `quarantined`, black/white stripes
  `drained`. Don't use them for anything else, and always pair them with the glyph and the word.
- Code violet and code teal colour syntax inside code blocks and nothing else; no other colour is
  used for syntax.
- Aisle yellow (`#ffd400`) is for navigation, focus and selection. It is never a status.
- The static report must stay self-contained and work offline: its pages share one stylesheet,
  `assets/report.css` in the report's folder, with the tokens and fonts embedded. Nothing is
  fetched from elsewhere.
- Light and dark both follow the system (`prefers-color-scheme`).

## Changing the design

Edit DESIGN.md first, then `design/tokens.css` (and the specimen if it shows the change). Then run:

```sh
npx @google/design.md lint DESIGN.md                     # must report 0 errors
npx @google/design.md diff <old DESIGN.md> DESIGN.md     # review token changes
```
