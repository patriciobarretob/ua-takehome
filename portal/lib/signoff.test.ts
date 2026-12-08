// lib/review.ts: sign-off stays locked until every review item is resolved the way its kind allows, and
// every entry balances. Uses April's real review item (W-1050 deferred) plus a synthetic Ask Client line
// built from an April card charge, and one built from April's Rooted Email prepaid release (a month-end
// entry, as engine/month_end.py books a prepaid read as unknown). Also: a month the firm closed in the
// workbook (April) has nothing open and nothing to sign. Run: npm test.

import { describe, expect, it } from "vitest";
import { applyChanges, fixedAccounts, keyLines } from "./changes";
import { MONTHS } from "./config";
import { allowedActions, closedMonthStatus, EMPTY_STATE, itemKey, signOffStatus, stillAskClient, type ReviewState } from "./review";
import { ACCOUNTS, aprEntries, aprReview, chartFromWorkbook } from "./testdata";
import type { ReviewItem } from "./types";

const ASK = ACCOUNTS.ask_client;
const fixed = fixedAccounts(ACCOUNTS);
const AT = "2026-06-02T10:00:00Z";

const QUESTION = "What was bought at Meadow Market?";

/** April with CC-404 turned into an Ask Client charge, and its review item added to the real one. Like the
 *  engine, both lines of the entry (the 1900 debit and the card credit) carry Ask Client and the question. */
function month() {
  const lines = keyLines(aprEntries()).map((l) => {
    if (l.source_id !== "CC-404") return l;
    const asked = { ...l, decided_by: "Ask Client", reason: "R-14: we do not know what it is", question: QUESTION };
    return l.account === 6250 ? { ...asked, account: ASK, account_name: "Ask Client" } : asked;
  });
  const review: ReviewItem[] = [...aprReview(), { source_id: "CC-404", kind: "ask_client", message: QUESTION }];
  return { lines, review, keys: review.map(itemKey) };
}

function status(state: ReviewState) {
  const { lines, review } = month();
  return signOffStatus(review, state, applyChanges(lines, state.changes, chartFromWorkbook(), "Accountant"), ASK);
}

