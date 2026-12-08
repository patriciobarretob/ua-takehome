"""Stage eval: run every engine stage built so far as one traced run, and grade the result as a whole.

Unit tests check each piece alone. This checks that the pieces, run together on the real workbook,
produce what the month's books need. It grades only what the stages built so far can know, and names
everything still PENDING for a later phase. It grows with every phase (STAGES_BUILT).

It runs load, match, read, resolve, compute, month end and P&L. Recurring vendors are tagged by their vendor
alias in code; the other rows are read by the reader --read picks:
  fixture  (default) the hand-written readings, engine/fixtures/readings_{month}.json
  cache    the model's committed answers, engine/cache/{month}/ (no key, no network; read.py)
  live     the model, cache first (needs ANTHROPIC_API_KEY)
With cache or live, the model's readings are also scored field by field against the fixture (score_readings):
graded fields tag, booked or asked, split, shipped_qty, client_says, match, evidence message ids; reported
only: confidence, precedent, why. The score is printed, not part of PASS / FAIL: the fixture is my reading,
not ground truth, and the checks already grade what the readings book (April: every line vs Apr Entries).

Expectations are derived from the workbook, never hand-written, so they cannot share the engine's
mistakes:
  Apr Entries      every line of every source (eval.diff_entries), which bank lines settle what, which
                   bills are Equipment, accruals, owner transfers (Correction column)
  Apr P&L          the Corrected column (eval.diff_pnl)
  Open Items 4/30  the balances April must close at (all nine types, per reference)
  rules.json       thresholds and rates (C-10 $2,500, C-02 9% / 12)

Checks, April (answer key available):
  load          every CSV row loaded or quarantined, nothing quarantined, ledger keys unique,
                opening state equals the Open Items rows it came from
  sources       every row is booked if Apr Entries books it, deferred to its month if dated after the
                month (W-1050), held if match explains it; nothing booked that Apr Entries does not book
  readings      every row that needs a reading has a valid one; the fixture holds none it does not need
  settlements   the account Apr Entries sets against Checking decides what match must find:
                2000 -> bill / open bill, 1100 -> invoice / open invoice, 1050 -> payout, at that amount
  patterns      card payments (2100), C-04 owner transfers, loan balance feeding C-02's interest
  groups        Equipment bills under C-10's threshold alone sit in a group at or above it
  accruals      a bill that debits Accrued Expenses trues up the opening accrual, at its amount
  duplicates    no bill Apr Entries books is held as a duplicate; every duplicate points at a real original
  entries       every (source, account) carries Apr Entries' debit and credit (month-end lines pooled)
  pnl           the P&L equals the Corrected column, and equals what its own lines add up to
  hard          the engine's hard checks: balance, contract, reasons, coverage (engine/checks.py)
  rollforward   the closing state equals Open Items 4/30: all nine types, per reference, months left
  ledger        the closing state ties to the lines (opening + movement per account), every subledger
                line carries a reference and none goes below zero, checking ties to the bank tab and the
                card to the card tab
  booked        no row is missing from the books because the engine failed on it (integrity.check_booked:
                coverage "error", a prepaid month end could not release); the publish gate blocks it too
  review        every flagged or short settlement, quarantined row and Ask Client line is in the review queue
  published     (Phase 5, the CLI checks portal/public/data/{month}/) what the portal shows: all six files,
                run.json from a passing run of this month that read with the model (never the fixture),
                eval.py clean on the published entries.json and pnl.json; with --read cache also not stale
                (the published files equal what this run built from the same cached answers). April must be
                published; a May folder is checked once Phase 6 publishes it.
  may_expected  (May, the CLI, once the file has content) the accountant's own hand-written reading of May,
                engine/may_expected.json, graded by eval_may.grade_may: every disagreement and every problem with
                the file is a problem here. It is a second reading, not ground truth: the run fails so the
                disagreement gets looked at, and eval.py --month may prints both sides. Nothing in the
                pipeline reads the file (engine/tests/test_eval_may.py checks that).
May (no answer key): load, sources, readings, settlements, duplicates, pnl (own lines), hard, ledger, booked,
review, may_expected, published.
The checks that need no answer key live in integrity.py and are also run.py's publish gate. The gate is more
lenient in one place, on purpose: a quarantined row or a flagged or short settlement publishes if it is in
the review queue (here they fail: the workbook's own months have none). A missing or invalid reading fails
here (readings) and blocks the gate too: under readings if the model was never reached, else under booked.
April's model readings get no history (vendor_history: April is the first month closed), so the replay tests
the reading, not recall. For aliased vendors and tag defaults the April replay checks consistency only:
those tables were written from the Chart of Accounts and compared with April. May's new vendors (CircuitBay,
Skyline, Webnest, Palletwise, SQ *MARKET ST) are the real test of the reading.
The closing state and the P&L are printed as a projection, not graded.

Reads:  data/csv/ (via load.py and eval.py), engine/rules.json, engine/fixtures/, portal/public/data/ and
        engine/may_expected.json (CLI only).
Writes: one traced run per month in engine/runs/{run_id}/ (run.json carries the check results).
Run:    .venv/bin/python engine/stage_eval.py [--month apr|may|all] [--read fixture|cache|live] [--refresh]
        [--selftest]
        Exit 0 all clean, 1 problems found, 2 inputs missing, 4 refused: --read live (it costs money) from a
        tree with uncommitted changes (run.dirty_refusal); fixture and cache runs only warn.
        Tested by engine/tests/test_stage_eval.py.
"""
import argparse
import copy
import csv
import json
import shutil
import sys
import tempfile
from collections import Counter, defaultdict
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import eval_may
import integrity
from checks import hard_problems
from common import CSV_DIR, MONTH_END, PUBLISH_DIR, cents, load_json, load_rules, money, month_config, write_json
from eval import diff_entries, diff_pnl, evaluate, expected_lines, expected_pnl
from integrity import all_rows, check_ledger
from match import norm_bill_number
# closing_open_items and normalized are also imported from here by the tests.
from month_end import ROLLFORWARD_ITEMS, check_rollforward, closing_open_items, normalized
from read import ModelReader
from readings import is_asked, load_fixture
# The pipeline and the published files live in run.py; imported here for the stage eval and the tests.
from run import EXIT_DIRTY, PUBLISH_READS, PUBLISHED_FILES, dirty_refusal, flat, output_files, run_stages, write_outputs
from tracer import SCHEMA_VERSION, Tracer, dirty_paths

