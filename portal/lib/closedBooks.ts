// The closed books: the firm's workbook with the month filled in, the one file the review produces. The only
// writer of it, used in the browser (Sign off, components/SignOff.tsx) and in Node (npm run books:baseline,
// scripts/books.mjs). It reads the template (a copy of data/workbook.xlsx, lib/config.ts TEMPLATE_URL) and
// writes three things into it, touching nothing else:
//   1. the month's Entries tab ("May Entries"): one row per journal line, from row 5, in its 12 columns, with
//      the accountant's changes applied. Account, Debit and Credit are numbers and Date a date, because the
//      P&L tab sums them with SUMIFS('May Entries'!H:H, 'May Entries'!F:F, 4000), which skips text.
//   2. the month's P&L tab: its formulas stay; each gets the portal's computed value as its cached result, so
//      a viewer that does not recalculate still shows numbers (ExcelJS writes a cached 0 as an empty value,
//      so zero rows show blank there). The workbook is also flagged to recalculate in full on open (Excel;
//      Google Sheets always recalculates on import), which fills every cell from the formulas.
//   3. a new "Sign-off" tab: who signed and when, which engine run made the books, every review item with its
//      resolution and note, every line the accountant changed, and what carries to next month.
// Refused, with a message and no file: entries that do not balance, a line on an account the chart does not
// have, a P&L row the computed P&L cannot fill, or a template whose Entries tab is not the empty 12-column
// layout. Tested by lib/closedBooks.test.ts and, on the files in deliverables/, engine/tests/test_books.py.

import type { Cell, Style, Workbook, Worksheet } from "exceljs";
import { unbalanced } from "./changes";
import { CLIENT, FIRM, type BooksTabs } from "./config";
import { buildPnl } from "./pnl";
import { itemKey, KINDS, signOffStatus, stillAskClient, type ReviewState } from "./review";
import type { MonthData, Pnl, ReviewedLine } from "./types";

/** The 12 columns of the Entries tab to fill, as May Entries row 4 names them, in order. */
export const ENTRY_COLUMNS = [
  "Entry", "Source Tab", "Source ID", "Date", "Description", "Account",
  "Account Name", "Debit", "Credit", "Decided By", "Reason", "Question",
] as const;

/** The template's Entries layout: title in row 1, the column headers in row 4, lines from row 5. */
const HEADER_ROW = 4;
const FIRST_ROW = 5;

/** Number formats as Apr Entries uses them: ISO dates, and amounts with thousands, negatives in parentheses
 *  and a dash for zero. */
const DATE_FORMAT = "yyyy-mm-dd";
const MONEY_FORMAT = "#,##0.00;(#,##0.00);-";

/** The tab this module adds, and the column holding each P&L tab's month amounts (A is the label). */
export const SIGNOFF_TAB = "Sign-off";
const PNL_AMOUNT_COLUMN = "B";

/** The file name prefix of every closed-books file. */
const FILE_PREFIX = "Tidewell_Close";

/** What the writer refuses to write, with a message for the accountant. */
export class BooksError extends Error {}

export type BooksInput = {
  /** The published month the review was done on. */
  data: MonthData;
  /** "May 2026", and the month that follows ("June"), for the Sign-off tab. */
  label: string;
  next: string;
  /** The tabs to fill (lib/config.ts MONTHS books). */
  tabs: BooksTabs;
  /** The lines with the accountant's changes applied (lib/changes.ts applyChanges). */
  lines: ReviewedLine[];
  /** The review: resolutions, changes and the signature (null for the engine's unsigned baseline). */
  state: ReviewState;
  /** The folder under public/ the month was read from: "data" (published) or "preview" (never submitted). */
  root: string;
};

/** The closed books as .xlsx bytes. template: the workbook's bytes. Throws BooksError when it must refuse. */
export async function buildClosedBooks(template: ArrayBuffer | Uint8Array, input: BooksInput): Promise<Uint8Array<ArrayBuffer>> {
  checkLines(input);
  const pnl = buildPnl(input.lines, input.data.close.chart);
  const Excel = await loadExcel();
  const wb = new Excel.Workbook();
  // ExcelJS's own Buffer type is a Node Buffer; in the browser an ArrayBuffer is what it reads.
  await wb.xlsx.load(template as unknown as ArrayBuffer);
  const entries = sheet(wb, input.tabs.entries);
  const styles = templateStyles(entries);
  fillEntries(entries, input.lines);
  fillPnlResults(sheet(wb, input.tabs.pnl), pnl);
  addSignOff(wb, input, pnl, styles, entries);
  wb.calcProperties.fullCalcOnLoad = true;
  return new Uint8Array(await wb.xlsx.writeBuffer());
}

