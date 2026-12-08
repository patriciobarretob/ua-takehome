// One source row's decision trail (decisions.json) in plain words, step by step, each marked with who did
// it: AI (the model's reading), Vendor list, or Code; plus a You step for every line the accountant changed.
// Shown in the entry drawer of section 2 (components/Booked.tsx). Step wording comes from lib/trail.ts.

import { fmt } from "@/lib/money";
import { stepView } from "@/lib/trail";
import type { ReviewedLine } from "@/lib/types";
import { WhoBadge } from "./Badges";
import type { View } from "./view";

/** The trail of sourceId, then a You step per changed line of the entry. */
export function Trail({ v, sourceId, changed }: { v: View; sourceId: string; changed: ReviewedLine[] }) {
  const steps = (v.data.decisions[sourceId]?.trail ?? []).map((s) => stepView(s, v.names));
  if (!steps.length && !changed.length) {
    return <p className="muted small">A month-end entry with no source row: its Reason shows the math.</p>;
  }
  return (
    <ol className="trail" aria-label={`How ${sourceId} was decided`}>
      {steps.map((s, i) => (
        <li key={i} className={`t-${s.actor}`}>
          <WhoBadge who={s.actor} />
          <span className="stage">{s.stage}</span>
          <div>
            <div>{s.head}</div>
            {s.details.length ? <ul>{s.details.map((d, j) => <li key={j}>{d}</li>)}</ul> : null}
          </div>
        </li>
      ))}
      {changed.map((l) => (
        <li key={l.key} className="t-you">
          <WhoBadge who="you" />
          <span className="stage">Review</span>
          <div>
            Moved {fmt(l.debit ?? l.credit)} from {l.was!.account} {l.was!.account_name} to {l.account} {l.account_name}:{" "}
            {v.state.changes[l.key]?.note}
          </div>
        </li>
      ))}
    </ol>
  );
}
