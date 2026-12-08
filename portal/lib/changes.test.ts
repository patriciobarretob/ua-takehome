// lib/changes.ts: a change moves one line and relabels its whole entry (Accountant, one Reason naming the
// move and the note, no Question), never touches an amount, keeps every entry balanced, and is refused on
// cash, card and rolled-forward balances. Run: npm test.

import { describe, expect, it } from "vitest";
import { applyChanges, canChange, fixedAccounts, keyLines, targetAccounts, unbalanced } from "./changes";
import { ACCOUNTS, aprEntries, chartFromWorkbook } from "./testdata";

const fixed = fixedAccounts(ACCOUNTS);

describe("changing a line", () => {
  it("keys every line by entry and position, uniquely", () => {
    const keys = keyLines(aprEntries()).map((l) => l.key);
    expect(new Set(keys).size).toBe(keys.length);
    expect(keys.slice(0, 2)).toEqual(["A-001#0", "A-001#1"]);
  });

  it("sets the account, Decided By Accountant and a Reason naming the move; amounts unchanged", () => {
    const lines = keyLines(aprEntries());
    const line = lines.find((l) => l.source_id === "CC-404" && l.account === 6250)!;
    const out = applyChanges(lines, { [line.key]: { account: 6200, note: "team lunch, not supplies" } }, chartFromWorkbook(), "Accountant");
    const changed = out.find((l) => l.key === line.key)!;
    expect(changed).toMatchObject({
      account: 6200, account_name: "Meals and Travel", decided_by: "Accountant",
      reason: "Changed at sign-off from 6250 Office Supplies to 6200 Meals and Travel: team lunch, not supplies",
      question: "", debit: line.debit, credit: line.credit,
    });
    expect(changed.was).toEqual({ account: 6250, account_name: "Office Supplies", decided_by: line.decided_by, reason: line.reason, question: line.question });
    expect(changed.relabelled).toBeUndefined();
    expect(out.filter((l) => l.was)).toHaveLength(1);
    expect(unbalanced(out)).toEqual([]);
  });

  it("relabels the whole entry: the card line keeps its account and amount but takes the entry's new label", () => {
    const lines = keyLines(aprEntries());
    const line = lines.find((l) => l.source_id === "CC-404" && l.account === 6250)!;
    const card = lines.find((l) => l.entry === line.entry && l.account === 2100)!;
    const out = applyChanges(lines, { [line.key]: { account: 6200, note: "team lunch" } }, chartFromWorkbook(), "Accountant");
    const after = out.find((l) => l.key === card.key)!;
    expect(after).toMatchObject({
      account: 2100, credit: card.credit, decided_by: "Accountant", question: "",
      reason: "Changed at sign-off from 6250 Office Supplies to 6200 Meals and Travel: team lunch",
    });
    expect(after.was).toBeUndefined();
    expect(after.relabelled).toEqual({ decided_by: card.decided_by, reason: card.reason, question: card.question });
    // Every other entry is exactly what the engine published.
    expect(out.filter((l) => l.entry !== line.entry)).toEqual(lines.filter((l) => l.entry !== line.entry));
  });

  it("two moves in one entry share one Reason naming both, with the note once", () => {
    const lines = keyLines(aprEntries());
    const on = (account: number) => lines.find((l) => l.source_id === "S-0401" && l.account === account)!;
    const note = "test: two moves";
    const out = applyChanges(lines, {
      [on(4900).key]: { account: 4000, note },
      [on(6300).key]: { account: 6250, note },
    }, chartFromWorkbook(), "Accountant");
    const entry = out.filter((l) => l.entry === on(4900).entry);
    const reason = `Changed at sign-off from 4900 Discounts and Refunds to 4000 Online Sales and from 6300 Payment and Bank Fees to 6250 Office Supplies: ${note}`;
    expect(entry.every((l) => l.decided_by === "Accountant" && l.reason === reason)).toBe(true);
    expect(entry.filter((l) => l.was).map((l) => l.was!.account)).toEqual([4900, 6300]);
    expect(entry.filter((l) => l.relabelled).map((l) => l.account)).toEqual([1050, 4000, 2200]);
    expect(unbalanced(out)).toEqual([]);
  });

  it("only offers lines the system classified: not cash, card, payables, prepaids or other referenced lines", () => {
    const lines = aprEntries();
    const on = (sid: string, account: number) => lines.find((l) => l.source_id === sid && l.account === account)!;
    expect(canChange(on("CC-404", 6250), fixed)).toBe(true);   // an expense the tag default picked
    expect(canChange(on("K-417", 3000), fixed)).toBe(true);    // owner money, read by the model
    expect(canChange(on("CC-404", 2100), fixed)).toBe(false);  // the card
    expect(canChange(on("K-401", 1000), fixed)).toBe(false);   // checking
    expect(canChange(on("B-401", 2000), fixed)).toBe(false);   // a payable with its bill number
    expect(canChange(on("K-403", 1200), fixed)).toBe(false);   // a prepaid the month end releases
    expect(canChange(on("K-408", 2500), fixed)).toBe(false);   // the loan
  });

  it("offers every account except the fixed ones as a target", () => {
    const targets = targetAccounts(chartFromWorkbook(), fixed).map((a) => a.account);
    expect(targets).toContain(1900);
    expect(targets).toContain(6200);
    expect(targets).not.toContain(1000);
    expect(targets).not.toContain(2000);
  });

  it("a change back to the engine's own account is no change, to the line or its entry", () => {
    const lines = keyLines(aprEntries());
    const line = lines.find((l) => l.source_id === "CC-404" && l.account === 6250)!;
    const out = applyChanges(lines, { [line.key]: { account: 6250, note: "fine" } }, chartFromWorkbook(), "Accountant");
    expect(out).toEqual(lines);
  });
});
