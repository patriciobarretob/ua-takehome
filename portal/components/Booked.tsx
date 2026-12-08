// Section 2, what was booked and why: every journal entry of the month, grouped by where it came from (bank,
// card, store payouts, wholesale invoices, bills, month end) in folded groups that show their count and
// total. A search box and filter chips narrow it by who decided the entry (AI read / vendor list / code
// alone, mutually exclusive), plus what still sits in Ask Client and what you changed; narrowing opens the
// groups that still have entries. Each row shows one badge for who decided it, with the Decided By and the
// rule's reason in its tooltip. Clicking a row opens a drawer with the entry's lines (account, debit,
// credit, Decided By, Reason, and Change for a line the system classified; cash, card and rolled-forward
// balances cannot be changed, lib/changes.ts canChange) and its decision trail. Logic: lib/booked.ts.

import { useState, type ReactNode } from "react";
import { bySource, entryAmount, groupEntries, matches, passes, reader, type Entry, type FilterId } from "@/lib/booked";
import { canChange } from "@/lib/changes";
import { count, shortDate, words } from "@/lib/format";
import { GLOSSARY } from "@/lib/glossary";
import { fmt } from "@/lib/money";
import type { ReviewedLine } from "@/lib/types";
import { DecidedBy, WhoBadge } from "./Badges";
import { ChangeForm } from "./ChangeLine";
import { Dialog } from "./Dialog";
import { Tip } from "./Tip";
import { Trail } from "./Trail";
import type { View } from "./view";

/** The longest reason shown in a row's tooltip; the drawer shows it whole. */
const TOOLTIP_REASON = 220;

/** Section 2: intro, search and filters, the source groups, and the drawer for the open entry. */
export function Booked({ v }: { v: View }) {
  const [filter, setFilter] = useState<FilterId>("all");
  const [query, setQuery] = useState("");
  const [openId, setOpenId] = useState<string | null>(null);
  // Built from the lines with changes applied, so the list and the drawer follow every edit at once.
  const entries = groupEntries(v.lines);
  const shown = entries.filter((e) => passes(e, filter, v.askClient) && matches(e, query));
  const groups = bySource(shown);
  const narrowed = filter !== "all" || query.trim() !== "";
  const open = entries.find((e) => e.id === openId) ?? null;

  const n = (f: FilterId) => entries.filter((e) => passes(e, f, v.askClient)).length;
  // label: what the chip shows (badges); name: the same in words, for screen readers.
  const chips: { id: FilterId; label: ReactNode; name: string; n: number }[] = [
    { id: "all", label: "All", name: "All", n: entries.length },
    { id: "ai", label: <><WhoBadge who="ai" /> read</>, name: "AI read", n: n("ai") },
    { id: "alias", label: <WhoBadge who="alias" />, name: "Vendor list", n: n("alias") },
    { id: "code", label: <><WhoBadge who="code" /> only</>, name: "Code only", n: n("code") },
    { id: "ask", label: "In Ask Client", name: "In Ask Client", n: n("ask") },
    // A month closed in the workbook cannot be changed here, so it has no "changed by you" filter.
    ...(v.closedIn ? [] : [{ id: "you" as FilterId, label: <><WhoBadge who="you" /> changed</>, name: "Changed by you", n: n("you") }]),
  ];

  return (
    <section id="booked" className="panel" tabIndex={-1}>
      <h2><span className="n">2</span>What was booked, and why</h2>
      <p className="muted section-intro">
        {count(entries.length, "entry", "entries")}, grouped by where they came from. Open an entry to see its lines and how each step was decided.
      </p>
      <div className="toolbar">
        <input
          type="search"
          className="search"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Search: id, vendor, account, amount"
          aria-label="Search entries"
        />
        <div className="chips" role="group" aria-label="Filter entries by who decided them">
          {chips.filter((c) => c.n > 0 || c.id === "all").map((c) => (
            <button key={c.id} type="button" className="chip" aria-pressed={c.id === filter} aria-label={`${c.name}: ${c.n}`} onClick={() => setFilter(c.id)}>
              {c.label} <span className="muted">{c.n}</span>
            </button>
          ))}
        </div>
      </div>

      {groups.length === 0 ? (
        <p className="muted">
          No entries match.{" "}
          <button type="button" className="linkish" onClick={() => { setQuery(""); setFilter("all"); }}>Show all</button>
        </p>
      ) : null}
      {groups.map((g) => (
        // Re-keyed when narrowing starts or stops, so the groups open to show matches and fold back after.
        <details key={`${g.key}:${narrowed}`} className="src-group" open={narrowed}>
          <summary>
            <span className="src-name">{g.label}</span>
            <span className="muted">{count(g.entries.length, "entry", "entries")}</span>
            {g.entries.some((e) => e.lines.some((l) => l.was)) ? <WhoBadge who="you" /> : null}
            {g.entries.some((e) => passes(e, "ask", v.askClient)) ? <span className="badge b-ask">Ask Client</span> : null}
            <span className="num src-total">{fmt(g.total)}</span>
          </summary>
          <div className="entries">
            <div className="entry-row entry-head" aria-hidden>
              <span>Date</span><span>Source</span><span>Description</span><span className="num">Amount</span><span>Decided by</span>
            </div>
            {g.entries.map((e) => <EntryRow key={e.id} v={v} e={e} onOpen={() => setOpenId(e.id)} />)}
          </div>
        </details>
      ))}

      <Dialog open={open != null} onClose={() => setOpenId(null)} title={open ? `${open.lines[0].source_id}: ${open.lines[0].description}` : ""} side="right">
        {open ? <EntryDetail v={v} e={open} /> : null}
      </Dialog>
    </section>
  );
}

