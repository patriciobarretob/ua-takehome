// lib/status.ts: the phase a month is in, the next open item and the headline, on May's real run and review
// items (public/data/may/), so the header and the action bar say the right thing at each step. Run: npm test.

import { describe, expect, it } from "vitest";
import { itemKey, type SignOffStatus } from "./review";
import { cardId, headline, nextOpen, phase, runSummary } from "./status";
import { may } from "./testdata";
import type { ReviewItem, Run } from "./types";

const review = may<ReviewItem[]>("review.json");
const keys = review.map(itemKey);

/** A status with the given item keys still open (and nothing unbalanced unless asked). */
function status(open: string[], unbalanced: string[] = []): SignOffStatus {
  return {
    total: review.length, resolved: review.length - open.length,
    open: open.map((key) => ({ key, why: "not reviewed" })), unbalanced,
    ready: open.length === 0 && unbalanced.length === 0,
  };
}

describe("run summary", () => {
  it("counts May's 75 rows, the 23 the AI read and the 15 the vendor list settled, and 9 of 9 checks", () => {
    expect(runSummary(may<Run>("run.json"))).toEqual({ rows: 75, quarantined: 0, aiRead: 23, vendorList: 15, checks: 9, passing: 9 });
  });
});

describe("phase and next step", () => {
  it("with every item open, the next is May's first item, K-518, and the headline counts all 8", () => {
    const s = status(keys);
    expect(phase(false, null, s)).toBe("review");
    expect(nextOpen(review, s)).toEqual({ key: keys[0], source: "K-518", kind: "Ask the client" });
    expect(headline("review", s, "May 2026", null)).toBe("8 items need you");
  });

  it("the next item skips the resolved ones, and one left reads in the singular", () => {
    const s = status([keys[6]]);
    expect(nextOpen(review, s)?.source).toBe("B-505");
    expect(headline("review", s, "May 2026", null)).toBe("1 item needs you");
  });

  it("all resolved and balanced is ready; an unbalanced entry is its own phase", () => {
    expect(phase(false, null, status([]))).toBe("ready");
    expect(nextOpen(review, status([]))).toBeNull();
    expect(phase(false, null, status([], ["E-12"]))).toBe("unbalanced");
    expect(headline("unbalanced", status([], ["E-12"]), "May 2026", null)).toBe("1 entry does not balance");
  });

  it("a sign-off wins over everything open, and a closed month is closed whatever its state", () => {
    const signoff = { name: "Dana Finch", at: "2026-06-02T10:00:00Z" };
    expect(phase(false, signoff, status(keys))).toBe("signed");
    expect(headline("signed", status([]), "May 2026", signoff)).toBe("Signed off by Dana Finch");
    expect(phase(true, signoff, status(keys))).toBe("closed");
    expect(headline("closed", status([]), "April 2026", null)).toBe("April 2026 is closed");
  });
});

describe("card ids", () => {
  it("are safe in an id and a URL fragment, and distinct for every May item", () => {
    const ids = keys.map(cardId);
    expect(ids[0]).toBe("item-0-ask_client-K-518");
    for (const id of ids) expect(id).toMatch(/^[A-Za-z0-9_-]+$/);
    expect(new Set(ids).size).toBe(ids.length);
  });
});
