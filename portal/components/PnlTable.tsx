// Section 4, the P&L: this month computed live in the browser from the entries and your changes
// (lib/pnl.ts, which mirrors engine/pnl.py), next to the prior month's published P&L. A cell your changes
// moved is marked and says what the engine had. Accounts with no activity in either month are left out.

import { fmt } from "@/lib/money";
import { TOTAL_LABELS } from "@/lib/pnl";
import type { Pnl, PnlRow } from "@/lib/types";
import type { View } from "./view";

/** Section 4. pnl: this month live (with changes); prior: the prior month's published P&L, if any. */
export function PnlTable({ v, pnl, prior }: { v: View; pnl: Pnl; prior: { short: string; pnl: Pnl } | null }) {
  const before = new Map(prior?.pnl.rows.map((r) => [r.label, r.amount ?? 0]) ?? []);
  const engine = new Map(v.data.pnl.rows.map((r) => [r.label, r.amount ?? 0]));
  const quiet = (r: PnlRow) => r.account != null && !r.amount && !before.get(r.label);
  const rows = pnl.rows.filter((r) => !quiet(r));
  const moved = pnl.rows.some((r) => r.amount != null && r.amount !== engine.get(r.label));
  return (
    <section id="pnl" className="panel">
      <h2>
        <span className="n">4</span>P&amp;L{prior ? `: ${v.short} vs ${prior.short}` : ""}
        <span className="muted small">net income {fmt(pnl.totals["Net Income"])}</span>
      </h2>
      {moved ? <p className="small"><span className="badge b-you">You</span> marked cells moved because of your changes.</p> : null}
      <table className="pnl">
        <thead>
          <tr>
            <th />
            {prior ? <th className="num">{prior.short}</th> : null}
            <th className="num">{v.short}</th>
            {prior ? <th className="num">Change</th> : null}
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => {
            if (r.amount == null) {
              return <tr key={r.label} className="section-head"><th colSpan={prior ? 4 : 2}>{r.label}</th></tr>;
            }
            const was = engine.get(r.label) ?? 0;
            const changed = r.amount !== was;
            const p = before.get(r.label) ?? 0;
            return (
              <tr key={r.label} className={TOTAL_LABELS.has(r.label) ? "total" : undefined}>
                <th scope="row">{r.label}</th>
                {prior ? <td className="num muted">{fmt(p)}</td> : null}
                <td className={`num${changed ? " you" : ""}`} title={changed ? `engine booked ${fmt(was)}` : undefined}>
                  {fmt(r.amount)}
                  {changed ? <div className="was">was {fmt(was)}</div> : null}
                </td>
                {prior ? <td className="num muted">{fmt(Math.round((r.amount - p) * 100) / 100)}</td> : null}
              </tr>
            );
          })}
        </tbody>
      </table>
    </section>
  );
}