/** The one badge that says who decided an entry, with what it means in a tooltip: You when you changed it,
 *  Ask Client when it waits on the client, else the reader (AI read: tag, Vendor list: tag) or Code. The
 *  tooltip names the Decided By and the reason of the line the system classified. */
function Decider({ v, e }: { v: View; e: Entry }) {
  const main = e.lines.find((l) => canChange(l, v.fixed)) ?? e.lines[0];
  const deciders = [...new Set(e.lines.map((l) => l.decided_by))];
  const reason = main.reason.length > TOOLTIP_REASON ? `${main.reason.slice(0, TOOLTIP_REASON)}…` : main.reason;
  const tip = `Decided by ${deciders.join(" and ")}. ${GLOSSARY[deciders[0]] ?? ""} ${reason}`;
  const r = reader(e);
  const tagged = e.lines.find((l) => l.read_by);
  const [cls, label] =
    e.lines.some((l) => l.was) ? ["b-you", "You changed it"]
    : e.lines.some((l) => l.account === v.askClient) ? ["b-ask", "Ask Client"]
    : r === "ai" ? ["b-ai", `AI read${tagged?.tag ? `: ${words(tagged.tag)}` : ""}`]
    : r === "alias" ? ["b-alias", `Vendor list${tagged?.tag ? `: ${words(tagged.tag)}` : ""}`]
    : ["b-code", "Code"];
  return <Tip text={tip} focusable={false}><span className={`badge ${cls}`}>{label}</span></Tip>;
}

/** One entry as a row; the whole row is a button that opens the drawer. */
function EntryRow({ v, e, onOpen }: { v: View; e: Entry; onOpen: () => void }) {
  const first = e.lines[0];
  const changed = e.lines.some((l) => l.was);
  return (
    <button type="button" className={`entry-row entry${changed ? " changed" : ""}`} onClick={onOpen} aria-label={`Open ${first.source_id}, ${first.description}`}>
      <span className="muted">{shortDate(first.date)}</span>
      <span><strong>{first.source_id}</strong></span>
      <span className="desc">{first.description}</span>
      <span className="num">{fmt(entryAmount(e))}</span>
      <span className="badges"><Decider v={v} e={e} /></span>
    </button>
  );
}

/** The drawer's content: the entry's facts, its lines with Change and Undo, and its decision trail. */
function EntryDetail({ v, e }: { v: View; e: Entry }) {
  const first = e.lines[0];
  const changed = e.lines.filter((l) => l.was);
  return (
    <div className="entry-detail">
      <dl className="facts">
        <dt>Date</dt><dd>{shortDate(first.date)}</dd>
        <dt>From</dt><dd>{first.source_tab} · entry {e.id}</dd>
        <dt>Amount</dt><dd>{fmt(entryAmount(e))}</dd>
        <dt>Decided by</dt><dd><Decider v={v} e={e} /></dd>
      </dl>
      <h3>Lines</h3>
      <table className="lines">
        <thead>
          <tr><th>Account</th><th className="num">Debit</th><th className="num">Credit</th><th>Decided by</th><th /></tr>
        </thead>
        <tbody>
          {e.lines.map((l) => <LineRow key={l.key} v={v} line={l} />)}
        </tbody>
      </table>
      <h3>How it was decided</h3>
      <Trail v={v} sourceId={first.source_id} changed={changed} />
    </div>
  );
}

/** One line, with its Reason under it, and Change (or Undo, once changed) when the line is the system's
 *  classification. In an entry you changed, every line shows the engine's Decided By it replaced
 *  (lib/changes.ts relabels the entry). */
function LineRow({ v, line }: { v: View; line: ReviewedLine }) {
  const [editing, setEditing] = useState(false);
  const changeable = !v.locked && canChange(line, v.fixed);
  const engineLabel = line.was ?? line.relabelled;
  return (
    <>
      <tr className={`line-row${line.was ? " you" : ""}`}>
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
        <td className="act">
          {line.was && !v.locked ? (
            <button type="button" onClick={() => v.dispatch({ type: "unchange", lineKey: line.key })}>Undo</button>
          ) : changeable && !editing ? (
            <button type="button" onClick={() => setEditing(true)}>Change</button>
          ) : null}
        </td>
      </tr>
      <tr className={`reason-row${line.was ? " you" : ""}`}>
        <td colSpan={5} className="reason">
          {line.reason}
          {line.question ? <div className="question">Question for the client: {line.question}</div> : null}
        </td>
      </tr>
      {editing ? (
        <tr className="editing">
          <td colSpan={5}>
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
