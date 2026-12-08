// Small labels that say who did what, used across the page so the AI step, the code steps and the
// accountant's steps always look different: AI (the model read a description), Vendor list (a known vendor
// tagged in code, no model), Code (matching, rules, corrections, dates, math) and You (the accountant).
// Every badge explains itself in a tooltip from lib/glossary.ts (components/Tip.tsx); badges take no Tab
// stop, since they repeat on every booked row.

import type { ReactNode } from "react";
import { words } from "@/lib/format";
import { GLOSSARY } from "@/lib/glossary";
import type { Actor } from "@/lib/trail";
import type { Line } from "@/lib/types";
import { Tip } from "./Tip";

export type Who = Actor | "you";

const WHO_LABELS: Record<Who, string> = { ai: "AI", alias: "Vendor list", code: "Code", you: "You" };

/** A badge with its glossary meaning as a hover tooltip. */
function Badge({ cls, term, children }: { cls: string; term: string; children: ReactNode }) {
  const text = GLOSSARY[term];
  const badge = <span className={`badge ${cls}`}>{children}</span>;
  return text ? <Tip text={text} focusable={false}>{badge}</Tip> : badge;
}

/** Who did a step. */
export function WhoBadge({ who }: { who: Who }) {
  return <Badge cls={`b-${who}`} term={WHO_LABELS[who]}>{WHO_LABELS[who]}</Badge>;
}

/** A line's Decided By, with what it means in a tooltip. The human label (Accountant) is styled as the
 *  accountant's, Ask Client as open. */
export function DecidedBy({ by, human }: { by: string; human: string }) {
  const cls = by === human ? "b-you" : by === "Ask Client" ? "b-ask" : "b-decider";
  return <Badge cls={cls} term={by}>{by}</Badge>;
}

/** What read a line's row, with the tag it gave: nothing when no reading was needed. */
export function ReadBy({ line }: { line: Pick<Line, "read_by" | "tag"> }) {
  if (!line.read_by) return null;
  const who: Who = line.read_by === "model" ? "ai" : "alias";
  return (
    <Badge cls={`b-${who}`} term={WHO_LABELS[who]}>
      {who === "ai" ? "AI read" : "Vendor list"}
      {line.tag ? `: ${words(line.tag)}` : ""}
    </Badge>
  );
}