describe("sign-off", () => {
  it("is locked while any item is unresolved", () => {
    const s = status(EMPTY_STATE);
    expect(s).toMatchObject({ total: 2, resolved: 0, ready: false });
    expect(s.open.map((o) => o.why)).toEqual(["not reviewed", "not reviewed"]);
  });

  it("unlocks once the deferral is approved and the Ask Client line is booked with a note", () => {
    const { lines, keys } = month();
    const ask = lines.find((l) => l.source_id === "CC-404" && l.account === ASK)!;
    const state: ReviewState = {
      ...EMPTY_STATE,
      resolutions: { [keys[0]]: { action: "approve", note: "", at: AT }, [keys[1]]: { action: "change", note: "client: break-room coffee", at: AT } },
      changes: { [ask.key]: { account: 6250, note: "client: break-room coffee" } },
    };
    expect(status(state)).toMatchObject({ resolved: 2, ready: true, unbalanced: [] });
  });

  it("an answered Ask Client entry is the accountant's as a whole: the card line drops Ask Client and the question", () => {
    const { lines } = month();
    const ask = lines.find((l) => l.source_id === "CC-404" && l.account === ASK)!;
    const out = applyChanges(lines, { [ask.key]: { account: 6250, note: "client: break-room coffee" } }, chartFromWorkbook(), "Accountant");
    const entry = out.filter((l) => l.source_id === "CC-404");
    expect(entry.map((l) => [l.account, l.decided_by, l.question])).toEqual([
      [6250, "Accountant", ""],
      [2100, "Accountant", ""],
    ]);
    expect(entry[1].relabelled).toMatchObject({ decided_by: "Ask Client", question: QUESTION });
    expect(stillAskClient(out, ASK)).toEqual([]);
  });

  it("an answer without a note, or one that leaves the line in Ask Client, does not count", () => {
    const { keys } = month();
    const noNote = status({ ...EMPTY_STATE, resolutions: { [keys[1]]: { action: "wait", note: " ", at: AT } } });
    expect(noNote.open.find((o) => o.key === keys[1])!.why).toBe("needs a note");
    const notMoved = status({ ...EMPTY_STATE, resolutions: { [keys[1]]: { action: "change", note: "answered", at: AT } } });
    expect(notMoved.open.find((o) => o.key === keys[1])!.why).toBe("no line was changed");
  });

  it("waiting on the client resolves the item and leaves the line in Ask Client for next month", () => {
    const { lines, keys } = month();
    const state: ReviewState = {
      ...EMPTY_STATE,
      resolutions: { [keys[0]]: { action: "approve", note: "", at: AT }, [keys[1]]: { action: "wait", note: "emailed Nadia 6/2", at: AT } },
    };
    expect(status(state).ready).toBe(true);
    expect(stillAskClient(lines, ASK).map((l) => l.source_id)).toEqual(["CC-404"]);
  });

  it("offers Ask Client only answer or wait, and approve-only where nothing is changeable", () => {
    const { lines, review } = month();
    expect(allowedActions(review[1], lines.filter((l) => l.source_id === "CC-404"), fixed)).toEqual(["change", "wait"]);
    expect(allowedActions(review[0], [], fixed)).toEqual(["approve"]);   // W-1050: deferred, nothing booked
  });

  it("a month closed in the workbook has nothing open and nothing to sign, whatever its review lists", () => {
    // April as published: W-1050's deferral was settled by Apr Entries, so it is not the accountant's.
    const lines = keyLines(aprEntries());
    expect(closedMonthStatus(aprReview(), lines)).toEqual({ total: 1, resolved: 1, open: [], unbalanced: [], ready: false });
  });

  it("only April is closed in the workbook; May is reviewed and signed in the portal", () => {
    expect(Object.fromEntries(MONTHS.map((m) => [m.key, m.closedIn]))).toEqual({ may: null, apr: "Apr Entries" });
  });

  it("answers a prepaid release the engine put in Ask Client (a month-end ADJ entry) like any other row", () => {
    // engine/month_end.py: a prepaid read as unknown releases its month into 1900, queued under its ADJ id.
    // Here April's Rooted Email release (ADJ-2: Dr 6500 100, Cr 1200 100 ref CC-403) is turned into one.
    const PREPAID_Q = "What is the Rooted Email annual plan for?";
    const lines = keyLines(aprEntries()).map((l) => {
      if (l.source_id !== "ADJ-2") return l;
      const asked = { ...l, decided_by: "Ask Client", reason: "R-14: we do not know what it is", question: PREPAID_Q };
      return l.account === 6500 ? { ...asked, account: ASK, account_name: "Ask Client" } : asked;
    });
    const item: ReviewItem = { source_id: "ADJ-2", kind: "ask_client", message: PREPAID_Q };
    const entry = lines.filter((l) => l.source_id === "ADJ-2");
    expect(allowedActions(item, entry, fixed)).toEqual(["change", "wait"]);
    // Only the 1900 line can move: the Prepaid Expenses credit carries its reference (CC-403) and stays.
    const ask = entry.find((l) => l.account === ASK)!;
    const changes = { [ask.key]: { account: 6500, note: "client: email hosting" } };
    const out = applyChanges(lines, changes, chartFromWorkbook(), "Accountant");
    expect(out.filter((l) => l.source_id === "ADJ-2").map((l) => [l.account, l.decided_by, l.question])).toEqual([
      [6500, "Accountant", ""],
      [1200, "Accountant", ""],
    ]);
    const state: ReviewState = { ...EMPTY_STATE, resolutions: { [itemKey(item, 0)]: { action: "change", note: "client: email hosting", at: AT } }, changes };
    expect(signOffStatus([item], state, out, ASK)).toMatchObject({ resolved: 1, ready: true, unbalanced: [] });
  });
});