# Stages the engine has so far, in pipeline order. Each phase appends its stage and its checks
# (Phase 5's publish is run.py's step, graded here by the `published` check).
STAGES_BUILT = ("load", "match", "read", "resolve", "compute", "month_end", "pnl")

# Check names in report order. April runs all of them; May only those it can grade without a key.
# `published` runs only when a publish folder is given (the CLI gives portal/public/data/) and, for May,
# only once something is published there. `may_expected` runs only when the CLI hands over a May reading
# that has content (tests stay hermetic: they never depend on what the accountant wrote).
APRIL_CHECKS = ("load", "sources", "readings", "settlements", "patterns", "groups", "accruals", "duplicates",
                "entries", "pnl", "hard", "rollforward", "ledger", "booked", "review", "published")
MAY_CHECKS = ("load", "sources", "readings", "settlements", "duplicates", "pnl", "hard", "ledger", "booked",
              "review", "may_expected", "published")

# Answer-key account set against Checking -> the settlement targets match must have found.
SETTLES_BY_ACCOUNT = {"accounts_payable": ("bill", "open_bill"),
                      "accounts_receivable": ("invoice", "open_invoice"),
                      "store_payouts_in_transit": ("payout", "payout_in_transit")}



# ---------- small helpers ----------

def answer_key_by_source():
    """Apr Entries lines grouped by source id (month-end lines excluded): {source_id: [line, ...]}."""
    by = defaultdict(list)
    for ln in expected_lines():
        if ln["source_tab"] != MONTH_END:
            by[ln["source_id"]].append(ln)
    return by


def side_c(ln):
    """The amount of a journal line in cents, whichever side it is on."""
    return cents(ln["debit"]) or cents(ln["credit"])


def find_item(rules, item_id):
    """One rule or correction from rules.json by id."""
    return next(i for i in rules["rules"] + rules["corrections"] if i["id"] == item_id)


def fmt_side(v):
    """[debit, credit] cents -> 'Dr 180.00 Cr 0.00'; None (absent) -> 'none'."""
    return "none" if v is None else f"Dr {money(v[0])} Cr {money(v[1])}"


# ---------- checks ----------

def check_load(month, loaded, csv_dir):
    """integrity.check_load (no row silently dropped, ledger keys unique, opening = its Open Items rows), and,
    stricter than the publish gate, nothing quarantined: the workbook's own rows are all well formed."""
    return integrity.check_load(month, loaded, csv_dir) + [
        f"{q['id']} quarantined: {'; '.join(q['problems'])}" for q in loaded["quarantined"]]


def check_sources(month, outs, key_sources):
    """Every row ends where it should. key_sources: source ids Apr Entries books (None for May).
    Both months: integrity.check_sources (dates decide the month). April: booked exactly when Apr Entries
    books it."""
    probs = integrity.check_sources(month, outs)
    if key_sources is None:
        return probs
    loaded, cov = outs["loaded"], outs["coverage"]
    for sid in all_rows(loaded):
        state = (cov.get(sid) or {}).get("state")
        if sid in key_sources and state != "booked":
            probs.append(f"{sid}: Apr Entries books it, coverage is {state!r}")
        if sid not in key_sources and state == "booked":
            probs.append(f"{sid}: booked, but Apr Entries does not book it")
    for sid in sorted(key_sources - set(loaded["source_ids"])):
        probs.append(f"{sid}: Apr Entries books it, but load did not produce it")
    return probs


def check_readings(readings):
    """Every row that needs a reading got a valid one, and the source holds none that is not needed."""
    probs = [f"{sid}: no reading" for sid in readings["missing"]]
    probs += [f"{sid}: reading rejected: {'; '.join(p)}" for sid, p in readings["invalid"].items()]
    probs += [f"{sid}: a reading for a row that needs none" for sid in readings["unused"]]
    return probs


def check_settlements(loaded, matched, key, accounts):
    """Both months: no settlement needs a person (integrity.settlement_conditions: no flags, the documents a
    line names add up to it, each document settled in full). The publish gate only requires those to be in
    the review queue; the workbook's own months have none, so here they fail. April also: each bank line's
    settlement equals what Apr Entries implies (key = Apr Entries by source)."""
    probs = [f"{sid}: {p}" for sid, p in integrity.settlement_conditions(loaded, matched)]
    if key is None:
        return probs
    recs = matched["rows"]
    want = {accounts[name]: targets for name, targets in SETTLES_BY_ACCOUNT.items()}
    for k in loaded["rows"]["bank"]:
        got = recs.get(k["id"], {}).get("settles", [])
        other = [ln for ln in key.get(k["id"], []) if ln["account"] != accounts["checking"]]
        expected = [(want[ln["account"]], side_c(ln)) for ln in other if ln["account"] in want]
        if not expected and got:
            probs.append(f"{k['id']}: Apr Entries books it to {sorted({ln['account'] for ln in other})}, "
                         f"but match settled it against {[s['ref'] for s in got]}")
        if expected and not got:
            probs.append(f"{k['id']}: Apr Entries books {expected[0][0][0]}-type settlement of "
                         f"{money(expected[0][1])}, match found none")
        for (targets, amount), s in zip(expected, got):
            if s["target"] not in targets:
                probs.append(f"{k['id']}: match settled a {s['target']}, Apr Entries implies one of {targets}")
            # Apr Entries clears each document by the part of the payment applied to it: the allocation.
            if s["allocated_c"] != amount or not s["matches"]:
                probs.append(f"{k['id']}: Apr Entries settles {money(amount)} against {s['ref']}, match applied "
                             f"{money(s['allocated_c'] or 0)} (document {money(s['expected_c'])})")
    return probs


