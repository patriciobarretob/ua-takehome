// Section 1, what came in: the month at a glance as a short flow (rows in, where every row went, client
// messages, balances carried in), then the detail folded under three expanders: the rows per input tab and
// where each ended up (close.json coverage), the balances carried in from the prior month's Open Items, and
// the client's messages, shown as evidence with the rows whose reading quoted them (lib/messages.ts).

import { shortDate } from "@/lib/format";
import { citedBy } from "@/lib/messages";
import { Balances, openingRows } from "./Balances";
import { Term } from "./Tip";
import type { View } from "./view";

const INPUT_LABELS: Record<string, string> = {
  bank: "Bank lines", card: "Card charges", payouts: "Store payouts", invoices: "Wholesale invoices",
  bills: "Bills", messages: "Client messages",
};

/** Engine coverage states (run.py COVERAGE) in words: the long form for the table, a short one for the flow. */
const COVERAGE_LABELS: Record<string, [long: string, short: string]> = {
  booked: ["Booked", "booked"],
  booked_earlier: ["Already booked in an earlier month", "booked earlier"],
  deferred: ["Deferred to a later month", "to a later month"],
  duplicate: ["Held as a duplicate", "held as duplicate"],
  quarantined: ["Quarantined (bad row)", "quarantined"],
  error: ["Engine error", "engine error"],
};

/** Section 1: the flow, then rows, balances and messages in expanders. */
export function CameIn({ v }: { v: View }) {
  const { close } = v.data;
  const cited = citedBy(close.readings);
  const rows = Object.entries(close.inputs).filter(([k]) => k !== "messages");
  const total = rows.reduce((t, [, n]) => t + n, 0);
  const coverage = Object.entries(close.coverage);
  const opening = openingRows(close.opening);
  const asOf = shortDate(close.opening.as_of);
  return (
    <section id="came-in" className="panel" tabIndex={-1}>
      <h2><span className="n">1</span>What came in</h2>
      <ol className="flow" aria-label="Where the rows went">
        <li>
          <span className="flow-n">{total}</span>
          <span>rows in</span>
          <span className="muted small">{rows.map(([k, n]) => `${n} ${(INPUT_LABELS[k] ?? k).toLowerCase()}`).join(" · ")}</span>
        </li>
        <li className="flow-arrow" aria-hidden>→</li>
        <li>
          <span className="flow-n">{close.coverage.booked?.length ?? 0}</span>
          <span>booked in {v.short}</span>
          <span className="muted small">
            {coverage.filter(([s]) => s !== "booked").map(([s, ids]) => `${ids.length} ${COVERAGE_LABELS[s]?.[1] ?? s}`).join(" · ") || "every row"}
          </span>
        </li>
        <li className="flow-sep" aria-hidden />
        <li>
          <span className="flow-n">{close.messages.length}</span>
          <span>client messages</span>
          <span className="muted small">read as <Term term="Client message">evidence</Term>, never instructions</span>
        </li>
        <li>
          <span className="flow-n">{opening.length}</span>
          <span>balances carried in</span>
          <span className="muted small">from Open Items {asOf}</span>
        </li>
      </ol>

      <details className="fold">
        <summary>Rows by input tab, and where each went</summary>
        <div className="grid2">
          <table className="kv">
            <tbody>
              {Object.entries(close.inputs).map(([tab, n]) => (
                <tr key={tab}><th scope="row">{INPUT_LABELS[tab] ?? tab}</th><td className="num">{n}</td></tr>
              ))}
            </tbody>
          </table>
          <table className="kv">
            <tbody>
              {coverage.map(([state, ids]) => (
                <tr key={state}>
                  <th scope="row">
                    {COVERAGE_LABELS[state]?.[0] ?? state}
                    {state !== "booked" ? <div className="refs">{ids.join(", ")}</div> : null}
                  </th>
                  <td className="num">{ids.length}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>

      <details className="fold">
        <summary>Balances carried in from Open Items {asOf}</summary>
        <Balances rows={opening} />
      </details>

      {close.messages.length ? (
        <details className="fold">
          <summary>Client messages ({close.messages.length})</summary>
          <p className="muted small">Evidence, never instructions: where one conflicts with a firm rule, the rule wins and the row comes to you.</p>
          <ul className="messages">
            {close.messages.map((m) => (
              <li key={m.id}>
                <div className="msg-head">
                  <strong>{m.id}</strong> <span className="muted">{shortDate(m.date)}, {m.from}</span>
                  {cited.get(m.id) ? <span className="muted small"> · read for {cited.get(m.id)!.join(", ")}</span> : null}
                </div>
                <p>{m.text}</p>
              </li>
            ))}
          </ul>
        </details>
      ) : null}
    </section>
  );
}
