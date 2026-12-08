// Which engine run produced these books (run.json), shown in the status header's "How this was made"
// dialog (components/StatusHeader.tsx): run id, time, how the AI step was read (live, from cache, or fixture
// in the preview), the commit, each stage with its counts, the checks the gate ran, and the model calls and
// cost. Only a passing run is ever shown (lib/load.ts).

import { count, when } from "@/lib/format";
import type { Run, Stage } from "@/lib/types";
import { WhoBadge } from "./Badges";

const STAGE_NAMES: Record<string, string> = {
  load: "Load", match: "Match", read: "Read", resolve: "Rules", compute: "Book", month_end: "Month end", pnl: "P&L",
};

/** How the read stage got its readings (engine/run.py --read). */
const READ_MODES: Record<string, string> = {
  live: "AI read live",
  cache: "AI readings replayed from cache",
  fixture: "readings from the fixture file, not the model",
};

/** A stage's counts in a few words. */
export function stageCounts(s: Stage): string {
  const c = s.counts;
  if (s.name === "load") {
    const rows = Object.entries(c).filter(([k]) => k !== "quarantined").reduce((t, [, v]) => t + v, 0);
    return `${rows} rows${c.quarantined ? `, ${c.quarantined} quarantined` : ""}`;
  }
  if (s.name === "read") {
    const alias = c.by_alias ?? 0;
    return `${c.read ?? 0} rows: ${(c.read ?? 0) - alias} by AI, ${alias} by vendor list`;
  }
  if (s.name === "match") {
    return [count(c.settlements ?? 0, "settlement"), count(c.duplicates ?? 0, "duplicate"), count(c.groups ?? 0, "group"), count(c.flags ?? 0, "flag")].join(", ");
  }
  if (s.name === "resolve") {
    return `${c.rules ?? 0} by rule or correction, ${c.settlement ?? 0} settling a document, ${c.unsure ?? 0} unsure, ${c.deferred ?? 0} deferred`;
  }
  if (s.name === "compute") return `${count(c.entries ?? 0, "entry", "entries")}, ${c.review ?? 0} for review`;
  if (s.name === "month_end") return count(c.entries ?? 0, "entry", "entries");
  if (s.name === "pnl") return count(c.lines ?? 0, "line");
  return Object.entries(c).map(([k, v]) => `${v} ${k.replace(/_/g, " ")}`).join(", ") || "nothing";
}

/** The strip: run identity, stages with counts, checks, model calls and cost. */
export function RunStrip({ run }: { run: Run }) {
  const checks = Object.entries(run.checks);
  const failing = checks.filter(([, c]) => !c.ok).map(([n]) => n);
  return (
    <section className="run" aria-label="Engine run">
      <div className="run-head">
        <WhoBadge who="code" />
        <span>Engine run <code>{run.run_id}</code></span>
        <span className="muted">{when(run.finished_at)}</span>
        <span className="muted">{READ_MODES[run.read_mode] ?? run.read_mode}</span>
        <span className="muted">
          commit <code>{run.git.commit ?? "unknown"}</code>
          {run.git.dirty ? <span className="warn-text"> with uncommitted changes</span> : null}
        </span>
      </div>
      <ol className="stages">
        {run.stages.map((s) => (
          <li key={s.name} className={s.error ? "bad" : undefined}>
            <span className="stage-name">{STAGE_NAMES[s.name] ?? s.name}</span>
            {s.name === "read" ? <WhoBadge who="ai" /> : null}
            <span className="muted">{stageCounts(s)}</span>
          </li>
        ))}
      </ol>
      <div className="run-foot">
        <span className={failing.length ? "bad-text" : "ok-text"}>
          {checks.length - failing.length} of {checks.length} checks pass{failing.length ? `: failing ${failing.join(", ")}` : ""}
        </span>
        <span className="muted">
          {run.model.calls} model calls, ${run.model.cost_usd.toFixed(2)}
          {run.model.fallbacks ? `, ${run.model.fallbacks} fallbacks` : ""}
        </span>
        {run.warnings.length ? <span className="warn-text">{run.warnings.length} warnings in run.json</span> : null}
      </div>
    </section>
  );
}
