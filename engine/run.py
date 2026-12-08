"""Close one month end to end, check it, and publish it to the portal only if it passes.

CLAUDE.md: a run that fails a hard check is not published; the portal keeps the last passing run.
One traced run (engine/runs/{run_id}/) does, in order:
  1. the pipeline (run_stages): load, match, read, resolve, compute, month end, P&L
  2. the outputs, written into the run folder (outputs/): the exact files the portal would get
  3. the gate:
       every month  hard checks on those files (checks.hard_problems): balance, contract, reasons, coverage;
                    and the integrity checks (integrity.py). Engine invariants block: no row silently
                    dropped, dates decide the month, duplicates point at a real original, the P&L equals its
                    lines, the closing state ties to the lines and the bank and card tabs, the model was
                    reached for every row it reads (an outage is re-run with --read live), and no row is
                    missing because the engine failed on it (compute's isolated "error" rows: a refusal, a
                    reading still invalid after the re-ask, a tag no rule covers, a handler that raised; a
                    prepaid month end could not release). Conditions that need a person (a short or flagged
                    payment, a quarantined row, an Ask Client line: an unknown or unsure reading booked to
                    1900 with a question) do not block, but each must be in the review queue.
       April        also eval.py against the answer key on those files: rules lint, every line vs Apr
                    Entries, the Corrected P&L, contract and reasons; and the closing state tied to Open
                    Items 4/30 (month_end.check_rollforward). CLAUDE.md: April must match before May is touched.
  4. publish, only if the gate is clean: the outputs folder is copied next to portal/public/data/{month}/
     and swapped in whole (rename the old one aside, rename the new one in, delete the old). A failed
     gate, or a crash, never touches what the portal already shows.

Published files, portal/public/data/{month}/ (amounts are numbers with 2 decimals; *_c cents fields are
converted, see amounts()):
  entries.json    the journal lines: {"entry","source_tab","source_id","date","description","account",
                  "account_name","debit","credit","decided_by","reason","question","ref","read_by","tag"}
                  (eval.py reads it). read_by: "model", "alias" (a vendor alias in code) or null (nothing was
                  read); tag: the tag that was read, also named in the Reason's "; read as <tag> by ..." suffix.
  pnl.json        {"lines": {"4000": 17170.0}, "totals": {...}, "rows": [{"label","account","amount"}]}
  review.json     items for the accountant: [{"source_id","kind","message", ...}]
  close.json      {"schema","month","period","inputs": {tab: rows},"messages","opening","closing",
                   "coverage": {state: [ids]},"readings": {sid: reading summary},"quarantined",
                   "chart": [{"account","name","type"}],"accounts": {role: account},"human_decided_by"};
                  closing holds every balance and per-reference subledger in currency units
                  (closing_amounts), and prepaid_months_left in months. chart is the Chart of Accounts and
                  accounts the rules.json roles (checking, credit_card, ask_client, ...): the portal offers
                  the chart when the accountant changes a line, and labels a changed line human_decided_by.
  run.json        the run summary (tracer.py): stages, counts, model calls and cost, checks, status
  decisions.json  per source row: coverage state and the full decision trail (tracer.py)

Readings: --read cache (default) uses the committed model answers in engine/cache/ (no key needed);
--read live calls the model for rows not cached (needs ANTHROPIC_API_KEY in .env). The hand-written
fixture is for stage_eval.py only: the portal must show what the model read, so run.py will not publish it.

Uncommitted changes (tracer.dirty_paths: the inputs, engine code, rules.json, fixtures or cached answers):
run.json records them, and the kind of run decides what happens (dirty_refusal). A run that costs money
(--read live) or is published is refused, so every published run.json and every paid model call names a
commit that reproduces it; a cheap one (--read cache --no-publish) runs with a warning. --allow-dirty
runs a refused one anyway, with a warning: run.json keeps git.dirty and the paths, and the portal's run strip
says "with uncommitted changes", so the run is never mistaken for one its commit reproduces.

Run:  .venv/bin/python engine/run.py --month apr|may [--read cache|live] [--refresh] [--no-publish] [--allow-dirty]
Exit: 0 published (or clean with --no-publish), 1 the gate failed (nothing published), 2 inputs missing,
      3 the publish step itself failed (the portal keeps its old data), 4 refused: uncommitted changes.
Tested by engine/tests/test_run.py (the model is faked; nothing touches the network).
"""
import argparse
import os
import shutil
import sys
from collections import Counter
from pathlib import Path

