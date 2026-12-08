// The live P&L: the month's P&L rebuilt in the browser from the entry lines (with the accountant's changes),
// so a change shows its effect at once. It mirrors engine/pnl.py build_pnl line for line: sections by the
// Chart of Accounts Type, income credit-positive (4900 Discounts and Refunds is negative), cost of goods sold
// and expenses debit-positive, totals with the workbook's labels. lib/pnl.test.ts checks that with no
// changes it equals the engine's pnl.json exactly.

import { amount, cents } from "./money";
import type { ChartAccount, Line, Pnl, PnlRow } from "./types";

/** Chart of Accounts Type -> P&L heading and its total label, in the workbook's order (engine SECTIONS). */
const SECTIONS: [type: string, heading: string, total: string][] = [
  ["Income", "Income", "Total Income"],
  ["Cost of Goods Sold", "Cost of Goods Sold", "Total Cost of Goods Sold"],
  ["Expense", "Expenses", "Total Expenses"],
];

/** The P&L of a list of lines, in pnl.json's shape. chart: close.json's Chart of Accounts. */
export function buildPnl(lines: Line[], chart: ChartAccount[]): Pnl {
  const net = new Map<number, number>();
  for (const ln of lines) {
    net.set(ln.account, (net.get(ln.account) ?? 0) + cents(ln.debit) - cents(ln.credit));
  }
  const amounts: Record<string, number> = {};
  const totals: Record<string, number> = {};
  const rows: PnlRow[] = [];
  for (const [type, heading, totalLabel] of SECTIONS) {
    rows.push({ label: heading });
    let total = 0;
    for (const a of chart.filter((x) => x.type === type).sort((x, y) => x.account - y.account)) {
      const v = type === "Income" ? -(net.get(a.account) ?? 0) : net.get(a.account) ?? 0;
      amounts[String(a.account)] = v;
      total += v;
      rows.push({ label: `${a.account} ${a.name}`, account: a.account, amount: amount(v) });
    }
    totals[totalLabel] = total;
    rows.push({ label: totalLabel, amount: amount(total) });
    if (type === "Cost of Goods Sold") {
      totals["Gross Profit"] = totals["Total Income"] - total;
      rows.push({ label: "Gross Profit", amount: amount(totals["Gross Profit"]) });
    }
  }
  totals["Net Income"] = totals["Gross Profit"] - totals["Total Expenses"];
  rows.push({ label: "Net Income", amount: amount(totals["Net Income"]) });
  const toAmounts = (o: Record<string, number>) => Object.fromEntries(Object.entries(o).map(([k, v]) => [k, amount(v)]));
  return { lines: toAmounts(amounts), totals: toAmounts(totals), rows };
}

/** Labels that are totals (shown bold) rather than account rows or section headings. */
export const TOTAL_LABELS = new Set(["Total Income", "Total Cost of Goods Sold", "Gross Profit", "Total Expenses", "Net Income"]);
