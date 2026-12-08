// lib/messages.ts: each client message lists the rows that quoted it once each, on May's real readings
// (public/data/may/close.json). Run: npm test.

import { describe, expect, it } from "vitest";
import { citedBy } from "./messages";
import { may } from "./testdata";
import type { Close } from "./types";

describe("rows that quoted a message", () => {
  it("M-501 lists CC-506 and CC-507 once each, though CC-507 quotes it twice", () => {
    const cited = citedBy(may<Close>("close.json").readings);
    expect(cited.get("M-501")).toEqual(["CC-506", "CC-507"]);
    for (const ids of cited.values()) expect(new Set(ids).size).toBe(ids.length);
  });

  it("a row's own text is not a message", () => {
    const cited = citedBy({ "X-1": { by: "model", tag: "rent", confidence: "high", evidence: [{ source: "row", quote: "RENT" }] } });
    expect(cited.size).toBe(0);
  });
});
