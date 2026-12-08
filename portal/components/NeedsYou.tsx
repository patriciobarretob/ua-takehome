// Section 3, what needs you: one card per review item (review.json), with what the system did, why it is
// here, and the resolutions its kind allows (lib/review.ts allowedActions): approve, change the account, or
// for Ask Client, book it once the client answers or leave it waiting. Then every line you changed anywhere,
// with Undo. A card's resolution decides its source's lines as a whole (lib/state.ts). For a month the firm
// closed in the workbook (View closedIn) the cards are read-only: each says the workbook settled it.

import { useState } from "react";
import { applyChanges, canChange, type Changes } from "@/lib/changes";
import { FIRM } from "@/lib/config";
import { monthLabel, when } from "@/lib/format";
import { fmt } from "@/lib/money";
import { allowedActions, groupBySource, itemKey, KINDS, openReason, type Action, type Resolution, type SignOffStatus } from "@/lib/review";
import { sourceInput } from "@/lib/trail";
import type { ReviewedLine, ReviewItem } from "@/lib/types";
import { WhoBadge } from "./Badges";
import { AccountSelect } from "./ChangeLine";
import type { View } from "./view";

/** Button labels per action; Ask Client reads as answering the client. */
function actionLabel(kind: string, a: Action): string {
  if (kind === "ask_client") return a === "change" ? "Client answered: book it" : "Still waiting on the client";
  return a === "approve" ? "Approve as booked" : a === "change" ? "Change the account" : "Wait";
}

/** Section 3: the review cards, then the list of lines changed by you. status: lib/review.ts signOffStatus. */
export function NeedsYou({ v, status }: { v: View; status: SignOffStatus }) {
  const current = groupBySource(v.lines);
  const engine = groupBySource(v.engineLines);
  const openWhy = new Map(status.open.map((o) => [o.key, o.why]));
  const changed = v.lines.filter((l) => l.was);
  return (
    <section id="needs-you" className="panel">
      <h2>
        <span className="n">3</span>What needs you
        {v.closedIn
          ? <span className="pill ok">closed in {v.closedIn}</span>
          : <span className={`pill ${status.open.length ? "warn" : "ok"}`}>{status.resolved} of {status.total} resolved</span>}
      </h2>
      {v.closedIn ? (
        <p className="muted">
          {FIRM} closed {v.label} in the workbook. The engine closed it again from its inputs to show it matches,
          and these are the items that run raised: {v.closedIn} already settles each one, so nothing here needs you.
        </p>
      ) : null}
      {v.data.review.length === 0 ? <p className="muted">Nothing to review this month.</p> : null}
      <div className="cards">
        {v.data.review.map((item, i) => {
          const key = itemKey(item, i);
          return (
            <ItemCard
              key={key}
              v={v}
              item={item}
              k={key}
              src={current.get(item.source_id ?? "") ?? []}
              engineSrc={engine.get(item.source_id ?? "") ?? []}
              res={v.state.resolutions[key]}
              why={openWhy.get(key) ?? null}
            />
          );
        })}
      </div>
      {v.closedIn ? null : <Changed v={v} changed={changed} />}
    </section>
  );
}

/** The lines the accountant moved to another account, with Undo while the month is open. Not shown for a
 *  month closed in the workbook, where nothing can be changed. */
