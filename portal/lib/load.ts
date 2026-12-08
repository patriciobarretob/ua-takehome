// Load one month's six JSON files, and refuse anything the portal cannot trust: a missing file, a file that
// is not JSON, a schema the portal was not written for, or a run that did not pass the engine's gate. Each
// gives an error state with a plain message instead of a broken page. Used by components/Portal.tsx;
// tested by lib/load.test.ts (the fetcher is injected).

import { DATA_ROOT, FILES, SCHEMA_VERSION } from "./config";
import type { MonthData } from "./types";

/** The part of fetch() the loader uses, so tests can pass a fake. */
export type Fetcher = (url: string) => Promise<{ ok: boolean; status: number; json(): Promise<unknown> }>;

/** close.json fields the portal cannot work without. */
const CLOSE_FIELDS = ["chart", "accounts", "human_decided_by"] as const;

export type LoadResult =
  | { ok: true; data: MonthData }
  | { ok: false; missing: boolean; error: string };

/** Fetch and check every file of a month from /{root}/{month}/. missing: true when nothing is published
 *  for the month at all (not an error: the month is simply not closed yet). */
export async function loadMonth(month: string, fetcher: Fetcher = fetch, root: string = DATA_ROOT): Promise<LoadResult> {
  const got: Record<string, unknown> = {};
  const absent: string[] = [];
  for (const name of FILES) {
    let res;
    try {
      res = await fetcher(`/${root}/${month}/${name}`);
    } catch {
      return { ok: false, missing: false, error: `could not reach /${root}/${month}/${name}` };
    }
    if (!res.ok) {
      absent.push(name);
      continue;
    }
    try {
      got[name] = await res.json();
    } catch {
      return { ok: false, missing: false, error: `${name} is not valid JSON` };
    }
  }
  if (absent.length === FILES.length) {
    return { ok: false, missing: true, error: `nothing published for ${month}` };
  }
  if (absent.length) {
    return { ok: false, missing: false, error: `${month} is missing ${absent.join(", ")}: re-run engine/run.py --month ${month}` };
  }
  const run = got["run.json"] as MonthData["run"];
  const close = got["close.json"] as MonthData["close"];
  for (const [name, schema] of [["run.json", run?.schema], ["close.json", close?.schema]] as const) {
    if (schema !== SCHEMA_VERSION) {
      return { ok: false, missing: false, error: `${name} has schema ${String(schema)}; this portal reads schema ${SCHEMA_VERSION}` };
    }
  }
  if (run.month !== month || close.month !== month) {
    return { ok: false, missing: false, error: `the files in /${root}/${month}/ are for ${run.month}` };
  }
  // The portal needs the chart of accounts, the account roles and the human Decided By label from close.json
  // (engine/run.py close_summary). A close.json published before those fields existed has the same schema
  // number, so they are checked by name.
  const lacking = CLOSE_FIELDS.filter((f) => close[f] == null);
  if (lacking.length) {
    return { ok: false, missing: false, error: `close.json has no ${lacking.join(", ")}: it predates this portal; re-run engine/run.py --month ${month}` };
  }
  if (run.status !== "passed") {
    return { ok: false, missing: false, error: `run ${run.run_id} did not pass the engine's checks (status ${run.status})` };
  }
  return {
    ok: true,
    data: {
      month,
      run,
      close,
      entries: got["entries.json"] as MonthData["entries"],
      pnl: got["pnl.json"] as MonthData["pnl"],
      review: got["review.json"] as MonthData["review"],
      decisions: got["decisions.json"] as MonthData["decisions"],
    },
  };
}
