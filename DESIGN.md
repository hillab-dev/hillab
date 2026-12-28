---
version: alpha
name: HIL Lab
description: Floor tape for hardware test results. Coloured tape says what each thing is and where it may go.
colors:
  primary: "#ffd400"
  on-primary: "#141414"
  aisle-soft: "#fff3b0"
  ground: "#f4f4f1"
  surface: "#ffffff"
  surface-sunk: "#ecece8"
  rule: "#dcdcd8"
  ink: "#141414"
  ink-muted: "#55555a"
  tape-passed: "#00a651"
  tape-failed: "#e4002b"
  tape-broken: "#0062e0"
  tape-suspect: "#ff7a00"
  tape-neutral: "#8c8c88"
  tape-error: "#141414"
  on-tape-error: "#ffffff"
  on-tape-bright: "#141414"
  on-tape-deep: "#ffffff"
  text-passed: "#00703a"
  text-failed: "#c8001f"
  text-broken: "#0055c4"
  text-suspect: "#a84a00"
  text-neutral: "#6b6b66"
  code-name: "#6b2fb3"
  code-string: "#00656f"
  dark:
    aisle-soft: "#3a3410"
    ground: "#121211"
    surface: "#1c1c1a"
    surface-sunk: "#262624"
    rule: "#34342f"
    ink: "#f2f2ee"
    ink-muted: "#a3a39c"
    tape-error: "#f2f2ee"
    on-tape-error: "#141414"
    text-passed: "#3fd38a"
    text-failed: "#ff6b78"
    text-broken: "#6ea8ff"
    text-suspect: "#ff9d4d"
    text-neutral: "#a3a39c"
    code-name: "#c4a1ff"
    code-string: "#5fd0d6"
typography:
  display-xl:
    fontFamily: Archivo
    fontSize: 88px
    fontWeight: 800
    lineHeight: 0.98
    letterSpacing: -0.015em
    fontVariation: "'wdth' 118"
  headline-lg:
    fontFamily: Archivo
    fontSize: 38px
    fontWeight: 800
    lineHeight: 1.1
    letterSpacing: -0.01em
    fontVariation: "'wdth' 118"
  display-lg:
    fontFamily: Archivo
    fontSize: 44px
    fontWeight: 800
    lineHeight: 1.05
    letterSpacing: -0.01em
    fontVariation: "'wdth' 118"
  display:
    fontFamily: Archivo
    fontSize: 34px
    fontWeight: 800
    lineHeight: 1.1
    letterSpacing: -0.01em
    fontVariation: "'wdth' 118"
  headline:
    fontFamily: Archivo
    fontSize: 22px
    fontWeight: 800
    lineHeight: 1.2
    fontVariation: "'wdth' 118"
  title:
    fontFamily: Archivo
    fontSize: 18px
    fontWeight: 750
    lineHeight: 1.25
    fontVariation: "'wdth' 118"
  nav:
    fontFamily: Archivo
    fontSize: 14px
    fontWeight: 700
    lineHeight: 1
    fontVariation: "'wdth' 118"
  body:
    fontFamily: Atkinson Hyperlegible Next
    fontSize: 15px
    fontWeight: 400
    lineHeight: 1.45
  lead:
    fontFamily: Atkinson Hyperlegible Next
    fontSize: 19px
    fontWeight: 400
    lineHeight: 1.5
  body-docs:
    fontFamily: Atkinson Hyperlegible Next
    fontSize: 17px
    fontWeight: 400
    lineHeight: 1.6
  label:
    fontFamily: Atkinson Hyperlegible Next
    fontSize: 13px
    fontWeight: 600
    lineHeight: 1.3
  button:
    fontFamily: Atkinson Hyperlegible Next
    fontSize: 14px
    fontWeight: 700
    lineHeight: 1
  mono:
    fontFamily: Atkinson Hyperlegible Mono
    fontSize: 13px
    fontWeight: 400
    lineHeight: 1.45
rounded:
  none: 0px
  sm: 2px
spacing:
  xs: 4px
  sm: 8px
  md: 12px
  lg: 16px
  xl: 24px
  2xl: 32px
  3xl: 48px
motion:
  state-change:
    duration: 160ms
    delay: 0ms
    timingFunction: cubic-bezier(0.2, 0, 0, 1)
  surface-enter:
    duration: 200ms
    delay: 0ms
    timingFunction: cubic-bezier(0.2, 0, 0, 1)
  tape-lay:
    duration: 1200ms
    delay: 0ms
    timingFunction: linear
