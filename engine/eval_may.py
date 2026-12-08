"""Grade the engine's May against engine/may_expected.json: the accountant's own hand-written reading of May.

The workbook has no answer key for May. may_expected.json is an independent second reading, written by hand
from the inputs and the rules before the live May run (its field_guide documents the shape). This diffs the
engine's May against it; each disagreement means one of the two readings is wrong (not necessarily the
engine), and is settled by going back to the rule or correction. It is graded, not a publish gate: run.py
publishes May on the hard and integrity checks alone. The engine and the model never read the file.

Reads the published May (portal/public/data/may/: entries.json, pnl.json, close.json, review.json), or, from
stage_eval.py, the same four files built in memory (run.output_files), plus engine/rules.json and the Chart
of Accounts.

Graded (each item agrees or disagrees):
  sources      per source id: its lines per account (debits and credits summed, order free), its date if
               given, and the id its Reasons open with (R-nn, C-nn, T-<tag>), or Ask Client with a question
  non_entries  no May lines, and the coverage state: deferred (to the month given, from the review item),
               duplicate, booked_earlier
  flags        a review item of that kind (default message_conflict) for the source, naming the message
  month_end    Month end lines pooled per account across entries (ADJ-n ids are a counter, as in eval.py),
               and the set of ids their Reasons open with
  totals       P&L accounts and totals (pnl.json); closing balances (close.json)
Listed for review, never counted: records marked unsure, Ask Client questions side by side, sources the file
does not cover, and engine flags the file does not expect.
Checked first, the file itself (expectation problems): known source ids, one positive side per line, real
accounts, balanced lines, decided_by a real id or Ask Client (with a question), sure / unsure with a why.
Also run on the May lines: the engine's balance, contract and reasons checks (checks.py, as the gate).

Run:  .venv/bin/python engine/eval.py --month may [--expected PATH] [--dir FOLDER]
Exit: 0 no disagreement, no expectation problem, engine checks clean; 1 otherwise; 2 an input is missing or
      the file expects nothing yet. Tested by engine/tests/test_eval_may.py.
"""
from collections import defaultdict

from checks import REASON_ID, check_balance, check_contract, check_reasons, has_sub_cent
from common import MONTH_END, PUBLISH_DIR, ROOT, account_names, cents, load_json, load_rules, money, read_table
from eval import TOTAL_LABELS, aggregate

EXPECTED_PATH = ROOT / "engine" / "may_expected.json"
DEFAULT_DIR = PUBLISH_DIR / "may"
FILES = ("entries.json", "pnl.json", "close.json", "review.json")
ASK_CLIENT = "Ask Client"                 # R-14's Decided By label (rules.json decided_by_values)
CONFIDENCE = ("sure", "unsure")
NON_ENTRY_STATES = ("deferred", "duplicate", "booked_earlier")   # tracer coverage states that book nothing
DEFAULT_FLAG_KIND = "message_conflict"    # compute.py's review kind for a client message against a rule
SECTIONS = ("sources", "non_entries", "flags", "month_end", "totals")
# totals.balances key -> its 5/31 value in close.json's closing state (run.closing_amounts: currency units).
BALANCES = {
    "checking": lambda c: c["checking"],
    "credit_card": lambda c: c["card"],
    "accounts_payable": lambda c: sum(c["open_bills"].values()),
    "accounts_receivable": lambda c: sum(c["open_invoices"].values()),
    "payouts_in_transit": lambda c: sum(c["payouts_in_transit"].values()),
    "loan": lambda c: c["loan"],
    "gift_cards": lambda c: c["gift_cards"],
    "prepaid_expenses": lambda c: sum(c["prepaids"].values()),
    "accrued_expenses": lambda c: sum(c["accrued_electric"].values()),
}


class NothingExpected(Exception):
    """may_expected.json has no record in any section yet: there is nothing to grade."""


# ---------- small helpers ----------

def leading_id(reason):
    """The id a Reason opens with (checks.REASON_ID: R-nn, C-nn or T-<tag>), or None."""
    m = REASON_ID.match(str(reason or ""))
    return m.group(1) if m else None


