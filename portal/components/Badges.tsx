// Small labels that say who did what, used across the page so the AI step, the code steps and the
// accountant's steps always look different: AI (the model read a description), Vendor list (a known vendor
// tagged in code, no model), Code (matching, rules, corrections, dates, math) and You (the accountant).

import { words } from "@/lib/format";
import type { Actor } from "@/lib/trail";
import type { Line } from "@/lib/types";

export type Who = Actor | "you";

const WHO_LABELS: Record<Who, string> = { ai: "AI", alias: "Vendor list", code: "Code", you: "You" };
const WHO_TITLES: Record<Who, string> = {
  ai: "The model read a messy description or message and picked a tag from a closed list. It never picks an account.",
  alias: "A known vendor, tagged by the vendor list in code. No model involved.",
  code: "Done by code: matching, firm rules, corrections, dates and all the math.",
  you: "Your decision at review.",
};

/** Who did a step. */
export function WhoBadge({ who }: { who: Who }) {
  return <span className={`badge b-${who}`} title={WHO_TITLES[who]}>{WHO_LABELS[who]}</span>;
}

/** A line's Decided By. The human label (Accountant) is styled as the accountant's, Ask Client as open. */
export function DecidedBy({ by, human }: { by: string; human: string }) {
  const cls = by === human ? "b-you" : by === "Ask Client" ? "b-ask" : "b-decider";
  return <span className={`badge ${cls}`}>{by}</span>;
}

/** What read a line's row, with the tag it gave: nothing when no reading was needed. */
export function ReadBy({ line }: { line: Pick<Line, "read_by" | "tag"> }) {
  if (!line.read_by) return null;
  const who: Who = line.read_by === "model" ? "ai" : "alias";
  return (
    <span className={`badge b-${who}`} title={WHO_TITLES[who]}>
      {who === "ai" ? "AI read" : "Vendor list"}
      {line.tag ? `: ${words(line.tag)}` : ""}
    </span>
  );
}
