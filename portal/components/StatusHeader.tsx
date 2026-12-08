// The top of a month: what the reviewer is looking at, where the close stands, and one button for the next
// step (review the next item, sign off, download, or open the month to review). A few key numbers sit under
// it. The engine run's details (run id, commit, stages, model cost), which used to open the page, are one
// click away in "How this was made" (a dialog with components/RunStrip.tsx), and any warning about the run
// stays visible here. Reads lib/status.ts for the phase and the next item, so it agrees with the action bar.

import { useState } from "react";
import { FIRM } from "@/lib/config";
import { count, when } from "@/lib/format";
import { fmt } from "@/lib/money";
import { cardId, headline, nextOpen, phase, runSummary } from "@/lib/status";
import type { SignOffStatus } from "@/lib/review";
import { WhoBadge } from "./Badges";
import { Dialog } from "./Dialog";
import { RunStrip } from "./RunStrip";
import { goTo } from "./scroll";
import { Term } from "./Tip";
import type { View } from "./view";

/** The month to review after a closed one (May after April), so a closed month's header can open it. */
export type OpenMonth = { label: string; open: () => void } | null;

/** The header. netIncome: the live P&L's Net Income (with the accountant's changes); reviewNext: the month to
 *  review, for a closed month's button. */
export function StatusHeader({ v, status, netIncome, reviewNext }: {
  v: View;
  status: SignOffStatus;
  netIncome: number;
  reviewNext: OpenMonth;
}) {
  const [details, setDetails] = useState(false);
  const run = v.data.run;
  const sum = runSummary(run);
  const p = phase(v.closedIn != null, v.state.signoff, status);
  const next = nextOpen(v.data.review, status);
  const entries = new Set(v.lines.map((l) => l.entry)).size;
  const failing = sum.checks - sum.passing;

  // One sentence on what happened, then what is left: the data story in two lines.
  const story = `${sum.rows} rows came in. Code matched, applied the firm's rules and did the math; AI read ${count(sum.aiRead, "unclear row")}. ${count(entries, "entry was", "entries were")} booked.`;
  const body: Record<typeof p, string> = {
    review: `${status.resolved} of ${status.total} review items resolved. Each one is a call the engine would not make alone.`,
    unbalanced: `Every item is resolved, but a change left ${status.unbalanced.join(", ")} out of balance. Fix it in What was booked.`,
    ready: `All ${status.total} review items are resolved and every entry balances. Signing downloads the closed books.`,
    signed: `${v.state.signoff ? when(v.state.signoff.at) : ""}. ${v.label} is locked; Reopen in Sign off to change anything.`,
    closed: `${FIRM} closed it in the workbook (${v.closedIn}). The engine closed it again from the same inputs to show it matches, so it is read-only: the reference for ${v.next}.`,
  };

  // The one primary action for the phase.
  const cta =
    p === "review" && next ? { label: `Review next: ${next.source}`, go: () => goTo(cardId(next.key)) }
    : p === "unbalanced" ? { label: "Go to What was booked", go: () => goTo("booked") }
    : p === "ready" ? { label: `Sign off ${v.label}`, go: () => goTo("sign-off", "sign-name") }
    : p === "signed" ? { label: "Download the closed books", go: () => goTo("sign-off") }
    : reviewNext ? { label: `Review ${reviewNext.label}`, go: reviewNext.open }
    : null;

  return (
    <section className={`status status-${p}`} aria-label="Where this close stands">
      <div className="status-main">
        <p className="eyebrow">{v.label} month-end close · prepared by the engine, {v.closedIn ? `closed by ${FIRM}` : "reviewed by you"}</p>
        <h1>{headline(p, status, v.label, v.state.signoff)}</h1>
        <p className="status-body">{body[p]}</p>
        <p className="status-story muted">{story}</p>
      </div>
      <div className="status-side">
        {cta ? <button type="button" className="primary big" onClick={cta.go}>{cta.label} →</button> : null}
        <button type="button" className="linkish" onClick={() => setDetails(true)}>How this was made</button>
      </div>
      <dl className="kpis">
        <div><dt><Term term="Net income" /></dt><dd className="num">{fmt(netIncome)}</dd></div>
        <div><dt>Entries booked</dt><dd className="num">{entries}</dd></div>
        <div><dt><WhoBadge who="ai" /> rows read</dt><dd className="num">{sum.aiRead}</dd></div>
        <div>
          <dt><Term term="Review items">Review items</Term></dt>
          <dd className="num">{v.closedIn ? `${status.total} settled` : `${status.resolved} of ${status.total}`}</dd>
        </div>
        <div>
          <dt><Term term="Checks" /></dt>
          <dd className={`num ${failing ? "bad-text" : "ok-text"}`}>{sum.passing} of {sum.checks} pass</dd>
        </div>
      </dl>
      {run.git.dirty || run.warnings.length || sum.quarantined ? (
        <p className="status-warn warn-text small">
          {run.git.dirty ? "This run was made with uncommitted changes. " : ""}
          {sum.quarantined ? `${count(sum.quarantined, "row was", "rows were")} quarantined. ` : ""}
          {run.warnings.length ? `${count(run.warnings.length, "warning")} in the run. ` : ""}
          <button type="button" className="linkish" onClick={() => setDetails(true)}>Details</button>
        </p>
      ) : null}
      <Dialog open={details} onClose={() => setDetails(false)} title="How this was made">
        <p className="muted">
          Every number on this page comes from this engine run. It ran in stages, and only a run that passes every
          check is published: a run that fails one never reaches this page.
        </p>
        <RunStrip run={run} />
      </Dialog>
    </section>
  );
}
