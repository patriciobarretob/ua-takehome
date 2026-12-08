// lib/plain.ts: the plain sentence on every review card, checked on May's real items (public/data/may/), one
// per kind a reviewer meets, so a card never says something the engine did not decide. Run: npm test.

import { describe, expect, it } from "vitest";
import { fixedAccounts, keyLines } from "./changes";
import { plainSentence, ROUTINE_KINDS } from "./plain";
import { groupBySource } from "./review";
import { may } from "./testdata";
import type { Close, Decisions, Line, ReviewItem } from "./types";

const close = may<Close>("close.json");
const review = may<ReviewItem[]>("review.json");
const bySource = groupBySource(keyLines(may<Line[]>("entries.json")));
const ctx = {
  decisions: may<Decisions>("decisions.json"),
  names: new Map(close.chart.map((a) => [a.account, a.name])),
  fixed: fixedAccounts(close.accounts),
  month: "May",
  label: "May 2026",
};

/** The sentence for May's item on this source. */
function sentence(source: string): string {
  const item = review.find((i) => i.source_id === source)!;
  return plainSentence(item, { ...ctx, lines: bySource.get(source) ?? [] });
}

describe("plain sentences on May's review items", () => {
  it("Ask Client says the amount, what the row said, and that it waits for the client", () => {
    expect(sentence("K-518")).toBe('1,840.00 from "ONLINE TRANSFER REF 88213": nothing on the row, the documents or the messages says what it is, so it waits in Ask Client until the client answers.');
  });

  it("a client request against a rule names both accounts and the rule that won", () => {
    expect(sentence("CC-508")).toBe("The client asked for Office Supplies (6250); firm rule R-11 books it to Owner Draws and Contributions (3000), so the rule was followed. Keep it, or change the account.");
  });

  it("a partial shipment says what shipped, what is income now and what waits", () => {
    expect(sentence("W-1056")).toBe("40 of 60 units shipped in May: 1,200.00 is May income, and the other 600.00 is booked when the rest ships.");
  });

  it("a deferral names the deciding event from the column that holds the date: ship date, received date", () => {
    expect(sentence("W-1057")).toBe("Ships Jun 1, so its 2,160.00 is booked in June 2026, not in May 2026.");
    expect(sentence("B-515")).toBe("Received Jun 2, so its 4,760.00 is booked in June 2026, not in May 2026.");
  });

  it("a duplicate bill is held; a repeated charge says where it was booked", () => {
    expect(sentence("B-505")).toMatch(/^Same bill as B-501 \(same vendor, amount, received date and bill number.*\)\. Held, so it is not booked twice; confirm with the vendor\.$/);
    expect(sentence("CC-507")).toBe("Repeats CC-506: an identical charge on the same day. Booked to Vendor Refunds Receivable (1150).");
  });

  it("a kind with no plain form falls back to the engine's message", () => {
    const item: ReviewItem = { source_id: "X-1", kind: "estimate", message: "booked from an estimate" };
    expect(plainSentence(item, { ...ctx, lines: [] })).toBe("booked from an estimate");
  });
});

describe("routine kinds", () => {
  it("May's routine items are the 5 a rule settled; Ask Client and the rule conflict need a decision", () => {
    expect(review.filter((i) => ROUTINE_KINDS.has(i.kind)).map((i) => i.source_id)).toEqual(["W-1056", "W-1057", "B-515", "B-505", "CC-507"]);
    expect(review.filter((i) => !ROUTINE_KINDS.has(i.kind)).map((i) => i.source_id)).toEqual(["K-518", "CC-508", "CC-516"]);
  });
});