def check_patterns(loaded, matched, key, rules):
    """Card payments, C-04 owner transfers and the loan line, each derived from Apr Entries."""
    probs = []
    acc = rules["accounts"]
    c02 = find_item(rules, "C-02")["action"]
    for k in loaded["rows"]["bank"]:
        rec, lines = matched["rows"].get(k["id"], {}), key.get(k["id"], [])
        accts = {ln["account"] for ln in lines}
        is_card = acc["credit_card"] in accts
        if is_card != (rec.get("pattern") == "card_payment"):
            probs.append(f"{k['id']}: Apr Entries {'books' if is_card else 'does not book'} it to Credit Card, "
                         f"match pattern is {rec.get('pattern')!r}")
        is_c04 = any("C-04" in ln["correction"] for ln in lines)
        if is_c04 != (rec.get("counterparty") == "N Reyes"):
            probs.append(f"{k['id']}: Apr Entries {'applies' if is_c04 else 'does not apply'} C-04, "
                         f"match counterparty is {rec.get('counterparty')!r}")
        interest = [ln for ln in lines if ln["account"] == acc["interest"]]
        if interest:
            if rec.get("pattern") != "loan_payment":
                probs.append(f"{k['id']}: Apr Entries splits it into interest, match did not see a loan payment")
                continue
            # C-02: interest = balance before the payment x annual rate / periods per year.
            calc = (Decimal(rec["loan_balance_before_c"]) * Decimal(str(c02["annual_rate"]))
                    / Decimal(c02["periods_per_year"])).quantize(Decimal(1), rounding=ROUND_HALF_UP)
            if int(calc) != side_c(interest[0]):
                probs.append(f"{k['id']}: balance before {money(rec['loan_balance_before_c'])} gives interest "
                             f"{money(int(calc))}, Apr Entries books {money(side_c(interest[0]))}")
    return probs


def check_groups(loaded, matched, key, rules):
    """C-10 tests the equipment threshold on the group total: every Equipment bill Apr Entries books that is
    under the threshold alone must sit in a match group whose total reaches it, with all its Equipment siblings."""
    probs = []
    threshold = cents(find_item(rules, "C-10")["action"]["threshold"])
    equipment = rules["accounts"]["equipment"]
    bills = {b["id"]: b for b in loaded["rows"]["bills"]}
    eq = [sid for sid in bills if any(ln["account"] == equipment for ln in key.get(sid, []))]
    for sid in eq:
        b = bills[sid]
        if b["amount_c"] >= threshold:
            continue
        g = matched["groups"].get(matched["rows"].get(sid, {}).get("group"))
        if g is None:
            probs.append(f"{sid}: Equipment at {money(b['amount_c'])} (under {money(threshold)}) but in no group")
            continue
        if g["total_c"] < threshold:
            probs.append(f"{sid}: its group {g['key']} totals {money(g['total_c'])}, under {money(threshold)}")
        siblings = {s for s in eq if norm_bill_number(bills[s]["bill_number"]) == g["bill_number"]
                    and bills[s]["vendor"] == g["vendor"]}
        if siblings != set(g["members"]):
            probs.append(f"{sid}: group {g['key']} has {sorted(g['members'])}, Apr Entries books {sorted(siblings)} as Equipment")
    return probs


def check_accruals(loaded, matched, key, rules):
    """A bill that debits Accrued Expenses (R-10) must true up an opening accrual, at the accrual's amount."""
    probs = []
    accrued_acct = rules["accounts"]["accrued_expenses"]
    accrued = loaded["opening"]["accrued_electric"]
    for b in loaded["rows"]["bills"]:
        rec = matched["rows"].get(b["id"], {})
        debit = [ln for ln in key.get(b["id"], []) if ln["account"] == accrued_acct and cents(ln["debit"])]
        ref = rec.get("trues_up_accrual")
        if bool(debit) != bool(ref):
            probs.append(f"{b['id']}: Apr Entries {'reverses' if debit else 'does not reverse'} an accrual, "
                         f"match trues up {ref!r}")
        elif debit and accrued[ref]["amount_c"] != cents(debit[0]["debit"]):
            probs.append(f"{b['id']}: accrual {ref} is {money(accrued[ref]['amount_c'])}, "
                         f"Apr Entries reverses {money(cents(debit[0]['debit']))}")
    return probs


def check_duplicates(loaded, matched, key):
    """Every duplicate points at a real original (integrity.check_duplicates); April also: no bill that
    Apr Entries books is held as a duplicate."""
    probs = integrity.check_duplicates(loaded, matched)
    if key is None:
        return probs
    rows = all_rows(loaded)
    return probs + [f"{sid}: held as a duplicate of {rec['duplicate_of']}, but Apr Entries books it"
                    for sid, rec in matched["rows"].items()
                    if rec.get("duplicate_of") and rows.get(sid, {}).get("kind") == "bills" and sid in key]


def check_entries(lines):
    """Every (source, account) of the engine's lines equals Apr Entries (eval.diff_entries)."""
    return [f"{group}: {kind} {acct} expected {fmt_side(e)} got {fmt_side(g)}"
            for group, bad in diff_entries(expected_lines(), lines).items() for kind, acct, e, g in bad]