def fmt_lines(lines):
    """Lines -> 'Dr 6150 175.65, Cr 1000 760.00' in account order, debits first."""
    out = []
    for (_, acct), (d, c) in sorted(aggregate(lines).items(), key=lambda kv: (kv[1][0] == 0, kv[0][1])):
        out += ([f"Dr {acct} {money(d)}"] if d else []) + ([f"Cr {acct} {money(c)}"] if c else [])
    return ", ".join(out) or "none"


def as_lines(entries, source_id, source_tab=""):
    """Expected entries [{"account", "debit"|"credit"}] -> lines in the engine's shape, for aggregate()."""
    return [{"source_id": source_id, "source_tab": source_tab, "account": int(e["account"]),
             "debit": e.get("debit"), "credit": e.get("credit")} for e in entries]


def coverage_states(close):
    """close.json coverage {state: [ids]} -> {id: state}."""
    return {sid: state for state, ids in close.get("coverage", {}).items() for sid in ids}


def known_ids(rules):
    """Every id a decided_by may name: rule and correction ids, and the T-<tag> tag defaults."""
    return {i["id"] for i in rules["rules"] + rules["corrections"]} | {d["id"] for d in rules["tag_defaults"]}


# ---------- the file itself ----------

def check_record(where, rec, coa, ids, need_entries=True):
    """Problems with one record of the file: its lines (one positive side, real account, balanced), its
    decided_by (a real id or Ask Client with a question), its confidence (sure / unsure with a why)."""
    probs = []
    lines = rec.get("entries", [])
    if need_entries and not lines:
        probs.append(f"{where}: no entries")
    for i, e in enumerate(lines):
        sides = [s for s in ("debit", "credit") if e.get(s) not in (None, 0)]
        if len(sides) != 1:
            probs.append(f"{where} line {i + 1}: needs exactly one of debit or credit")
            continue
        v = e[sides[0]]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0 or has_sub_cent(v):
            probs.append(f"{where} line {i + 1}: {sides[0]} {v!r} is not a positive amount with at most 2 decimals")
        if e.get("account") not in coa:
            probs.append(f"{where} line {i + 1}: account {e.get('account')!r} is not in the Chart of Accounts")
        if e.get("decided_by") and e["decided_by"] not in ids:
            probs.append(f"{where} line {i + 1}: decided_by {e['decided_by']!r} is not a rule, correction or tag default")
    if lines and not probs:
        dr = sum(cents(e.get("debit")) for e in lines)
        cr = sum(cents(e.get("credit")) for e in lines)
        if dr != cr:
            probs.append(f"{where}: debits {money(dr)} and credits {money(cr)} do not balance")
    by = rec.get("decided_by")
    if need_entries:
        if by == ASK_CLIENT:
            if not str(rec.get("question") or "").strip():
                probs.append(f"{where}: Ask Client needs the question you would ask")
        elif by not in ids:
            probs.append(f"{where}: decided_by {by!r} is not a rule, correction, tag default (T-<tag>) or Ask Client")
    if rec.get("confidence") not in CONFIDENCE:
        probs.append(f"{where}: confidence must be 'sure' or 'unsure'")
    elif rec["confidence"] == "unsure" and not str(rec.get("why_unsure") or "").strip():
        probs.append(f"{where}: unsure needs why_unsure")
    return probs


