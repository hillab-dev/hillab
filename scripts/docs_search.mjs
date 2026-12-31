// Check what the docs' search finds: each query below has a page that answers it, which must be
// among the first three results. Run it after the site is built and indexed:
//
//     uv run --only-group docs mkdocs build && uv run --only-group docs python -m pagefind
//     node scripts/docs_search.mjs            # or one query: node scripts/docs_search.mjs "udev rules"
//
// It asks the way the page does, through docs/javascripts/find.js. When a reader can't find
// something, add their words here, then fix it: say it on the page, in its `description`, or in
// its `keywords`.

import { readFile } from "node:fs/promises";
import { createServer } from "node:http";
import { join, normalize } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

import { OPTIONS, find } from "../docs/javascripts/find.js";

const SITE = fileURLToPath(new URL("../site/docs/", import.meta.url));
const TOP = 3;

// What a reader types: the pages that answer it.
const QUERIES = {
  "install": ["install"],
  "upgrade hillab": ["install", "operating"],
  "raspberry pi": ["bench-guide", "desk-bench"],
  "udev rules": ["bench-guide"],
  "write a driver": ["writing-drivers"],
  "custom runner": ["writing-runners"],
  "cmake": ["writing-build-systems"],
  "pytest fixtures": ["writing-tests"],
  "claude code": ["ai-tools"],
  "mcp": ["ai-tools"],
  "llms.txt": ["ai-tools"],
  "github actions": ["ci-submit", "bench-in-ci"],
  "junit": ["import-results"],
  "flaky": ["flaky-tests"],
  "mute a flaky test": ["flaky-tests"],
  "test history": ["history"],
  "measure current": ["instruments"],
  "babblesim": ["simulation"],
  "test on two boards at once": ["simulation", "writing-tests", "plan-format"],
  "esp32": ["esp-idf"],
  "kas yocto": ["linux-boards"],
  "supported boards": ["platform-support"],
  "docker": ["deploying"],
  "https reverse proxy": ["deploying"],
  "restore backup": ["storage"],
  "postgres": ["storage"],
  "okta login": ["identity"],
  "SSO": ["identity"],
  "fork pull request": ["security"],
  "secret token in test": ["secrets"],
  "drain a station": ["operating", "dashboard"],
  "share boards between teams": ["labs", "team-lab"],
  "worker": ["remote-agent"],
  "jumpstarter": ["concept-mapping"],
  // names from the CLI, files and records
  "--only": ["commands", "plan-format"],
  "api.listen": ["config-format", "operating", "api"],
  "config.yaml": ["config-format"],
  "record.json": ["record-format"],
  "troubleshooting": ["troubleshooting"],
  "console_silent": ["troubleshooting"],
  "why is my run broken": ["troubleshooting", "concepts"],
  "flash_failed": ["troubleshooting", "writing-tests", "writing-drivers", "concepts", "glossary", "desk-bench"],
  "hil import junit": ["import-results", "commands"],
  "hil login": ["identity", "commands"],
};

// Pagefind reads its index over HTTP only.
const server = createServer(async (request, response) => {
  const path = normalize(new URL(request.url, "http://localhost").pathname);
  try {
    response.end(await readFile(join(SITE, path)));
  } catch {
    response.writeHead(404).end();
  }
});
await new Promise((ready) => server.listen(0, "127.0.0.1", ready));
const origin = `http://127.0.0.1:${server.address().port}`;
const pagefind = await import(pathToFileURL(join(SITE, "pagefind/pagefind.js")));
await pagefind.options({ ...OPTIONS, basePath: `${origin}/pagefind/`, baseUrl: "/", noWorker: true });

async function pages(query, most) {
  const results = (await find(pagefind, query)).slice(0, most);
  const found = await Promise.all(results.map((result) => result.data()));
  return found.map(({ url }) => url.split("/")[1] || "index");
}

const asked = process.argv.slice(2).join(" ");
let failed = 0;
if (asked) {
  console.log((await pages(asked, 10)).join("\n") || "nothing");
} else {
  for (const [query, answers] of Object.entries(QUERIES)) {
    const found = await pages(query, TOP);
    if (found.some((page) => answers.includes(page))) continue;
    failed += 1;
    console.log(`"${query}" should find ${answers.join(" or ")}, not ${found.join(", ") || "nothing"}`);
  }
  // left out of the index by `search: exclude` in the page
  if ((await pages("changelog", 60)).includes("changelog")) {
    failed += 1;
    console.log("the changelog is in the index");
  }
  console.log(`${Object.keys(QUERIES).length} searches, ${failed} problems`);
}
process.exit(failed ? 1 : 0);
