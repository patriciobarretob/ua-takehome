// lib/state.ts and lib/storage.ts: what each review edit does to the state, the lock after sign-off, and
// saving to a (fake) localStorage that may hold nothing or garbage. Run: npm test.

import { describe, expect, it } from "vitest";
import { EMPTY_STATE, type ReviewState } from "./review";
import { reduce } from "./state";
import { loadState, saveState, storageKey, type Store } from "./storage";

const AT = "2026-06-02T10:00:00Z";

describe("review edits", () => {
  it("a resolution decides its source's lines: earlier changes to them are replaced", () => {
    let s = reduce(EMPTY_STATE, { type: "change", lineKey: "E-1#0", account: 6200, note: "lunch" });
    s = reduce(s, { type: "resolve", key: "0:match:CC-1", resolution: { action: "approve", note: "", at: AT }, lineKeys: ["E-1#0", "E-1#1"], changes: {} });
    expect(s.changes).toEqual({});
    expect(s.resolutions["0:match:CC-1"].action).toBe("approve");
  });

  it("a change resolution keeps the changes it was saved with; changes to other lines stay", () => {
    let s = reduce(EMPTY_STATE, { type: "change", lineKey: "E-9#0", account: 6200, note: "lunch" });
    s = reduce(s, {
      type: "resolve", key: "1:ask_client:K-1", resolution: { action: "change", note: "owner money", at: AT },
      lineKeys: ["E-2#0", "E-2#1"], changes: { "E-2#1": { account: 3000, note: "owner money" } },
    });
    expect(Object.keys(s.changes).sort()).toEqual(["E-2#1", "E-9#0"]);
  });

  it("undoing a resolution removes it and its lines' changes", () => {
    let s = reduce(EMPTY_STATE, {
      type: "resolve", key: "1:ask_client:K-1", resolution: { action: "change", note: "owner money", at: AT },
      lineKeys: ["E-2#0", "E-2#1"], changes: { "E-2#1": { account: 3000, note: "owner money" } },
    });
    s = reduce(s, { type: "unresolve", key: "1:ask_client:K-1", lineKeys: ["E-2#0", "E-2#1"] });
    expect(s).toEqual(EMPTY_STATE);
  });

  it("a signed-off month ignores every edit until it is reopened", () => {
    const signed = reduce(EMPTY_STATE, { type: "signoff", name: " Dana Finch ", at: AT });
    expect(signed.signoff).toEqual({ name: "Dana Finch", at: AT });
    expect(reduce(signed, { type: "change", lineKey: "E-1#0", account: 6200, note: "x" })).toBe(signed);
    const reopened = reduce(signed, { type: "reopen" });
    expect(reopened.signoff).toBeNull();
    expect(reduce(reopened, { type: "change", lineKey: "E-1#0", account: 6200, note: "x" }).changes).toHaveProperty("E-1#0");
  });

  it("a sign-off without a name is refused", () => {
    expect(reduce(EMPTY_STATE, { type: "signoff", name: "  ", at: AT }).signoff).toBeNull();
  });
});

describe("saved review state", () => {
  /** A localStorage stand-in over a plain object. */
  function memory(init: Record<string, string> = {}): Store & { data: Record<string, string> } {
    const data = { ...init };
    return { data, getItem: (k) => data[k] ?? null, setItem: (k, v) => void (data[k] = v) };
  }

  it("is keyed by month and run, so a new run starts a fresh review", () => {
    expect(storageKey("may", "may-1")).toBe("tidewell-close:may:may-1");
  });

  it("round-trips, and nothing saved or unreadable gives the empty state", () => {
    const store = memory({ bad: "{not json" });
    const state: ReviewState = { ...EMPTY_STATE, signoff: { name: "Dana", at: AT } };
    saveState("k", state, store);
    expect(loadState("k", store)).toEqual(state);
    expect(loadState("none", store)).toEqual(EMPTY_STATE);
    expect(loadState("bad", store)).toEqual(EMPTY_STATE);
  });
});

describe("approving several items at once", () => {
  const items = [{ key: "3:partial:W-1", lineKeys: ["E-1#0", "E-1#1"] }, { key: "6:match:B-5", lineKeys: [] }];
  const resolution = { action: "approve" as const, note: "checked dates", at: AT };

  it("gives each item its own approval, and puts their lines back to what the engine booked", () => {
    let s = reduce(EMPTY_STATE, { type: "change", lineKey: "E-1#1", account: 4000, note: "x" });
    s = reduce(s, { type: "change", lineKey: "E-9#0", account: 6200, note: "lunch" });
    s = reduce(s, { type: "resolveMany", items, resolution });
    expect(s.resolutions).toEqual({ "3:partial:W-1": resolution, "6:match:B-5": resolution });
    expect(s.resolutions["3:partial:W-1"]).not.toBe(s.resolutions["6:match:B-5"]);
    expect(Object.keys(s.changes)).toEqual(["E-9#0"]);
  });

  it("is the same as resolving each one on its card, and each can be undone alone", () => {
    const many = reduce(EMPTY_STATE, { type: "resolveMany", items, resolution });
    const one = items.reduce((s, it) => reduce(s, { type: "resolve", key: it.key, resolution, lineKeys: it.lineKeys, changes: {} }), EMPTY_STATE);
    expect(many).toEqual(one);
    const undone = reduce(many, { type: "unresolve", key: items[0].key, lineKeys: items[0].lineKeys });
    expect(Object.keys(undone.resolutions)).toEqual(["6:match:B-5"]);
  });

  it("a signed-off month ignores it", () => {
    const signed = reduce(EMPTY_STATE, { type: "signoff", name: "Dana Finch", at: AT });
    expect(reduce(signed, { type: "resolveMany", items, resolution })).toBe(signed);
  });
});

