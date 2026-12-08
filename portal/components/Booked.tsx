// Section 2, what the system booked and why: every journal entry of the month, filterable by who decided
// it (AI read, vendor list, each Decided By, changed by you). An entry opens to its lines (account, debit,
// credit, Decided By, Reason) and its decision trail. A line the system classified can be moved to another
// account here; cash, card and the rolled-forward balances cannot (lib/changes.ts canChange).

import { useState } from "react";
import { canChange } from "@/lib/changes";
import { shortDate } from "@/lib/format";
import { fmt, sum } from "@/lib/money";
import type { ReviewedLine } from "@/lib/types";
import { DecidedBy, ReadBy, WhoBadge, type Who } from "./Badges";
import { ChangeForm } from "./ChangeLine";
import { Trail } from "./Trail";
import type { View } from "./view";

type Entry = { id: string; lines: ReviewedLine[] };
type Filter = { id: string; label: string; who?: Who; test: (e: Entry) => boolean };

/** Decided By values in the order the firm reads them (precedence, then the rest). */
const DECIDER_ORDER = ["Correction", "Rule", "Tag", "Computation", "Ask Client"];

/** Lines grouped into entries, in file order. */
function groupEntries(lines: ReviewedLine[]): Entry[] {
  const out: Entry[] = [];
  const at = new Map<string, Entry>();
  for (const ln of lines) {
    let e = at.get(ln.entry);
    if (!e) {
      e = { id: ln.entry, lines: [] };
      at.set(ln.entry, e);
      out.push(e);
    }
    e.lines.push(ln);
  }
  return out;
}

/** The filter chips: who read the row, then each Decided By the engine used, then the accountant. */
function filters(engineLines: ReviewedLine[]): Filter[] {
  const used = new Set(engineLines.map((l) => l.decided_by));
  const deciders = [...DECIDER_ORDER.filter((d) => used.has(d)), ...[...used].filter((d) => !DECIDER_ORDER.includes(d))];
  return [
    { id: "all", label: "All", test: () => true },
    { id: "ai", label: "AI read", who: "ai", test: (e) => e.lines.some((l) => l.read_by === "model") },
    { id: "alias", label: "Vendor list", who: "alias", test: (e) => e.lines.some((l) => l.read_by === "alias") },
    ...deciders.map((d): Filter => ({ id: d, label: d, test: (e) => e.lines.some((l) => l.decided_by === d) })),
    { id: "you", label: "Changed by you", who: "you", test: (e) => e.lines.some((l) => l.was) },
  ];
}

/** Section 2: the legend of who did what, the filter chips, and every entry of the month. */
export function Booked({ v }: { v: View }) {
  const [filter, setFilter] = useState("all");
  const entries = groupEntries(v.lines);
  const chips = filters(v.engineLines).map((f) => ({ ...f, n: entries.filter(f.test).length }));
  const active = chips.find((c) => c.id === filter) ?? chips[0];
  const shown = entries.filter(active.test);
  return (
    <section id="booked" className="panel">
      <h2><span className="n">2</span>What the system booked, and why</h2>
      <p className="legend">
        <span><WhoBadge who="ai" /> read a description or message and gave it a tag from a closed list, never an account</span>
        <span><WhoBadge who="alias" /> known vendor, tagged in code</span>
        <span><WhoBadge who="code" /> matching, firm rules, corrections, dates and all the math</span>
        {/* A month closed in the workbook cannot be changed here, so it has no "you" in its legend. */}
        {v.closedIn ? null : <span><WhoBadge who="you" /> your changes</span>}
      </p>
      <div className="chips" role="group" aria-label="Filter entries">
        {chips.filter((c) => c.n > 0 || c.id === "all").map((c) => (
          <button key={c.id} type="button" className="chip" aria-pressed={c.id === active.id} onClick={() => setFilter(c.id)}>
            {c.label} <span className="muted">{c.n}</span>
          </button>
        ))}
      </div>
      <div className="entries">
        <div className="entry-row entry-head" aria-hidden>
          <span>Date</span><span>Source</span><span>Description</span><span className="num">Amount</span><span>Decided by</span>
        </div>
        {shown.map((e) => <EntryRow key={e.id} v={v} e={e} />)}
      </div>
    </section>
  );
}

/** One entry: a summary row that opens to the lines and the trail. */
function EntryRow({ v, e }: { v: View; e: Entry }) {
  const first = e.lines[0];
  const deciders = [...new Set(e.lines.map((l) => l.decided_by))];
  const read = e.lines.find((l) => l.read_by);
  const changed = e.lines.filter((l) => l.was);
  return (
    <details className={`entry${changed.length ? " changed" : ""}`}>
      <summary className="entry-row">
        <span className="muted">{shortDate(first.date)}</span>
        <span><strong>{first.source_id}</strong> <span className="muted small">{first.source_tab}</span></span>
        <span className="desc">{first.description}</span>
        <span className="num">{fmt(sum(e.lines.map((l) => l.debit)))}</span>
        <span className="badges">
          {deciders.map((d) => <DecidedBy key={d} by={d} human={v.human} />)}
          {read ? <ReadBy line={read} /> : null}
        </span>
      </summary>
      <div className="entry-body">
        <table className="lines">
          <thead>
            <tr><th>Account</th><th className="num">Debit</th><th className="num">Credit</th><th>Decided by</th><th>Reason</th><th /></tr>
          </thead>
          <tbody>
            {e.lines.map((l) => <LineRow key={l.key} v={v} line={l} />)}
          </tbody>
        </table>
        <Trail v={v} sourceId={first.source_id} changed={changed} />
      </div>
    </details>
  );
}

/** One line, with Change (or Undo, once changed) when the line is the system's classification. In an entry
 *  you changed, every line shows the engine's Decided By it replaced (lib/changes.ts relabels the entry). */
function LineRow({ v, line }: { v: View; line: ReviewedLine }) {
  const [editing, setEditing] = useState(false);
  const changeable = !v.locked && canChange(line, v.fixed);
  const engineLabel = line.was ?? line.relabelled;
  return (
    <>
      <tr className={line.was ? "you" : undefined}>
        <td>
          {line.account} {line.account_name}
          {line.was ? <div className="was">was {line.was.account} {line.was.account_name}</div> : null}
        </td>
        <td className="num">{line.debit ? fmt(line.debit) : ""}</td>
        <td className="num">{line.credit ? fmt(line.credit) : ""}</td>
        <td>
          <DecidedBy by={line.decided_by} human={v.human} />
          {engineLabel ? <div className="was">was {engineLabel.decided_by}</div> : null}
        </td>
        <td className="reason">
          {line.reason}
          {line.question ? <div className="question">Question for the client: {line.question}</div> : null}
        </td>
        <td className="act">
          {line.was && !v.locked ? (
            <button type="button" onClick={() => v.dispatch({ type: "unchange", lineKey: line.key })}>Undo</button>
          ) : changeable && !editing ? (
            <button type="button" onClick={() => setEditing(true)}>Change</button>
          ) : null}
        </td>
      </tr>
      {editing ? (
        <tr className="editing">
          <td colSpan={6}>
            <ChangeForm
              current={line.account}
              accounts={v.targets}
              onCancel={() => setEditing(false)}
              onSave={(account, note) => {
                v.dispatch({ type: "change", lineKey: line.key, account, note });
                setEditing(false);
              }}
            />
          </td>
        </tr>
      ) : null}
    </>
  );
}
