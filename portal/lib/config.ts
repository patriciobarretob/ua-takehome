// Portal settings: where the data lives, which months exist, and the schema the portal understands.
// Read by lib/load.ts and the components.

/** Folder under public/ the JSON is fetched from: "data" (published by engine/run.py, deployed) by default;
 *  npm run dev:preview sets "preview" (engine/preview.py, fixture readings, gitignored, never deployed). */
export const DATA_ROOT = process.env.NEXT_PUBLIC_DATA_ROOT || "data";

/** The workbook tabs a month's closed books fill (lib/closedBooks.ts): its empty Entries tab and the P&L tab
 *  whose SUMIFS formulas read it. */
export type BooksTabs = { entries: string; pnl: string };

/** Months the portal knows, newest first: the first one that is published opens by default. `prior` is the
 *  month its P&L is compared with. `books`: the tabs its signed workbook fills; null for April, whose final
 *  entries are already in the workbook (Apr Entries is the answer key), so there is nothing to download.
 *  `closedIn`: the workbook tab holding the month's final entries when the firm already closed it there.
 *  Such a month is a reference, shown read-only: the engine closed it again from its inputs to prove it
 *  matches, so its review items are already settled in that tab and there is nothing to approve or sign.
 *  null: the accountant reviews and signs the month here. */
export const MONTHS: { key: string; label: string; short: string; prior: string | null; books: BooksTabs | null; closedIn: string | null }[] = [
  { key: "may", label: "May 2026", short: "May", prior: "apr", books: { entries: "May Entries", pnl: "May P&L" }, closedIn: null },
  { key: "apr", label: "April 2026", short: "April", prior: null, books: null, closedIn: "Apr Entries" },
];

/** The workbook the closed books are written into: a byte-for-byte copy of data/workbook.xlsx (npm run
 *  template), served with the site because Vercel builds from portal/ alone. data/workbook.xlsx itself is
 *  never edited; lib/closedBooks.test.ts checks the copy is identical. */
export const TEMPLATE_URL = "/template.xlsx";

/** run.json and close.json "schema" the portal is written for (engine/tracer.py SCHEMA_VERSION). A different
 *  number means the engine changed the files' shape: the portal shows an error instead of guessing. */
export const SCHEMA_VERSION = 1;

/** The six files of a published month (engine/run.py PUBLISHED_FILES). */
export const FILES = ["run.json", "close.json", "entries.json", "pnl.json", "review.json", "decisions.json"] as const;

/** The client and firm, for the page header. */
export const CLIENT = "Tidewell Coffee Roasters";
export const FIRM = "Alder & Finch";
