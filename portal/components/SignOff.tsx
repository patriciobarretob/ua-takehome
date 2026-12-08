// Section 5, sign off: the checklist (every review item resolved, every entry balanced; an open item is a
// link to the next one, not a repeat of the list in section 3), what carries to next month (folded: the
// engine's closing balances, deferred and partly shipped items, lines still in Ask Client), and the
// signature. Signing needs a name and a ready checklist. It writes the closed books first (the
// workbook with the month filled in and a Sign-off tab, lib/closedBooks.ts) and downloads them; only if
// that worked does it lock the month and record the time. A signed month can download them again; Reopen
// unlocks it. A month the firm closed in the workbook (View closedIn) has no checklist or signature: it
// says where it was signed and shows only what carries forward.

import { useState, type FormEvent } from "react";
import { BooksError, booksFileName, buildClosedBooks } from "@/lib/closedBooks";
import { DATA_ROOT, FIRM, TEMPLATE_URL } from "@/lib/config";
import { count, monthLabel, when } from "@/lib/format";
import { fmt } from "@/lib/money";
import { stillAskClient, type SignOff as Signature, type SignOffStatus } from "@/lib/review";
import { cardId, nextOpen } from "@/lib/status";
import { Balances, closingRows } from "./Balances";
import { goTo } from "./scroll";
import type { View } from "./view";

/** The .xlsx media type, so the browser saves the file as a spreadsheet. */
const XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";

/** Hand bytes to the browser as a download called `name`. */
function saveFile(bytes: Uint8Array<ArrayBuffer>, name: string): void {
  const url = URL.createObjectURL(new Blob([bytes], { type: XLSX_TYPE }));
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  document.body.appendChild(a);
  a.click();
  a.remove();
  // Revoked later, not at once: revoking during the click can cancel the download in some browsers.
  setTimeout(() => URL.revokeObjectURL(url), 10_000);
}