def check_file(exp, known_sources, rules, bill_numbers=None):
    """Problems with may_expected.json itself, before anything is graded. known_sources: every source id
    the run covered; bill_numbers: {bill number: source id}, to say which id a bill number means."""
    coa, ids = set(account_names()), known_ids(rules)
    bill_numbers = bill_numbers or {}
    probs = []

    def known(where, sid):
        """A problem if sid is not a source id of this month (with a hint when it is a bill number)."""
        if sid in known_sources:
            return []
        hint = f" (bill {sid} is source {bill_numbers[sid]})" if sid in bill_numbers else ""
        return [f"{where}: {sid} is not a May source id{hint}"]

    for sid, rec in exp.get("sources", {}).items():
        probs += known(f"sources.{sid}", sid) + check_record(f"sources.{sid}", rec, coa, ids)
    for sid, rec in exp.get("non_entries", {}).items():
        probs += known(f"non_entries.{sid}", sid) + check_record(f"non_entries.{sid}", rec, coa, ids, need_entries=False)
        if rec.get("state") not in NON_ENTRY_STATES:
            probs.append(f"non_entries.{sid}: state must be one of {', '.join(NON_ENTRY_STATES)}")
        if sid in exp.get("sources", {}):
            probs.append(f"{sid} is in both sources and non_entries")
    for i, f in enumerate(exp.get("flags", [])):
        probs += known(f"flags[{i}]", f.get("source_id")) + check_record(f"flags[{i}]", f, coa, ids, need_entries=False)
    for i, rec in enumerate(exp.get("month_end", [])):
        probs += check_record(f"month_end[{i}]", rec, coa, ids)
    totals = exp.get("totals", {})
    for k in totals.get("pnl", {}):
        if k not in TOTAL_LABELS and not (k.isdigit() and int(k) in coa):
            probs.append(f"totals.pnl.{k}: not an account number or one of {', '.join(TOTAL_LABELS)}")
    for k in totals.get("balances", {}):
        if k not in BALANCES:
            probs.append(f"totals.balances.{k}: must be one of {', '.join(BALANCES)}")
    return probs


def is_empty(exp):
    """True when no section holds a record yet (the skeleton as committed)."""
    totals = exp.get("totals", {})
    return not any(exp.get(s) for s in SECTIONS[:-1]) and not totals.get("pnl") and not totals.get("balances")


# ---------- grading ----------

