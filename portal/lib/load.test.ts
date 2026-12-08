// lib/load.ts: a month loads only when all six files are there, parse, have the schema the portal reads,
// belong to the month and come from a passing run; anything else is an error state, never a crash.
// Run: npm test.

import { describe, expect, it } from "vitest";
import { FILES, SCHEMA_VERSION } from "./config";
import { loadMonth, type Fetcher } from "./load";
import { ACCOUNTS, april, chartFromWorkbook } from "./testdata";

/** A fake fetch over {file name: body}; a missing name is a 404, a string body is not JSON. */
function server(files: Record<string, unknown>): Fetcher {
  return async (url) => {
    const name = url.split("/").pop()!;
    if (!(name in files)) return { ok: false, status: 404, json: async () => ({}) };
    const body = files[name];
    return { ok: true, status: 200, json: async () => (typeof body === "string" ? JSON.parse(body) : body) };
  };
}

/** The published April as the current engine writes it. The April in public/data/ was published before
 *  close.json gained chart, accounts and human_decided_by; until it is republished those come from the
 *  workbook here (the published values win once they exist). */
function published(): Record<string, unknown> {
  const files: Record<string, unknown> = Object.fromEntries(FILES.map((f) => [f, april(f)]));
  files["close.json"] = { chart: chartFromWorkbook(), accounts: ACCOUNTS, human_decided_by: "Accountant", ...(files["close.json"] as object) };
  return files;
}

describe("loading a month", () => {
  it("loads the published April", async () => {
    const res = await loadMonth("apr", server(published()), "data");
    expect(res.ok).toBe(true);
    if (res.ok) expect(res.data.entries.length).toBeGreaterThan(100);
  });

  it("reports a month with nothing published as missing, not an error", async () => {
    expect(await loadMonth("may", server({}), "data")).toEqual({ ok: false, missing: true, error: "nothing published for may" });
  });

  it("a missing file is an error naming it", async () => {
    const { ["pnl.json"]: _, ...rest } = published();
    const res = await loadMonth("apr", server(rest), "data");
    expect(res).toMatchObject({ ok: false, missing: false });
    if (!res.ok) expect(res.error).toContain("pnl.json");
  });

  it("a schema the portal was not written for is an error", async () => {
    const files = published();
    files["run.json"] = { ...(files["run.json"] as object), schema: SCHEMA_VERSION + 1 };
    const res = await loadMonth("apr", server(files), "data");
    expect(res).toMatchObject({ ok: false, error: `run.json has schema ${SCHEMA_VERSION + 1}; this portal reads schema ${SCHEMA_VERSION}` });
  });

  it("a run that failed the engine's gate is an error", async () => {
    const files = published();
    files["run.json"] = { ...(files["run.json"] as object), status: "failed" };
    expect((await loadMonth("apr", server(files), "data")).ok).toBe(false);
  });

  it("a close.json without the fields the portal needs is an error, not a broken page", async () => {
    const files = published();
    const { chart: _, ...close } = files["close.json"] as Record<string, unknown>;
    const res = await loadMonth("apr", server({ ...files, "close.json": close }), "data");
    expect(res).toMatchObject({ ok: false, error: "close.json has no chart: it predates this portal; re-run engine/run.py --month apr" });
  });

  it("a file that is not JSON is an error", async () => {
    const res = await loadMonth("apr", server({ ...published(), "review.json": "{not json" }), "data");
    expect(res).toMatchObject({ ok: false, error: "review.json is not valid JSON" });
  });
});
