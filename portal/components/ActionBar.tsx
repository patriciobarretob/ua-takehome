// The bar pinned to the bottom of the screen while a month is under review: how far the review is
// (a progress bar, "3 of 8 resolved") and one button to the next thing to do, so the reviewer never scrolls
// looking for it. "Next: K-518" jumps to that card; once everything is resolved it becomes "Sign off May
// 2026". Hidden for a signed month and a month closed in the workbook, where there is nothing left to do.

import { count } from "@/lib/format";
import { cardId, nextOpen, phase } from "@/lib/status";
import type { SignOffStatus } from "@/lib/review";
import { goTo } from "./scroll";
import type { View } from "./view";

/** The bottom bar; null when the month is locked (signed or closed). */
export function ActionBar({ v, status }: { v: View; status: SignOffStatus }) {
  const p = phase(v.closedIn != null, v.state.signoff, status);
  if (p === "closed" || p === "signed") return null;
  const next = nextOpen(v.data.review, status);
  return (
    <div className="actionbar" role="region" aria-label="Review progress">
      <div className="wrap actionbar-in">
        <div className="progress">
          <progress max={status.total || 1} value={status.resolved} aria-label="Review items resolved" />
          <span>
            <strong>{status.resolved} of {status.total}</strong> resolved
            {status.open.length ? <span className="muted"> · {count(status.open.length, "item", "items")} left</span> : null}
          </span>
        </div>
        {p === "review" && next ? (
          <button type="button" className="primary" onClick={() => goTo(cardId(next.key))}>
            Next: {next.source} <span className="btn-sub">{next.kind}</span> →
          </button>
        ) : p === "unbalanced" ? (
          <button type="button" className="primary" onClick={() => goTo("booked")}>
            Fix {status.unbalanced.join(", ")}: does not balance →
          </button>
        ) : (
          <button type="button" className="primary" onClick={() => goTo("sign-off", "sign-name")}>
            Sign off {v.label} →
          </button>
        )}
      </div>
    </div>
  );
}
