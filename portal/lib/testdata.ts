// Test data for the vitest suites (lib/*.test.ts), read straight from the repo with Node's fs: the engine's
// published April and May (public/data/apr/ and may/, the real output) and the Chart of Accounts from the workbook export
// (data/csv/), an independent source for the account types. Never imported by the app itself.

import { readFileSync } from "node:fs";
import type { ChartAccount, Close, Decisions, Line, MonthData, Pnl, ReviewItem, Run } from "./types";

const APR = new URL("../public/data/apr/", import.meta.url);
const MAY = new URL("../public/data/may/", import.meta.url);
const COA_CSV = new URL("../../data/csv/Chart_of_Accounts.csv", import.meta.url);

/** One published April file, parsed. */
export function april<T>(name: string): T {
  return JSON.parse(readFileSync(new URL(name, APR), "utf8")) as T;
}

/** One published May file, parsed: May has the review items of every kind a reviewer resolves. */
export function may<T>(name: string): T {
  return JSON.parse(readFileSync(new URL(name, MAY), "utf8")) as T;
}

export const aprEntries = (): Line[] => april<Line[]>("entries.json");
export const aprPnl = (): Pnl => april<Pnl>("pnl.json");
export const aprReview = (): ReviewItem[] => april<ReviewItem[]>("review.json");

/** The Chart of Accounts tab: three title rows, then "Account,Name,Type" and one account per row. */
export function chartFromWorkbook(): ChartAccount[] {
  const rows = readFileSync(COA_CSV, "utf8").trim().split(/\r?\n/).slice(4);
  return rows.map((r) => {
    const [account, name, type] = r.split(",");
    return { account: Number(account), name, type };
  });
}

/** rules.json accounts roles the tests need (close.json publishes the full map). */
export const ACCOUNTS: Record<string, number> = {
  checking: 1000, store_payouts_in_transit: 1050, accounts_receivable: 1100, prepaid_expenses: 1200,
  ask_client: 1900, accounts_payable: 2000, accrued_expenses: 2050, credit_card: 2100,
  gift_cards_outstanding: 2200, equipment_loan: 2500, owner: 3000,
};

/** The published April as one MonthData, the shape the portal works on. The April in public/data/ was
 *  published before close.json gained chart, accounts and human_decided_by; until it is republished those
 *  come from the workbook here (the published values win once they exist). */
export function aprMonth(): MonthData {
  const close = april<Close>("close.json");
  return {
    month: "apr",
    run: april<Run>("run.json"),
    close: { ...close, chart: close.chart ?? chartFromWorkbook(), accounts: close.accounts ?? ACCOUNTS, human_decided_by: close.human_decided_by ?? "Accountant" },
    entries: aprEntries(),
    pnl: aprPnl(),
    review: aprReview(),
    decisions: april<Decisions>("decisions.json"),
  };
}
