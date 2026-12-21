# Login pages and the static report: design audit · Dec 20 2026

Impeccable's audit of the HTML the coordinator serves besides the dashboard
([its own audit](2026-12-20-dashboard.md)): the login pages of the `auth` plug-in
(`service/auth/routes.py`) and the static report (`report/templates/`). The login pages are
fixed in the same change as this note; the report is not.

## 1. The login pages

`/`, `/auth/login` (the provider chooser, and its failures), `/auth/device` (entering a code,
approving a command line) and the device flow's results. Rendered on a local coordinator with a
fake identity provider and two providers, light and dark.

### Before: 6/20, Poor

| # | Dimension | Score | Key finding |
| --- | --- | --- | --- |
| 1 | Accessibility | 2 | No `lang`; the code input had no visible label of its own; Approve and Deny were browser-default buttons of equal weight |
| 2 | Performance | 2 | Fine (tiny pages); nothing to optimise, but nothing cached either |
| 3 | Theming | 0 | No tokens, no dark mode, one inline `<style>` with system fonts |
| 4 | Responsive | 2 | Readable column; `viewport` without `initial-scale` |
| 5 | Implementation integrity | 0 | Not Floor tape at all: no header, no wordmark, no design fonts; no CSP |

Findings:

- **[P1] Not the product's design.** Unstyled browser defaults, so the step between the
  dashboard's "Log in" and the provider looks like another site. That's a phishing tell, and
  people are trained to stop at it.
- **[P1] The code to compare wasn't the focus.** On the approval page the code sat inline at
  body weight; it's the one thing the person must check against their terminal.
- **[P2] No Content-Security-Policy** (only `X-Frame-Options`), and an inline `<style>`.
- **[P2] `hillab login` in the copy**: the docs and the dashboard say `hil login`.
- **[P2] Dead ends.** "Login failed" and "Login unavailable" offered no way back; the landing
  page didn't link to the dashboard.
- **[P3] Provider links showed only the config's name** ("corp"), not what kind of login it is.

### After: 17/20, Good

The pages use the dashboard's frame: the aisle-yellow header with the wordmark, the sign-in
panel, its buttons, inputs and type, light and dark from the system or the dashboard's choice.
Their files come from `/auth/static` (the dashboard's copy of `design/` plus a small
`auth.css`), so they look the same with the dashboard off. A CSP allows only the coordinator
itself; nothing is inline. The approval page shows the code in a large two-cell plate, Approve
as the primary button and Deny beside it. Failures offer "Try again"; the landing page offers
"Open the dashboard" when it's on; the copy says `hil login`. Providers show their kind
(OpenID Connect, GitHub).

Not checked: a phone-width render (the browser window wouldn't go below 606 px); the CSS is
the dashboard's, whose 640 px breakpoint applies.

## 2. The static report: not Floor tape yet (for its own change)

Decision 0023 left the report to adopt the design "later, as its own work". It still has its own
palette and look, and some of it breaks DESIGN.md's rules, not just its style:

- **[P1] `broken` is orange** (`--warning`, `base.html.j2:58`), the colour of `suspect`. The
  Your Code or the Lab Rule: `broken` is lab blue, always.
- **[P1] `quarantined` is solid red** in the timeline (`base.html.j2:81`), the colour of
  `failed`; it should be the red-and-white keep-out stripes.
- **[P2] Unicode glyphs** (✕, ⚠) instead of the status sprite (`design/icons/status.svg`).
- **[P2] Rounded cards** (`border-radius: 8px`), system fonts, uppercase tracked table heads,
  a blue link colour: none of them Floor tape.
- **[P2] The design fonts would have to be inlined** (the report works offline): about
  600 KB of WOFF2 per report, or a single shared file beside the pages. That's the one decision
  the change needs.