def check_pnl(lines, pnl, graded):
    """The P&L equals what its own lines add up to (integrity.check_pnl), and when graded (April) the
    Corrected column of Apr P&L."""
    probs = integrity.check_pnl(lines, pnl)
    if graded:
        exp_lines, exp_totals = expected_pnl()
        probs += [f"{label}: Corrected P&L {money(e) if e is not None else 'none'}, engine {money(g) if g is not None else 'none'}"
                  for label, e, g in diff_pnl(exp_lines, exp_totals, pnl)]
    return probs


def check_hard(outs, rules):
    """The engine's own pre-publish checks (checks.hard_problems): balance, contract, reasons, coverage."""
    return hard_problems(outs["lines"], rules, outs["loaded"]["source_ids"], outs["coverage"])


def as_json(obj):
    """obj as it reads back from a JSON file (dates and Decimals become strings, as common.write_json writes
    them), so it can be compared with a published file."""
    return json.loads(json.dumps(obj, default=str))


def check_published(month, outs, rules, publish_dir, read):
    """Phase 5: the month as the portal shows it, publish_dir/{month}/. Returns None when nothing is published
    and the month may wait (May until Phase 6), else a list of problems:
      - a file missing (a half-published folder);
      - run.json not from a passing run of this month and schema, or read by the fixture (run.py publishes
        model readings only: the portal must show what the model read);
      - April: eval.py on the published entries.json and pnl.json (Apr Entries, Corrected P&L, contract);
      - --read cache: stale, the published files differ from what this run built from the same cached
        answers, so the code, rules or cache changed after the last publish (re-run engine/run.py)."""
    folder = Path(publish_dir) / month.key
    if not folder.exists():
        if month.answer_key:   # CLAUDE.md: April is closed and published before May is touched
            return [f"nothing published at {folder}: run engine/run.py --month {month.key}"]
        return None
    missing = [f for f in PUBLISHED_FILES if not (folder / f).exists()]
    if missing:
        return [f"{folder} is missing {', '.join(missing)}"]
    run = load_json(folder / "run.json")
    want = {"month": month.key, "status": "passed", "schema": SCHEMA_VERSION}
    probs = [f"run.json {k} is {run.get(k)!r}, not {v!r}" for k, v in want.items() if run.get(k) != v]
    if run.get("read_mode") not in PUBLISH_READS:
        probs.append(f"run.json read_mode is {run.get('read_mode')!r}: only model readings are published")
    if month.answer_key:
        res = evaluate(load_json(folder / "entries.json"), load_json(folder / "pnl.json"), rules)
        probs += [f"eval.py on the published files: {name}: {p}" for name, v in res.items() for p in flat(v)]
    if read == "cache":
        stale = [name for name, obj in output_files(month, outs).items() if load_json(folder / name) != as_json(obj)]
        if stale:
            probs.append(f"stale: published {', '.join(stale)} differ from what the current code and cached readings "
                         f"build; re-run engine/run.py --month {month.key}")
    return probs


# ---------- scoring the model's readings against the fixture ----------

# Fields graded field by field (decided with the accountant), then fields only reported.
SCORED_FIELDS = ("tag", "booked_or_asked", "split", "shipped_qty", "client_says", "match", "evidence_messages")
REPORTED_FIELDS = ("confidence", "precedent", "why")


def field_values(reading):
    """The comparable value of every scored and reported field of one reading (None: no reading at all).
    booked_or_asked: 'asked' when the rules will not book it (readings.is_asked)."""
    if reading is None:
        return None
    return {"tag": reading.get("tag"),
            "booked_or_asked": "asked" if is_asked(reading) else "booked",
            "split": sorted((p["tag"], cents(p["amount"])) for p in reading["split"]) if reading.get("split") else None,
            "shipped_qty": reading.get("shipped_qty"),
            "client_says": (reading["client_says"]["message"], reading["client_says"]["tag"]) if reading.get("client_says") else None,
            "match": reading.get("match"),
            "evidence_messages": sorted({e["source"] for e in reading.get("evidence", []) if e.get("source") != "row"}),
            "confidence": reading.get("confidence"), "precedent": reading.get("precedent"), "why": reading.get("why")}


def score_readings(readings, fixture):
    """Field-by-field agreement of the run's model readings with the fixture, over the rows the fixture reads.
    A row with no usable reading (missing, invalid, refused) scores wrong on every graded field.
    Returns {"rows": n, "fields": {field: [agree, n]}, "disagree": [(sid, field, fixture, model)],
    "reported": [(sid, field, fixture, model)] for the reported-only fields that differ}."""
    ref = {**fixture["rows"], **{f"open item {k}": v for k, v in fixture["open_items"].items()}}
    got = {**readings["rows"], **{f"open item {k}": v for k, v in readings["open_items"].items()}}
    out = {"rows": len(ref), "fields": {f: [0, 0] for f in SCORED_FIELDS}, "disagree": [], "reported": []}
    for sid in sorted(ref):
        want, have = field_values(ref[sid]), field_values(got.get(sid))
        for f in SCORED_FIELDS:
            out["fields"][f][1] += 1
            if have is not None and have[f] == want[f]:
                out["fields"][f][0] += 1
            else:
                out["disagree"].append((sid, f, want[f], have[f] if have else "no reading"))
        for f in REPORTED_FIELDS:
            if have is not None and have[f] != want[f] and f != "why":
                out["reported"].append((sid, f, want[f], have[f]))
    return out


# ---------- the accountant's own reading of May ----------

