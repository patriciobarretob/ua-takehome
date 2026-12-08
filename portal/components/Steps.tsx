// The sticky step bar under the status header: the five sections of the month as numbered steps, with the
// one in view highlighted (an IntersectionObserver watches the sections) and a short state on the two that
// take action: Needs you ("3 left" or ✓) and Sign off ("ready", "signed"). A closed month shows "closed".
// Clicking a step scrolls there (components/scroll.ts).

import { useEffect, useState } from "react";
import { phase } from "@/lib/status";
import type { SignOffStatus } from "@/lib/review";
import { goTo } from "./scroll";
import type { View } from "./view";

/** The sections in page order: their element id and the step's name. */
export const SECTIONS: [id: string, name: string][] = [
  ["came-in", "What came in"],
  ["booked", "What was booked"],
  ["needs-you", "Needs you"],
  ["pnl", "P&L"],
  ["sign-off", "Sign off"],
];

/** The id of the section being read. The observer's band starts below the sticky bars (the top 96px) and
 *  ends halfway down; when two sections share the band (the end of one and the start of the next), the later
 *  one wins, since the reader has scrolled on to it. */
function useActiveSection(ids: string[]): string | null {
  const [active, setActive] = useState<string | null>(null);
  useEffect(() => {
    const visible = new Set<string>();
    const obs = new IntersectionObserver(
      (records) => {
        for (const r of records) (r.isIntersecting ? visible.add(r.target.id) : visible.delete(r.target.id));
        // The last section in page order that is in the band; keep the current one while none is.
        const last = [...ids].reverse().find((id) => visible.has(id));
        if (last) setActive(last);
      },
      { rootMargin: "-96px 0px -50% 0px" },
    );
    for (const id of ids) {
      const el = document.getElementById(id);
      if (el) obs.observe(el);
    }
    return () => obs.disconnect();
  }, [ids]);
  return active;
}

const IDS = SECTIONS.map(([id]) => id);

/** The step bar. status: lib/review.ts signOffStatus (or closedMonthStatus for a closed month). */
export function Steps({ v, status }: { v: View; status: SignOffStatus }) {
  const active = useActiveSection(IDS);
  const p = phase(v.closedIn != null, v.state.signoff, status);

  /** The small state after a step's name, for the steps that take action. */
  function note(id: string) {
    if (id === "needs-you") {
      if (p === "closed") return <span className="pill ok">closed</span>;
      return status.open.length ? <span className="pill warn">{status.open.length} left</span> : <span className="pill ok">✓</span>;
    }
    if (id === "sign-off") {
      if (p === "closed") return <span className="pill ok">closed</span>;
      if (p === "signed") return <span className="pill ok">signed</span>;
      if (p === "ready") return <span className="pill ok">ready</span>;
    }
    return null;
  }

  return (
    <nav className="steps" aria-label="Sections">
      <ol>
        {SECTIONS.map(([id, name], i) => (
          <li key={id}>
            <a
              href={`#${id}`}
              aria-current={active === id ? "location" : undefined}
              onClick={(e) => { e.preventDefault(); goTo(id); }}
            >
              <span className="step-n">{i + 1}</span>
              {name}
              {note(id)}
            </a>
          </li>
        ))}
      </ol>
    </nav>
  );
}
