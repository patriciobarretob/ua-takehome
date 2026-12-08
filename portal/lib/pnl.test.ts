// lib/pnl.ts: the live P&L in the browser must equal the engine's pnl.json when nothing changed, and move
// exactly the right lines when the accountant changes an account. Run: npm test.

import { describe, expect, it } from "vitest";
import { applyChanges, keyLines } from "./changes";
import { buildPnl } from "./pnl";
import { aprEntries, aprPnl, chartFromWorkbook } from "./testdata";

describe("live P&L", () => {
  it("equals the engine's pnl.json with no changes (lines, totals and rows)", () => {
    expect(buildPnl(aprEntries(), chartFromWorkbook())).toEqual(aprPnl());
  });

  it("gives April's Corrected net income, 3,601.44", () => {
    expect(buildPnl(aprEntries(), chartFromWorkbook()).totals["Net Income"]).toBe(3601.44);
  });

  it("moves an amount between two expense lines when a line is changed, totals unchanged", () => {
    const chart = chartFromWorkbook();
    const lines = keyLines(aprEntries());
    const office = lines.find((l) => l.source_id === "CC-404" && l.account === 6250)!; // 64.18 break-room supplies
    const changed = applyChanges(lines, { [office.key]: { account: 6200, note: "team lunch" } }, chart, "Accountant");
    const before = buildPnl(lines, chart);
    const after = buildPnl(changed, chart);
    expect(after.lines["6250"]).toBeCloseTo(before.lines["6250"] - 64.18, 2);
    expect(after.lines["6200"]).toBeCloseTo(before.lines["6200"] + 64.18, 2);
    expect(after.totals).toEqual(before.totals);
  });

  it("moves net income when an expense becomes an owner draw (off the P&L)", () => {
    const chart = chartFromWorkbook();
    const lines = keyLines(aprEntries());
    const office = lines.find((l) => l.source_id === "CC-404" && l.account === 6250)!;
    const after = buildPnl(applyChanges(lines, { [office.key]: { account: 3000, note: "personal" } }, chart, "Accountant"), chart);
    expect(after.totals["Net Income"]).toBe(3601.44 + 64.18);
  });
});