/** "Tidewell_Close_May2026_signed.xlsx"; "PREVIEW_" in front when the month came from public/preview/. */
export function booksFileName(label: string, signed: boolean, root: string): string {
  const name = `${FILE_PREFIX}_${label.replace(/\s+/g, "")}_${signed ? "signed" : "unsigned"}.xlsx`;
  return root === "data" ? name : `PREVIEW_${name}`;
}

/** ExcelJS, loaded only when a workbook is written (it is large, and most visits never download). Node's
 *  import of the CommonJS package puts it under `default`; bundlers give the module itself. */
async function loadExcel(): Promise<typeof import("exceljs")> {
  const mod: typeof import("exceljs") & { default?: typeof import("exceljs") } = await import("exceljs");
  return mod.default ?? mod;
}

/** The same invariants the engine's gate checks, again on the reviewed lines: every entry balances, every
 *  line is on an account in the chart (a SUMIFS on an unknown account would drop it from the P&L silently),
 *  and every line is exactly one of a debit or a credit. */
function checkLines({ lines, data }: BooksInput): void {
  if (!lines.length) throw new BooksError("Not exported: the month has no entry lines.");
  const bad = unbalanced(lines);
  if (bad.length) throw new BooksError(`Not exported: ${bad.join(", ")} do not balance.`);
  const chart = new Set(data.close.chart.map((a) => a.account));
  const off = lines.filter((l) => !chart.has(l.account)).map((l) => `${l.entry} (${l.account})`);
  if (off.length) throw new BooksError(`Not exported: lines on accounts not in the Chart of Accounts: ${off.join(", ")}.`);
  const sided = lines.filter((l) => (l.debit != null) === (l.credit != null)).map((l) => l.key);
  if (sided.length) throw new BooksError(`Not exported: lines that are not exactly a debit or a credit: ${sided.join(", ")}.`);
}

/** A tab of the template, or a BooksError naming it. */
function sheet(wb: Workbook, name: string): Worksheet {
  const ws = wb.getWorksheet(name);
  if (!ws) throw new BooksError(`The workbook template has no "${name}" tab.`);
  return ws;
}

/** Styles taken from the template, for the Sign-off tab: title, subtitle, column header and body text. */
type Styles = { title: Partial<Style>; subtitle: Partial<Style>; header: Partial<Style>; body: Partial<Style> };

/** The Entries tab's own styles (A1, A2, A4, C5), copied before anything is written, so the Sign-off tab looks
 *  like the rest of the workbook. Deep copies: the cells they come from are restyled afterwards. */
function templateStyles(entries: Worksheet): Styles {
  const copy = (c: Cell): Partial<Style> => JSON.parse(JSON.stringify(c.style ?? {}));
  return { title: copy(entries.getCell("A1")), subtitle: copy(entries.getCell("A2")), header: copy(entries.getCell("A4")), body: copy(entries.getCell("C5")) };
}

/** A cell's new style: its own plus the given fields, as a new object. ExcelJS can share one style object
 *  between cells loaded with the same style, so styles are never edited in place. */
function restyle(cell: Cell, extra: Partial<Style>): void {
  cell.style = { ...cell.style, ...extra };
}

/** "2026-05-21" -> that date at UTC midnight, which ExcelJS writes as the date's serial number. */
function isoDate(iso: string): Date {
  const [y, m, d] = iso.split("-").map(Number);
  return new Date(Date.UTC(y, m - 1, d));
}