/** Section 5: checklist and signature on the left, what carries to next month on the right. */
export function SignOff({ v, status }: { v: View; status: SignOffStatus }) {
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const fileName = booksFileName(v.label, true, DATA_ROOT);

  /** Write the closed books with this signature and download them. False, with the reason shown, when the
   *  writer refuses or the template cannot be fetched; true at once for a month with nothing to fill. */
  async function download(signature: Signature): Promise<boolean> {
    if (!v.books) return true;
    setBusy(true);
    setError(null);
    try {
      const res = await fetch(TEMPLATE_URL);
      if (!res.ok) throw new BooksError(`Could not load the workbook template (${TEMPLATE_URL}: ${res.status}).`);
      const bytes = await buildClosedBooks(await res.arrayBuffer(), {
        data: v.data, label: v.label, next: v.next, tabs: v.books, lines: v.lines,
        state: { ...v.state, signoff: signature }, root: DATA_ROOT,
      });
      saveFile(bytes, fileName);
      return true;
    } catch (e) {
      setError(e instanceof BooksError ? e.message : `The workbook could not be written: ${e instanceof Error ? e.message : String(e)}`);
      return false;
    } finally {
      setBusy(false);
    }
  }

  /** Sign: the closed books are written and downloaded first, and the month locks only if that worked, so a
   *  signature never exists without its workbook. */
  async function sign(e: FormEvent) {
    e.preventDefault();
    if (!status.ready || !name.trim() || busy) return;
    const signature = { name: name.trim(), at: new Date().toISOString() };
    if (await download(signature)) v.dispatch({ type: "signoff", ...signature });
  }

  const review = v.data.review;
  const next = nextOpen(review, status);
  const later = review.filter((i) => i.kind === "deferred" || i.kind === "partial");
  const waiting = stillAskClient(v.lines, v.askClient);
  const changedCount = v.lines.filter((l) => l.was).length;
  const signed = v.state.signoff;
  return (
    <section id="sign-off" className="panel" tabIndex={-1}>
      <h2><span className="n">5</span>Sign off</h2>
      <div className="grid2">
        {v.closedIn ? (
          <div>
            <h3>Closed in the workbook</h3>
            <p>{FIRM} signed off {v.label} in the workbook: {v.closedIn} holds its final entries, so there is nothing to sign here.</p>
            <p className="muted small">Shown as the reference month: its closing balances, under What carries to {v.next}, are where {v.next} starts.</p>
          </div>
        ) : (
        <div>
          <h3>Before you sign</h3>
          <ul className="checklist">
            <li className={status.open.length ? "no" : "yes"}>
              Review items resolved: {status.resolved} of {status.total}
              {next ? (
                <>
                  {" · "}
                  <button type="button" className="linkish" onClick={() => goTo(cardId(next.key))}>
                    {count(status.open.length, "left", "left")}: next is {next.source}
                  </button>
                </>
              ) : null}
            </li>
            <li className={status.unbalanced.length ? "no" : "yes"}>
              Every entry balances{status.unbalanced.length ? `: not ${status.unbalanced.join(", ")}` : ""}
            </li>
            <li className="info">Lines you changed: {changedCount}</li>
          </ul>
          {signed ? (
            <div className="signed">
              <p><strong>Signed off by {signed.name}</strong>, {when(signed.at)}. {v.label} is locked.</p>
              {v.books ? (
                <p className="books">
                  <button type="button" className="primary" disabled={busy} onClick={() => download(signed)}>
                    {busy ? "Writing the workbook…" : "Download the closed books"}
                  </button>
                  <span className="muted small"><code>{fileName}</code>: {v.books.entries} and {v.books.pnl} filled in, plus a Sign-off tab with every review decision.</span>
                </p>
              ) : (
                <p className="muted small">The workbook already holds {v.label}&apos;s final entries, so there is nothing to download.</p>
              )}
              <button type="button" onClick={() => v.dispatch({ type: "reopen" })}>Reopen</button>
            </div>
          ) : (
            <form className="sign-form" onSubmit={sign}>
              <label>
                Your name
                <input id="sign-name" value={name} onChange={(e) => setName(e.target.value)} autoComplete="name" />
              </label>
              <button type="submit" className="primary" disabled={!status.ready || !name.trim() || busy}>
                {busy ? "Writing the workbook…" : `Sign off ${v.label}`}
              </button>
              {!status.ready ? (
                <p className="muted small">Resolve every item in What needs you first.</p>
              ) : v.books ? (
                <p className="muted small">Signing downloads <code>{fileName}</code>: the workbook with {v.books.entries} and {v.books.pnl} filled in and a Sign-off tab.</p>
              ) : null}
            </form>
          )}
          {error ? <p className="bad-text small" role="alert">Not signed: {error}</p> : null}
        </div>
        )}
        <details className="fold carry-fold">
          <summary>
            What carries to {v.next}
            <span className="muted small">
              {" "}closing balances{later.length ? ` · ${count(later.length, "item")} booked later` : ""}{waiting.length ? ` · ${count(waiting.length, "line")} in Ask Client` : ""}
            </span>
          </summary>
          <Balances rows={closingRows(v.data.close.closing)} />
          {later.length ? (
            <>
              <h4>Booked in a later month</h4>
              <ul className="carry">
                {later.map((i) => (
                  <li key={`${i.kind}:${i.source_id}`}>
                    <strong>{i.source_id}</strong>{" "}
                    {i.kind === "partial" ? `${fmt(i.not_booked)} not shipped yet` : i.month ? `in ${monthLabel(i.month)}` : i.message}
                  </li>
                ))}
              </ul>
            </>
          ) : null}
          {waiting.length ? (
            <>
              <h4>Still in Ask Client</h4>
              <ul className="carry">
                {waiting.map((l) => (
                  <li key={l.key}><strong>{l.source_id}</strong> {fmt(l.debit ?? l.credit)}: {l.question}</li>
                ))}
              </ul>
            </>
          ) : null}
        </details>
      </div>
    </section>
  );
}
