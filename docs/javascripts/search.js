// The docs' search: a dialog over Pagefind's index (pagefind.yml). DESIGN.md, Docs search, says how
// it looks. The index loads when the dialog first opens.

import { OPTIONS, find } from "./find.js";

const PAGEFIND = new URL("../pagefind/", import.meta.url);
const MARKED = "h"; // the address parameter with the words to mark on the page a result opens
const STEP = 8; // pages shown at first, and added by "Show more"

const opener = document.querySelector(".search-open");
const dialog = document.createElement("dialog");
dialog.className = "search";
dialog.setAttribute("aria-label", "Search the docs");
dialog.innerHTML = `
  <form class="search__form" role="search">
    <input type="search" class="search__input" aria-label="Search the docs" placeholder="Search"
      autocomplete="off" autocapitalize="off" autocorrect="off" spellcheck="false">
    <button type="button" class="search__button">Close</button>
  </form>
  <p class="search__count" role="status"></p>
  <div class="search__results"><ol></ol><button type="button" class="search__button" hidden>Show more</button></div>`;
document.body.append(dialog);

const input = dialog.querySelector("input");
const count = dialog.querySelector(".search__count");
const list = dialog.querySelector("ol");
const [close, more] = dialog.querySelectorAll("button");

let loading;
function load() {
  loading ??= import(new URL("pagefind.js", PAGEFIND)).then(async (pagefind) => {
    await pagefind.options({ ...OPTIONS, highlightParam: MARKED });
    await pagefind.init();
    return pagefind;
  });
  return loading;
}

function element(name, className, text) {
  const made = document.createElement(name);
  if (className) made.className = className;
  if (text) made.textContent = text;
  return made;
}

// Pagefind escapes the page's text in an excerpt: the only markup in it is <mark>.
function link(className, { url, title, excerpt }) {
  const made = element("a", className);
  made.href = url;
  const text = element("span", "search__excerpt");
  text.innerHTML = excerpt;
  made.append(element("span", "search__title", title), text);
  return made;
}

function item(page) {
  const made = element("li");
  made.append(link("search__page", { url: page.url, title: page.meta.title, excerpt: page.excerpt }));
  // the first heading is the page's title, which is already there
  const sections = page.sub_results.filter(
    (section) => section.url.includes("#") && section.title !== page.meta.title,
  );
  made.append(...sections.slice(0, 3).map((section) => link("search__section", section)));
  return made;
}

let results = [];
let latest = 0; // a slower, older search must not replace a newer one's results
async function show(search) {
  const shown = list.children.length;
  const pages = await Promise.all(results.slice(shown, shown + STEP).map((result) => result.data()));
  if (search !== latest) return;
  list.append(...pages.map(item));
  more.hidden = list.children.length >= results.length;
}

async function run() {
  const search = ++latest;
  const query = input.value.trim();
  const address = new URL(location);
  if (query) address.searchParams.set("q", query);
  else address.searchParams.delete("q");
  history.replaceState(history.state, "", address); // so a search can be linked to
  try {
    const found = query ? await find(await load(), query) : [];
    if (search !== latest) return;
    results = found;
    list.replaceChildren();
    more.hidden = true;
    count.textContent = !query ? "" : found.length === 1 ? "1 page" : `${found.length || "No"} pages`;
    await show(search);
  } catch (error) {
    if (search !== latest) return;
    console.error(error);
    list.replaceChildren();
    more.hidden = true;
    count.textContent = "Search didn't load. Reload the page to try again.";
  }
}

function open() {
  if (dialog.open) return;
  dialog.showModal();
  input.select();
  load().catch(() => {}); // run() says so when there is something to search for
}

let typing;
input.addEventListener("input", () => {
  clearTimeout(typing);
  typing = setTimeout(run, 120);
});
dialog.querySelector("form").addEventListener("submit", (event) => {
  event.preventDefault();
  list.querySelector("a")?.click();
});
more.addEventListener("click", async () => {
  const next = list.children.length;
  await show(latest);
  list.children[next]?.querySelector("a").focus();
});
opener.addEventListener("click", open);
close.addEventListener("click", () => dialog.close());
dialog.addEventListener("click", (event) => {
  if (event.target === dialog) dialog.close(); // outside its content
});
dialog.addEventListener("close", () => {
  const address = new URL(location);
  address.searchParams.delete("q");
  history.replaceState(history.state, "", address);
});
dialog.addEventListener("keydown", (event) => {
  if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
  const stops = [input, ...list.querySelectorAll("a")];
  const at = stops.indexOf(document.activeElement);
  if (at < 0) return;
  event.preventDefault();
  stops[Math.max(0, Math.min(stops.length - 1, at + (event.key === "ArrowDown" ? 1 : -1)))].focus();
});
document.addEventListener("keydown", (event) => {
  // the theme's switches are inputs too: radio buttons and checkboxes
  const typed = event.target.closest?.(
    "input:not([type=radio], [type=checkbox]), textarea, select, [contenteditable]",
  );
  const slash = event.key === "/" && !typed && !event.ctrlKey && !event.metaKey && !event.altKey;
  const k = event.key.toLowerCase() === "k" && (event.ctrlKey || event.metaKey) && !event.altKey;
  if (!slash && !k) return;
  event.preventDefault();
  open();
});

const parameters = new URLSearchParams(location.search);
if (parameters.has("q")) {
  input.value = parameters.get("q");
  open();
  run();
}
if (parameters.has(MARKED)) {
  import(new URL("pagefind-highlight.js", PAGEFIND)).then(
    ({ default: Highlight }) => new Highlight({ highlightParam: MARKED, markContext: "article", addStyles: false }),
    console.error,
  );
}
