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

## Documentation

- User documentation lives in `docs/` and is published at hillab.run/docs/. The landing page at
  the root of hillab.run is `website/` (plain HTML and CSS on the design tokens; it keeps the
  "used by" section as a comment until there are real users to cite). Design decisions, phase
  plans, the specification, audits and drill evidence live in `notes/`, which is not published.
  Pages in `docs/` don't link to `notes/` or mention decision numbers, phases or milestones.
- The README's intro section is included into `docs/index.md`, and `CONTRIBUTING.md` into
  `docs/developing.md`; edit those at the source.
- Tagline: "Continuous verification infrastructure for embedded systems."

## Design rules that are easy to break

- Each status colour means one thing everywhere: red `failed` (your code), blue `broken` (the
  lab), green `passed`, orange `suspect`, red/white stripes `quarantined`, black/white stripes
  `drained`. Don't use them for anything else, and always pair them with the glyph and the word.
- Aisle yellow (`#ffd400`) is for navigation, focus and selection. It is never a status.
- The static report must stay self-contained and work offline: inline the CSS and fonts it needs.
- Light and dark both follow the system (`prefers-color-scheme`).

## Changing the design

Edit DESIGN.md first, then `design/tokens.css` (and the specimen if it shows the change). Then run:

```sh
npx @google/design.md lint DESIGN.md                     # must report 0 errors
npx @google/design.md diff <old DESIGN.md> DESIGN.md     # review token changes
```
