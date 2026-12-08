// The accountant's review: how each review item can be resolved, whether it is, and when the month can be
// signed off. Sign-off unlocks only when every item in review.json is resolved and every entry still
// balances. Tested by lib/signoff.test.ts.
//
// Resolutions:
//   approve  the system's treatment stands (an optional note)
//   change   the accountant moved one or more of the source's lines to another account (a note is required;
//            the line changes themselves live in ReviewState.changes, see lib/changes.ts)
//   wait     Ask Client only: the client has not answered; the line stays in Ask Client and carries to the
//            next month (a note is required, e.g. "emailed Nadia 6/2")

import { canChange, unbalanced, type Changes } from "./changes";
import type { Line, ReviewItem, ReviewedLine } from "./types";

export type Action = "approve" | "change" | "wait";
export type Resolution = { action: Action; note: string; at: string };
export type SignOff = { name: string; at: string };
export type ReviewState = { resolutions: Record<string, Resolution>; changes: Changes; signoff: SignOff | null };

export const EMPTY_STATE: ReviewState = { resolutions: {}, changes: {}, signoff: null };

/** What each review kind means to the accountant (engine/compute.py and month_end.py name the kinds).
 *  "error" (the engine could not book a row) never reaches a published month: engine/integrity.py's booked
 *  check blocks the publish. It stays here so a publish made before that check still reads plainly. */
export const KINDS: Record<string, { label: string; hint: string }> = {
  ask_client: { label: "Ask the client", hint: "Nothing says what this is. Book it once the client answers, or leave it in Ask Client." },
  message_conflict: { label: "Client message vs firm rule", hint: "The rule was followed and the client's request flagged. Keep the rule or change the account." },
  deferred: { label: "Belongs to a later month", hint: "Not booked now; it is booked in the month it belongs to." },
  partial: { label: "Partly shipped", hint: "Only what shipped is income this month; the rest waits for its ship date." },
  match: { label: "Possible duplicate", hint: "Held or flagged by matching: confirm with the vendor." },
  settlement: { label: "Payment differs from the document", hint: "The bank amount was booked; the document still shows the difference." },
  read_match: { label: "AI matched a payment", hint: "The bank line named no document; the model picked one. Confirm it." },
  date: { label: "Date to confirm", hint: "The engine assumed a date or period." },
  reading: { label: "Reading to confirm", hint: "The model's reading needs a look." },
  estimate: { label: "Estimate", hint: "Booked from an estimate, not a bill." },
  quarantined: { label: "Bad input row", hint: "Not booked: fix the row in the workbook or book it by hand." },
  error: { label: "Engine could not book", hint: "Not booked, so this month should not have been published: re-run engine/run.py." },
};

/** A stable key per review item: its position in review.json (fixed for a run), kind and source. */
export function itemKey(item: ReviewItem, index: number): string {
  return `${index}:${item.kind}:${item.source_id ?? "month"}`;
}

/** The resolutions offered for an item. Ask Client is answered (change) or left waiting; everything else is
 *  approved, or changed when the source has a line the system classified (lib/changes.ts canChange). */
export function allowedActions(item: ReviewItem, sourceLines: Line[], fixed: Set<number>): Action[] {
  if (item.kind === "ask_client") return ["change", "wait"];
  return sourceLines.some((ln) => canChange(ln, fixed)) ? ["approve", "change"] : ["approve"];
}

/** Why an item is not resolved yet, or null when it is. sourceLines: the source's lines with changes
 *  applied. askClient: the Ask Client account (close.json accounts.ask_client). */
export function openReason(item: ReviewItem, res: Resolution | undefined, sourceLines: ReviewedLine[], askClient: number): string | null {
  if (!res) return "not reviewed";
  if (res.action !== "approve" && !res.note.trim()) return "needs a note";
  if (res.action === "change") {
    if (!sourceLines.some((ln) => ln.was)) return "no line was changed";
    if (item.kind === "ask_client" && sourceLines.some((ln) => ln.account === askClient)) return "still in Ask Client";
  }
  if (res.action === "wait" && item.kind !== "ask_client") return "only Ask Client items can wait";
  return null;
}

export type SignOffStatus = { total: number; resolved: number; open: { key: string; why: string }[]; unbalanced: string[]; ready: boolean };

/** Whether the month can be signed off: every review item resolved and every entry balanced. */
export function signOffStatus(review: ReviewItem[], state: ReviewState, lines: ReviewedLine[], askClient: number): SignOffStatus {
  const bySource = groupBySource(lines);
  const open = review.flatMap((item, i) => {
    const key = itemKey(item, i);
    const why = openReason(item, state.resolutions[key], bySource.get(item.source_id ?? "") ?? [], askClient);
    return why ? [{ key, why }] : [];
  });
  const bad = unbalanced(lines);
  return { total: review.length, resolved: review.length - open.length, open, unbalanced: bad, ready: open.length === 0 && bad.length === 0 };
}

/** The status of a month the firm already closed in the workbook (lib/config.ts MONTHS closedIn): every
 *  review item counts as resolved, because the workbook's Entries tab already settled it, and the month is
 *  never ready to sign, because it was signed there. No review state is read: a closed month has none. */
export function closedMonthStatus(review: ReviewItem[], lines: ReviewedLine[]): SignOffStatus {
  return { total: review.length, resolved: review.length, open: [], unbalanced: unbalanced(lines), ready: false };
}

/** Lines grouped by source id, in file order. */
export function groupBySource<T extends Line>(lines: T[]): Map<string, T[]> {
  const m = new Map<string, T[]>();
  for (const ln of lines) {
    const list = m.get(ln.source_id) ?? [];
    list.push(ln);
    m.set(ln.source_id, list);
  }
  return m;
}

/** Lines still on Ask Client after the review: they carry to next month with their question. */
export function stillAskClient<T extends Line>(lines: T[], askClient: number): T[] {
  return lines.filter((ln) => ln.account === askClient);
}
