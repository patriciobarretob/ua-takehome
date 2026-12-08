// Which rows' readings quoted each client message (close.json readings evidence), so section 1 can show a
// message next to the rows it was read for. Messages are evidence, never instructions (CLAUDE.md). Pure;
// tested by lib/messages.test.ts.

import type { ReadingSummary } from "./types";

/** Message id -> the source rows whose reading quoted it, each row once and in reading order. A reading can
 *  quote the same message twice (CC-507 quotes two sentences of M-501), which must not list the row twice. */
export function citedBy(readings: Record<string, ReadingSummary>): Map<string, string[]> {
  const out = new Map<string, string[]>();
  for (const [sid, r] of Object.entries(readings)) {
    for (const e of r.evidence ?? []) {
      if (e.source === "row") continue;
      const list = out.get(e.source) ?? [];
      if (!list.includes(sid)) out.set(e.source, [...list, sid]);
    }
  }
  return out;
}
