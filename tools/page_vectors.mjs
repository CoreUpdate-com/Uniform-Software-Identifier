// Run the search page's own code (the static backend "S" of src/usi/web/page.html)
// on a folder written by "usi export", and print its answers as JSON.
//
//   node tools/page_vectors.mjs <page.html> <site folder> <vectors.json>
//
// Used by tests/unit/test_page_vectors.py: the page and the Python reference
// implementation must give the same answers to spec/vectors/page.json.
// Needs Node 18 or later (fetch, crypto.subtle, DecompressionStream).
import { readFile } from "node:fs/promises";
import path from "node:path";

const [pagePath, siteDir, vectorsPath] = process.argv.slice(2);
const page = await readFile(pagePath, "utf8");
const start = page.indexOf("const S = (() => {");
const end = page.indexOf("\n})();", start);
if (start < 0 || end < 0) throw new Error("the static backend S was not found in the page");
const code = page.slice(start, end + "\n})();".length);

// The page asks for "data/v1/..." relative to itself: serve it from the folder.
const localFetch = async (url, options) => {
  if (/^https?:/.test(url)) return { ok: false, status: 599, arrayBuffer: async () => new ArrayBuffer(0), json: async () => ({}), text: async () => "" };
  try {
    const bytes = await readFile(path.join(siteDir, url));
    return new Response(bytes, { status: 200 });
  } catch {
    return new Response(null, { status: 404 });
  }
};
const S = new Function("fetch", code + "\nreturn S;")(localFetch);
await S.start();

const vectors = JSON.parse(await readFile(vectorsPath, "utf8"));
const out = [];
for (const v of vectors.cases) {
  if (v.build) {
    const [base, version, namespace, release] = v.build;
    const r = S.build(base, version, namespace || "", release || "");
    out.push(r.error ? { error: true } : { usi: r.usi });
  } else {
    const items = await S.search(v.input);
    if (v.top) { out.push({ bases: items.slice(0, v.top).map(it => it.base) }); continue; }
    const first = items[0] || {};
    out.push(first.error ? { error: true } : { base: first.base ?? null, version: first.version ?? null, how: first.how ?? null });
  }
}
process.stdout.write(JSON.stringify(out));
