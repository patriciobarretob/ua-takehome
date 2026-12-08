// Balance tables: what was carried in from the prior month's Open Items (section 1) and what carries to the
// next month (section 5). The subledgers list their references; the single balances (checking, card, loan,
// gift cards) are one number each. Reads close.json opening and closing.

import { count } from "@/lib/format";
import { fmt, sum } from "@/lib/money";
import type { Closing, OpenItem, Opening } from "@/lib/types";

/** One reference of a subledger. who: the counterparty (opening only); months: a prepaid's months left. */
type Ref = { ref: string; amount: number; who?: string; months?: number };
export type BalanceRow = { label: string; amount: number; refs?: Ref[] };

/** Subledgers in Open Items order: [field, label]. */
const SUBLEDGERS: [keyof Opening & keyof Closing, string][] = [
  ["open_bills", "Open bills"],
  ["open_invoices", "Open invoices"],
  ["payouts_in_transit", "Store payouts in transit"],
  ["accrued_electric", "Accrued electric"],
  ["prepaids", "Prepaids"],
];
const SINGLES: [keyof Opening & keyof Closing, string][] = [
  ["checking", "Checking"],
  ["card", "Credit card"],
  ["loan", "Equipment loan"],
  ["gift_cards", "Gift cards outstanding"],
];

/** A subledger row: its references and their total. */
function group(label: string, refs: Ref[]): BalanceRow {
  return { label, amount: sum(refs.map((r) => r.amount)), refs };
}

/** close.json opening (Open Items of the prior month end) as rows. */
export function openingRows(o: Opening): BalanceRow[] {
  return [
    ...SUBLEDGERS.map(([field, label]) =>
      group(label, Object.values(o[field] as Record<string, OpenItem>).map((i) => ({
        ref: i.ref,
        amount: i.amount,
        who: i.who,
        months: i.months_left,
      })))),
    ...SINGLES.map(([field, label]) => ({ label, amount: o[field] as number })),
  ];
}

/** close.json closing (this month end, the engine's roll-forward) as rows. */
export function closingRows(c: Closing): BalanceRow[] {
  return [
    ...SUBLEDGERS.map(([field, label]) =>
      group(label, Object.entries(c[field] as Record<string, number>).map(([ref, amount]) => ({
        ref,
        amount,
        months: field === "prepaids" ? c.prepaid_months_left[ref] : undefined,
      })))),
    ...SINGLES.map(([field, label]) => ({ label, amount: c[field] as number })),
  ];
}

/** The rows as a table; each subledger lists its references under its label. */
export function Balances({ rows }: { rows: BalanceRow[] }) {
  return (
    <table className="balances">
      <tbody>
        {rows.map((r) => (
          <tr key={r.label}>
            <th scope="row">
              {r.label}
              {r.refs?.length ? (
                <div className="refs">
                  {r.refs.map((x) => (
                    <span key={x.ref} title={x.who}>
                      {x.ref} {fmt(x.amount)}{x.months != null ? ` (${count(x.months, "month")} left)` : ""}
                    </span>
                  ))}
                </div>
              ) : null}
            </th>
            <td className="num">{fmt(r.amount)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