/** Write the lines into the Entries tab from row 5, after checking the tab is the empty 12-column layout. */
function fillEntries(ws: Worksheet, lines: ReviewedLine[]): void {
  const header = ENTRY_COLUMNS.map((_, i) => ws.getRow(HEADER_ROW).getCell(i + 1).value);
  if (header.join("|") !== ENTRY_COLUMNS.join("|")) {
    throw new BooksError(`"${ws.name}" row ${HEADER_ROW} is not the Entries header (${ENTRY_COLUMNS.join(", ")}): found ${header.join(", ")}.`);
  }
  for (let r = FIRST_ROW; r <= ws.rowCount; r++) {
    const row = ws.getRow(r);
    if (ENTRY_COLUMNS.some((_, i) => row.getCell(i + 1).value != null)) {
      throw new BooksError(`"${ws.name}" already has entries (row ${r}): the template must be the unfilled workbook.`);
    }
  }
  lines.forEach((ln, i) => {
    const row = ws.getRow(FIRST_ROW + i);
    const values = [
      ln.entry, ln.source_tab, ln.source_id, isoDate(ln.date), ln.description, ln.account,
      ln.account_name, ln.debit, ln.credit, ln.decided_by, ln.reason, ln.question || null,
    ];
    values.forEach((v, c) => { row.getCell(c + 1).value = v; });
    // Apr Entries' look: ids, date and account left-aligned; the date and the amounts formatted.
    for (const c of [1, 2, 3, 4, 5, 6]) restyle(row.getCell(c), { alignment: { horizontal: "left" } });
    restyle(row.getCell(4), { numFmt: DATE_FORMAT });
    restyle(row.getCell(8), { numFmt: MONEY_FORMAT });
    restyle(row.getCell(9), { numFmt: MONEY_FORMAT });
  });
}

/** Give each formula of the P&L tab its computed value, matched by the row's label ("4000 Online Sales",
 *  "Net Income"), and check both ways: every formula row has a P&L line, and every P&L line with an amount
 *  has a row, so the workbook's P&L can never quietly leave an account out. */
function fillPnlResults(ws: Worksheet, pnl: Pnl): void {
  const byLabel = new Map(pnl.rows.filter((r) => r.amount != null).map((r) => [r.label, r.amount!]));
  const seen = new Set<string>();
  ws.eachRow((row, r) => {
    const cell = row.getCell(PNL_AMOUNT_COLUMN);
    const v = cell.value;
    if (v == null || typeof v !== "object" || !("formula" in v)) return;
    const label = String(row.getCell("A").value ?? "");
    const amount = byLabel.get(label);
    if (amount == null) throw new BooksError(`"${ws.name}" row ${r} ("${label}") has a formula but no line in the computed P&L.`);
    cell.value = { ...v, result: amount };
    seen.add(label);
  });
  const missing = [...byLabel.keys()].filter((l) => !seen.has(l));
  if (missing.length) throw new BooksError(`"${ws.name}" has no row for ${missing.join(", ")}.`);
}

/** "2026-06-02T10:04:31.000Z" -> "2026-06-02 10:04 UTC": the same text wherever the file is opened. */
function utc(ts: string): string {
  return `${ts.slice(0, 10)} ${ts.slice(11, 16)} UTC`;
}

/** What each resolution reads as in the Sign-off tab (lib/review.ts Action). */
const RESOLUTION_TEXT: Record<string, string> = {
  approve: "Approved as booked",
  change: "Changed the account",
  wait: "Waiting on the client: stays in Ask Client",
};

/** Add the Sign-off tab: the close's identity, then three tables (review items, lines changed, what
 *  carries to next month). Columns are fixed so the tables line up. */
