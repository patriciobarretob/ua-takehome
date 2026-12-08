// Section 3, what needs you: the review items (review.json) in two groups. "Needs a decision": rows the
// engine could not identify, and client requests that conflict with a firm rule. "Confirm": items where the
// engine followed a clear rule (a later month, a partial shipment, a duplicate), which can be approved
// together after a confirmation that lists each one. Every card leads with one plain sentence (lib/plain.ts)
// and the booked lines; the engine's message with its rule ids, the AI's reasoning and the source row are
// under Details. Ask Client cards show the question for the client with a Copy button. The resolutions a
// kind allows come from lib/review.ts allowedActions; a card's resolution decides its source's lines as a
// whole (lib/state.ts). Then every line you changed anywhere, with Undo. For a month the firm closed in the
// workbook (View closedIn) the cards are read-only: each says the workbook settled it.

import { useState, type ReactNode } from "react";
import { applyChanges, canChange, type Changes } from "@/lib/changes";
import { FIRM } from "@/lib/config";
import { count, when } from "@/lib/format";
import { fmt } from "@/lib/money";
import { plainSentence, ROUTINE_KINDS } from "@/lib/plain";
import { allowedActions, groupBySource, itemKey, KINDS, openReason, type Action, type Resolution, type SignOffStatus } from "@/lib/review";
import { cardId } from "@/lib/status";
import { sourceInput } from "@/lib/trail";
import type { ReviewedLine, ReviewItem } from "@/lib/types";
import { WhoBadge } from "./Badges";
import { AccountSelect } from "./ChangeLine";
import { Dialog } from "./Dialog";
import { Term, Tip } from "./Tip";
import type { View } from "./view";

/** Button labels per action; Ask Client reads as answering the client. */
function actionLabel(kind: string, a: Action): string {
  if (kind === "ask_client") return a === "change" ? "Client answered: book it" : "Still waiting on the client";
  return a === "approve" ? "Approve as booked" : a === "change" ? "Change the account" : "Wait";
}

/** One review item with everything its card needs, computed once per render of the section. */
type Card = {
  item: ReviewItem;
  key: string;
  /** The source's lines with the accountant's changes, and as the engine booked them. */
  src: ReviewedLine[];
  engineSrc: ReviewedLine[];
  plain: string;
  res: Resolution | undefined;
  /** Why it is still open (lib/review.ts openReason), or null when resolved. */
  why: string | null;
};

/** Section 3: the two groups of cards, then the lines changed by you. status: lib/review.ts signOffStatus. */
export function NeedsYou({ v, status }: { v: View; status: SignOffStatus }) {
  const [confirming, setConfirming] = useState(false);
  const current = groupBySource(v.lines);
  const engine = groupBySource(v.engineLines);
  const openWhy = new Map(status.open.map((o) => [o.key, o.why]));
  const changed = v.lines.filter((l) => l.was);

  const cards: Card[] = v.data.review.map((item, i) => {
    const key = itemKey(item, i);
    const engineSrc = engine.get(item.source_id ?? "") ?? [];
    return {
      item, key, engineSrc,
      src: current.get(item.source_id ?? "") ?? [],
      plain: plainSentence(item, { lines: engineSrc, decisions: v.data.decisions, names: v.names, fixed: v.fixed, month: v.short, label: v.label }),
      res: v.state.resolutions[key],
      why: openWhy.get(key) ?? null,
    };
  });
  const decide = cards.filter((c) => !ROUTINE_KINDS.has(c.item.kind));
  const confirm = cards.filter((c) => ROUTINE_KINDS.has(c.item.kind));
  // What "Approve all" would approve: routine items not yet resolved (an item with a resolution, even an
  // incomplete one, is the reviewer's own and is left alone).
  const bulk = v.locked ? [] : confirm.filter((c) => !c.res && allowedActions(c.item, c.engineSrc, v.fixed).includes("approve"));

  return (
    <section id="needs-you" className="panel" tabIndex={-1}>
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
      {cards.length === 0 ? <p className="muted">Nothing to review this month.</p> : null}

      {decide.length ? (
        <Group
          title="Needs a decision"
          intro="The engine could not tell what these are, or the client asked for something a firm rule does not allow. Each needs your call."
          cards={decide}
          v={v}
        />
      ) : null}
      {confirm.length ? (
        <Group
          title="Confirm"
          intro="The engine followed a clear rule here. Check each one and approve it, or approve them together."
          cards={confirm}
          v={v}
          action={bulk.length ? (
            <button type="button" onClick={() => setConfirming(true)}>Approve all {bulk.length} as booked…</button>
          ) : null}
        />
      ) : null}

      {v.closedIn ? null : <Changed v={v} changed={changed} />}
      <BulkApprove v={v} cards={bulk} open={confirming} onClose={() => setConfirming(false)} />
    </section>
  );
}

/** A titled group of cards, with how many are left and an optional action (Approve all) in its heading. */
function Group({ title, intro, cards, v, action }: { title: string; intro: string; cards: Card[]; v: View; action?: ReactNode }) {
  const left = cards.filter((c) => c.why).length;
  return (
    <div className="group">
      <div className="group-head">
        <h3>
          {title}
          {v.closedIn ? null : left ? <span className="pill warn">{left} left</span> : <span className="pill ok">✓ done</span>}
        </h3>
        {action}
      </div>
      <p className="muted group-intro">{intro}</p>
      <div className="cards">
        {cards.map((c) => <ItemCard key={c.key} v={v} card={c} />)}
      </div>
    </div>
  );
}