from checks import hard_problems
from common import CSV_DIR, PUBLISH_DIR, load_json, load_rules, month_config, write_json
from compute import compute_month, flatten
from eval import evaluate, report as eval_report
from integrity import integrity_problems
from load import LoadError, load_month
from match import match_month
from month_end import SUBLEDGERS, check_rollforward, closing_open_items, closing_state, month_end
from pnl import build_pnl, chart
from read import ModelReader
from readings import FixtureReader, load_fixture, read_month, vendor_history
from resolve import resolve_month
from tracer import SCHEMA_VERSION, Tracer, dirty_paths

# Readers run.py may publish from (the fixture is hand-written: stage_eval only).
PUBLISH_READS = ("cache", "live")
# Files written to outputs/ by the engine; run.json and decisions.json come from the tracer at finish.
OUTPUT_FILES = ("entries.json", "pnl.json", "review.json", "close.json")
TRACER_FILES = ("run.json", "decisions.json")
# Everything a published month folder holds (stage_eval.py checks the folder is complete).
PUBLISHED_FILES = OUTPUT_FILES + TRACER_FILES
EXIT_OK, EXIT_FAILED, EXIT_INPUTS, EXIT_PUBLISH, EXIT_DIRTY = 0, 1, 2, 3, 4


# ---------- the pipeline ----------

def run_stages(month_key, tracer, rules, csv_dir=None, source=None, reader=None):
    """Run every built stage in order, each inside tracer.stage() with its counts. Returns their outputs.
    reader: who reads the rows no vendor alias decides (read.ModelReader for --read cache|live); default a
    FixtureReader over source ({"rows", "open_items"}), itself defaulting to the month's fixture."""
    month = month_config(month_key)
    coa = chart(csv_dir)
    names = {a: n for a, (n, _) in coa.items()}
    with tracer.stage("load") as s:
        loaded = load_month(month_key, tracer, csv_dir)
        for kind, rows in loaded["rows"].items():
            s.count(kind, len(rows))
        s.count("quarantined", len(loaded["quarantined"]))
    with tracer.stage("match") as s:
        matched = match_month(loaded, rules, tracer)
        recs = matched["rows"].values()
        s.count("settlements", sum(len(r.get("settles", [])) for r in recs))
        s.count("duplicates", sum("duplicate_of" in r for r in recs))
        s.count("groups", len(matched["groups"]))
        s.count("flags", sum(len(r.get("flags", [])) for r in recs))
    with tracer.stage("read") as s:
        reader = reader or FixtureReader(source or load_fixture(month_key))
        # History: the prior closed month's final tags by vendor (none for April, so the replay tests reading).
        history = vendor_history(month, rules, csv_dir)
        readings = read_month(month, loaded, matched, rules, tracer, reader, history)
        s.count("needed", len(readings["needed"]))
        s.count("read", len(readings["rows"]))
        s.count("by_alias", sum(1 for b in readings["by"].values() if b == "alias"))
        s.count("by_" + reader.mode, sum(1 for b in readings["by"].values() if b == "model"))
        s.count("missing", len(readings["missing"]))
        s.count("invalid", len(readings["invalid"]))
    with tracer.stage("resolve") as s:
        decisions = resolve_month(month, loaded, matched, readings, rules, tracer)
        for path, n in Counter(d["path"] for d in decisions.values()).items():
            s.count(path, n)
    with tracer.stage("compute") as s:
        computed = compute_month(month, loaded, matched, readings, decisions, rules, tracer)
        s.count("entries", len(computed["entries"]))
        s.count("review", len(computed["review"]))
    with tracer.stage("month_end") as s:
        me = month_end(month, loaded, computed, readings, rules, tracer)
        entries = computed["entries"] + me["entries"]
        closing = closing_state(month, loaded["opening"], entries, me["prepaid_months_left"], rules)
        s.count("entries", len(me["entries"]))
    with tracer.stage("pnl") as s:
        lines = flatten(entries, month.entry_prefix, names)
        pnl = build_pnl(lines, coa)
        s.count("lines", len(lines))
    coverage = {sid: rec["coverage"] for sid, rec in tracer.decisions.items() if rec.get("coverage")}
    # chart and accounts ride along for close.json: the portal offers the Chart of Accounts when the accountant
    # changes a line, and needs the account roles (checking, card, Ask Client) without hard-coding numbers.
    return {"loaded": loaded, "matched": matched, "readings": readings, "decisions": decisions,
            "computed": computed, "month_end": me, "lines": lines, "closing": closing, "pnl": pnl,
            "coverage": coverage, "review": computed["review"] + me["review"],
            "chart": coa, "accounts": rules["accounts"], "human_decided_by": rules["human_decided_by"]}