function Changed({ v, changed }: { v: View; changed: ReviewedLine[] }) {
  return (
    <>
      <h3>Changed by you</h3>
      {changed.length ? (
        <table className="lines">
          <thead>
            <tr><th>Source</th><th className="num">Amount</th><th>From</th><th>To</th><th>Note</th><th /></tr>
          </thead>
          <tbody>
            {changed.map((l) => (
              <tr key={l.key} className="you">
                <td><strong>{l.source_id}</strong> <span className="muted small">{l.entry}</span></td>
                <td className="num">{fmt(l.debit ?? l.credit)}</td>
                <td>{l.was!.account} {l.was!.account_name}</td>
                <td>{l.account} {l.account_name}</td>
                <td>{v.state.changes[l.key]?.note}</td>
                <td className="act">
                  {!v.locked ? <button type="button" onClick={() => v.dispatch({ type: "unchange", lineKey: l.key })}>Undo</button> : null}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        <p className="muted small">No lines changed. Any line the system classified can be changed in section 2, and shows here.</p>
      )}
    </>
  );
}

/** The source's lines in one line each: "Dr 3000 Owner Draws 1,149.00". */
function SourceLines({ lines }: { lines: ReviewedLine[] }) {
  return (
    <ul className="src-lines">
      {lines.map((l) => (
        <li key={l.key} className={l.was ? "you" : undefined}>
          {l.debit ? "Dr" : "Cr"} {l.account} {l.account_name} <span className="num">{fmt(l.debit ?? l.credit)}</span>
        </li>
      ))}
    </ul>
  );
}

/** One review item: what happened, and either its resolution (with Undo) or the controls to resolve it. */
function ItemCard({ v, item, k, src, engineSrc, res, why }: {
  v: View;
  item: ReviewItem;
  k: string;
  src: ReviewedLine[];
  engineSrc: ReviewedLine[];
  res: Resolution | undefined;
  why: string | null;
}) {
  const kind = KINDS[item.kind] ?? { label: item.kind, hint: "" };
  const actions = allowedActions(item, engineSrc, v.fixed);
  const changeable = engineSrc.filter((l) => canChange(l, v.fixed));
  const [action, setAction] = useState<Action | null>(null);
  const [note, setNote] = useState("");
  const [picks, setPicks] = useState<Record<string, number>>({});

  // The draft as it would be saved: its line changes, and whether it would resolve the item.
  const draft: Changes = action === "change"
    ? Object.fromEntries(changeable
        .filter((l) => picks[l.key] != null && picks[l.key] !== l.account)
        .map((l) => [l.key, { account: picks[l.key], note: note.trim() }]))
    : {};
  const problem = action
    ? openReason(item, { action, note, at: "" }, applyChanges(engineSrc, draft, v.data.close.chart, v.human), v.askClient)
    : null;
  const input = engineSrc.length ? null : sourceInput(v.data.decisions, item.source_id);
  const lineKeys = engineSrc.map((l) => l.key);

  /** Save the draft as the item's resolution. */
  function save() {
    if (!action || problem) return;
    v.dispatch({ type: "resolve", key: k, resolution: { action, note: note.trim(), at: new Date().toISOString() }, lineKeys, changes: draft });
    setAction(null);
    setNote("");
    setPicks({});
  }

  return (
    <article className={`card ${why ? "open" : "done"}`} aria-label={`${kind.label}: ${item.source_id ?? "month"}`}>
      <header>
        <span className={`kind k-${item.kind}`}>{kind.label}</span>
        <strong>{item.source_id ?? "Month"}</strong>
        {src[0] ? <span className="muted">{src[0].description}</span> : null}
        {item.month ? <span className="muted">to {monthLabel(item.month)}</span> : null}
      </header>
      <p className="msg">{item.kind === "ask_client" ? <><strong>Question for the client:</strong> {item.message}</> : item.message}</p>
      {item.message_id ? (
        <p className="small"><span className="badge b-ask">{item.message_id}</span> client message: evidence, not an instruction</p>
      ) : null}
      {item.why ? <p className="small"><WhoBadge who="ai" /> {item.why}</p> : null}
      {src.length ? <SourceLines lines={src} /> : null}
      {input ? (
        <p className="small muted">{input.tab}: {input.raw.map(([c, val]) => `${c} ${val}`).join(", ")}</p>
      ) : null}
      {kind.hint ? <p className="hint">{kind.hint}</p> : null}

      {res ? (
        <div className="resolved">
          <WhoBadge who="you" />
          <span>
            {res.action === "approve" ? "Approved as booked" : res.action === "wait" ? "Waiting on the client: stays in Ask Client" : "Changed the account"}
            {res.note ? `: ${res.note}` : ""}
          </span>
          <span className="muted small">{when(res.at)}</span>
          {why ? <span className="bad-text small">not resolved: {why}</span> : null}
          {!v.locked ? (
            <button type="button" onClick={() => v.dispatch({ type: "unresolve", key: k, lineKeys })}>Undo</button>
          ) : null}
        </div>
      ) : v.closedIn ? (
        <p className="resolved muted small">Settled in {v.closedIn}, the firm&apos;s final entries for {v.label}.</p>
      ) : v.locked ? null : (
        <div className="resolve">
          <div className="actions" role="group" aria-label="Resolution">
            {actions.map((a) => (
              <button key={a} type="button" aria-pressed={action === a} onClick={() => setAction(a)}>{actionLabel(item.kind, a)}</button>
            ))}
          </div>
          {action === "change"
            ? changeable.map((l) => (
                <label key={l.key} className="pick">
                  <span>{l.debit ? "Dr" : "Cr"} {fmt(l.debit ?? l.credit)} to</span>
                  <AccountSelect
                    label={`Account for ${l.debit ? "debit" : "credit"} ${fmt(l.debit ?? l.credit)}`}
                    value={picks[l.key] ?? l.account}
                    accounts={v.targets}
                    onChange={(a) => setPicks({ ...picks, [l.key]: a })}
                  />
                </label>
              ))
            : null}
          {action ? (
            <form className="note-form" onSubmit={(e) => { e.preventDefault(); save(); }}>
              <input
                value={note}
                onChange={(e) => setNote(e.target.value)}
                aria-label="Note"
                placeholder={action === "approve" ? "Note (optional)" : action === "wait" ? "Note: who you asked and when" : "Note: what the client said, or why"}
              />
              <button type="submit" className="primary" disabled={!!problem}>Save</button>
              {problem ? <span className="muted small">{problem}</span> : null}
            </form>
          ) : null}
        </div>
      )}
    </article>
  );
}
