// npm run books:baseline -- [--month may] [--root data|preview]
// The engine's books for a month as the closed-books workbook, before any review: unsigned, no changes. The
// same writer as the portal's Sign off (lib/closedBooks.ts), run in Node, so the file the accountant
// downloads and this one can only differ by the review.
// Reads: portal/public/{root}/{month}/*.json through lib/load.ts (the same checks as the portal) and
//        portal/public/template.xlsx.
// Writes: deliverables/Tidewell_Close_May2026_unsigned.xlsx (root data, the published run), or
//         deliverables/preview/PREVIEW_Tidewell_Close_May2026_unsigned.xlsx (root preview: fixture readings,
//         gitignored, never submitted). engine/tests/test_books.py checks every workbook in deliverables/.
// Needs Node 23.6+: it runs the TypeScript in lib/ with Node's built-in type stripping. The resolve hook
// below lets lib/'s extensionless imports ("./types", written for the bundler) find their .ts files.
// Exit codes: 0 written, 1 refused (the message says why), 2 bad arguments.

import { mkdir, readFile, writeFile } from "node:fs/promises";
import { registerHooks } from "node:module";
import { parseArgs } from "node:util";

/** Resolve "./changes" to "./changes.ts" when the plain specifier does not resolve: lib/ imports without
 *  extensions, as Next.js and vitest expect, but Node's ESM loader needs the file name. */
registerHooks({
  resolve(specifier, context, nextResolve) {
    try {
      return nextResolve(specifier, context);
    } catch (err) {
      if (!/^\.\.?\//.test(specifier) || /\.[cm]?[jt]s$/.test(specifier)) throw err;
      return nextResolve(`${specifier}.ts`, context);
    }
  },
});

const PORTAL = new URL("../", import.meta.url);
const DELIVERABLES = new URL("../deliverables/", PORTAL);

const { loadMonth } = await import("../lib/load.ts");
const { MONTHS } = await import("../lib/config.ts");
const { keyLines } = await import("../lib/changes.ts");
const { BooksError, booksFileName, buildClosedBooks } = await import("../lib/closedBooks.ts");
const { EMPTY_STATE } = await import("../lib/review.ts");
const { nextMonthName } = await import("../lib/format.ts");

/** lib/load.ts's fetcher, over portal/public/ on disk: a missing file is a 404, as on the site. */
async function fromDisk(url) {
  try {
    const text = await readFile(new URL(`public${url}`, PORTAL), "utf8");
    return { ok: true, status: 200, json: async () => JSON.parse(text) };
  } catch {
    return { ok: false, status: 404, json: async () => null };
  }
}

/** Parse the arguments, build the workbook, write it; returns the exit code. */
async function main() {
  let args;
  try {
    args = parseArgs({ options: { month: { type: "string", default: "may" }, root: { type: "string", default: "data" } } }).values;
  } catch (err) {
    console.error(`books: ${err.message}`);
    return 2;
  }
  const meta = MONTHS.find((m) => m.key === args.month);
  if (!meta || !["data", "preview"].includes(args.root)) {
    console.error(`books: --month must be one of ${MONTHS.map((m) => m.key).join(", ")} and --root data or preview`);
    return 2;
  }
  if (!meta.books) {
    console.error(`books: ${meta.label} has no tabs to fill: its final entries are already in the workbook.`);
    return 1;
  }
  const res = await loadMonth(meta.key, fromDisk, args.root);
  if (!res.ok) {
    console.error(`books: public/${args.root}/${meta.key}/: ${res.error}`);
    return 1;
  }
  const { data } = res;
  try {
    const bytes = await buildClosedBooks(await readFile(new URL("public/template.xlsx", PORTAL)), {
      data,
      label: meta.label,
      next: nextMonthName(data.close.period.end),
      tabs: meta.books,
      lines: keyLines(data.entries),
      state: EMPTY_STATE,
      root: args.root,
    });
    const dir = args.root === "data" ? DELIVERABLES : new URL("preview/", DELIVERABLES);
    await mkdir(dir, { recursive: true });
    const out = new URL(booksFileName(meta.label, false, args.root), dir);
    await writeFile(out, bytes);
    console.log(`books: wrote ${out.pathname} (${data.entries.length} lines, run ${data.run.run_id}, net income ${data.pnl.totals["Net Income"]})`);
    return 0;
  } catch (err) {
    if (err instanceof BooksError) {
      console.error(`books: refused: ${err.message}`);
      return 1;
    }
    throw err;
  }
}

process.exit(await main());