def check_may_expected(month, outs, rules, may_expected, csv_dir=None):
    """Grade May's outputs against the accountant's hand-written reading (eval_may.grade_may, on the files as
    run.py would publish them). Returns (problems, note): one problem per disagreement or file problem; the
    note counts what eval.py --month may lists for review without failing (unsure, not covered, flags the
    file does not expect)."""
    res = eval_may.grade_may(may_expected, as_json(output_files(month, outs)), rules,
                             eval_may.bill_number_ids(csv_dir))
    probs = [f"may_expected.json: {p}" for p in res["problems"]]
    probs += [f"{d['id']} {d['what']}: expected {d['expected']}; engine {d['engine']}" for d in res["disagree"]]
    note = (f"may_expected.json: agreed {res['agreed']}/{res['graded']}; {len(res['unsure'])} unsure, "
            f"{len(res['uncovered'])} sources not covered, {len(res['unexpected_flags'])} engine flags it does not "
            "expect (eval.py --month may lists them)")
    return probs, note


# ---------- grading ----------

def grade(month_key, outs, rules, csv_dir=None, read="fixture", publish_dir=None, may_expected=None):
    """Grade one month's stage outputs. Pure: reads the workbook (and publish_dir), never runs a stage, so the
    selftest can hand it mutated outputs. Returns {"checks": {name: [problem]}, "pending": [{"what","phase",
    "why"}], "notes": [str], "closing": {...}, "expected": Open Items at the close or None, "pnl": {...}}.
    read: which reader read the rows no alias decides (fixture, cache, live). publish_dir: where the portal's
    data is (the CLI: portal/public/data/); None skips the `published` check. may_expected: May only, the
    accountant's reading (the parsed file; the CLI passes it); None or an empty one leaves it pending."""
    month = month_config(month_key)
    csv_dir = csv_dir or CSV_DIR
    key = answer_key_by_source() if month.answer_key else None
    loaded, matched = outs["loaded"], outs["matched"]
    checks = {
        "load": check_load(month, loaded, csv_dir),
        "sources": check_sources(month, outs, set(key) if key is not None else None),
        "readings": check_readings(outs["readings"]),
        "settlements": check_settlements(loaded, matched, key, rules["accounts"]),
        "duplicates": check_duplicates(loaded, matched, key),
        "pnl": check_pnl(outs["lines"], outs["pnl"], graded=key is not None),
        "hard": check_hard(outs, rules),
        "ledger": check_ledger(outs, rules),
        "booked": integrity.check_booked(outs),
        "review": integrity.check_review(outs),
    }
    expected = None
    if key is not None:
        expected = closing_open_items(month, csv_dir)
        checks.update({
            "patterns": check_patterns(loaded, matched, key, rules),
            "groups": check_groups(loaded, matched, key, rules),
            "accruals": check_accruals(loaded, matched, key, rules),
            "entries": check_entries(outs["lines"]),
            "rollforward": check_rollforward(outs["closing"], expected),
        })
    notes, pending = [], []
    if publish_dir is not None:
        published = check_published(month, outs, rules, publish_dir, read)
        if published is not None:
            checks["published"] = published
        else:
            notes.append(f"nothing published for {month_key} yet: not checked")
    else:
        notes.append("published folder not checked (the CLI checks portal/public/data/)")
    if key is None:
        if may_expected is not None and not eval_may.is_empty(may_expected):
            checks["may_expected"], note = check_may_expected(month, outs, rules, may_expected, csv_dir)
            notes.append(note)
        else:
            pending.append({"what": "your reading of May", "phase": 6, "why": "write engine/may_expected.json by "
                            "hand before the live May run; eval.py --month may and this check grade May against it"})
    if read == "fixture":
        by = Counter(outs["readings"]["by"].values())
        notes.append(f"{by['model']} rows read by the hand-written fixture ({by['alias']} by vendor alias); "
                     "--read cache scores the model's committed answers against it")
    order = APRIL_CHECKS if key is not None else MAY_CHECKS
    return {"checks": {c: checks[c] for c in order if c in checks}, "pending": pending, "notes": notes,
            "closing": outs["closing"], "expected": expected, "pnl": outs["pnl"], "review": outs["review"]}


# ---------- report ----------

def fmt_amount(v):
    """A roll-forward value for the report: cents -> money; {ref: cents} -> 'REF 1.00, ...'."""
    if isinstance(v, dict):
        return ", ".join(f"{k} {money(c)}" for k, c in sorted(v.items())) or "none"
    return money(v)


