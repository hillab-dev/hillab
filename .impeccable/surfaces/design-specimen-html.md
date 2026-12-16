---
version: 1
slug: "design-specimen-html"
primary_target: "design/specimen.html"
related_targets: ["DESIGN.md"]
---

# Surface brief: Jigworks design language

Scope: the visual language itself (DESIGN.md, logo, specimen sheet), for a future live web UI, the
docs site, the static report and coordinator pages. No product UI is built in this task.
Mode: Operate (the web UI and report are working screens); the docs site applies the same world in Read register.
Audience and job: PRODUCT.md (firmware engineers and lab operators, equally).
Constraints: report stays self-contained and offline; light and dark follow the system; logo works as favicon / GitHub avatar and in a header.
Must not be confused with labgrid (RTD blue, teal stencil plug), Jumpstarter (near-black, yellow bolt),
LAVA (lime header), OpenHTF (near-black, teal check), Allure (violet, yellow = broken).
User steer: no hacker costume, no SaaS/startup look; colour must be vivid, not drab.

## Direction contract

THESIS: Jigworks is marked out like a lean factory floor: coloured tape says what each thing is and where it may go. Refuses the category default of a grey console with one blue accent and red-amber-green pills.

OWN-WORLD: Aisle yellow (#ffd400) owns navigation, focus and the header field; status is flat full-strength tape: red #e4002b failed (rework), blue #0062e0 broken (the lab), green #00a651 passed (finished), orange #ff7a00 suspect (held for inspection), red/white diagonal stripes quarantined, black/white stripes drained. Square corners, 2px ink outlines, 5-7px tape borders, no shadows. Archivo at expanded width for display, Atkinson Hyperlegible Next and Mono for text and identifiers. Logo: four corner-locator marks holding a solid square.

STORY: An engineer opens a run and knows within a second whether the red is theirs (red tape zone, with the evidence inside it) or the lab's (blue zone, retried on a sibling, not counted). An operator sees which boards sit behind stripes and why. A docs reader meets the same key and the same mark.

FIRST VIEWPORT: Specimen sheet: yellow header with mark, wordmark and standard tabs; below, the run excerpt from the chosen sketch (red Rework zone with evidence, blue Inspection zone, green Finished zone) beside the always-visible ranked Key; then tokens, type, logo, components, dark theme.

FORM: Floor tape (5S visual management), assigned candidate 4 of 7 on re-roll 1; seed:1ed976c83f40f647

FINISH: "unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance"
