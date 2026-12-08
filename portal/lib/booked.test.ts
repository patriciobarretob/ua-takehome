// lib/booked.ts: May's entries (public/data/may/) grouped by source, split by who read them, and searched,
// so the Booked list never drops or double-counts an entry. Run: npm test.

import { describe, expect, it } from "vitest";
import { bySource, entryAmount, groupEntries, groupKey, matches, passes, reader } from "./booked";
import { applyChanges, keyLines } from "./changes";
import { sum } from "./money";
import { may } from "./testdata";
import type { Close, Line } from "./types";

const close = may<Close>("close.json");
const ASK = close.accounts.ask_client;
const lines = keyLines(may<Line[]>("entries.json"));
const entries = groupEntries(lines);

describe("grouping", () => {
  it("May has 74 entries, each balanced, in six source groups in working order", () => {
    expect(entries.length).toBe(74);
    for (const e of entries) expect(entryAmount(e)).toBe(sum(e.lines.map((l) => l.credit)));
    const groups = bySource(entries);
    expect(groups.map((g) => g.label)).toEqual(["Bank", "Card", "Store payouts", "Wholesale invoices", "Bills", "Month end"]);
    expect(groups.reduce((t, g) => t + g.entries.length, 0)).toBe(74);
  });

  it("a prior month's row booked now sits with this month's of the same kind", () => {
    expect(groupKey("Apr Wholesale Invoices")).toBe("Wholesale Invoices");
    const invoices = bySource(entries).find((g) => g.label === "Wholesale invoices")!;
    expect(invoices.entries.map((e) => e.lines[0].source_id)).toContain("W-1050");
  });

  it("a tab it does not know gets its own group instead of being dropped", () => {
    const odd = groupEntries([{ ...lines[0], entry: "X-1", source_tab: "May Loans" }]);
    expect(bySource(odd).map((g) => g.label)).toEqual(["Loans"]);
  });
});

describe("filters", () => {
  it("AI read, vendor list and code alone split the month: 23 + 17 + 34 = 74", () => {
    const n = (f: "ai" | "alias" | "code") => entries.filter((e) => passes(e, f, ASK)).length;
    expect([n("ai"), n("alias"), n("code")]).toEqual([23, 17, 34]);
    expect(entries.every((e) => ["ai", "alias", "code"].includes(reader(e)))).toBe(true);
  });

  it("In Ask Client finds K-518 and CC-516; Changed by you follows the review's changes", () => {
    expect(entries.filter((e) => passes(e, "ask", ASK)).map((e) => e.lines[0].source_id)).toEqual(["K-518", "CC-516"]);
    expect(entries.filter((e) => passes(e, "you", ASK))).toEqual([]);
    const line = lines.find((l) => l.source_id === "CC-508" && l.account === 3000)!;
    const changed = groupEntries(applyChanges(lines, { [line.key]: { account: 6250, note: "client says office" } }, close.chart, close.human_decided_by));
    expect(changed.filter((e) => passes(e, "you", ASK)).map((e) => e.lines[0].source_id)).toEqual(["CC-508"]);
  });
});

describe("search", () => {
  const ids = (q: string) => entries.filter((e) => matches(e, q)).map((e) => e.lines[0].source_id);

  it("finds by id, vendor words in any case, account name and the reader's tag", () => {
    expect(ids("cc-508")).toEqual(["CC-508"]);
    expect(ids("pingmail")).toEqual(["CC-506", "CC-507"]);
    expect(ids("owner draws")).toContain("CC-508");
    expect(ids("new equipment")).toEqual(expect.arrayContaining(["B-508", "B-513"]));
  });

  it("finds by amount with or without the thousands comma, and empty matches all", () => {
    expect(ids("1,149.00")).toEqual(["CC-508"]);
    expect(ids("1149.00")).toEqual(["CC-508"]);
    expect(ids("   ").length).toBe(74);
  });
});