def report(month_key, result, run_id):
    """Print one month's stage eval: each check, the closing state, the P&L, review items, pending, PASS/FAIL."""
    month = month_config(month_key)
    print(f"STAGE EVAL {month_key.upper()} through {STAGES_BUILT[-1]} (stages: {', '.join(STAGES_BUILT)})  run {run_id}")
    for name, probs in result["checks"].items():
        print(f"  {name:<12} {'ok' if not probs else str(len(probs)) + ' problem(s)'}")
        for p in probs:
            print(f"      {p}")
    expected = result["expected"]
    label = f"Open Items {month.closing_as_of}" if expected else f"projected {month.end} (not graded)"
    print(f"  closing state vs {label}")
    for item in ROLLFORWARD_ITEMS:
        got = normalized(item, result["closing"][item])
        line = f"      {item:<20} {fmt_amount(got)}"
        if item == "prepaids":
            line += "  (months left: " + ", ".join(f"{r} {n}" for r, n in sorted(result["closing"]["prepaid_months_left"].items())) + ")"
        if expected and normalized(item, expected[item]) != got:
            line += f"   (Open Items: {fmt_amount(normalized(item, expected[item]))})"
        print(line)
    totals = result["pnl"]["totals"]
    print(f"  P&L {'(graded vs Apr P&L Corrected)' if expected else '(projected, not graded)'}: "
          + ", ".join(f"{k} {v:,.2f}" for k, v in totals.items()))
    if result.get("score"):
        sc, st = result["score"], result.get("reader_stats", {})
        print(f"  reading score vs fixture ({sc['rows']} rows the model reads; reader: "
              + ", ".join(f"{k} {v}" for k, v in st.items()) + ")")
        print("      " + ", ".join(f"{f} {a}/{n}" for f, (a, n) in sc["fields"].items()))
        unread = sorted({sid for sid, _, _, have in sc["disagree"] if have == "no reading"})
        if unread:
            print(f"      no usable reading (every graded field wrong): {', '.join(unread)}")
        for sid, f, want, have in sc["disagree"]:
            if sid not in unread:
                print(f"      {sid:<8} {f:<18} fixture {want!r}  model {have!r}")
        for sid, f, want, have in sc["reported"]:
            print(f"      {sid:<8} {f:<18} (reported) fixture {want!r}  model {have!r}")
    kinds = Counter(r["kind"] for r in result["review"])
    print("  for the accountant: " + (", ".join(f"{n} {k}" for k, n in sorted(kinds.items())) or "nothing"))
    for n in result.get("notes", []):
        print(f"  note: {n}")
    print("  PENDING (later phases)" + ("" if result["pending"] else ": none"))
    for p in result["pending"]:
        print(f"      Phase {p['phase']}: {p['what']}: {p['why']}")
    failed = [c for c, v in result["checks"].items() if v]
    print("  " + ("PASS" if not failed else "FAIL: " + ", ".join(failed)))
    return len(failed)


def evaluate_month(month_key, runs_dir=None, csv_dir=None, quiet=False, read="fixture", refresh=False, reader=None,
                   publish_dir=None, may_expected=None):
    """Run the built stages in a traced run, grade them, record the checks on the run, print the report.
    read: fixture | cache | live (module header); refresh: live only, ignore cached answers. reader: an
    already built reader (tests pass a ModelReader with a fake call). publish_dir: the portal's data folder
    to check (main() passes portal/public/data/; None skips it, so tests never depend on it). may_expected:
    the accountant's May reading (main() passes engine/may_expected.json; None leaves it pending). Returns
    (result, tracer). The run finishes 'passed' or 'failed' by the checks."""
    rules = load_rules()
    if reader is None and read != "fixture":
        reader = ModelReader(month_key, mode=read, refresh=refresh)
    t = Tracer(month_key, read_mode=read, runs_dir=runs_dir)
    with t:
        outs = run_stages(month_key, t, rules, csv_dir, reader=reader)
        res = grade(month_key, outs, rules, csv_dir, read, publish_dir, may_expected)
        if reader is not None:
            res["score"] = score_readings(outs["readings"], load_fixture(month_key))
            res["reader_stats"] = getattr(reader, "stats", {})
            t.event("reading_score", fields=res["score"]["fields"], disagree=res["score"]["disagree"])
        t.record_checks(res["checks"])
        t.event("stage_eval", stages=list(STAGES_BUILT), pending=res["pending"])
        t.finish("failed" if any(res["checks"].values()) else "passed")
    if not quiet:
        report(month_key, res, t.run_id)
    return res, t


# ---------- selftest ----------
# The stage eval is a referee too: if a check never fires, a broken stage would pass. Each mutation
# below breaks one thing in the real stage outputs and asserts exactly which checks fire (as in eval.py).

def bank_whatif(dst, month_key, changes, csv_dir=None):
    """Copy the CSV export to dst and edit the month's bank tab, to try an input the workbook does not
    have (one payment for two bills). changes: {bank id: (description, amount text), or None to drop it}.
    Title rows and every other row are copied as they are. Returns dst, to pass as csv_dir."""
    shutil.copytree(csv_dir or CSV_DIR, dst)
    path = Path(dst) / month_config(month_key).tab_file("bank")
    with path.open(newline="", encoding="utf-8") as f:
        rows = list(csv.reader(f))
    out = []
    for r in rows:
        if r and r[0] in changes:
            if changes[r[0]] is None:
                continue
            r = [r[0], r[1], *changes[r[0]]]   # Txn ID, Date, Description, Amount
        out.append(r)
    with path.open("w", newline="", encoding="utf-8") as f:
        csv.writer(f).writerows(out)
    return dst