def grade_may(exp, files, rules, bill_numbers=None):
    """Grade the four May files ({name: content}, FILES) against the file. Raises NothingExpected if the
    file is empty. Returns {"problems": [str], "disagree": [item], "unsure": [item], "questions": [item],
    "uncovered": [sid], "unexpected_flags": [str], "checks": {balance, contract, reasons}, "agreed": n,
    "graded": n}; an item is {"id","what","expected","engine","reason","engine_reason","confidence"}."""
    if is_empty(exp):
        raise NothingExpected("engine/may_expected.json expects nothing yet: write your May reading first")
    entries, pnl, close, review = (files[n] for n in FILES)
    states = coverage_states(close)
    res = {"problems": check_file(exp, set(states), rules, bill_numbers), "disagree": [], "unsure": [],
           "questions": [], "uncovered": [], "unexpected_flags": [], "agreed": 0, "graded": 0,
           "checks": {"balance": check_balance(entries), "contract": check_contract(entries, rules),
                      "reasons": check_reasons(entries, rules)}}
    if res["problems"]:
        return res   # a malformed file is fixed first: grading it would mislead

    def item(rid, what, expected, engine, rec, engine_reason=""):
        """Count one graded item; record it if it disagrees (expected != engine)."""
        res["graded"] += 1
        if expected == engine:
            res["agreed"] += 1
            return
        res["disagree"].append({"id": rid, "what": what, "expected": expected, "engine": engine,
                                "reason": rec.get("reason", ""), "engine_reason": engine_reason,
                                "confidence": rec.get("confidence")})

    def unsure(rid, rec):
        """List a record marked unsure, so review time goes to it even when the engine agrees."""
        if rec.get("confidence") == "unsure":
            res["unsure"].append({"id": rid, "why_unsure": rec.get("why_unsure"), "reason": rec.get("reason", "")})

    by_src = defaultdict(list)
    for ln in entries:
        if ln.get("source_tab") != MONTH_END:
            by_src[ln["source_id"]].append(ln)

    for sid, rec in exp.get("sources", {}).items():
        unsure(sid, rec)
        got = by_src.get(sid, [])
        why = got[0].get("reason", "") if got else f"no May lines (coverage: {states.get(sid)})"
        item(sid, "lines", fmt_lines(as_lines(rec["entries"], sid)), fmt_lines(got), rec, why)
        if rec.get("date"):
            item(sid, "date", rec["date"], ", ".join(sorted({str(ln.get("date")) for ln in got})) or "none", rec, why)
        if rec["decided_by"] == ASK_CLIENT:
            engine_by = sorted({ln.get("decided_by") for ln in got}) == [ASK_CLIENT] and all(
                str(ln.get("question") or "").strip() for ln in got)
            item(sid, "decided_by", ASK_CLIENT + " with a question",
                 ASK_CLIENT + " with a question" if engine_by else
                 ", ".join(sorted({str(ln.get("decided_by")) for ln in got})) or "none", rec, why)
            res["questions"].append({"id": sid, "expected": rec.get("question"),
                                     "engine": next((ln.get("question") for ln in got if ln.get("question")), None)})
        else:
            want = {rec["decided_by"]} | {e["decided_by"] for e in rec["entries"] if e.get("decided_by")}
            have = {leading_id(ln.get("reason")) for ln in got}
            item(sid, "decided_by", ", ".join(sorted(want)), ", ".join(sorted(map(str, have))) or "none", rec, why)

    deferred_to = {r["source_id"]: r.get("month") for r in review if r.get("kind") == "deferred"}
    for sid, rec in exp.get("non_entries", {}).items():
        unsure(sid, rec)
        want = rec["state"] + (f" to {rec['month']}" if rec.get("month") else "")
        state = states.get(sid)
        # The month is compared only when the file names one and the engine deferred the row too.
        have = str(state) + (f" to {deferred_to.get(sid)}" if rec.get("month") and state == "deferred" else "")
        if by_src.get(sid):
            have += f", but books {fmt_lines(by_src[sid])}"
        item(sid, "non-entry", want, have, rec)

    for f in exp.get("flags", []):
        sid, kind, msg = f["source_id"], f.get("kind") or DEFAULT_FLAG_KIND, f.get("message")
        unsure(f"flag {sid}", f)
        hit = [r for r in review if r["source_id"] == sid and r["kind"] == kind and (not msg or r.get("message_id") == msg)]
        item(sid, "flag", f"{kind}" + (f" on {msg}" if msg else ""),
             f"{kind}" + (f" on {msg}" if msg else "") if hit else
             "none (" + (", ".join(sorted({r["kind"] for r in review if r["source_id"] == sid})) or "no review item") + ")", f)
    expected_flags = {(f["source_id"], f.get("kind") or DEFAULT_FLAG_KIND) for f in exp.get("flags", [])}
    res["unexpected_flags"] = [f"{r['source_id']} {r['kind']}: {r['message']}" for r in review
                               if r["kind"] == DEFAULT_FLAG_KIND and (r["source_id"], r["kind"]) not in expected_flags]

    me = exp.get("month_end", [])
    if me:
        for i, rec in enumerate(me):
            unsure(f"month end {rec.get('description') or i + 1}", rec)
        got = [ln for ln in entries if ln.get("source_tab") == MONTH_END]
        want_lines = [ln for rec in me for ln in as_lines(rec["entries"], MONTH_END, MONTH_END)]
        pooled = {"reason": "; ".join(r.get("reason", "") for r in me), "confidence":
                  "unsure" if any(r.get("confidence") == "unsure" for r in me) else "sure"}
        item("Month end", "lines", fmt_lines(want_lines), fmt_lines(got), pooled)
        # The deciders, as for sources: each record's id plus any per-line id, against the ids the engine's
        # Month end Reasons open with.
        want = {r["decided_by"] for r in me} | {e["decided_by"] for r in me for e in r["entries"] if e.get("decided_by")}
        item("Month end", "decided_by", ", ".join(sorted(want)),
             ", ".join(sorted({str(leading_id(ln.get("reason"))) for ln in got})) or "none", pooled)

    totals = exp.get("totals", {})
    for k, v in totals.get("pnl", {}).items():
        have = pnl.get("totals", {}).get(k) if k in TOTAL_LABELS else pnl.get("lines", {}).get(k, 0)
        item(f"P&L {k}", "amount", money(cents(v)), money(cents(have)) if have is not None else "none", {})
    for k, v in totals.get("balances", {}).items():
        item(f"balance {k}", "5/31", money(cents(v)), money(cents(BALANCES[k](close["closing"]))), {})

    covered = set(exp.get("sources", {})) | set(exp.get("non_entries", {}))
    res["uncovered"] = sorted(sid for sid in states if sid not in covered)
    return res


