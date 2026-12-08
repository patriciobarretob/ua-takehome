// One plain sentence per review item: what happened and why it is on the reviewer's desk, in words a
// reviewer reads at a glance ("Ships Jun 1, so its 2,160.00 is booked in June 2026, not in May 2026"). The
// engine's own message, with its rule ids and ISO dates, stays available under the card's Details. Built only
// from what the engine published: the review item, the source's journal lines, and the row's decision trail
// (decisions.json: the input row, the date step, the match step). Pure; tested by lib/plain.test.ts.

import { canChange } from "./changes";
import { monthLabel, shortDate, words } from "./format";
import { fmt, sum } from "./money";
import type { Decisions, Line, ReviewItem, TrailStep } from "./types";

/** What the sentence is built from. lines: the source's lines as the engine booked them; names: account
 *  number -> name; fixed: accounts no review may change (lib/changes.ts fixedAccounts); month: "May". */
export type PlainContext = {
  lines: Line[];
  decisions: Decisions;
  names: Map<number, string>;
  fixed: Set<number>;
  month: string;
  label: string;
};

/** Input columns that can be the deciding date of a row, and the verb that says what happened then. The
 *  engine decides the month by ship date, received date or service period (CLAUDE.md "Dates decide the
 *  month"); the date step names the date, and the column holding it names the event. */
const DATE_VERBS: Record<string, string> = {
  "Ship Date": "Ships",
  "Received or Period": "Received",
  "Invoice Date": "Invoiced",
  "Bill Date": "Billed",
  Date: "Dated",
};

/** The first trail step of a kind for a source, or undefined. */
function step(decisions: Decisions, id: string | null, kind: string): TrailStep | undefined {
  return decisions[id ?? ""]?.trail.find((s) => s.step === kind);
}

/** The source row's cells (the trail's input step), or {}. */
function raw(decisions: Decisions, id: string | null): Record<string, string> {
  return (step(decisions, id, "input")?.raw as Record<string, string>) ?? {};
}

/** "Owner Draws and Contributions (3000)". */
function account(n: number, names: Map<number, string>): string {
  return `${names.get(n) ?? "account"} (${n})`;
}

/** The sentence for one review item. Falls back to the engine's message for a kind with no plain form, so
 *  nothing is ever hidden. */
export function plainSentence(item: ReviewItem, ctx: PlainContext): string {
  const { lines, decisions, names, fixed } = ctx;
  const id = item.source_id;
  // The line the engine classified (not a settlement or a fixed account such as Checking or Credit Card).
  const classified = lines.find((l) => canChange(l, fixed));

  switch (item.kind) {
    case "ask_client": {
      // Both lines of an Ask Client entry carry the same amount; the row's description says what it was.
      const amt = lines[0]?.debit ?? lines[0]?.credit ?? Number(raw(decisions, id).Amount ?? 0);
      return `${fmt(amt)} from "${lines[0]?.description ?? id}": nothing on the row, the documents or the messages says what it is, so it waits in Ask Client until the client answers.`;
    }
    case "message_conflict": {
      const rule = /;\s*([RC]-\d+)\b/.exec(item.message)?.[1];
      const booked = classified ? account(classified.account, names) : "its rule account";
      const asked = item.asked_account != null ? account(item.asked_account, names) : words(item.asked_tag);
      return `The client asked for ${asked}; ${rule ? `firm rule ${rule}` : "a firm rule"} books it to ${booked}, so the rule was followed. Keep it, or change the account.`;
    }
    case "partial": {
      // "20 of 60 units (600.00) not shipped yet": the engine names what did not ship and the total.
      const m = /(\d+) of (\d+) units/.exec(item.message);
      const booked = sum(lines.filter((l) => l.credit != null && canChange(l, fixed)).map((l) => l.credit));
      if (!m) return item.message;
      const [notShipped, total] = [Number(m[1]), Number(m[2])];
      return `${total - notShipped} of ${total} units shipped in ${ctx.month}: ${fmt(booked)} is ${ctx.month} income, and the other ${fmt(item.not_booked)} is booked when the rest ships.`;
    }
    case "deferred": {
      const date = String(step(decisions, id, "date")?.date ?? "");
      const row = raw(decisions, id);
      const col = Object.keys(DATE_VERBS).find((c) => row[c] === date);
      const amt = row.Amount ? `its ${fmt(Number(row.Amount))}` : "it";
      const when = item.month ? monthLabel(item.month) : "a later month";
      return date
        ? `${col ? DATE_VERBS[col] : "Dated"} ${shortDate(date)}, so ${amt} is booked in ${when}, not in ${ctx.label}.`
        : `Belongs to ${when}, so it is not booked in ${ctx.label}.`;
    }
    case "match": {
      const m = step(decisions, id, "match");
      if (m?.relation === "duplicate_of") {
        return `Same bill as ${String(m.of)} (${String(m.basis)}). Held, so it is not booked twice; confirm with the vendor.`;
      }
      if (m?.relation === "duplicate_charge_of") {
        return `Repeats ${String(m.of)}: an identical charge on the same day.${classified ? ` Booked to ${account(classified.account, names)}.` : ""}`;
      }
      return item.message;
    }
    default:
      return item.message;
  }
}

/** Review kinds a reviewer confirms rather than decides: the engine followed a clear rule (a date, a
 *  shipped quantity, a duplicate match), so these can be approved together (components/NeedsYou.tsx). Every
 *  other kind, including any new one, needs a decision of its own. */
export const ROUTINE_KINDS = new Set(["deferred", "partial", "match"]);