def selftest():
    """Grade golden and deliberately broken stage outputs. Returns 0 if every verdict is right."""
    rules = load_rules()
    outs = {}
    with tempfile.TemporaryDirectory() as tmp:
        for key in ("apr", "may"):
            t = Tracer(key, runs_dir=tmp)
            outs[key] = run_stages(key, t, rules)
            t.finish("passed")
    failures = []

    def check(name, cond, got=None):
        """Print one verdict and remember failures (with the checks that actually fired)."""
        print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"   fired: {sorted(got or [])}"))
        if not cond:
            failures.append(name)

    def fired(key, may_expected=None, **parts):
        """Names of the checks with problems when some stage outputs are replaced by mutated copies."""
        res = grade(key, {**outs[key], **parts}, rules, may_expected=may_expected)
        return {k for k, v in res["checks"].items() if v}

    def mutated(key, part):
        """A deep copy of one stage output to break."""
        return copy.deepcopy(outs[key][part])

    def verdict(name, key, expect, may_expected=None, **parts):
        """Check that exactly `expect` fires for the mutated outputs (and May reading, if given)."""
        got = fired(key, may_expected, **parts)
        check(name, got == expect, got)

    def line(lines, sid, account):
        """The output line of a source on an account (to mutate it)."""
        return next(ln for ln in lines if ln["source_id"] == sid and ln["account"] == account)

    print("stage eval selftest")
    verdict("golden April passes every check", "apr", set())
    verdict("golden May passes every check", "may", set())

    # ----- load and match (Phase 2) -----
    m = mutated("apr", "matched")  # match misses that K-414 pays B-401 (HB-2204)
    m["rows"]["K-414"].pop("settles"); m["rows"]["B-401"].pop("settled_by")
    verdict("K-414 loses its settlement -> settlements only", "apr", {"settlements"}, matched=m)

    m = mutated("apr", "matched")  # a real April bill wrongly held as a duplicate
    m["rows"].setdefault("B-407", {})["duplicate_of"] = "B-401"
    verdict("B-407 held as a duplicate -> duplicates only", "apr", {"duplicates"}, matched=m)

    m = mutated("apr", "matched")  # ME-302 not grouped: C-10 would test 1,980 and 640 alone
    del m["groups"][m["rows"]["B-411"]["group"]]
    m["rows"]["B-411"].pop("group"); m["rows"]["B-412"].pop("group")
    verdict("ME-302 group split -> groups only", "apr", {"groups"}, matched=m)

    ld = mutated("apr", "loaded")  # load silently drops a bank row: its entry and coverage no longer match
    ld["rows"]["bank"] = [k for k in ld["rows"]["bank"] if k["id"] != "K-426"]
    ld["source_ids"].remove("K-426")
    verdict("bank row K-426 dropped -> load, sources, hard, ledger", "apr", {"load", "sources", "hard", "ledger"}, loaded=ld)

    m = mutated("apr", "matched")  # wrong loan balance would give the wrong C-02 interest
    m["rows"]["K-408"]["loan_balance_before_c"] = 2300000
    verdict("loan balance before is wrong -> patterns only", "apr", {"patterns"}, matched=m)

    m = mutated("apr", "matched")  # the March electric bill no longer trues up its accrual
    m["rows"]["B-402"].pop("trues_up_accrual")
    verdict("B-402 loses its accrual link -> accruals only", "apr", {"accruals"}, matched=m)

    # ----- read, resolve, compute, month end, P&L (Phase 3) -----
    rd = mutated("apr", "readings")  # a needed reading never arrived
    rd["rows"].pop("CC-416"); rd["missing"].append("CC-416")
    verdict("reading for CC-416 missing -> readings only", "apr", {"readings"}, readings=rd)

    ln = mutated("apr", "lines")  # C-03 beat C-09: inbound coffee freight booked to Shipping
    line(ln, "B-404", 5000)["account"] = 5200
    verdict("B-404 booked to Shipping, not Coffee Beans -> entries and pnl", "apr", {"entries", "pnl"}, lines=ln)

    ln = mutated("apr", "lines")  # the insurance release never booked (C-01): drop that whole entry
    insurance = next(x["entry"] for x in ln if x["source_tab"] == MONTH_END and x["account"] == 6100)
    ln = [x for x in ln if x["entry"] != insurance]
    verdict("insurance release dropped -> entries, pnl, ledger", "apr", {"entries", "pnl", "ledger"}, lines=ln)

    p = mutated("apr", "pnl"); p["totals"]["Net Income"] += 0.01
    verdict("P&L Net Income off by a cent -> pnl only", "apr", {"pnl"}, pnl=p)

    c = mutated("apr", "closing"); c["loan_c"] += 58000  # as if the whole payment went to interest
    verdict("closing loan balance wrong -> rollforward and ledger", "apr", {"rollforward", "ledger"}, closing=c)

    c = mutated("apr", "closing"); c["prepaid_months_left"]["K-403"] = 12
    verdict("K-403 months left wrong -> rollforward only", "apr", {"rollforward"}, closing=c)

    ln = mutated("apr", "lines")  # an engine line claiming the accountant's label
    line(ln, "K-401", 6400)["decided_by"] = "Accountant"
    verdict("engine line labelled Accountant -> hard only", "apr", {"hard"}, lines=ln)

    cov = mutated("apr", "coverage"); cov["W-1050"] = {"state": "booked"}  # W-1050 not deferred to May
    verdict("W-1050 covered booked instead of deferred -> sources only", "apr", {"sources"}, coverage=cov)

    m = mutated("may", "matched")  # May has no answer key, but a payment that does not match still fails;
    m["rows"]["K-504"]["settles"][0]["matches"] = False  # and unflagged, nothing put it in the review queue
    verdict("May: K-504 settles at the wrong amount, unflagged -> settlements and review", "may",
            {"settlements", "review"}, matched=m)

    rv = [r for r in mutated("may", "review") if r["source_id"] != "K-518"]  # an Ask Client line nobody is asked about
    verdict("May: K-518's Ask Client item dropped from the queue -> review only", "may", {"review"}, review=rv)

    rv = mutated("may", "review")  # month end could not release a prepaid (no usable reading of CC-403)
    rv.append({"source_id": "CC-403", "kind": "error", "message": "prepaid CC-403: no reading of what it is"})
    verdict("May: a prepaid month end could not release -> booked only", "may", {"booked"}, review=rv)

    ln = mutated("may", "lines")  # May: an unbalanced rent entry
    line(ln, "K-501", 6400)["debit"] = 3200.01
    verdict("May: K-501 unbalanced -> pnl and hard", "may", {"pnl", "hard"}, lines=ln)

    c = mutated("may", "closing"); c["open_invoices"]["W-1056"] = 180000  # all 60 bags as if shipped
    verdict("May: W-1056 open at 1,800 in the closing state -> ledger only", "may", {"ledger"}, closing=c)

    # ----- the accountant's May reading (Phase 6) -----
    # A one-record reading of K-508, written from the engine's own lines (so it agrees), then K-508 as the
    # April first close booked the loan (all 760 to interest, before C-02): only may_expected fires.
    k508 = [x for x in outs["may"]["lines"] if x["source_id"] == "K-508"]
    rec = {"entries": [{"account": x["account"], **({"debit": x["debit"]} if x["debit"] else {"credit": x["credit"]})}
                       for x in k508], "decided_by": eval_may.leading_id(k508[0]["reason"]), "confidence": "sure"}
    verdict("May: a reading that agrees on K-508 -> nothing fires", "may", set(),
            may_expected={"month": "may", "sources": {"K-508": rec}})
    wrong = dict(rec, entries=[{"account": 6150, "debit": 760.0}, {"account": 1000, "credit": 760.0}])
    verdict("May: a reading with K-508 all interest -> may_expected only", "may", {"may_expected"},
            may_expected={"month": "may", "sources": {"K-508": wrong}})

    # ----- the published folder (Phase 5) -----
    def patch_json(path, **change):
        """Rewrite one published JSON file with some top-level fields changed."""
        write_json(path, {**load_json(path), **change})

    def edit_amount(folder):
        """Change one published April amount by hand: K-401's rent debit 3,200 -> 3,100."""
        lines = load_json(folder / "entries.json")
        line(lines, "K-401", 6400)["debit"] = 3100.0
        write_json(folder / "entries.json", lines)

    def published(name, key, edit=None, expect=("published",), **parts):
        """Publish the golden outputs to a temp folder as run.py would after a passing cache run, apply
        edit(folder), grade with --read cache (so staleness is checked), and check exactly `expect` fires."""
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / key
            write_outputs(folder, month_config(key), outs[key])
            write_json(folder / "run.json", {"schema": SCHEMA_VERSION, "month": key, "status": "passed",
                                             "read_mode": "cache"})
            write_json(folder / "decisions.json", {})
            if edit:
                edit(folder)
            res = grade(key, {**outs[key], **parts}, rules, read="cache", publish_dir=tmp)
        got = {k for k, v in res["checks"].items() if v}
        check(name, got == set(expect), got)

    published("golden April published -> nothing fires", "apr", expect=())
    published("golden May published -> nothing fires", "may", expect=())
    published("April not published -> published only", "apr", edit=shutil.rmtree)
    published("pnl.json missing from the April folder -> published only", "apr",
              edit=lambda f: (f / "pnl.json").unlink())
    published("published run.json says failed -> published only", "apr",
              edit=lambda f: patch_json(f / "run.json", status="failed"))
    published("published April read by the fixture -> published only", "apr",
              edit=lambda f: patch_json(f / "run.json", read_mode="fixture"))
    published("a published April amount edited by hand -> published only", "apr", edit=edit_amount)
    ln = mutated("may", "lines"); line(ln, "K-501", 6400)["reason"] += " (reworded)"  # code changed since publish
    published("May: a reason reworded after the publish (stale) -> published only", "may", lines=ln)

    # ----- one bank line naming several documents (inputs changed, every stage re-run) -----
    def whatif(name, key, changes, expect):
        """Re-run every stage on a copy of the CSVs with bank lines changed, and check exactly `expect` fires."""
        with tempfile.TemporaryDirectory() as tmp:
            d = bank_whatif(Path(tmp) / "csv", key, changes)
            t = Tracer(key, runs_dir=Path(tmp) / "runs")
            res = grade(key, run_stages(key, t, rules, csv_dir=d), rules, csv_dir=d)
            t.finish("passed")
        got = {k for k, v in res["checks"].items() if v}
        check(name, got == expect, got)

    # K-519 and K-520 (486 each) paid as one 972 transfer: settled in full, nothing fires.
    whatif("May: one payment of 972 for BX-7815 and BX-7816 -> nothing fires", "may",
           {"K-519": ("BOXLINE PACKAGING BX-7815 BX-7816", "-972"), "K-520": None}, set())
    # The same transfer 172 short: applied in the order named, BX-7816 left part open, flagged.
    whatif("May: 800 for BX-7815 and BX-7816 (972) -> settlements only", "may",
           {"K-519": ("BOXLINE PACKAGING BX-7815 BX-7816", "-800"), "K-520": None}, {"settlements"})

    print("stage eval selftest " + ("PASS" if not failures else f"FAIL ({len(failures)})"))
    return 1 if failures else 0


