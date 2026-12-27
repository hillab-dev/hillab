// How the docs' search asks Pagefind. The page (search.js) and CI's check of the results
// (scripts/docs_search.mjs) share it.

export const OPTIONS = {
  ranking: {
    pageLength: 0.4, // the reference pages are long, and often the right answer
    termFrequency: 0.6,
    metaWeights: { title: 5, description: 3, keywords: 3 },
  },
};

const ENOUGH = 3;
const SMALL = new Set("a an and at do for from how i in is my of on or the to with".split(" "));

// Pagefind finds pages that have every word, so the small ones only get in the way (except between
// quotes, where the words are a phrase). When few pages match, look again with each word left out in
// turn. Those pages come after the ones that have them all.
export async function find(pagefind, query) {
  const found = new Map();
  const add = async (words) => {
    const { results } = await pagefind.search(words.join(" "));
    for (const result of results) if (!found.has(result.id)) found.set(result.id, result);
  };
  const all = query.trim().split(/\s+/).filter(Boolean);
  if (!all.length) return [];
  if (query.includes('"')) {
    await add(all);
    return [...found.values()];
  }
  const telling = all.filter((word) => !SMALL.has(word.toLowerCase()));
  const words = telling.length ? telling : all;
  await add(words);
  for (let i = words.length - 1; i >= 0 && words.length > 1 && found.size < ENOUGH; i--) {
    await add(words.filter((_, at) => at !== i));
  }
  return [...found.values()];
}