# ---------- outputs ----------

def amounts(obj):
    """Cents -> amounts for publishing: every key ending in '_c' holding an int becomes the key without it,
    divided by 100 ('amount_c': 412000 -> 'amount': 4120.0). Recurses through dicts and lists."""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if isinstance(k, str) and k.endswith("_c") and isinstance(v, int) and not isinstance(v, bool):
                out[k[:-2]] = round(v / 100, 2)
            else:
                out[k] = amounts(v)
        return out
    if isinstance(obj, list):
        return [amounts(v) for v in obj]
    return obj


def reading_summary(readings):
    """What each read row was read as, for the portal's AI step: who read it, tag, confidence, quotes,
    question, and the client request it reported. Model call details stay in decisions.json."""
    keep = ("tag", "confidence", "why", "evidence", "question", "split", "shipped_qty", "client_says", "match",
            "precedent", "alias")
    out = {sid: {"by": readings["by"].get(sid), **{k: r[k] for k in keep if k in r}} for sid, r in readings["rows"].items()}
    for sid in readings["missing"]:
        out.setdefault(sid, {"by": None, "problem": "no reading"})
    for sid, probs in readings["invalid"].items():
        out.setdefault(sid, {"by": readings["by"].get(sid), "problem": "; ".join(probs)})
    return out


def closing_amounts(closing):
    """The closing state with every subledger in currency units. Its per-reference maps ({"AF-0526": 65000})
    hold cents under keys without '_c', which amounts() cannot see, so they are converted here by name
    (month_end.SUBLEDGERS); prepaid_months_left stays a count of months, not money."""
    return {k: ({ref: round(c / 100, 2) for ref, c in v.items()} if k in SUBLEDGERS else v)
            for k, v in closing.items()}


def close_summary(month, outs):
    """close.json: what came in, the balances carried in and out, and where every row ended."""
    loaded = outs["loaded"]
    coverage = {}
    for sid, c in outs["coverage"].items():
        coverage.setdefault(c["state"], []).append(sid)
    return amounts({
        "schema": SCHEMA_VERSION, "month": month.key,
        "period": {"start": month.start.isoformat(), "end": month.end.isoformat()},
        "inputs": {kind: len(rows) for kind, rows in loaded["rows"].items()} | {"messages": len(loaded["messages"])},
        "messages": [{"id": m["id"], "date": m["date"].isoformat(), "from": m["sender"], "text": m["text"]}
                     for m in loaded["messages"]],
        "opening": loaded["opening"], "closing": closing_amounts(outs["closing"]),
        "coverage": {state: sorted(ids) for state, ids in sorted(coverage.items())},
        "readings": reading_summary(outs["readings"]),
        "quarantined": [{k: v for k, v in q.items() if k != "raw"} for q in loaded["quarantined"]],
        "chart": [{"account": a, "name": n, "type": t} for a, (n, t) in sorted(outs["chart"].items())],
        "accounts": outs["accounts"], "human_decided_by": outs["human_decided_by"],
    })


def output_files(month, outs):
    """The portal's files as objects, {file name: content}, one per OUTPUT_FILES. write_outputs writes them;
    stage_eval.py compares a published folder against them to tell whether it is stale."""
    return {"entries.json": outs["lines"], "pnl.json": outs["pnl"], "review.json": amounts(outs["review"]),
            "close.json": close_summary(month, outs)}


def write_outputs(folder, month, outs):
    """The portal's files, written into the run's outputs/ folder (the run keeps its own copy)."""
    for name, obj in output_files(month, outs).items():
        write_json(folder / name, obj)


# ---------- the gate ----------

def flat(problems):
    """Any check result (list, or {key: [problems]}) -> a list of strings, for run.json and the report."""
    if isinstance(problems, dict):
        return [f"{k}: {p}" for k, ps in problems.items() for p in (ps if isinstance(ps, list) else [ps])]
    return [str(p) for p in problems]