function addSignOff(wb: Workbook, input: BooksInput, pnl: Pnl, st: Styles, entries: Worksheet): void {
  if (wb.getWorksheet(SIGNOFF_TAB)) throw new BooksError(`The template already has a "${SIGNOFF_TAB}" tab.`);
  const { data, state, lines, label, next, tabs, root } = input;
  const ws = wb.addWorksheet(SIGNOFF_TAB, { properties: { tabColor: entries.properties.tabColor } });
  ws.columns = [16, 30, 64, 30, 48, 20].map((width) => ({ width }));
  const ask = data.close.accounts.ask_client;
  const status = signOffStatus(data.review, state, lines, ask);
  const changed = lines.filter((l) => l.was);
  const money = { ...st.body, numFmt: MONEY_FORMAT, alignment: { horizontal: "right" as const } };
  let r = 1;

  /** One row of cells, each with a style; the row number advances. */
  const put = (values: (string | number | null)[], style: Partial<Style> | ((col: number) => Partial<Style>)) => {
    const row = ws.getRow(r++);
    values.forEach((v, i) => {
      const cell = row.getCell(i + 1);
      cell.value = v;
      cell.style = typeof style === "function" ? style(i + 1) : style;
    });
  };
  /** A table: a heading, a header row, then the rows (or a line saying there are none). */
  const table = (heading: string, header: string[], rows: (string | number | null)[][], moneyCols: number[], none: string) => {
    r++;
    put([heading], { ...st.body, font: { ...st.body.font, bold: true, size: 12 } });
    put(header, st.header);
    if (!rows.length) put([none], st.body);
    for (const row of rows) put(row, (c) => (moneyCols.includes(c) ? money : st.body));
  };

  put([`${label} sign-off`], st.title);
  put([state.signoff
    ? `Signed off by ${state.signoff.name} on ${utc(state.signoff.at)}. The entries are in ${tabs.entries}; ${tabs.pnl} is computed from them.`
    : `Not signed: the engine's books as published, before the accountant's review.`], st.subtitle);
  if (root !== "data") {
    put([`PREVIEW: built from public/${root}/ (fixture readings, not the published run). Not for submission.`],
      { ...st.body, font: { ...st.body.font, bold: true, color: { argb: "FFB00020" } } });
  }
  r++;
  put(["About this close", ""], st.header);
  const checks = Object.values(data.run.checks);
  const about: [string, string | number][] = [
    ["Client", `${CLIENT}, books kept by ${FIRM}`],
    ["Month", label],
    ["Signed by", state.signoff?.name ?? "not signed"],
    ["Signed at", state.signoff ? utc(state.signoff.at) : "not signed"],
    ["Engine run", data.run.run_id],
    ["Engine commit", `${data.run.git.commit ?? "unknown"}${data.run.git.dirty ? " (with uncommitted changes)" : ""}`],
    ["AI readings", data.run.read_mode],
    ["Engine checks", `${checks.filter((c) => c.ok).length} of ${checks.length} pass`],
    ["Data", `public/${root}/${data.month}/`],
    ["Review items", `${status.resolved} of ${status.total} resolved`],
    ["Lines changed", changed.length],
    ["Net income", pnl.totals["Net Income"]],
  ];
  for (const [k, v] of about) put([k, v], (c) => (c === 1 ? { ...st.body, font: { ...st.body.font, bold: true } } : k === "Net income" ? money : st.body));

  table(
    "Review items",
    ["Source", "What it was", "What the engine said", "Resolution", "Note", "Resolved at"],
    data.review.map((item, i) => {
      const res = state.resolutions[itemKey(item, i)];
      return [item.source_id ?? "Month", KINDS[item.kind]?.label ?? item.kind, item.message,
        res ? RESOLUTION_TEXT[res.action] ?? res.action : "Not reviewed", res?.note || null, res ? utc(res.at) : null];
    }),
    [], "No review items this month.",
  );
  table(
    "Lines changed at review",
    ["Source", "Entry", "Amount", "From", "To", "Note"],
    changed.map((l) => [l.source_id, l.entry, l.debit ?? l.credit, `${l.was!.account} ${l.was!.account_name}`,
      `${l.account} ${l.account_name}`, state.changes[l.key]?.note ?? null]),
    [3], "No lines changed: every line is as the engine booked it.",
  );
  // Lines left in Ask Client (the client has not answered) and items booked in a later month: deferred
  // whole, or partly shipped with the unshipped amount (review.json not_booked).
  const carries: (string | number | null)[][] = [
    ...stillAskClient(lines, ask).map((l) => [l.source_id, "Still in Ask Client", l.question || null, l.debit ?? l.credit]),
    ...data.review.filter((i) => i.kind === "deferred" || i.kind === "partial")
      .map((i) => [i.source_id ?? "Month", KINDS[i.kind].label, i.message, i.not_booked ?? null]),
  ];
  table(`What carries to ${next}`, ["Source", "What", "Detail", "Amount"], carries, [4], "Nothing carries over from the review.");
}
