---
version: 1
slug: "website-index-html"
primary_target: "website/index.html"
related_targets: ["website/site.css","website/404.html"]
---

# Surface brief: hillab.run landing page

Scope: the root of hillab.run (website/index.html, website/site.css, website/404.html). The MkDocs docs move to /docs/ unchanged.
Mode: Persuade.
Audience and job: teams evaluating HIL Lab (firmware engineers and lab operators). They should understand in one viewport what it does, believe the failed/broken split, and go to the Quickstart.
Proof on hand: the reference bench (nRF52840 DK, nRF5340 DK, ESP32-C3, FRDM-MCXA153, FRDM-IMX93), drills (power cuts, cable pulls, network cuts reported broken), 100-run soak across two labs, Apache-2.0, version 0.17.0. No users, testimonials or benchmarks: a "used by" section stays as an HTML comment until there are real adopters.
Constraints: DESIGN.md tokens and rules; self-hosted fonts, no CDN; light and dark follow the system; old docs URLs may 404 (user decision).
Primary action: Quickstart (/docs/quickstart/), with the uv install command copyable beside it.
Hero demonstration: an example attempt strip and run evidence, labelled as an example.

## Direction contract

THESIS: The landing page reads one test's history the way HIL Lab does: a full-width attempt strip whose one red segment is your code and whose blue segment is the lab, retried. Refuses the dev-tool default of a centred headline over a screenshot and a row of feature cards.

OWN-WORLD: Floor tape. Aisle-yellow header field; swept-concrete ground; flat full-strength tape with glyph and word; 7px zone borders with tape legend tabs; 2px ink outlines; square corners; Archivo at wdth 118 for display, Atkinson Hyperlegible Next and Mono for text and evidence. No shadows, no gradients but keep-out stripes.

STORY: The visitor sees a test's last two weeks as tape, learns that blue was the lab (retried, not counted) and red was their code (with the assert line), then reads how it works on real boards, sees the bench it was proven on and its honest limits, and goes to the Quickstart or copies the install.

FIRST VIEWPORT: Yellow header with wordmark and Docs, Quickstart, Changelog 0.17.0, GitHub. Left-aligned display headline (about 80px) and one paragraph with Quickstart and the copyable install command on one line. Below, a full-bleed attempt strip (72px) with a date axis, the failed segment selected in aisle yellow; under it, the blue Inspection zone (1/3) and the red Rework zone (2/3) carrying the evidence.

FORM: One test's history, full width; dealt candidate 5 of 7; seed:e68c4239b54186d8

FINISH: "unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance"