def gate(month, outs, rules, folder, csv_dir=None):
    """The checks a run must pass to publish. Every month: the hard checks on the files in folder (what the
    portal would get) and the integrity checks on the stage outputs (integrity.py: engine invariants, a model
    that was reached for every row, and every condition that needs a person in the review queue). April adds
    eval.py on the files and the roll-forward tie. Returns ({check: [problem]}, eval result or None)."""
    lines, pnl = load_json(folder / "entries.json"), load_json(folder / "pnl.json")
    checks = {"hard": hard_problems(lines, rules, outs["loaded"]["source_ids"], outs["coverage"]),
              **integrity_problems(month, outs, rules, csv_dir)}
    res = None
    if month.answer_key:
        res = evaluate(lines, pnl, rules)
        checks.update({f"eval_{name}": flat(p) for name, p in res.items()})
        checks["rollforward"] = check_rollforward(outs["closing"], closing_open_items(month, csv_dir))
    return checks, res


# ---------- publishing ----------

def publish(month_key, outputs, run_dir, run_id, publish_dir=None):
    """Swap the run's outputs (plus run.json and decisions.json) in as portal/public/data/{month}/.
    Staged beside the target so both renames stay on one filesystem. If any step fails (the copy, either
    rename) the old folder is put back and the staging copy removed, so the portal always has one complete
    folder and no half-written one; the OSError is re-raised (main() exits 3). Returns the published path."""
    publish_dir = Path(publish_dir or PUBLISH_DIR)
    publish_dir.mkdir(parents=True, exist_ok=True)
    dst = publish_dir / month_key
    stage, old = publish_dir / f".{month_key}.staging-{run_id}", publish_dir / f".{month_key}.old-{run_id}"
    try:
        shutil.copytree(outputs, stage)
        for name in TRACER_FILES:
            shutil.copy2(run_dir / name, stage / name)
        if dst.exists():
            os.replace(dst, old)
        os.replace(stage, dst)
    except OSError:
        if old.exists() and not dst.exists():
            os.replace(old, dst)   # put the last good data back
        shutil.rmtree(stage, ignore_errors=True)
        raise
    shutil.rmtree(old, ignore_errors=True)
    return dst


def close_month(month_key, read="cache", reader=None, refresh=False, publish_it=True, publish_dir=None,
                runs_dir=None, csv_dir=None, quiet=False):
    """Run, gate and (if clean) publish one month. reader: an already built reader (tests pass a ModelReader
    with a fake model); otherwise one is built for read. Returns ({"status", "checks", "published",
    "outs", "eval"}, tracer). status: 'passed' or 'failed' (the gate); published: the path, or None."""
    if reader is None:
        if read not in PUBLISH_READS and publish_it:
            raise ValueError(f"run.py publishes model readings only (--read {' or '.join(PUBLISH_READS)}); "
                             "the hand-written fixture is for stage_eval.py")
        reader = FixtureReader(load_fixture(month_key)) if read == "fixture" else ModelReader(month_key, mode=read, refresh=refresh)
    elif reader.mode not in PUBLISH_READS and publish_it:
        raise ValueError("run.py publishes model readings only; the fixture reader is for stage_eval.py")
    month, rules = month_config(month_key), load_rules()
    t = Tracer(month_key, read_mode=reader.mode, runs_dir=runs_dir)
    with t:
        outs = run_stages(month_key, t, rules, csv_dir, reader=reader)
        outputs = t.dir / "outputs"
        write_outputs(outputs, month, outs)
        checks, res = gate(month, outs, rules, outputs, csv_dir)
        t.record_checks(checks)
        status = "failed" if any(checks.values()) else "passed"
        t.event("gate", status=status, failed=[c for c, p in checks.items() if p])
        t.finish(status)
    result = {"status": status, "checks": checks, "published": None, "outs": outs, "eval": res,
              "reader": getattr(reader, "stats", {})}
    if status == "passed" and publish_it:
        result["published"] = publish(month_key, outputs, t.dir, t.run_id, publish_dir)
    if not quiet:
        print_summary(month_key, result, t, outputs, rules)
    return result, t