# ---------- report and CLI ----------

def report_may(res, path):
    """Print the grade: the file's problems, the disagreements (to settle by the rule or correction), what is
    listed for review, the engine checks, then PASS or FAIL. Returns the exit code (0 or 1)."""
    print(f"MAY vs {path} (your reading, not ground truth: settle each disagreement by the rule or correction)")
    if res["problems"]:
        print(f"EXPECTATION FILE: {len(res['problems'])} problem(s), fix these first (nothing else was graded)")
        for p in res["problems"]:
            print(f"  {p}")
        print("FAIL: the expectation file")
        return 1
    print(f"DISAGREEMENTS ({len(res['disagree'])})")
    for d in res["disagree"]:
        print(f"  {d['id']:<10} {d['what']:<10} expected {d['expected']}")
        print(f"  {'':<10} {'':<10} engine   {d['engine']}")
        if d["reason"] or d["engine_reason"]:
            print(f"  {'':<10} {'':<10} your reason ({d['confidence']}): {d['reason']}")
            print(f"  {'':<10} {'':<10} engine reason: {d['engine_reason']}")
    print(f"UNSURE ({len(res['unsure'])}): listed for review even where the engine agrees")
    for u in res["unsure"]:
        print(f"  {u['id']:<10} {u['why_unsure']}")
    print(f"ASK CLIENT QUESTIONS ({len(res['questions'])}), side by side")
    for q in res["questions"]:
        print(f"  {q['id']:<10} yours:  {q['expected']}\n  {'':<10} engine: {q['engine']}")
    print(f"NOT COVERED by the file ({len(res['uncovered'])}): {', '.join(res['uncovered']) or 'none'}")
    print(f"ENGINE FLAGS the file does not expect ({len(res['unexpected_flags'])})")
    for f in res["unexpected_flags"]:
        print(f"  {f}")
    bad_checks = [c for c, v in res["checks"].items() if v]
    print("ENGINE CHECKS: " + ("balance, contract and reasons clean" if not bad_checks else
                               "problems in " + ", ".join(bad_checks)))
    print(f"AGREED {res['agreed']}/{res['graded']}")
    failed = res["disagree"] or bad_checks
    print("PASS" if not failed else f"FAIL: {len(res['disagree'])} disagreement(s)"
          + (f", engine checks: {', '.join(bad_checks)}" if bad_checks else ""))
    return 1 if failed else 0


def bill_number_ids(csv_dir=None):
    """{bill number: source id} from May Bills, to say which id a bill number in the file means.
    csv_dir: the CSV export to read (default data/csv/; the stage eval passes its own)."""
    return {r["Bill Number"]: r["ID"] for r in read_table("May_Bills.csv", csv_dir=csv_dir)}


def run_may(expected_path=EXPECTED_PATH, folder=DEFAULT_DIR):
    """CLI body for eval.py --month may. Returns the exit code (module header)."""
    missing = [p for p in [expected_path] + [folder / n for n in FILES] if not p.exists()]
    if missing:
        print("missing: " + ", ".join(map(str, missing))
              + "\npublish May first (engine/run.py --month may), and write engine/may_expected.json")
        return 2
    try:
        res = grade_may(load_json(expected_path), {n: load_json(folder / n) for n in FILES}, load_rules(),
                        bill_number_ids())
    except NothingExpected as e:
        print(e)
        return 2
    return report_may(res, expected_path)