components:
  page:
    backgroundColor: "{colors.ground}"
    textColor: "{colors.ink}"
    typography: "{typography.body}"
  page-dark:
    backgroundColor: "{colors.dark.ground}"
    textColor: "{colors.dark.ink}"
    typography: "{typography.body}"
  page-title:
    textColor: "{colors.ink}"
    typography: "{typography.display}"
  docs-title:
    textColor: "{colors.ink}"
    typography: "{typography.display-lg}"
  section-heading:
    textColor: "{colors.ink}"
    typography: "{typography.headline}"
  secondary-text:
    backgroundColor: "{colors.ground}"
    textColor: "{colors.ink-muted}"
    typography: "{typography.body}"
  secondary-text-dark:
    backgroundColor: "{colors.dark.ground}"
    textColor: "{colors.dark.ink-muted}"
    typography: "{typography.body}"
  divider:
    backgroundColor: "{colors.rule}"
    height: 1px
  divider-dark:
    backgroundColor: "{colors.dark.rule}"
    height: 1px
  header:
    backgroundColor: "{colors.primary}"
    textColor: "{colors.on-primary}"
    height: 56px
    padding: 0 24px
  nav-tab:
    backgroundColor: "{colors.primary}"
    textColor: "{colors.on-primary}"
    typography: "{typography.nav}"
    padding: 5px 16px 0
  nav-tab-active:
    backgroundColor: "{colors.primary}"
    textColor: "{colors.on-primary}"
    typography: "{typography.nav}"
  user-menu-tile:
    backgroundColor: "{colors.primary}"
    textColor: "{colors.on-primary}"
    typography: "{typography.nav}"
    rounded: "{rounded.none}"
    size: 26px
  user-menu-panel:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    typography: "{typography.body}"
    rounded: "{rounded.none}"
    padding: 12px 16px
    width: 280px
  tour-card:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    typography: "{typography.body}"
    rounded: "{rounded.none}"
    padding: 12px 16px 16px
    width: 380px
  skip-link:
    backgroundColor: "{colors.ink}"
    textColor: "{colors.ground}"
    typography: "{typography.button}"
    rounded: "{rounded.none}"
    padding: 10px 16px
  page-tab:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink-muted}"
    typography: "{typography.button}"
    padding: 8px 16px 6px
  page-tab-active:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    typography: "{typography.button}"
  button-primary:
    backgroundColor: "{colors.ink}"
    textColor: "{colors.ground}"
    typography: "{typography.button}"
    rounded: "{rounded.none}"
    padding: 10px 16px
  button-primary-hover:
    backgroundColor: "{colors.primary}"
    textColor: "{colors.on-primary}"
  button-primary-dark:
    backgroundColor: "{colors.dark.ink}"
    textColor: "{colors.dark.ground}"
    typography: "{typography.button}"
    rounded: "{rounded.none}"
    padding: 10px 16px
  button-secondary:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    typography: "{typography.button}"
    rounded: "{rounded.none}"
    padding: 10px 16px
  button-secondary-dark:
    backgroundColor: "{colors.dark.surface}"
    textColor: "{colors.dark.ink}"
    typography: "{typography.button}"
    rounded: "{rounded.none}"
    padding: 10px 16px
  button-danger:
    backgroundColor: "{colors.tape-failed}"
    textColor: "{colors.on-tape-deep}"
    typography: "{typography.button}"
    rounded: "{rounded.none}"
    padding: 10px 16px
  button-danger-hover:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.text-failed}"
  button-disabled:
    backgroundColor: "{colors.ground}"
    textColor: "{colors.text-neutral}"
    typography: "{typography.button}"
    rounded: "{rounded.none}"
    padding: 10px 16px
  input:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    typography: "{typography.body}"
    rounded: "{rounded.sm}"
    height: 38px
    padding: 0 12px
  input-placeholder:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink-muted}"
    typography: "{typography.body}"
  input-label:
    textColor: "{colors.ink}"
    typography: "{typography.label}"
  input-error-message:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.text-failed}"
    typography: "{typography.label}"
  tag-passed:
    backgroundColor: "{colors.tape-passed}"
    textColor: "{colors.on-tape-bright}"
    typography: "{typography.label}"
    rounded: "{rounded.none}"
    padding: 3px 9px 3px 7px
  tag-failed:
    backgroundColor: "{colors.tape-failed}"
    textColor: "{colors.on-tape-deep}"
    typography: "{typography.label}"
    rounded: "{rounded.none}"
    padding: 3px 9px 3px 7px
  tag-broken:
    backgroundColor: "{colors.tape-broken}"
    textColor: "{colors.on-tape-deep}"
    typography: "{typography.label}"
    rounded: "{rounded.none}"
    padding: 3px 9px 3px 7px
  tag-suspect:
    backgroundColor: "{colors.tape-suspect}"
    textColor: "{colors.on-tape-bright}"
    typography: "{typography.label}"
    rounded: "{rounded.none}"
    padding: 3px 9px 3px 7px
  tag-error:
    backgroundColor: "{colors.tape-error}"
    textColor: "{colors.on-tape-error}"
    typography: "{typography.label}"
    rounded: "{rounded.none}"
    padding: 3px 9px 3px 7px
  tag-error-dark:
    backgroundColor: "{colors.dark.tape-error}"
    textColor: "{colors.dark.on-tape-error}"
    typography: "{typography.label}"
  tag-incomplete:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.text-broken}"
    typography: "{typography.label}"
    padding: 3px 9px 3px 7px
  tag-skipped:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.text-neutral}"
    typography: "{typography.label}"
    padding: 3px 9px 3px 7px
  tag-held:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    typography: "{typography.label}"
    padding: 3px 9px 3px 7px
  tag-flaky:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.text-failed}"
    typography: "{typography.label}"
    padding: 3px 9px 3px 7px
  tag-retried:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink-muted}"
    typography: "{typography.label}"
    padding: 3px 9px 3px 0
  tag-quarantined-label:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.text-failed}"
    typography: "{typography.label}"
    padding: 2px 7px 2px 5px
  tag-drained-label:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    typography: "{typography.label}"
    padding: 2px 7px 2px 5px
  status-text-passed:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.text-passed}"
  status-text-failed:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.text-failed}"
  status-text-broken:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.text-broken}"
  status-text-suspect:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.text-suspect}"
  status-text-neutral:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.text-neutral}"
  status-text-passed-dark:
    backgroundColor: "{colors.dark.surface}"
    textColor: "{colors.dark.text-passed}"
  status-text-failed-dark:
    backgroundColor: "{colors.dark.surface}"
    textColor: "{colors.dark.text-failed}"
  status-text-broken-dark:
    backgroundColor: "{colors.dark.surface}"
    textColor: "{colors.dark.text-broken}"
  status-text-suspect-dark:
    backgroundColor: "{colors.dark.surface}"
    textColor: "{colors.dark.text-suspect}"
  status-text-neutral-dark:
    backgroundColor: "{colors.dark.surface}"
    textColor: "{colors.dark.text-neutral}"
  tape-swatch-idle:
    backgroundColor: "{colors.tape-neutral}"
    textColor: "{colors.on-tape-bright}"
    typography: "{typography.label}"
    height: 64px
  zone:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    padding: 12px 16px 16px
  zone-legend-failed:
    backgroundColor: "{colors.tape-failed}"
    textColor: "{colors.on-tape-deep}"
    typography: "{typography.title}"
    padding: 4px 12px 7px 16px
  zone-legend-broken:
    backgroundColor: "{colors.tape-broken}"
    textColor: "{colors.on-tape-deep}"
    typography: "{typography.title}"
    padding: 4px 12px 7px 16px
  zone-legend-passed:
    backgroundColor: "{colors.tape-passed}"
    textColor: "{colors.on-tape-bright}"
    typography: "{typography.title}"
    padding: 4px 12px 7px 16px
  panel:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    padding: 12px 16px
  panel-dark:
    backgroundColor: "{colors.dark.surface}"
    textColor: "{colors.dark.ink}"
    padding: 12px 16px
  evidence:
    backgroundColor: "{colors.surface-sunk}"
    textColor: "{colors.ink}"
    typography: "{typography.mono}"
    padding: 8px 12px
  evidence-dark:
    backgroundColor: "{colors.dark.surface-sunk}"
    textColor: "{colors.dark.ink}"
    typography: "{typography.mono}"
    padding: 8px 12px
  evidence-mark:
    backgroundColor: "{colors.tape-failed}"
    textColor: "{colors.on-tape-deep}"
    typography: "{typography.mono}"
    padding: 0 4px
  diagnosis:
    backgroundColor: "{colors.tape-broken}"
    textColor: "{colors.on-tape-deep}"
    typography: "{typography.mono}"
    padding: 0 6px
  station-plate:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    typography: "{typography.mono}"
    padding: 3px 9px
  station-plate-suspect:
    backgroundColor: "{colors.tape-suspect}"
    textColor: "{colors.on-tape-bright}"
    typography: "{typography.mono}"
    padding: 3px 9px
  person-plate:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    typography: "{typography.mono}"
    padding: 3px 9px
  change-summary:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    typography: "{typography.body}"
    rounded: "{rounded.none}"
    padding: 12px 16px
  change-summary-dark:
    backgroundColor: "{colors.dark.surface}"
    textColor: "{colors.dark.ink}"
    typography: "{typography.body}"
    padding: 12px 16px
  change-panel:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    typography: "{typography.body}"
    rounded: "{rounded.none}"
    padding: 16px
  shown-once:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    typography: "{typography.body}"
    rounded: "{rounded.none}"
    padding: 12px 16px 16px
  shown-once-legend:
    backgroundColor: "{colors.ink}"
    textColor: "{colors.ground}"
    typography: "{typography.title}"
    padding: 4px 12px 7px 16px
  checkbox:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    rounded: "{rounded.sm}"
    size: 18px
  checkbox-checked:
    backgroundColor: "{colors.ink}"
    textColor: "{colors.ground}"
    rounded: "{rounded.sm}"
    size: 18px
  table-row-selected:
    backgroundColor: "{colors.aisle-soft}"
    textColor: "{colors.ink}"
  table-row-selected-dark:
    backgroundColor: "{colors.dark.aisle-soft}"
    textColor: "{colors.dark.ink}"
  docs-nav-current:
    backgroundColor: "{colors.primary}"
    textColor: "{colors.on-primary}"
    padding: 3px 8px
  code-block:
    backgroundColor: "{colors.surface-sunk}"
    textColor: "{colors.ink}"
    typography: "{typography.mono}"
    padding: 12px 16px
  code-name:
    backgroundColor: "{colors.surface-sunk}"
    textColor: "{colors.code-name}"
    typography: "{typography.mono}"
  code-name-dark:
    backgroundColor: "{colors.dark.surface-sunk}"
    textColor: "{colors.dark.code-name}"
    typography: "{typography.mono}"
  code-string:
    backgroundColor: "{colors.surface-sunk}"
    textColor: "{colors.code-string}"
    typography: "{typography.mono}"
  code-string-dark:
    backgroundColor: "{colors.dark.surface-sunk}"
    textColor: "{colors.dark.code-string}"
    typography: "{typography.mono}"
  admonition-note:
    backgroundColor: "{colors.ink}"
    textColor: "{colors.surface}"
    typography: "{typography.button}"
    padding: 3px 12px
  admonition-warning:
    backgroundColor: "{colors.tape-suspect}"
    textColor: "{colors.on-tape-bright}"
    typography: "{typography.button}"
    padding: 3px 12px
  admonition-danger:
    backgroundColor: "{colors.tape-failed}"
    textColor: "{colors.on-tape-deep}"
    typography: "{typography.button}"
    padding: 3px 12px
