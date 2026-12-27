// The docs' diagrams: docs/diagrams/<name>.mmd (Mermaid text) to <name>.html (inline SVG), with
// Pele (https://pele.run).
//
//     npm ci --prefix scripts/diagrams
//     node scripts/diagrams/render.mjs            # render them all
//     node scripts/diagrams/render.mjs --check    # only say whether they're current (CI does this)
//
// The result is in git, so building the docs needs no Node, and a page needs no script to show a
// diagram. Each file holds the diagram twice, laid out for the reading column and for a phone;
// docs/stylesheets/hillab.css shows the one that fits, and gives both the colours and faces of
// DESIGN.md. Pele reflows a diagram for the phone. When that's still too wide,
// <name>-narrow.mmd is the phone's.
//
// In a label, inside "`backticks`":
//   **Coordinator**   a heading, in Archivo
//   *hil daemon*      a command, file or code, in mono
//   fa:fa-failed      a status glyph, from design/icons/status.svg
// A node's class (:::failed) gives it a status's tape. Always with the glyph and the word.
import { readFileSync, readdirSync, writeFileSync, existsSync } from 'node:fs';
import { dirname, join, relative } from 'node:path';
import { fileURLToPath } from 'node:url';
import { render } from 'pele';

const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = join(HERE, '..', '..');
const DIAGRAMS = join(ROOT, 'docs', 'diagrams');
const LAYOUTS = { wide: 688, narrow: 340 }; // px: the reading column, and a phone's
const WIDEST = { wide: 860, narrow: 424 }; // px: shrunk to fit from here, text is still 11 px
const HEADING = 1.12; // headings against the text around them; the same in hillab.css

const widths = JSON.parse(readFileSync(join(HERE, 'widths.json'), 'utf8'));
const measurer = {
  // style: 1 is bold, 2 italic
  width(text, size, style) {
    const face = style & 2 ? 'mono' : style & 1 ? 'display' : 'text';
    let em = 0;
    for (const c of text) {
      if (!(c in widths[face])) throw new Error(`widths.json has no ${JSON.stringify(c)}`);
      em += widths[face][c];
    }
    return em * size * (face === 'display' ? HEADING : 1);
  },
};

const sprite = readFileSync(join(ROOT, 'design', 'icons', 'status.svg'), 'utf8');
const glyphs = Object.fromEntries(
  [...sprite.matchAll(/<symbol id="g-([a-z]+)" viewBox="([^"]+)">(.*?)<\/symbol>/gs)].map(
    ([, name, box, body]) => [name, `<svg viewBox="${box}">${body}</svg>`],
  ),
);
const icons = (name) => {
  const glyph = glyphs[name.replace(/^fa:fa-/, '')];
  if (!glyph) throw new Error(`design/icons/status.svg has no glyph for ${name}`);
  return glyph;
};

const config = (layout) => ({
  flowchart: { curve: 'step', rankSpacing: 40, nodeSpacing: layout === 'narrow' ? 14 : 24 },
  sequence: { mirrorActors: false },
});

// Keep-out stripes (DESIGN.md) for a border: SVG has no repeating gradient, so a pattern.
function striped(svg, prefix) {
  for (const state of ['quarantined', 'drained']) {
    const node = new RegExp(`(<g class="pele-node [^"]*\\b${state}"[^>]*><rect [^>]*?)style="`, 'g');
    if (!node.test(svg)) continue;
    const id = `${prefix}${state}`;
    const pattern =
      `<defs><pattern id="${id}" class="d-stripes-${state}" width="12" height="12" ` +
      'patternUnits="userSpaceOnUse" patternTransform="rotate(45)">' +
      '<rect width="12" height="12"/><rect class="d-stripe" width="6" height="12"/></pattern></defs>';
    svg = svg
      .replace(node, `$1style="stroke:url(#${id});`)
      .replace('<g class="pele-clusters"', `${pattern}<g class="pele-clusters"`);
    if (!svg.includes(pattern)) svg = svg.replace('</desc>', `</desc>${pattern}`);
  }
  return svg;
}

// Lines turn at right angles: each of Pele's rounded bends becomes its corner.
const square = (svg) =>
  svg
    .replace(/Q([\d.-]+,[\d.-]+) ([\d.-]+,[\d.-]+)/g, 'L$1L$2')
    .replace(/H([\d.-]+)A6,6 0 0 1 ([\d.]+),[\d.]+V[\d.]+A6,6 0 0 1 [\d.]+,([\d.]+)/g, 'H$2V$3');

function drawLayout(name, layout) {
  const own = layout === 'narrow' && existsSync(join(DIAGRAMS, `${name}-narrow.mmd`));
  const file = join(DIAGRAMS, `${name}${own ? '-narrow' : ''}.mmd`);
  const source = readFileSync(file, 'utf8');
  for (const key of ['accTitle', 'accDescr']) {
    if (!new RegExp(`^\\s*${key}\\s*[:{]`, 'm').test(source)) throw new Error(`no ${key}`);
  }
  const prefix = `${name}-${layout}-`;
  const { svg, width } = render(source, {
    measurer,
    icons,
    fontSize: 15,
    fontFamily: 'Atkinson Hyperlegible Next',
    fontFamilyMono: 'Atkinson Hyperlegible Mono',
    idPrefix: prefix,
    maxWidth: LAYOUTS[layout],
    autoDirection: !own,
    config: config(layout),
  });
  if (width > WIDEST[layout]) {
    throw new Error(`${layout} is ${Math.round(width)} px wide, too small to read once it fits`);
  }
  const drawn = svg
    .replace('class="pele ', `data-diagram="${name}" data-pagefind-ignore class="pele d-${layout} `)
    .replace('role="graphics-document document"', 'role="img"')
    .replace(/ aria-roledescription="[^"]*"/, '');
  return striped(square(drawn), prefix) + '\n';
}

const check = process.argv.includes('--check');
let bad = 0;
const names = readdirSync(DIAGRAMS)
  .filter((file) => file.endsWith('.mmd'))
  .map((file) => file.replace(/(-narrow)?\.mmd$/, ''));
for (const name of [...new Set(names)].sort()) {
  const out = join(DIAGRAMS, `${name}.html`);
  try {
    const drawn = Object.keys(LAYOUTS).map((layout) => drawLayout(name, layout)).join('');
    if (existsSync(out) && readFileSync(out, 'utf8') === drawn) continue;
    if (check) throw new Error('its .html is out of date: run node scripts/diagrams/render.mjs');
    writeFileSync(out, drawn);
    console.log(relative(ROOT, out));
  } catch (error) {
    console.error(`docs/diagrams/${name}: ${error.message}`);
    bad = 1;
  }
}
process.exit(bad);