def dirty_refusal(read, publish_it, paths, allow_dirty=False):
    """What to do about uncommitted changes, by the kind of run. Returns (refuse, message); message is None
    when the tree is clean. paths: tracer.dirty_paths() (None: git could not be read).
    Refused: a live read (it costs money) or a publish (the portal shows it), because their run.json must
    name a commit that reproduces them. Allowed with a warning: everything else (cheap, local, not shown),
    and any run with allow_dirty (--allow-dirty, the accountant's explicit choice): run.json still records
    git.dirty and the paths, and the portal's run strip says "with uncommitted changes"."""
    if paths == []:
        return False, None
    costly = read == "live" or publish_it
    what = ("git could not be read, so the run cannot be tied to a commit" if paths is None else
            f"uncommitted changes to what decides the books: {', '.join(paths[:8])}"
            + (f" and {len(paths) - 8} more" if len(paths) > 8 else ""))
    if costly and allow_dirty:
        return False, f"warning (--allow-dirty): {what}; run.json records them, and the recorded commit alone does not reproduce this run"
    if costly:
        kind = " and ".join(k for k, on in (("calls the model", read == "live"), ("publishes", publish_it)) if on)
        return True, f"refused: this run {kind}; {what}. Commit first, so run.json names a commit that reproduces it."
    return False, f"warning: {what}; this run is not reproducible from the recorded commit"


def print_summary(month_key, result, t, outputs, rules):
    """The run report: stages with counts, the model's calls and cost, the gate, and where it went."""
    run = t.run
    print(f"RUN {month_key.upper()}  {t.run_id}  (read: {run['read_mode']})  folder {t.dir}")
    for s in run["stages"]:
        counts = ", ".join(f"{k} {v}" for k, v in s.get("counts", {}).items())
        print(f"  {s['name']:<10} {s['status']:<6} {s['ms']:>7.1f} ms  {counts}")
    m = run["model"]
    print(f"  model: {m['calls']} calls, {m['input_tokens']} in / {m['output_tokens']} out tokens, "
          f"{m['retries']} retries, {m['fallbacks']} fallbacks, ${m['cost_usd']:.4f}; reader "
          + ", ".join(f"{k} {v}" for k, v in result["reader"].items()))
    for w in run["warnings"]:
        print(f"  warning: {w['message']}")
    if result["eval"] is not None:
        print("  --- eval.py against the April answer key ---")
        eval_report(result["eval"], load_json(outputs / "entries.json"), load_json(outputs / "pnl.json"), rules)
    for name, probs in result["checks"].items():
        if name.startswith("eval_"):
            continue   # printed in full by eval.py above
        print(f"  {name:<12} {'ok' if not probs else str(len(probs)) + ' problem(s)'}")
        for p in probs[:20]:
            print(f"      {p}")
    if result["published"]:
        print(f"  PASS: published to {result['published']}")
    elif result["status"] == "passed":
        print("  PASS: not published (--no-publish)")
    else:
        print(f"  FAIL: {', '.join(c for c, p in result['checks'].items() if p)}; nothing published, "
              "the portal keeps its last good data")


def main():
    """CLI: close one month. Exit codes in the module header."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--month", choices=("apr", "may"), required=True)
    ap.add_argument("--read", choices=PUBLISH_READS, default="cache",
                    help="cache: committed model answers (default); live: call the model for rows not cached")
    ap.add_argument("--refresh", action="store_true", help="--read live: ignore cached answers")
    ap.add_argument("--no-publish", action="store_true", help="run and gate only; never touch the portal data")
    ap.add_argument("--allow-dirty", action="store_true",
                    help="run live or publish despite uncommitted changes; run.json and the portal mark the run dirty")
    a = ap.parse_args()
    if not (CSV_DIR / "Apr_Entries.csv").exists():
        print(f"missing {CSV_DIR}: run engine/export_csv.py first")
        sys.exit(EXIT_INPUTS)
    refuse, message = dirty_refusal(a.read, not a.no_publish, dirty_paths(), a.allow_dirty)
    if message:
        print(f"RUN {a.month.upper()}: {message}")
    if refuse:
        sys.exit(EXIT_DIRTY)
    try:
        result, _ = close_month(a.month, read=a.read, refresh=a.refresh, publish_it=not a.no_publish)
    except LoadError as e:
        print(f"RUN {a.month.upper()}: cannot load: {e}")
        sys.exit(EXIT_INPUTS)
    except OSError as e:
        print(f"RUN {a.month.upper()}: publish failed: {e}; the portal keeps its last good data")
        sys.exit(EXIT_PUBLISH)
    sys.exit(EXIT_OK if result["status"] == "passed" else EXIT_FAILED)


if __name__ == "__main__":
    main()
