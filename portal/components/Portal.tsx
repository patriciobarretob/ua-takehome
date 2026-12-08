"use client";
// The portal: one month's close as a single story, top to bottom. The run strip says which engine run made
// the books; then 1 what came in, 2 what the system booked and why, 3 what needs you, 4 the P&L, 5 sign off.
// Reads the engine's JSON through lib/load.ts (public/data/, or public/preview/ with npm run dev:preview);
// keeps the accountant's review in localStorage (lib/storage.ts). A month the firm already closed in the
// workbook (lib/config.ts MONTHS closedIn: April) is shown read-only, as the reference: no review state, no
// edits, no sign-off. This file is the client boundary: the page is a static export and everything below
// runs in the browser.

import { useEffect, useMemo, useReducer, useState } from "react";
import { applyChanges, fixedAccounts, keyLines, targetAccounts } from "@/lib/changes";
import { CLIENT, DATA_ROOT, FIRM, MONTHS } from "@/lib/config";
import { nextMonthName } from "@/lib/format";
import { loadMonth, type LoadResult } from "@/lib/load";
import { buildPnl } from "@/lib/pnl";
import { closedMonthStatus, EMPTY_STATE, signOffStatus } from "@/lib/review";
import { reduce } from "@/lib/state";
import { loadState, saveState, storageKey } from "@/lib/storage";
import type { MonthData, Pnl } from "@/lib/types";
import { Booked } from "./Booked";
import { CameIn } from "./CameIn";
import { NeedsYou } from "./NeedsYou";
import { PnlTable } from "./PnlTable";
import { RunStrip } from "./RunStrip";
import { SignOff } from "./SignOff";
import type { View } from "./view";

type MonthMeta = (typeof MONTHS)[number];

/** fetch without the browser cache, so a fresh publish shows on reload. */
const fetcher = (url: string) => fetch(url, { cache: "no-store" });

/** The page: loads every known month once, shows the month tabs and the chosen month. */
export default function Portal() {
  const [results, setResults] = useState<Record<string, LoadResult> | null>(null);
  const [month, setMonth] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    Promise.all(MONTHS.map(async (m) => [m.key, await loadMonth(m.key, fetcher)] as const)).then((pairs) => {
      if (!live) return;
      const r = Object.fromEntries(pairs);
      setResults(r);
      // Open the newest month that is published.
      setMonth((cur) => cur ?? (MONTHS.find((m) => r[m.key].ok) ?? MONTHS[0]).key);
    });
    return () => {
      live = false;
    };
  }, []);

  const meta = MONTHS.find((m) => m.key === month);
  const res = month && results ? results[month] : null;
  const priorRes = meta?.prior && results ? results[meta.prior] : null;
  const priorMeta = MONTHS.find((m) => m.key === meta?.prior);
  const prior = priorRes?.ok && priorMeta ? { short: priorMeta.short, pnl: priorRes.data.pnl } : null;

  return (
    <>
      <header className="top">
        <div className="wrap top-in">
          <div className="brand">
            <strong>{CLIENT}</strong>
            <span className="muted">Month-end close, reviewed by {FIRM}</span>
          </div>
          <nav className="months" aria-label="Month">
            {MONTHS.map((m) => (
              <button key={m.key} type="button" aria-pressed={m.key === month} onClick={() => setMonth(m.key)}>
                {m.label}
                {results ? <MonthNote res={results[m.key]} closed={m.closedIn != null} /> : null}
              </button>
            ))}
          </nav>
        </div>
      </header>
      {DATA_ROOT !== "data" ? (
        <div className="preview-banner">
          Local preview from public/{DATA_ROOT}/: built by engine/preview.py from the fixture readings, not the published close. Never deployed.
        </div>
      ) : null}
      <main className="wrap">
        {!results || !res || !meta ? (
          <p className="muted state">Loading…</p>
        ) : res.ok ? (
          <MonthView key={`${res.data.month}:${res.data.run.run_id}`} data={res.data} meta={meta} prior={prior} />
        ) : res.missing ? (
          <div className="state">
            <h2>{meta.label} is not published yet</h2>
            <p className="muted">The engine publishes a month only when its run passes every check: <code>engine/run.py --month {meta.key}</code>.</p>
          </div>
        ) : (
          <div className="state bad">
            <h2>{meta.label} cannot be shown</h2>
            <p>{res.error}</p>
            <p className="muted">Nothing is shown rather than part of a month.</p>
          </div>
        )}
      </main>
    </>
  );
}

