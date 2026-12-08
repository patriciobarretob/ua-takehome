// lib/closedBooks.ts: the closed books are the real workbook with the month's Entries tab filled (numbers as
// numbers, dates as dates), its P&L tab's own formulas giving the engine's P&L, and a Sign-off tab; and the
// writer refuses what must not be exported. April's published lines stand in for a month here (written into
// May's empty tabs, whose formulas read 'May Entries'), so the expected P&L is April's pnl.json.
// Run: npm test (each build reads the 900 KB template, so the main one is built once).

import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import ExcelJS from "exceljs";
import { beforeAll, describe, expect, it } from "vitest";
import { applyChanges, keyLines } from "./changes";
import { BooksError, booksFileName, buildClosedBooks, ENTRY_COLUMNS, SIGNOFF_TAB, type BooksInput } from "./closedBooks";
import { amount, cents } from "./money";
import { EMPTY_STATE, itemKey, type ReviewState } from "./review";
import { aprMonth, aprPnl } from "./testdata";

const TEMPLATE = new URL("../public/template.xlsx", import.meta.url);
const WORKBOOK = new URL("../../data/workbook.xlsx", import.meta.url);
const TABS = { entries: "May Entries", pnl: "May P&L" };
const AT = "2026-06-02T10:04:31.000Z";

/** The inputs of a build: April's lines with the given changes, and the given review state. */
function input(state: ReviewState = EMPTY_STATE): BooksInput {
  const data = aprMonth();
  const lines = applyChanges(keyLines(data.entries), state.changes, data.close.chart, data.close.human_decided_by);
  return { data, label: "April 2026", next: "May", tabs: TABS, lines, state, root: "data" };
}

/** Build, then read the bytes back as a workbook. */
async function build(inp: BooksInput): Promise<ExcelJS.Workbook> {
  const bytes = await buildClosedBooks(readFileSync(TEMPLATE), inp);
  const wb = new ExcelJS.Workbook();
  await wb.xlsx.load(bytes as unknown as ArrayBuffer);
  return wb;
}

/** A cell's plain value: a formula's cached result, a date as "YYYY-MM-DD", empty as null. */
function plain(v: ExcelJS.CellValue): unknown {
  if (v instanceof Date) return v.toISOString().slice(0, 10);
  if (v && typeof v === "object" && "formula" in v) return v.result;
  return v ?? null;
}

/** Evaluate a P&L formula the way a spreadsheet would, for the three shapes the template uses:
 *  SUMIFS('Tab'!X:X,'Tab'!F:F,4000) (sums only numeric cells of X whose F is that number, as SUMIFS
 *  skips text), SUM(B6:B8), and B9-B14; joined by + and -. Returns cents. */
function evaluate(formula: string, wb: ExcelJS.Workbook, sheet: ExcelJS.Worksheet): number {
  const terms = formula.match(/[+-]?(SUMIFS\([^)]*\)|SUM\([^)]*\)|[A-Z]+\d+)/g) ?? [];
  expect(terms.join("")).toBe(formula);   // nothing in the formula went unread
  let total = 0;
  for (const t of terms) {
    const sign = t.startsWith("-") ? -1 : 1;
    const body = t.replace(/^[+-]/, "");
    let v = 0;
    const sumifs = body.match(/^SUMIFS\('(.+)'!([A-Z]):[A-Z],'.+'!([A-Z]):[A-Z],(\d+)\)$/);
    const sum = body.match(/^SUM\(([A-Z])(\d+):[A-Z](\d+)\)$/);
    if (sumifs) {
      const [, tab, sumCol, critCol, crit] = sumifs;
      wb.getWorksheet(tab)!.eachRow((row) => {
        const amt = row.getCell(sumCol).value;
        if (row.getCell(critCol).value === Number(crit) && typeof amt === "number") v += cents(amt);
      });
    } else if (sum) {
      for (let r = Number(sum[2]); r <= Number(sum[3]); r++) v += cell(sheet, `${sum[1]}${r}`, wb);
    } else {
      v = cell(sheet, body, wb);
    }
    total += sign * v;
  }
  return total;
}

/** A P&L cell's value in cents, evaluating its formula. */
function cell(sheet: ExcelJS.Worksheet, ref: string, wb: ExcelJS.Workbook): number {
  const v = sheet.getCell(ref).value;
  return v && typeof v === "object" && "formula" in v ? evaluate(v.formula ?? "", wb, sheet) : cents(v as number);
}

/** The Sign-off tab's "About this close" value for a key (column A), or undefined. */
function about(ws: ExcelJS.Worksheet, key: string): unknown {
  let found: unknown;
  ws.eachRow((row) => { if (row.getCell(1).value === key) found = row.getCell(2).value; });
  return found;
}

