// The one prop every section of the month gets: the month's data, the review state, and what is derived
// from them once in components/Portal.tsx (lines with changes applied, the fixed accounts, account names).
// Types only.

import type { Dispatch } from "react";
import type { BooksTabs } from "@/lib/config";
import type { ReviewState } from "@/lib/review";
import type { Act } from "@/lib/state";
import type { ChartAccount, MonthData, ReviewedLine } from "@/lib/types";

export type View = {
  data: MonthData;
  /** "May 2026", "May", and the month the closing balances carry to ("June"). */
  label: string;
  short: string;
  next: string;
  state: ReviewState;
  dispatch: Dispatch<Act>;
  /** The lines as the engine booked them, keyed (lib/changes.ts keyLines). */
  engineLines: ReviewedLine[];
  /** The lines with the accountant's changes applied: what the P&L and the sign-off use. */
  lines: ReviewedLine[];
  fixed: Set<number>;
  targets: ChartAccount[];
  names: Map<number, string>;
  /** rules.json human_decided_by ("Accountant") and the Ask Client account (1900). */
  human: string;
  askClient: number;
  /** True once signed off, or for a month closed in the workbook: every control that edits is hidden. */
  locked: boolean;
  /** The workbook tab that holds the final entries of a month the firm already closed there ("Apr
   *  Entries"); null for a month reviewed and signed here (lib/config.ts MONTHS closedIn). */
  closedIn: string | null;
  /** The workbook tabs the closed books fill (lib/config.ts MONTHS); null: nothing to download. */
  books: BooksTabs | null;
};
