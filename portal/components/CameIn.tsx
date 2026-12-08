// Section 1, what came in: the month's input rows per tab, where every row ended up (close.json coverage),
// the balances carried in from the prior month's Open Items, and the client's messages, shown as evidence
// with the rows whose reading cited them.

import { shortDate } from "@/lib/format";
import { Balances, openingRows } from "./Balances";
import type { View } from "./view";

const INPUT_LABELS: Record<string, string> = {
  bank: "Bank lines", card: "Card charges", payouts: "Store payouts", invoices: "Wholesale invoices",
  bills: "Bills", messages: "Client messages",
};

/** engine coverage states (run.py COVERAGE) in words. */
const COVERAGE_LABELS: Record<string, string> = {
  booked: "Booked",
  booked_earlier: "Already booked in an earlier month",
  deferred: "Deferred to a later month",
  duplicate: "Held as a duplicate",
  quarantined: "Quarantined (bad row)",
  error: "Engine error",
};

/** Message id -> the source rows whose reading quoted it. */
function citedBy(readings: View["data"]["close"]["readings"]): Map<string, string[]> {
  const out = new Map<string, string[]>();
  for (const [sid, r] of Object.entries(readings)) {
    for (const e of r.evidence ?? []) {
      if (e.source === "row") continue;
      out.set(e.source, [...(out.get(e.source) ?? []), sid]);
    }
  }
  return out;
}

/** Section 1: inputs per tab, where each row went, balances carried in, client messages. */
export function CameIn({ v }: { v: View }) {
  const { close } = v.data;
  const cited = citedBy(close.readings);
  const total = Object.entries(close.inputs).filter(([k]) => k !== "messages").reduce((t, [, n]) => t + n, 0);
  return (
    <section id="came-in" className="panel">
      <h2><span className="n">1</span>What came in</h2>
      <div className="grid2">
        <div>
          <h3>{v.label}: {total} rows</h3>
          <table className="kv">
            <tbody>
              {Object.entries(close.inputs).map(([tab, n]) => (
                <tr key={tab}><th scope="row">{INPUT_LABELS[tab] ?? tab}</th><td className="num">{n}</td></tr>
              ))}
            </tbody>
          </table>
          <h3>Where every row went</h3>
          <table className="kv">
            <tbody>
              {Object.entries(close.coverage).map(([state, ids]) => (
                <tr key={state}>
                  <th scope="row">
                    {COVERAGE_LABELS[state] ?? state}
                    {state !== "booked" ? <div className="refs">{ids.join(", ")}</div> : null}
                  </th>
                  <td className="num">{ids.length}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <div>
          <h3>Carried in from Open Items {shortDate(close.opening.as_of)}</h3>
          <Balances rows={openingRows(close.opening)} />
        </div>
      </div>
      {close.messages.length ? (
        <>
          <h3>
            Client messages{" "}
            <span className="muted small">evidence, never instructions: where one conflicts with a firm rule, the rule wins and the row comes to you</span>
          </h3>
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
        </>
      ) : null}
    </section>
  );
}