describe("closed books", () => {
  let wb: ExcelJS.Workbook;
  const signed: ReviewState = {
    ...EMPTY_STATE,
    resolutions: { [itemKey(aprMonth().review[0], 0)]: { action: "approve", note: "ships May 2", at: AT } },
    signoff: { name: "Test Reviewer", at: AT },
  };
  beforeAll(async () => { wb = await build(input(signed)); });

  it("starts from the workbook itself: the template is data/workbook.xlsx byte for byte", () => {
    const hash = (u: URL) => createHash("sha256").update(readFileSync(u)).digest("hex");
    expect(hash(TEMPLATE)).toBe(hash(WORKBOOK));
  });

  it("writes every line into the Entries tab from row 5, in its 12 columns, numbers as numbers and dates as dates", () => {
    const ws = wb.getWorksheet("May Entries")!;
    const lines = input().lines;
    expect(ENTRY_COLUMNS.map((_, i) => ws.getRow(4).getCell(i + 1).value)).toEqual([...ENTRY_COLUMNS]);
    lines.forEach((ln, i) => {
      const row = ws.getRow(5 + i);
      expect(ENTRY_COLUMNS.map((_, c) => plain(row.getCell(c + 1).value))).toEqual([
        ln.entry, ln.source_tab, ln.source_id, ln.date, ln.description, ln.account,
        ln.account_name, ln.debit, ln.credit, ln.decided_by, ln.reason, ln.question || null,
      ]);
      expect(typeof row.getCell(6).value).toBe("number");
      expect(row.getCell(4).value).toBeInstanceOf(Date);
    });
    expect(ws.getRow(5 + lines.length).getCell(1).value).toBeNull();
  });

  it("the P&L tab's own formulas, run over the written rows, give the engine's P&L, which is also cached", () => {
    const ws = wb.getWorksheet("May P&L")!;
    const expected = new Map(aprPnl().rows.filter((r) => r.amount != null).map((r) => [r.label, r.amount]));
    let checked = 0;
    ws.eachRow((row) => {
      const v = row.getCell("B").value;
      if (!(v && typeof v === "object" && "formula" in v)) return;
      const label = String(row.getCell("A").value);
      expect([label, amount(evaluate(v.formula ?? "", wb, ws))]).toEqual([label, expected.get(label)]);
      // ExcelJS writes a cached 0 as an empty <v/>, which reads back as no result (see closedBooks.ts).
      expect([label, v.result ?? 0]).toEqual([label, expected.get(label)]);
      checked++;
    });
    expect(checked).toBe(expected.size);
    // The recalculate-on-open flag is written (calcPr fullCalcOnLoad="1") but ExcelJS does not read it back;
    // engine/tests/test_books.py checks it in the file's XML.
  });

  it("adds a Sign-off tab with the signer, the engine run and every review item's resolution", () => {
    const ws = wb.getWorksheet(SIGNOFF_TAB)!;
    expect(ws).toBeDefined();
    expect(about(ws, "Signed by")).toBe("Test Reviewer");
    expect(about(ws, "Signed at")).toBe("2026-06-02 10:04 UTC");
    expect(about(ws, "Engine run")).toBe(aprMonth().run.run_id);
    expect(about(ws, "Net income")).toBe(3601.44);
    const rows: unknown[][] = [];
    ws.eachRow((row) => rows.push((row.values as unknown[]).slice(1)));
    expect(rows).toContainEqual(["W-1050", "Belongs to a later month", aprMonth().review[0].message, "Approved as booked", "ships May 2", "2026-06-02 10:04 UTC"]);
    // Every other tab of the workbook is still there, in order, with the new tab last.
    expect(wb.worksheets.map((w) => w.name).slice(-3)).toEqual(["May Entries", "May P&L", SIGNOFF_TAB]);
  });

  it("a changed line goes out as Accountant on its whole entry and moves the P&L", async () => {
    const lines = input().lines;
    const line = lines.find((l) => l.source_id === "CC-404" && l.account === 6250)!;
    const out = await build(input({ ...EMPTY_STATE, changes: { [line.key]: { account: 6200, note: "team lunch" } } }));
    const ws = out.getWorksheet("May Entries")!;
    const rows = lines.map((_, i) => ws.getRow(5 + i)).filter((r) => r.getCell(3).value === "CC-404");
    expect(rows.map((r) => [r.getCell(6).value, r.getCell(10).value])).toEqual([[6200, "Accountant"], [2100, "Accountant"]]);
    const pnl = out.getWorksheet("May P&L")!;
    const result = (label: string) => {
      let v: unknown;
      pnl.eachRow((row) => { if (row.getCell("A").value === label) v = plain(row.getCell("B").value); });
      return v;
    };
    const before = new Map(aprPnl().rows.map((r) => [r.label, r.amount]));
    expect(result("6200 Meals and Travel")).toBe(amount(cents(before.get("6200 Meals and Travel")) + cents(line.debit)));
    expect(result("Net Income")).toBe(3601.44);   // a move between two expenses leaves net income alone
  });

  it("refuses entries that do not balance, with a message and no file", async () => {
    const inp = input();
    inp.lines = inp.lines.map((l, i) => (i === 0 ? { ...l, credit: (l.credit ?? 0) + 1 } : l));
    await expect(buildClosedBooks(readFileSync(TEMPLATE), inp)).rejects.toThrow(/A-001 do not balance/);
  });

  it("refuses a line on an account the chart does not have", async () => {
    const inp = input();
    inp.lines = inp.lines.map((l) => (l.source_id === "CC-404" && l.account === 6250 ? { ...l, account: 6999 } : l));
    await expect(buildClosedBooks(readFileSync(TEMPLATE), inp)).rejects.toThrow(/not in the Chart of Accounts/);
  });

  it("refuses to write over a tab that is not the empty Entries layout (Apr Entries is the answer key)", async () => {
    const inp = { ...input(), tabs: { entries: "Apr Entries", pnl: "Apr P&L" } };
    await expect(buildClosedBooks(readFileSync(TEMPLATE), inp)).rejects.toThrow(BooksError);
    await expect(buildClosedBooks(readFileSync(TEMPLATE), inp)).rejects.toThrow(/row 4 is not the Entries header/);
  });

  it("names the file by month and signature, and marks a preview", () => {
    expect(booksFileName("May 2026", true, "data")).toBe("Tidewell_Close_May2026_signed.xlsx");
    expect(booksFileName("May 2026", false, "data")).toBe("Tidewell_Close_May2026_unsigned.xlsx");
    expect(booksFileName("May 2026", true, "preview")).toBe("PREVIEW_Tidewell_Close_May2026_signed.xlsx");
  });
});
