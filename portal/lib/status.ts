// Where the reviewer is in a month and what to do next, in plain words: the status header
// (components/StatusHeader.tsx), the sticky action bar (components/ActionBar.tsx) and the step bar read it
// from here so they always agree. Pure functions of the run, the review status and the sign-off; tested by
// lib/status.test.ts.

import { count } from "./format";
import { itemKey, KINDS, type SignOff, type SignOffStatus } from "./review";
import type { ReviewItem, Run } from "./types";

/** The engine run in a few numbers: rows in, how many the model read, checks passed. */
export type RunSummary = { rows: number; quarantined: number; aiRead: number; vendorList: number; checks: number; passing: number };

/** Count the run's rows and readings from its stages (run.json): the load stage counts rows per input tab
 *  (client messages are not rows), the read stage counts readings and how many the vendor list settled. */
export function runSummary(run: Run): RunSummary {
  const stage = (name: string) => run.stages.find((s) => s.name === name)?.counts ?? {};
  const load = stage("load");
  const read = stage("read");
  const rows = Object.entries(load).filter(([k]) => k !== "quarantined").reduce((t, [, v]) => t + v, 0);
  const checks = Object.values(run.checks);
  return {
    rows,
    quarantined: load.quarantined ?? 0,
    aiRead: (read.read ?? 0) - (read.by_alias ?? 0),
    vendorList: read.by_alias ?? 0,
    checks: checks.length,
    passing: checks.filter((c) => c.ok).length,
  };
}

/** The phase a month is in, in the order a reviewer meets them. */
export type Phase = "closed" | "review" | "unbalanced" | "ready" | "signed";

/** The month's phase. closed: the firm closed it in the workbook (read-only reference); signed: locked by a
 *  sign-off; ready: every item resolved and every entry balanced; unbalanced: resolved, but a change left an
 *  entry out of balance; review: items still open. */
export function phase(closed: boolean, signoff: SignOff | null, status: SignOffStatus): Phase {
  if (closed) return "closed";
  if (signoff) return "signed";
  if (status.ready) return "ready";
  if (status.open.length === 0) return "unbalanced";
  return "review";
}

/** The next open review item, in review.json order: its key, source id and kind label. null when none. */
export function nextOpen(review: ReviewItem[], status: SignOffStatus): { key: string; source: string; kind: string } | null {
  const open = new Set(status.open.map((o) => o.key));
  for (const [i, item] of review.entries()) {
    const key = itemKey(item, i);
    if (open.has(key)) return { key, source: item.source_id ?? "Month", kind: KINDS[item.kind]?.label ?? item.kind };
  }
  return null;
}

/** The headline for a phase: "3 items need you", "Ready to sign off", ... `label` is "May 2026". */
export function headline(p: Phase, status: SignOffStatus, label: string, signoff: SignOff | null): string {
  switch (p) {
    case "closed": return `${label} is closed`;
    case "signed": return `Signed off by ${signoff?.name ?? ""}`;
    case "ready": return "Ready to sign off";
    case "unbalanced": return count(status.unbalanced.length, "entry does not balance", "entries do not balance");
    case "review": return `${count(status.open.length, "item needs", "items need")} you`;
  }
}

/** The DOM id of a review card, from its item key ("0:ask_client:K-518" -> "item-0-ask_client-K-518"), so the
 *  header and the action bar can jump to it. Only characters safe in an id and a URL fragment are kept. */
export function cardId(key: string): string {
  return `item-${key.replace(/[^A-Za-z0-9_-]/g, "-")}`;
}
