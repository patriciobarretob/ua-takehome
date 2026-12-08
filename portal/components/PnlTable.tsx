// Section 4, the P&L: this month computed live in the browser from the entries and your changes
// (lib/pnl.ts, which mirrors engine/pnl.py), next to the prior month's published P&L. It opens folded to
// its totals (income, cost of goods sold, gross profit, expenses, net income); each section opens to its
// accounts, and "Only what you changed" shows just the account lines your changes moved, marked with what
// the engine had. Accounts with no activity in either month are left out.

import { useState } from "react";
import { fmt } from "@/lib/money";
import { TOTAL_LABELS } from "@/lib/pnl";
import type { Pnl, PnlRow } from "@/lib/types";
import { Term } from "./Tip";
import type { View } from "./view";

/** Section 4. pnl: this month live (with changes); prior: the prior month's published P&L, if any. */
export function PnlTable({ v, pnl, prior }: { v: View; pnl: Pnl; prior: { short: string; pnl: Pnl } | null }) {
  const [open, setOpen] = useState<Record<string, boolean>>({});
  const [onlyChanged, setOnlyChanged] = useState(false);
  const before = new Map(prior?.pnl.rows.map((r) => [r.label, r.amount ?? 0]) ?? []);
  const engine = new Map(v.data.pnl.rows.map((r) => [r.label, r.amount ?? 0]));
  const quiet = (r: PnlRow) => r.account != null && !r.amount && !before.get(r.label);
  const rows = pnl.rows.filter((r) => !quiet(r));
  const moved = (r: PnlRow) => r.amount != null && r.amount !== (engine.get(r.label) ?? 0);
  const anyMoved = rows.some(moved);
  // The section headings (rows with no amount), for Open all / Fold all.
  const headings = rows.filter((r) => r.amount == null).map((r) => r.label);
  const allOpen = headings.every((h) => open[h]);
  const cols = prior ? 4 : 2;
  // How many account rows sit under each heading (shown on the folded heading).
  const counts: Record<string, number> = {};
  let under: string | null = null;
  for (const r of rows) {
    if (r.amount == null) under = r.label;
    else if (r.account != null && under) counts[under] = (counts[under] ?? 0) + 1;
  }

  // Each account row belongs to the heading above it; a total row closes the section.
  let section: string | null = null;
  const body = rows.map((r) => {
    if (r.amount == null) {
      section = r.label;
      return (
        <tr key={r.label} className="section-head">
          <th colSpan={cols}>
            <button type="button" className="fold-btn" aria-expanded={!!open[r.label]} onClick={() => setOpen({ ...open, [r.label]: !open[r.label] })}>
              <span aria-hidden>{open[r.label] ? "▾" : "▸"}</span> {r.label} <span className="muted small">{counts[r.label] ?? 0} accounts</span>
            </button>
          </th>
        </tr>
      );
    }
    const isTotal = TOTAL_LABELS.has(r.label);
    if (isTotal) section = null;
    else if (onlyChanged ? !moved(r) : !(section && open[section])) return null;
    const was = engine.get(r.label) ?? 0;
    const changed = moved(r);
    const p = before.get(r.label) ?? 0;
    return (
      <tr key={r.label} className={isTotal ? "total" : undefined}>
        <th scope="row">{r.label === "Net Income" ? <Term term="Net income">Net Income</Term> : r.label}</th>
        {prior ? <td className="num muted">{fmt(p)}</td> : null}
        <td className={`num${changed ? " you" : ""}`}>
          {fmt(r.amount)}
          {changed ? <div className="was">was {fmt(was)}</div> : null}
        </td>
        {prior ? <td className="num muted">{fmt(Math.round((r.amount! - p) * 100) / 100)}</td> : null}
      </tr>
    );
  });

  return (
    <section id="pnl" className="panel" tabIndex={-1}>
      <h2>
        <span className="n">4</span>P&amp;L{prior ? `: ${v.short} vs ${prior.short}` : ""}
        <span className="muted small">net income {fmt(pnl.totals["Net Income"])}</span>
      </h2>
      <div className="toolbar">
        <button type="button" onClick={() => setOpen(Object.fromEntries(headings.map((h) => [h, !allOpen])))}>
          {allOpen ? "Fold all sections" : "Open all sections"}
        </button>
        <label className={`check${anyMoved ? "" : " muted"}`}>
          <input type="checkbox" checked={onlyChanged} disabled={!anyMoved} onChange={(e) => setOnlyChanged(e.target.checked)} />
          Only lines your changes moved{anyMoved ? "" : " (none yet)"}
        </label>
      </div>
      <table className="pnl">
        <thead>
          <tr>
            <th />
            {prior ? <th className="num">{prior.short}</th> : null}
            <th className="num">{v.short}</th>
            {prior ? <th className="num">Change</th> : null}
          </tr>
        </thead>
        <tbody>{body}</tbody>
      </table>
    </section>
  );
}