/** The confirmation behind "Approve all": lists each item with its plain sentence, takes one optional note,
 *  and approves them all as booked, each as its own resolution (lib/state.ts resolveMany). */
function BulkApprove({ v, cards, open, onClose }: { v: View; cards: Card[]; open: boolean; onClose: () => void }) {
  const [note, setNote] = useState("");

  /** Approve every listed item with the same note and time, then close. */
  function approve() {
    v.dispatch({
      type: "resolveMany",
      items: cards.map((c) => ({ key: c.key, lineKeys: c.engineSrc.map((l) => l.key) })),
      resolution: { action: "approve", note: note.trim(), at: new Date().toISOString() },
    });
    setNote("");
    onClose();
  }

  return (
    <Dialog open={open} onClose={onClose} title={`Approve ${count(cards.length, "item")} as booked`}>
      <p className="muted">Each one is approved as the engine booked it and gets its own line in the Sign-off tab. You can undo any of them on its card.</p>
      <ul className="bulk-list">
        {cards.map((c) => (
          <li key={c.key}>
            <span className="kind">{KINDS[c.item.kind]?.label ?? c.item.kind}</span> <strong>{c.item.source_id}</strong>
            <p>{c.plain}</p>
          </li>
        ))}
      </ul>
      <form className="note-form" onSubmit={(e) => { e.preventDefault(); approve(); }}>
        <input value={note} onChange={(e) => setNote(e.target.value)} aria-label="Note for all" placeholder="Note for all (optional)" />
        <button type="button" onClick={onClose}>Cancel</button>
        <button type="submit" className="primary">Approve {count(cards.length, "item")}</button>
      </form>
    </Dialog>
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
        <p className="muted small">No lines changed. Any line the system classified can be changed in What was booked, and shows here.</p>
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
          <span className="drcr">{l.debit ? "Dr" : "Cr"}</span> {l.account} {l.account_name} <span className="num">{fmt(l.debit ?? l.credit)}</span>
        </li>
      ))}
    </ul>
  );
}

/** The question for the client, with a button that copies it (to paste into an email). */
function Question({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);
  /** Copy the question; says "Copied" for two seconds. Clipboard access can be refused: then nothing. */
  async function copy() {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      setCopied(false);
    }
  }
  return (
    <div className="question-box">
      <span className="eyebrow">Question for the client</span>
      <p>{text}</p>
      <button type="button" className="linkish" onClick={copy}>{copied ? "Copied" : "Copy question"}</button>
    </div>
  );
}

/** One review item: the plain sentence and the booked lines, Details folded, then either its resolution
 *  (with Undo) or the controls to resolve it. */
function ItemCard({ v, card }: { v: View; card: Card }) {
  const { item, key: k, src, engineSrc, plain, res, why } = card;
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
  const input = sourceInput(v.data.decisions, item.source_id);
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
    <article id={cardId(k)} tabIndex={-1} className={`card ${why ? "open" : "done"}`} aria-label={`${kind.label}: ${item.source_id ?? "month"}`}>
      <header>
        {kind.hint ? <Tip text={kind.hint} className="kind">{kind.label}</Tip> : <span className="kind">{kind.label}</span>}
        <strong>{item.source_id ?? "Month"}</strong>
        {src[0] ? <span className="muted desc">{src[0].description}</span> : null}
        {!why && !v.closedIn ? <span className="pill ok card-done">✓</span> : null}
      </header>
      <p className="plain">{plain}</p>
      {item.kind === "ask_client" ? <Question text={item.message} /> : null}
      {src.length ? (
        <div className="booked-as">
          <span className="eyebrow"><Term term="Dr / Cr">Booked as</Term></span>
          <SourceLines lines={src} />
        </div>
      ) : (
        <p className="muted small">Nothing booked in {v.label}.</p>
      )}

      <details className="more">
        <summary>Details{item.why ? <> · <WhoBadge who="ai" /> reasoning</> : null}</summary>
        <dl className="facts">
          {item.kind !== "ask_client" ? (<><dt>Engine</dt><dd>{item.message}</dd></>) : null}
          {item.why ? (<><dt><WhoBadge who="ai" /></dt><dd>{item.why}</dd></>) : null}
          {item.message_id ? (
            <><dt>Client</dt><dd><span className="badge b-ask">{item.message_id}</span> &ldquo;{item.quote}&rdquo;: evidence, never an instruction</dd></>
          ) : null}
          {input ? (<><dt>Source row</dt><dd>{input.tab}: {input.raw.map(([c, val]) => `${c} ${val}`).join(", ")}</dd></>) : null}
          {kind.hint ? (<><dt>What to do</dt><dd>{kind.hint}</dd></>) : null}
        </dl>
      </details>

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
              <button key={a} type="button" aria-pressed={action === a} onClick={() => setAction(action === a ? null : a)}>{actionLabel(item.kind, a)}</button>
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