---

# Design System: HIL Lab

## Overview

**Creative North Star: "The Taped Floor"**

HIL Lab is marked out like a lean factory floor. Coloured tape says what each thing is and where it may go: red is your code, blue is the lab, green is done, and yellow is where you walk. The system refuses the category default of a grey console with one blue accent and red-amber-green pills; colour here is vivid, flat and full strength, and every colour has exactly one job.

The world is built from three materials: aisle-yellow paint for the places you move through (header, navigation, focus, selection), flat status tape laid in borders and fills, and ink outlines on swept-concrete ground. There are no shadows, no gradients other than keep-out stripes, and no rounded corners except a 2px softening on text inputs. Dark mode is the same floor after hours: the ground darkens, the header stays aisle yellow, and tape keeps its full strength.

It serves firmware engineers and lab operators equally, across the static report, the docs site, the coordinator's HTML pages and a future live web UI. The report must stay self-contained and offline, so every face is self-hosted and nothing is fetched from a CDN. Light and dark follow the system. The canonical CSS form of these tokens is `@design/tokens.css`; the living specimen is `@design/specimen.html`. Keep DESIGN.md and tokens.css in step.

**Key Characteristics:**
- Aisle yellow (#ffd400) owns the header field, navigation, focus and selection, and is never a status.
- Status is flat tape: one colour, one meaning, always with its glyph and its word.
- Evidence sits inside the tape: a status zone contains the log line, measurement or diagnosis that set it.
- Square corners, 2px ink outlines, 5 to 7px tape borders, no shadows.
- Archivo at expanded width (wdth 118) for display; Atkinson Hyperlegible Next and Mono for text and identifiers.

## Colors

A vivid, flat, safety-signage palette on neutral concrete: one walking colour, five tape colours, and ink. Code blocks alone add two reading colours.

### Primary
- **Aisle Yellow** (`primary`, #ffd400): the header field in both themes, the active tab underline's ground, the focus ring's outer band, text selection, link hover and the current docs page. Text on it is always `on-primary` (#141414, 12.9:1), in both themes.
- **Aisle Soft** (`aisle-soft`, #fff3b0; dark #3a3410): selected and hovered table rows.

### Tape (status)
Tape fills are identical in both themes.
- **Rework Red** (`tape-failed`, #e4002b): `failed`, a gate failed on a healthy board: your code. White label (`on-tape-deep`, 4.85:1). Also the `flaky` outline, the `quarantined` stripe, the danger button and the danger admonition.
- **Lab Blue** (`tape-broken`, #0062e0): `broken`, the lab failed (power, cable, flash, console). White label (5.49:1). Its outline forms mark `incomplete` (solid) and `unknown` (dashed); it fills diagnosis chips.
- **Finished Green** (`tape-passed`, #00a651): `passed`, every gate passed. Ink label (`on-tape-bright`, 5.77:1).
- **Inspection Orange** (`tape-suspect`, #ff7a00): the `suspect` station state, held for inspection. Ink label (7.05:1). Also the warning admonition.
- **Idle Grey** (`tape-neutral`, #8c8c88): `skipped`, `queued`, `restoring`/`resetting` and disabled controls, as outlines. Ink label when filled (5.46:1).
- **Error Ink** (`tape-error`, #141414; dark #f2f2ee): `error`, HIL Lab itself could not run the job. Label `on-tape-error` (white; dark #141414).

### Status as text
When a status is set as text on `surface` or `ground` rather than as a fill, use its text form, which is darker in light mode and lighter in dark mode to stay legible: `text-passed` #00703a / #3fd38a, `text-failed` #c8001f / #ff6b78, `text-broken` #0055c4 / #6ea8ff, `text-suspect` #a84a00 / #ff9d4d, `text-neutral` #6b6b66 / #a3a39c (light / dark).

### Neutral
- **Swept Concrete** (`ground`, #f4f4f1; dark #121211): the page.
- **Surface** (`surface`, #ffffff; dark #1c1c1a): zones, panels, tables.
- **Sunk** (`surface-sunk`, #ecece8; dark #262624): evidence blocks and code.
- **Rule** (`rule`, #dcdcd8; dark #34342f): 1px hairlines.
- **Ink** (`ink`, #141414; dark #f2f2ee): text and 2px outlines.
- **Muted Ink** (`ink-muted`, #55555a; dark #a3a39c): secondary text.

### Code
Two colours that mean nothing about a run, for reading code. They appear only inside code blocks, on `surface-sunk`.
- **Code Violet** (`code-name`, #6b2fb3; dark #c4a1ff): what the language or format names: keywords, decorators, and the keys of YAML, JSON, TOML and INI. Always bold. 6.6:1 (dark 7.1:1).
- **Code Teal** (`code-string`, #00656f; dark #5fd0d6): quoted strings and numbers. 5.7:1 (dark 8.3:1).

### Keep-out stripes
Two station states are drawn as stripes, not colours: -45 degrees, 6px bands. **Quarantined** is `tape-failed` and `surface` stripes (`repeating-linear-gradient(-45deg, var(--tape-failed) 0 6px, var(--surface) 6px 12px)`); **drained** is `ink` and `surface` stripes. A tag or hold card in stripes carries a 3px stripe frame around a `surface` label.

### Status key
Every status has a tape treatment, a glyph and a word. Order any key by urgency: failed, broken, suspect, quarantined, then the rest.

| Status | Means | Tape |
|---|---|---|
| `failed` | A gate failed on a healthy board: your code | Rework red fill |
| `broken` | The lab failed; retried on a sibling, never turns a run red by itself | Lab blue fill |
| `incomplete` | No gate failed, but some results are unknown | Lab blue outline |
| `unknown` | The result could not be determined | Lab blue dashed outline |
| `error` | HIL Lab could not run the job | Ink fill |
| `running` | Running now, on a board or a worker | Ink dashes, moving (tape-lay) |
| `queued` | Waiting for a station | Grey dashed outline |
| `skipped` | Not run | Grey outline |
| `passed` | Every gate passed | Finished green fill |
| `suspect` (station) | A lab fault was seen; a canary decides next | Inspection orange fill |
| `quarantined` (station) | Out after repeated lab faults until requalified | Red and white stripes |
| `drained` (station) | Taken out of scheduling by an operator | Black and white stripes |
| `held` (station) | Kept for a run's next job | Ink outline |
| `restoring`, `resetting` (station) | Writing back its known-good image, or resetting | Grey dashed outline |
| retried (marker) | Took more than one attempt | No tape, muted ink |
| `flaky` (marker) | Passed after failing on the same artifact: look at your code | Rework red outline |

### Named Rules
**The One Meaning Rule.** Each tape colour has one meaning on every surface and always arrives with its glyph and its word. Nothing decorative may use a tape colour. Colour never stands alone, so the key works in greyscale and for colour-blind readers.

**The Code Stays in Its Block Rule.** Code violet and code teal are for syntax in code blocks: never for a status, a link, a button, a chart, a log line or evidence. Tape colours and aisle yellow never colour syntax.

**The Walking Yellow Rule.** Aisle yellow marks where you move: header, navigation, focus, selection, hover. It is never a status, never a chart series, and never laid in diagonal stripes with black.

**The Your Code or the Lab Rule.** Red and blue never stand in for each other. Lab trouble is always blue (or orange or stripes at the station level) and never borrows red.

## Typography

**Display Font:** Archivo (variable, wght 100 to 900, wdth 62 to 125), always set at expanded width 118 (`font-stretch: 118%` / `'wdth' 118`), fallback "Arial Narrow", system-ui. Wide, heavy, signage-like.
**Text Font:** Atkinson Hyperlegible Next, fallback system-ui. Chosen for unambiguous letterforms at small sizes.
**Mono Font:** Atkinson Hyperlegible Mono, fallback ui-monospace, Menlo. For identifiers: station names, board targets, hashes, addresses, log lines, durations and counts.

All three are SIL OFL 1.1 and self-hosted as woff2 in `design/fonts/` (latin and latin-ext subsets). Numbers in tables use tabular figures.

### Hierarchy
- **Display XL** (Archivo 800, 88px, 0.98, -0.015em, wdth 118): the landing page's hero headline only, fluid from 44px (display-lg) on phones. See Landing register.
- **Headline Large** (Archivo 800, 38px, 1.1, -0.01em, wdth 118): landing page section headings, fluid from 28px.
- **Display Large** (Archivo 800, 44px, 1.05, -0.01em, wdth 118): docs h1 and specimen titles. Drops to 34px under 640px.
- **Display** (Archivo 800, 34px, 1.1, -0.01em, wdth 118): app page titles ("Run 1287").
- **Headline** (Archivo 800, 22px, 1.2, wdth 118): section headings, docs h2.
- **Title** (Archivo 750, 18px, 1.25, wdth 118): zone legends, panel headings, h3.
- **Nav** (Archivo 700, 14px, 1, wdth 118): header navigation tabs.
- **Body** (Atkinson Hyperlegible Next 400, 15px, 1.45): app and report text; paragraphs capped at 72ch.
- **Lead** (Atkinson Hyperlegible Next 400, 19px, 1.5): the landing page's opening paragraph; 17px under 640px.
- **Body, docs** (Atkinson Hyperlegible Next 400, 17px, 1.6): the docs reading register; measure 68ch.
- **Button** (Atkinson Hyperlegible Next 700, 14px, 1): buttons, page tabs, admonition titles.
- **Label** (Atkinson Hyperlegible Next 600, 13px, 1.3): tags, field labels, metadata.
- **Mono** (Atkinson Hyperlegible Mono 400, 13px, 1.45): identifiers and evidence; 14px/1.55 in docs code blocks.

**The Wide Display Rule.** Archivo is never set at its default width. Every Archivo role carries wdth 118; the wordmark is never retyped in Archivo at default width.

## Layout

A 4px base with a seven-step scale (4, 8, 12, 16, 24, 32, 48). Density is working-screen density: 12 to 16px inside panels and zones, 24px between columns, 48px between major sections.

The run view is a two-column grid: the result zones on the left and a 280px always-visible key and hold panel on the right, collapsing to one column under 1000px. The docs register is a 220px navigation column beside an article capped at 820px. Tables are full width inside a hairline frame, in line with the text. In the docs they never scroll sideways: they wrap, and stack on narrow screens (Tables, below).

Breakpoints: 1000px (two-column layouts collapse) and 640px (header wraps, docs nav hides, page padding drops to 16px, display-lg drops to 34px). The landing page (Landing register) scales its display type fluidly between the same breakpoints. The header is sticky at 56px (52px in compact app frames) above 640px.

## Elevation & Depth

Flat. There are no shadows anywhere. Hierarchy comes from tape and ink: 1px `rule` hairlines separate rows, 2px `ink` outlines frame interactive and containing elements, 5px tape underlines mark the active tab, and 7px tape borders mark a status zone. Tonal layering is three steps: `ground`, then `surface` for content, then `surface-sunk` for evidence and code.

The one `box-shadow` in the system is the focus ring, which is a drawn line, not depth: `0 0 0 2px var(--ground), 0 0 0 4px var(--ink), 0 0 0 7px var(--aisle)`, an ink line inside an aisle-yellow band. Apply it on `:focus-visible` with `outline: none`.

**The Painted Not Lifted Rule.** Nothing floats. If an element needs emphasis, give it tape or an ink outline, never a shadow.

## Shapes

Square. Every container, button, tag, tab, zone and plate has 0 radius (`rounded.none`). Only text inputs and selects take `rounded.sm` (2px). The wordmark and the H tile are never rounded.

Line weights are a fixed set: hairline 1px (`--hairline`, table rows, frames), outline 2px (`--outline`, buttons, inputs, panels, tags), tape 5px (`--tape`, active tab underline), wide tape 7px (`--tape-wide`, status zone borders). Dashed variants of the 2px outline mean "not yet" or "not determined" (queued, unknown, restoring, disabled).

**Status glyphs** live in one sprite, `@design/icons/status.svg` (symbols `g-passed`, `g-failed`, `g-broken`, `g-incomplete`, `g-unknown`, `g-skipped`, `g-queued`, `g-running`, `g-error`, `g-held`, `g-restoring`, `g-suspect`, `g-quarantined`, `g-drained`, `g-retried`, `g-flaky`). They are drawn on a 16px grid with a 2px square-capped, mitred stroke in `currentColor`, rendered at 16px (14px inside the attempt strip). New glyphs follow the same grid and stroke.

## Motion & Micro-interaction

Motion is small and functional. Interactive state changes (button and link background and colour) take 160ms with a decelerating curve (`state-change`). Entering surfaces take 200ms on the same curve (`surface-enter`). The one loop in the system is `running`: the tag's dashed ink border travels around its edge every 1200ms, linearly (`tape-lay`), like tape being laid.

Under `prefers-reduced-motion: reduce`, transitions are removed and the `running` dashes stand still; the dashed border and the glyph and word still say `running`. Animate colour, background and background-position only; never layout.

## Voice & Content Strategy

- **Tone of voice:** plain, direct, concrete, and honest about limits. Say what happened and what it means ("A lab failure is retried on a sibling board, so one bad cable never turns your run red."). No marketing language, no exclamation marks, no invented numbers or testimonials. Experimental features are labelled as never run on hardware.
- **Who is at fault:** frame every failure as **your code** (`failed`) or **the lab** (`broken`). Zone legends read "Rework · your code" and "Inspection · the lab".
- **Terminology:** use product terms exactly as written: statuses `passed`, `failed`, `broken`, `incomplete`, `unknown`, `skipped`, `queued`, `running`, `error`; station states `held`, `restoring`, `resetting`, `suspect`, `quarantined`, `drained`; and run, job, attempt, station, lab, coordinator, agent, plan, variant, target, project, canary, diagnosis. Status words are lowercase in tags and tables.
- **Capitalization:** sentence case for headings, buttons, tabs and labels.
- **Actions:** verb phrases naming the outcome: "Re-run", "Download logs", "Drain station", "Requalify", "Suspend", "Take away".
- **Errors:** say what is wrong and how to write it correctly ("Write it as 95 … 105, units in the unit field.").
- **Numbers and units:** durations as "18 min 42 s" or "1:02" in tables; a space between value and unit; identifiers in mono.

## Components

All components are standard web controls drawn in tape and ink. Live examples are in `@design/specimen.html`.

### Header and navigation
The aisle-yellow field (`header`, 56px) in both themes, with the ink wordmark at 20px tall on the left and nav tabs in Archivo 700 14px. A tab's active and hover state is a 5px `currentColor` (ink) underline; never a fill. The focus ring inside the field is `on-primary` in both themes. When the coordinator serves the report, its header has a way back to the live dashboard: "Dashboard" with a left arrow, between the wordmark and the report's tabs, set apart by a 2px ink rule because it leaves the report. On a phone it sits on the wordmark's row. The live dashboard's header wraps to two rows under 760px: the wordmark, Live and the user menu, then the tabs.

**User menu** (live dashboard): the header's last item. The button is a 26px square tile, a 2px ink outline on the yellow field with the person's initial in ink (never yellow on ink: an H would be the logo's forbidden form), then their login in label type and a chevron; under 920px the tile and chevron stand alone. A long login is cut with an ellipsis. An API token has a key in the tile, since it isn't a person. Hover, open and "you're on a page from this menu" take the tabs' 5px ink underline. The panel (`user-menu-panel`) hangs flush from the header's edge with a 2px ink outline and no shadow: the name and login, the places (Admin), the theme, then the way out, set apart by hairlines. A link to the documentation sits with the places. The page you're on is an aisle-yellow row, as in the docs navigation. Status and work tabs never go in it. Never fetch a provider's picture for the tile.

**Tour** (live dashboard, `tour-card`): a walk through the pages, one thing lit at a time. A flat scrim, `on-primary` at 65% in both themes, covers everything else; the lit part keeps its colours and stays in use. Around it is a 2px ink line inside a 5px aisle-yellow band, in the focus ring's order: it says where you are. The card is a panel beside what is lit, never over it where there's room, and a sheet along the bottom edge in windows under 640px wide or 480px tall. It has "Tour · 3 of 7" in label type and "End tour" on one line, a Title heading, a few short sentences, then Back and Next. Seven steps at most, with `failed` and `broken` second: people leave a tour part-way. It moves from step to step without animation. It's offered once in a browser, by a panel in the bottom left corner that covers no more than itself; it never starts by itself. After that it's in the user menu.

**Logged out**, the header keeps the wordmark and drops the tabs: they lead nowhere yet. The same goes for someone who has logged in and has no role.

**Skip link** (`skip-link`): the first thing Tab reaches, an ink field with ground text over the header's left end, seen only while it has focus. It moves focus to the page's content.

**Live** is a button, so the keyboard reaches its explanation: focus shows the tip, as pointing at it does.

In-page tabs (`page-tab`) are Atkinson 700 14px in muted ink over a 2px `rule` baseline; the active tab turns ink with a 5px ink underline. When they don't fit on one line they wrap: none is ever off-screen.

### Buttons
Square, 2px ink outline, Atkinson 700 14px, 10px by 16px padding.
- **Primary** (`button-primary`): ink fill, ground text. **Hover**: aisle yellow fill, ink text.
- **Secondary** (`button-secondary`): surface fill, ink text; hovers to aisle yellow like primary.
- **Danger** (`button-danger`): rework red fill and border, white text, reserved for actions that take boards out of service. **Hover**: surface fill, `text-failed` text, red border.
- **Disabled** (`button-disabled`): transparent, `text-neutral` text, 2px dashed `tape-neutral` border, not-allowed cursor.
- **Focus**: the focus ring.

### Inputs
`input`: surface fill, 2px ink outline, 2px radius, 38px tall, 12px side padding, body type. Labels sit above in `label` type with a 4px gap. Placeholder is `ink-muted`. **Focus**: the focus ring. **Error**: border turns `tape-failed`; a message in `text-failed` 13px follows, with the failed glyph. Selects use the same box with a 2px square-capped chevron.

**Checkboxes** (`checkbox`): an 18px box with the inputs' outline and radius; checked, it fills with ink and the mark is ground. Never green: a tick here is a choice, not `passed`. The label is the click target, 44px tall on a phone. When each choice needs explaining, its name is in bold and one line under it says what it does. Related choices share a fieldset whose legend asks the question in Title type ("What may it do?").

### Tags
Inline status chips in `label` type, padding 3px 9px 3px 7px, glyph then word, 2px border. Filled tags (`tag-passed`, `tag-failed`, `tag-broken`, `tag-suspect`, `tag-error`) use the tape fill and its label colour. Outline tags (`tag-incomplete`, `tag-skipped`, `tag-held`, `tag-flaky`) use a 2px tape border with the text-form colour, dashed for `unknown`, `queued` and `restoring`. `running` is a moving 2px ink dashed frame. Stripe tags (`quarantined`, `drained`) have no padding: the stripe shows as a 3px frame around a `surface` label (`tag-quarantined-label` in `text-failed`, `tag-drained-label` in ink). `retried` has no tape at all.

### Status zones (signature)
A run's results are grouped into zones: `surface` panels with a 7px tape border in the zone's status colour. The zone legend (`zone-legend-failed`, `-broken`, `-passed`) is a tape-filled title tab flush with the zone's top-left corner, in Title type, with a count in label type ("Rework · your code", then "1 failed"). Evidence for the status sits inside the zone.

### Evidence block
`evidence`: `surface-sunk`, mono 13px, 8px by 12px, pre-wrapped. The line that set the status is marked with a rework-red highlight (`evidence-mark`). A **diagnosis** chip (`diagnosis`, lab blue, mono 12.5px) names a lab fault such as `flash_failed` or `no_console`.

### Station plate
`station-plate`: a single 2px ink-outlined strip of mono cells divided by 2px ink rules, always in the same order: name, lab, physical place (linked to the bench), state. The state cell takes its tape fill (`station-plate-suspect`).

**Person plate** (`person-plate`): the same strip for someone who logs in: login, the provider's id, then their state in words. No cell takes a tape fill, because tape is for runs and stations. A long login or id wraps inside its cell; under 640px the cells stack.

### Key and hold panels
`panel`: surface, 2px ink outline, 12px by 16px. The key lists 26px by 14px tape swatches with word and count, ordered by urgency. Hold cards sit inside a 6px tape frame (stripes for quarantined, orange for suspect).

### Attempt strip
A 26px ink-outlined strip of a test's recent jobs, oldest first, 2px gaps. Segment width is the real duration, never a uniform cell; every segment that is not a pass carries its glyph. A mono 12px date axis sits below.

### Tables
Surface, 1px `rule` row lines, 2px ink header underline, header in Atkinson 700 13px. Numbers right-aligned in mono. Hover and selected rows use `aisle-soft`.

**Rows with controls** (`rows`): a table whose rows hold a select or a button, as on the Admin page. Under 760px each row stacks: its cells go one under the other, each with its column's name in label type, and rows are parted by a 2px ink rule. Controls then never sit off-screen to the right. A row of tokens is shorter: what it may do and where go without their column's name, and "Last used" and "Expires" sit side by side.

After an action takes a row away, focus goes to the same control in the next row (the previous one's if it was the last, the section's heading if it was the only one), and the page doesn't scroll. Choices made in other rows and not saved yet stay as they were.

**Docs tables**: nobody should have to scroll sideways to read a row. Column names wrap, and a word of code of 24 characters or more may break after its punctuation, but a flag such as `--only` never breaks. Under 760px each row stacks into a record, as rows with controls do: the first cell heads it in bold, and each value sits beside its column's name; under 480px a value longer than 32 characters goes below the name, at full width. Empty cells and lone dashes are left out, a two-column table needs no names, and records are parted by a 2px ink rule. A stacked table keeps its table roles for screen readers.

**Notes below** (`notes-below`): a comparison of five short columns and a last column of prose. The short cells share a row, and the prose runs under them across the table in muted ink, so it isn't squeezed into a sixth of the width.

**Long lists**: the first 50 rows, then a secondary button ("Show 50 more") beside the count in muted small type. Search and filters look at every row, shown or not. In a confirmation, "and 25 more" is a link that opens the rest in place.

### People and access
People's states are words, never tape: "Has access", "Waiting for access", "Suspended". Bold ink marks the ones that need a decision.
- **Waiting for access**: the people waiting come first, in an ink-taped zone (as a lab's on the Lab page) whose legend has the count. It's the only zone on the page, and it isn't there when nobody waits.
- **Change summary** (`change-summary`): what a change of role would do, shown in the row before it's made, in place of the control. A 2px ink-outlined box holds the question in bold, "They could then" and "They could no longer" as short lists, any higher role that a team or config keeps in force, and the buttons. The primary button names the change ("Make developer"), the secondary one keeps things as they are. When the change would do nothing, because a team gives a higher role, the two swap: keeping things as they are is the primary button, and links lead to the team at its provider and to its role here.
- **Decision panel** (`change-panel`): the change summary for a whole person, such as suspending them. Its button stays in the title row; the panel opens under the person plate, as wide as the page, so nothing is pushed aside. What happens and the reason are on one side, their tokens on the other; under 760px they stack. Focus goes to its heading, never past a choice that can't be undone.
- **One more step for admin**: making someone an admin also asks for the word `admin` in an input. The button stays disabled until it's typed.
- **Shown once** (`shown-once`): a new token or an invitation's link, which can't be shown again. An ink-taped zone above everything else on its page, with "Copy this token now" in its legend. It holds a sentence saying it's the only time it's shown, the value in a read-only mono input beside a primary Copy button, what it's for, and a secondary button that says it's been kept ("I've saved it"). It stays until that's pressed. If the browser refuses to copy, the value is selected and the zone says so.
- **Expiry** is said in words. Bold ink marks what needs a new one soon ("Expires in 3 days") or has stopped ("Expired"), never red or orange.
- Taking a role away and suspending someone use the primary button. Danger red is only for taking boards out of service.

### Docs register
Body-docs type in a 820px article. The current page in the side navigation is an aisle-yellow bar (`docs-nav-current`). Code blocks are `surface-sunk` mono 14px/1.55; inline code is `surface-sunk` at 0.88em. Admonitions are 2px ink-outlined boxes with a filled title strip: **note** ink (`admonition-note`), **warning** inspection orange (`admonition-warning`), **danger** rework red (`admonition-danger`). On the docs site (MkDocs Material) the register is `docs/stylesheets/hillab.css`, which only maps Material onto the tokens; `docs/hooks/design_assets.py` serves `design/tokens.css`, the fonts, the logo files and the status glyphs into the site at build time, so the docs keep no copy of them. Code highlighting has two colours of its own (Colors, Code), because tape colours mean status, even in code: keys and keywords are bold `code-name`; quoted strings and numbers are `code-string`; the names of functions and classes where they are defined, and the command a shell line runs, are bold ink; comments are muted italic; punctuation, prompts and printed output are muted. Everything else is ink, unquoted YAML values and shell arguments included, since they are what people copy.

**Diagrams**: square `surface` boxes with a 2px ink outline on the page's ground, joined by 2px ink lines that turn at right angles. A box's name is Archivo 800 at wdth 118, a command or file is mono in `ink-muted`, the rest is body text; labels on lines are `label` type in `ink-muted`, on the ground. The piece the diagram is about is `surface-sunk`. A machine or network around several boxes is a 2px `tape-neutral` outline with its name in the corner. Tape is only for a status, with its glyph and word: fills and stripes as in Tags. Don't use aisle yellow in a diagram. A diagram is centred in the column, and so is its caption, as a block whose lines stay left-aligned. Every diagram has a layout for the reading column and one for a phone (text at least 11px in a 358px column, no sideways scroll), and a description that says everything it shows. Pele draws them from Mermaid text, and `docs/stylesheets/hillab.css` maps its `--pele-*` variables onto the tokens.

**Docs search**: the header holds a button drawn as an `input`, with the magnifier and the word Search in ink-muted; on a phone it is the magnifier alone, 44px. It opens a dialog on the page's ground: a 2px ink outline, square, 720px at most, the full screen on a phone, over ink at 60%. Inside, an `input` with a Close button, a count in label type, then the results, split by hairlines: the page in `title`, a line of its text, and up to three matching sections under it behind a 2px rule. The result under the pointer or with focus takes `aisle-soft`; matched words get a 3px aisle-yellow underline, never a fill.

### Landing register
The root of hillab.run (`website/`) is the one Persuade surface: it shows the product's world at full scale and hands the visitor to the docs. It is the only place display type goes above display-lg: the hero headline is `display-xl` (fluid, 44px to 88px), section headings `headline-lg` (28px to 38px), the opening paragraph `lead`, and prose 17px/1.6 as in the docs. Content sits in a 1240px wrap with 32px gutters (16px under 640px); sections are 64px to 112px apart.
- **Actions**: a 46px row of the primary button (Quickstart) beside the install command in a `surface-sunk`, 2px ink-outlined field with a copy cell; under 640px both go full width. The copy result is announced in a status region.
- **Explainer video**: under the hero's actions, the full 1240px wrap wide in a 2px ink frame, with the browser's own controls. It never plays by itself and loads only its poster until it's played. A visually hidden text description follows it for screen readers.
- **Why it matters**: the section after the hero says, in plain prose, why hardware tests fail when the code is fine and what that costs. It comes before any status colour or status word.
- **How it decides**: the next section shows the evidence behind each verdict. Two equal status zones, `broken` then `failed`, hold one log line or diagnosis each; here the zone legend says what HIL Lab saw, and the tag inside gives the verdict. Under them a 2px ink-outlined panel takes the ambiguous case, a silent board: the two checks, then a row for each outcome ending in its status tag. The panel has no tape of its own, since it isn't a verdict.
- **Definition first**: the lead opens by saying what hardware-in-the-loop testing means here, linked to the glossary.
- **Length**: about 550 words of prose on the whole page. A block gets one or two sentences and a link; the detail belongs in the docs.
- **Platform tabs**: a row of 46px Archivo 700 tabs on a 2px ink rule. The selected tab is an aisle-yellow field with a 2px ink edge (selection, as in the navigation); hover is `aisle-soft`. Under 640px the tabs share the full width. Without the script the row is hidden and every platform is shown.
- **Code samples**: `surface-sunk` blocks in a 2px ink frame with a `surface` file bar in label type; short config lines sit in sunk snippets with a file label. Syntax is coloured as in the docs.
- **Closing field**: the page ends on an aisle-yellow field, the way into the docs. It is navigation, not a status, and is pinned light (`.theme-light`) so it reads the same after hours; hovers inside it invert to ink with yellow text.
- **Proof**: only what is true and checkable (the fault drills, real extension points). There are no testimonials or logos until real teams can be cited; the "used by" section waits as a comment in `website/index.html`.

### Logo
For now the logo is the wordmark alone, with no symbol: "HIL Lab" in Archivo ExtraBold (800) at wdth 118, Archivo's own kerning, converted to outlines so it needs no font. Where a square icon is needed (favicon, touch icon, avatar) the wordmark's own H stands in, ink on an aisle-yellow tile. Files are in `design/logo/`: `@design/logo/hillab-wordmark.svg` (ink, for light and yellow grounds), `@design/logo/hillab-wordmark-on-dark.svg` (paper #f2f2ee, for dark grounds), `@design/logo/favicon.svg` and `@design/logo/favicon-16.svg` (the H snapped to whole pixels), favicon.ico and PNGs, `@design/logo/hillab-avatar.svg` and its 512px PNG for the GitHub avatar (the H is half the tile's height, so it survives a round crop). Links shared elsewhere preview with `@design/logo/hillab-share.png` (1200 × 630): the ink wordmark and the landing page's headline on the yellow field, drawn from `design/share-card.html`. Keep clear space of half the wordmark's height on every side. The wordmark works down to 14px tall; below that use the H tile. In the header, use the ink wordmark on the yellow field in both themes.

## Do's and Don'ts

### Do:
- **Do** pair every status colour with its glyph and its word, every time.
- **Do** keep the header the aisle-yellow field (#ffd400) with the ink wordmark in both light and dark.
- **Do** put the evidence (log line, measurement, diagnosis) inside the status zone it explains.
- **Do** use the text form of a status (`text-failed` and so on) for status set as text, and the full-strength tape for fills; labels on green, orange, grey and yellow are #141414, on red and blue white.
- **Do** order keys by urgency: failed, broken, suspect, quarantined, then the rest.
- **Do** keep corners square (inputs alone at 2px) and lines on the 1/2/5/7px set.
- **Do** self-host every font and asset; the report must open offline from disk.
- **Do** set Archivo at wdth 118 in every display role.

### Don't:
- **Don't** use aisle yellow as a status, a chart series, or in diagonal stripes with black; never black-and-yellow hazard stripes anywhere.
- **Don't** use a tape colour for decoration, branding or emphasis; red, blue, green or orange on the logo reads as a status.
- **Don't** let lab trouble look like a code failure: `broken` is never red.
- **Don't** add shadows, gradients (other than keep-out stripes) or rounded cards.
- **Don't** add a lightning bolt, plug, ring or check-mark motif to the logo or any brand mark (labgrid, Jumpstarter, OpenHTF, Allure). The check stays only as the `passed` status glyph.
- **Don't** build the near-black page with a single yellow accent look (Jumpstarter, OpenHTF); yellow is a field, not an accent on black.
- **Don't** use a blue documentation sidebar in the Read the Docs style (labgrid), a lime header (LAVA), or violet call-to-action buttons (Allure).
- **Don't** set a bare yellow H on black; the H always sits on its yellow tile.
- **Don't** rotate, outline, shadow, track or recolour the wordmark, or set it in another face; never retype it as live text.
- **Don't** fetch fonts or assets from a CDN.
