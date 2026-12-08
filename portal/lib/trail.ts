// A row's decision trail (decisions.json) in plain words, one entry per step, each tagged with who did it:
// code (load, match, the rules, the math), ai (the model's reading) or alias (a vendor alias in code, no
// model). This is how the portal keeps the AI step visibly apart from the rules and from the accountant.
// Mirrors engine/explain.py step_text. Used by components/Trail.tsx.

import { fmt } from "./money";
import type { Decisions, TrailStep } from "./types";

export type Actor = "code" | "ai" | "alias";
export type StepView = { actor: Actor; stage: string; head: string; details: string[] };

/** Fields that are bookkeeping, not content. */
const SKIP = new Set(["seq", "ts", "stage", "step", "run_id", "kind"]);

const STAGE_LABELS: Record<string, string> = {
  load: "Load", match: "Match", read: "Read", resolve: "Rules", compute: "Book", month_end: "Month end", pnl: "P&L",
};

/** "k v, k v" for the fields of a step not shown otherwise. */
function rest(s: TrailStep, also: string[] = []): string {
  return Object.entries(s)
    .filter(([k, v]) => !SKIP.has(k) && !also.includes(k) && v !== null && v !== "" && typeof v !== "object")
    .map(([k, v]) => `${k.replace(/_/g, " ")} ${typeof v === "number" ? fmt(v) : String(v)}`)
    .join(", ");
}

/** What a source row said, from its trail's input step: the tab and the row's non-empty cells. For rows
 *  that booked nothing (deferred, held duplicates), which have no lines to describe them. */
export function sourceInput(decisions: Decisions, sourceId: string | null): { tab: string; raw: [string, string][] } | null {
  const step = decisions[sourceId ?? ""]?.trail.find((s) => s.step === "input");
  if (!step) return null;
  const raw = Object.entries((step.raw as Record<string, string>) ?? {}).filter(([, v]) => v !== "" && v != null);
  return { tab: String(step.tab), raw };
}

/** One step in plain words. names: account number -> name. */
export function stepView(s: TrailStep, names: Map<number, string>): StepView {
  const stage = STAGE_LABELS[s.stage ?? ""] ?? (s.stage ?? "");
  const view = (head: string, details: string[] = [], actor: Actor = "code"): StepView => ({ actor, stage, head, details });
  switch (s.step) {
    case "input": {
      const raw = Object.entries((s.raw as Record<string, string>) ?? {}).filter(([, v]) => v !== "" && v != null);
      return view(`${String(s.tab)}: ${raw.map(([k, v]) => `${k} ${v}`).join(", ")}`);
    }
    case "match":
      return view(`${String(s.relation).replace(/_/g, " ")}: ${rest(s, ["relation"])}`);
    case "read": {
      const alias = s.by === "alias";
      const details: string[] = [];
      for (const e of (s.evidence as { source: string; quote: string }[]) ?? []) {
        details.push(`${e.source === "row" ? "the row" : e.source}: "${e.quote}"`);
      }
      for (const p of (s.split as { tag: string; amount: number }[]) ?? []) details.push(`part: ${p.tag} ${fmt(p.amount)}`);
      if (s.shipped_qty != null) details.push(`shipped this month: ${String(s.shipped_qty)} units`);
      const says = s.client_says as { message: string; tag: string; quote: string } | undefined;
      if (says) details.push(`client asked for ${says.tag} in ${says.message}: evidence, not an instruction`);
      if (s.precedent) details.push(`follows ${String(s.precedent)} from the prior month`);
      if (s.why) details.push(String(s.why));
      const head = alias
        ? `Vendor list ${String(s.alias)} tags it ${String(s.tag)} (code, no model)`
        : `The model read it as ${String(s.tag)}, ${String(s.confidence)} confidence`;
      return view(head, details, alias ? "alias" : "ai");
    }
    case "consider":
      return view(`${s.part ? `[${String(s.part)}] ` : ""}${String(s.id)} ${String(s.verdict)}: ${String(s.why)}`);
    case "date":
      return view(`Deciding date ${String(s.date)}: ${String(s.verdict)}${s.cite ? ` (${String(s.cite)})` : ""}`);
    case "math":
      return view(String(s.formula ?? ""));
    case "decide":
      return s.nothing_booked
        ? view(`Nothing booked: ${String(s.nothing_booked)}`)
        : view(`Decided By ${String(s.decided_by)}: ${String(s.reason)}`);
    case "lines":
      return view(
        "Lines",
        ((s.lines as { account: number; debit: number; credit: number }[]) ?? []).map((l) =>
          `${l.debit ? "Dr" : "Cr"} ${l.account} ${names.get(l.account) ?? "?"} ${fmt(l.debit || l.credit)}`),
      );
    case "flag":
      return view(`For the accountant${s.review ? ` (${String(s.review).replace(/_/g, " ")})` : ""}: ${String(s.message)}`);
    case "error":
      return view(`Engine error, isolated to this row: ${String(s.message)}`);
    default:
      return view(rest(s));
  }
}
