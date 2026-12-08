// The accountant's changes to the books: pick a different account for a line the system classified.
// Amounts never change in the portal, so every entry still balances. The engine labels an entry as a unit
// (every line carries the same Decided By, Reason and Question), so a change relabels the whole entry: every
// line gets the human Decided By (rules.json human_decided_by, "Accountant"), one Reason saying what moved
// and why, and no Question. That is what clears an answered Ask Client entry's cash or card line too. The
// engine never emits that label: only this module writes it. Tested by lib/changes.test.ts.

import type { ChartAccount, Line, ReviewedLine } from "./types";

/** A change to one line: the new account and the accountant's note (required: it becomes the Reason). */
export type Change = { account: number; note: string };
/** lineKey -> change. */
export type Changes = Record<string, Change>;

/** Account roles (rules.json accounts, published in close.json) whose lines are never changeable: cash and
 *  the card, and every balance the engine rolls forward to next month (payables, receivables, payouts in
 *  transit, prepaids, accruals, gift cards, the loan). Changing one of those would break the closing state
 *  the engine tied out. */
export const FIXED_ROLES = [
  "checking",
  "credit_card",
  "store_payouts_in_transit",
  "accounts_receivable",
  "accounts_payable",
  "prepaid_expenses",
  "accrued_expenses",
  "gift_cards_outstanding",
  "equipment_loan",
];

/** The account numbers of FIXED_ROLES, from close.json's accounts. */
export function fixedAccounts(accounts: Record<string, number>): Set<number> {
  return new Set(FIXED_ROLES.map((r) => accounts[r]).filter((a): a is number => a != null));
}

/** A stable key per line: entry id plus its position inside the entry ("E-034#1"). entries.json lists an
 *  entry's lines together and in order, so the key is the same on every load of the same run. */
export function keyLines(lines: Line[]): ReviewedLine[] {
  const seen: Record<string, number> = {};
  return lines.map((ln) => {
    const n = seen[ln.entry] ?? 0;
    seen[ln.entry] = n + 1;
    return { ...ln, key: `${ln.entry}#${n}` };
  });
}

/** True for a line the system classified: no subledger reference, not on a fixed account. */
export function canChange(line: Line, fixed: Set<number>): boolean {
  return line.ref == null && !fixed.has(line.account);
}

/** Accounts a line may be moved to: every account in the chart except the fixed ones. */
export function targetAccounts(chart: ChartAccount[], fixed: Set<number>): ChartAccount[] {
  return chart.filter((a) => !fixed.has(a.account));
}

/** True when the change really moves the line: a change back to the engine's own account is no change. */
function moves(ln: Line, c: Change | undefined): c is Change {
  return c != null && c.account !== ln.account;
}

/** The one Reason every line of a changed entry gets: each move, then the notes (deduplicated, since one
 *  review card saves the same note on every line it moves). "Changed at sign-off from 6250 Office Supplies
 *  to 6200 Meals and Travel: team lunch". */
function entryReason(moved: ReviewedLine[], changes: Changes, names: Map<number, string>): string {
  const what = moved.map((ln) => {
    const to = changes[ln.key].account;
    return `from ${ln.account} ${ln.account_name} to ${to} ${names.get(to) ?? "?"}`;
  });
  const notes = [...new Set(moved.map((ln) => changes[ln.key].note.trim()).filter(Boolean))];
  return `Changed at sign-off ${what.join(" and ")}${notes.length ? `: ${notes.join("; ")}` : ""}`;
}

/** The lines with the accountant's changes applied. In an entry with a moved line, every line gets Decided
 *  By humanLabel, the entry's Reason (entryReason) and no Question. A moved line also gets the new account
 *  and its name, and `was` keeps what the engine booked; the entry's other lines keep their account and get
 *  `relabelled` with the engine's label. Debit and credit are untouched. */
export function applyChanges(lines: ReviewedLine[], changes: Changes, chart: ChartAccount[], humanLabel: string): ReviewedLine[] {
  const names = new Map(chart.map((a) => [a.account, a.name]));
  const movedByEntry = new Map<string, ReviewedLine[]>();
  for (const ln of lines) {
    if (!moves(ln, changes[ln.key])) continue;
    movedByEntry.set(ln.entry, [...(movedByEntry.get(ln.entry) ?? []), ln]);
  }
  const reasons = new Map([...movedByEntry].map(([entry, moved]) => [entry, entryReason(moved, changes, names)]));
  return lines.map((ln) => {
    const reason = reasons.get(ln.entry);
    if (reason == null) return ln;
    const engineLabel = { decided_by: ln.decided_by, reason: ln.reason, question: ln.question };
    const label = { decided_by: humanLabel, reason, question: "" };
    const c = changes[ln.key];
    if (!moves(ln, c)) return { ...ln, ...label, relabelled: engineLabel };
    return {
      ...ln,
      ...label,
      account: c.account,
      account_name: names.get(c.account) ?? "?",
      was: { account: ln.account, account_name: ln.account_name, ...engineLabel },
    };
  });
}

/** Entries whose debits do not equal their credits (always none, since amounts never change; checked anyway
 *  before sign-off, the same invariant the engine's gate checks). */
export function unbalanced(lines: Line[]): string[] {
  const tot: Record<string, number> = {};
  for (const ln of lines) {
    tot[ln.entry] = (tot[ln.entry] ?? 0) + Math.round((ln.debit ?? 0) * 100) - Math.round((ln.credit ?? 0) * 100);
  }
  return Object.keys(tot).filter((e) => tot[e] !== 0);
}
