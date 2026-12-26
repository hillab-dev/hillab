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
| `design/fonts/` | Archivo, Atkinson Hyperlegible Next and Mono (SIL OFL 1.1), self-hosted. No font CDNs. |

## Open work

Open work is tracked in [GitHub issues](https://github.com/hillab-dev/hillab/issues), and nowhere
else. The plans in `notes/plans/` are retired: read them for history, don't take tasks from them or
add to them.

## Documentation

- User documentation lives in `docs/` and is published at hillab.run/docs/. The landing page at
  the root of hillab.run is `website/` (plain HTML and CSS on the design tokens; it keeps the
  "used by" section as a comment until there are real users to cite). Design decisions, phase
  plans, the specification, audits and drill evidence live in `notes/`, which is not published.
  Pages in `docs/` don't link to `notes/` or mention decision numbers, phases or milestones.
- The README's intro section is included into `docs/index.md`, and `CONTRIBUTING.md` into
  `docs/developing.md`; edit those at the source.
- **What's supported lives in `support.yaml`**, and nowhere else: boards, drivers, host systems,
  tool versions, what's untested. `scripts/support_tables.py` makes the tables in
  `docs/platform-support.md` from it. Pages in `docs/`, the README and `website/` say how to use
  a feature and link there. Don't write test diaries ("Not yet verified", "tested on our bench"),
  times or sizes from one run, or "since 0.19" into them. Test runs go in `support.yaml`'s
  `evidence`. CONTRIBUTING.md has the full rule.
- Tagline (README, docs): "Continuous verification infrastructure for embedded systems." The
  landing page uses "Open-source hardware-in-the-loop testing for embedded systems."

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