/** The note on a month's tab: "closed" for a month the firm closed in the workbook (shown read-only);
 *  otherwise only when it cannot open: "not published" when nothing is there yet (normal before a close),
 *  "cannot be shown" when a publish is there but broken (an error the page explains). */
function MonthNote({ res, closed }: { res: LoadResult; closed: boolean }) {
  if (res.ok) return closed ? <span className="muted small"> closed</span> : null;
  return res.missing
    ? <span className="muted small"> not published</span>
    : <span className="bad-text small"> cannot be shown</span>;
}

/** One published month: the review state, the lines with changes, the live P&L, and the five sections. */
function MonthView({ data, meta, prior }: { data: MonthData; meta: MonthMeta; prior: { short: string; pnl: Pnl } | null }) {
  const key = storageKey(data.month, data.run.run_id);
  const closed = meta.closedIn != null;
  // Lazy init from localStorage is safe here: this view only renders after the fetch, in the browser.
  const [saved, dispatch] = useReducer(reduce, key, (k: string) => loadState(k));
  // A month closed in the workbook has no review of its own: anything stored for it (from before it was
  // marked closed) is ignored and never written, so its books are exactly the engine's.
  const state = closed ? EMPTY_STATE : saved;
  useEffect(() => {
    if (!closed) saveState(key, saved);
  }, [closed, key, saved]);

  const { close } = data;
  const fixed = useMemo(() => fixedAccounts(close.accounts), [close]);
  const engineLines = useMemo(() => keyLines(data.entries), [data.entries]);
  const lines = useMemo(
    () => applyChanges(engineLines, state.changes, close.chart, close.human_decided_by),
    [engineLines, state.changes, close],
  );
  const pnl = useMemo(() => buildPnl(lines, close.chart), [lines, close.chart]);
  const v: View = {
    data,
    label: meta.label,
    short: meta.short,
    next: nextMonthName(close.period.end),
    state,
    dispatch,
    engineLines,
    lines,
    fixed,
    targets: targetAccounts(close.chart, fixed),
    names: new Map(close.chart.map((a) => [a.account, a.name])),
    human: close.human_decided_by,
    askClient: close.accounts.ask_client,
    locked: closed || state.signoff != null,
    closedIn: meta.closedIn,
    books: meta.books,
  };
  const status = closed ? closedMonthStatus(data.review, lines) : signOffStatus(data.review, state, lines, v.askClient);
  // Section pills: a closed month shows "closed" in both, never "open" or "ready".
  const closedPill = <span className="pill ok">closed</span>;

  return (
    <>
      <RunStrip run={data.run} />
      <nav className="steps" aria-label="Sections">
        <a href="#came-in">1 Came in</a>
        <a href="#booked">2 Booked</a>
        <a href="#needs-you">
          3 Needs you {closed ? closedPill : status.open.length ? <span className="pill warn">{status.open.length} open</span> : <span className="pill ok">done</span>}
        </a>
        <a href="#pnl">4 P&amp;L</a>
        <a href="#sign-off">
          5 Sign off {closed ? closedPill : state.signoff ? <span className="pill ok">signed</span> : status.ready ? <span className="pill ok">ready</span> : null}
        </a>
      </nav>
      <CameIn v={v} />
      <Booked v={v} />
      <NeedsYou v={v} status={status} />
      <PnlTable v={v} pnl={pnl} prior={prior} />
      <SignOff v={v} status={status} />
    </>
  );
}