def main():
    """CLI: run the stage eval for one month or both, or its selftest. Exit 0 clean, 1 problems, 2 inputs missing."""
    from load import LoadError
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--month", choices=["apr", "may", "all"], default="all")
    ap.add_argument("--read", choices=["fixture", "cache", "live"], default="fixture",
                    help="who reads the rows no vendor alias decides (default: the hand-written fixture)")
    ap.add_argument("--refresh", action="store_true", help="--read live: ignore cached answers")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if not (CSV_DIR / "Apr_Entries.csv").exists():
        print(f"missing {CSV_DIR}: run engine/export_csv.py first")
        sys.exit(2)
    if a.selftest:
        sys.exit(selftest())
    refuse, message = dirty_refusal(a.read, False, dirty_paths())   # the stage eval never publishes
    if message:
        print(f"STAGE EVAL: {message}\n")
    if refuse:
        sys.exit(EXIT_DIRTY)
    failed = 0
    # The accountant's May reading, graded once it has content (the engine itself never reads it).
    own = load_json(eval_may.EXPECTED_PATH) if eval_may.EXPECTED_PATH.exists() else None
    for key in (["apr", "may"] if a.month == "all" else [a.month]):
        try:
            res, _ = evaluate_month(key, read=a.read, refresh=a.refresh, publish_dir=PUBLISH_DIR,
                                    may_expected=own if key == "may" else None)
        except LoadError as e:  # a broken tab or opening balance: nothing to grade
            print(f"STAGE EVAL {key.upper()}: cannot load: {e}")
            sys.exit(2)
        failed += any(res["checks"].values())
        print()
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
