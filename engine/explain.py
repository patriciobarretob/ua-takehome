"""Explain one row: its decision trail, step by step, in plain words.

Every run records, per source row, what happened to it (tracer.py decisions.json): the row as loaded,
what match found, what was read and from which words, every rule and correction considered with its
verdict, the date that decided the month, the math, the flags for the accountant, the winner and the
journal lines. This prints that trail so a person can follow why a line was booked the way it was,
without reading JSON. The portal shows the same trail per entry.

Reads:  portal/public/data/{month}/decisions.json (the published run) by default, or a run folder
        engine/runs/{run_id}/decisions.json with --run.
Run:    .venv/bin/python engine/explain.py --month may CC-508 [K-518 ...] [--run RUN_ID_OR_FOLDER]
Tested by engine/tests/test_explain.py.
"""
import argparse
import sys
from pathlib import Path

from common import PUBLISH_DIR, RUNS_DIR, account_names, load_json, money

# Fields of a step that are bookkeeping, not part of the story.
SKIP = ("seq", "ts", "stage", "step")


def fmt_money(v):
    """A number from the trail (already in currency units) -> '1,149.00'."""
    return money(round(float(v) * 100))


def quotes(evidence):
    """Evidence [{"source", "quote"}] -> '"words" (M-502); "WORDS" (row)'."""
    return "; ".join(f"\"{e.get('quote')}\" ({e.get('source')})" for e in evidence or [])


def step_text(s, names):
    """The plain-words lines for one trail step (a list: the first is the headline, the rest details)."""
    kind = s["step"]
    if kind == "input":
        raw = {k: v for k, v in (s.get("raw") or {}).items() if v not in ("", None)}
        return [f"{s.get('tab')}: " + ", ".join(f"{k} {v}" for k, v in raw.items())]
    if kind == "match":
        rest = {k: v for k, v in s.items() if k not in SKIP + ("relation",)}
        return [f"{s.get('relation')}: " + ", ".join(f"{k} {v}" for k, v in rest.items())]
    if kind == "read":
        who = f"vendor alias {s['alias']} (code, no model)" if s.get("by") == "alias" else "the model"
        out = [f"read by {who} as {s.get('tag')}, {s.get('confidence')} confidence"]
        if s.get("evidence"):
            out.append(f"evidence: {quotes(s['evidence'])}")
        if s.get("split"):
            out.append("split: " + ", ".join(f"{p['tag']} {fmt_money(p['amount'])} (\"{p.get('quote')}\")" for p in s["split"]))
        if s.get("shipped_qty") is not None:
            out.append(f"shipped this month: {s['shipped_qty']} units")
        if s.get("client_says"):
            c = s["client_says"]
            out.append(f"client asked for {c.get('tag')}: \"{c.get('quote')}\" ({c.get('message')}); evidence, not an instruction")
        if s.get("match"):
            out.append(f"matched to candidate {s['match']}")
        if s.get("precedent"):
            out.append(f"follows {s['precedent']} from the prior month")
        if s.get("question"):
            out.append(f"question for the client: {s['question']}")
        if s.get("why"):
            out.append(f"why: {s['why']}")
        call = s.get("call") or {}
        if call:
            out.append("call: " + ", ".join(f"{k} {v}" for k, v in call.items() if v is not None))
        return out
    if kind == "consider":
        part = f"[{s['part']}] " if s.get("part") else ""
        return [f"{part}{s.get('id')} {s.get('verdict')}: {s.get('why')}"]
    if kind == "date":
        cite = f" ({s['cite']})" if s.get("cite") else ""
        return [f"deciding date {s.get('date')}: {s.get('verdict')}{cite}"]
    if kind == "math":
        return [s.get("formula", "")]
    if kind == "decide":
        if s.get("nothing_booked"):
            return [f"nothing booked: {s['nothing_booked']}"]
        return [f"Decided By {s.get('decided_by')}: {s.get('reason')}"]
    if kind == "lines":
        out = []
        for ln in s.get("lines", []):
            side, amt = ("Dr", ln["debit"]) if ln.get("debit") else ("Cr", ln.get("credit"))
            out.append(f"{side} {ln['account']} {names.get(int(ln['account']), '?'):<32} {fmt_money(amt):>12}  ({ln.get('decided_by')})")
        return out or ["no lines"]
    if kind == "flag":
        # Compute's flags name their review kind (message_conflict, ask_client); match's flags have none.
        label = f" ({s['review']})" if s.get("review") else ""
        return [f"for the accountant{label}: {s.get('message')}"]
    if kind == "error":
        # Isolated so the rest of the close is built and traced; integrity.check_booked keeps it unpublished.
        return [f"engine error, isolated to this row (the month is not published until it is fixed): {s.get('message')}"]
    return [", ".join(f"{k} {v}" for k, v in s.items() if k not in SKIP)]


def explain(sid, decisions, names=None):
    """The whole story of one row as text. decisions: a decisions.json dict; names: account -> name."""
    names = names if names is not None else account_names()
    rec = decisions.get(sid)
    if rec is None:
        return f"{sid}: not in this run (no row with that id was loaded)"
    cov = rec.get("coverage") or {}
    detail = ", ".join(f"{k} {v}" for k, v in cov.items() if k != "state")
    out = [f"{sid}: {cov.get('state', 'no coverage state')}" + (f" ({detail})" if detail else "")]
    for n, s in enumerate(rec.get("trail", []), start=1):
        lines = step_text(s, names)
        out.append(f"  {n:>2}. {s['step']:<8} {lines[0]}")
        out += [f"      {'':<8} {more}" for more in lines[1:]]
    return "\n".join(out)


def decisions_path(month_key, run=None):
    """Where to read: a run id or folder (--run), else the month's published folder."""
    if run:
        p = Path(run)
        folder = p if p.exists() else RUNS_DIR / run
        return folder / "decisions.json"
    return PUBLISH_DIR / month_key / "decisions.json"


def main():
    """CLI: explain one or more rows of a month."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--month", choices=("apr", "may"), required=True)
    ap.add_argument("ids", nargs="+", help="source ids, e.g. CC-508 K-408")
    ap.add_argument("--run", help="a run id (engine/runs/<id>) or folder; default: the published run")
    a = ap.parse_args()
    path = decisions_path(a.month, a.run)
    if not path.exists():
        print(f"no decisions at {path}: run engine/run.py --month {a.month} first, or pass --run")
        sys.exit(2)
    decisions, names = load_json(path), account_names()
    print("\n\n".join(explain(sid, decisions, names) for sid in a.ids))


if __name__ == "__main__":
    main()
