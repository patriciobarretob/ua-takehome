"""Tests for engine/eval_may.py: grading the engine's May against the accountant's hand-written reading.

The grader is tested with synthetic expectations only, never with engine/may_expected.json's content: that
file is the accountant's, written by hand, and the suite must stay green whatever it says. The mirror
expectation below is built mechanically from the engine's own May (fixture readings), so it agrees
everywhere; each test then changes one thing and asserts exactly what the grader reports.
Also guarded here: no engine pipeline module mentions may_expected.json (the engine must never read it).
Run: .venv/bin/pytest engine/tests/test_eval_may.py
"""
import copy
import json
import re
from pathlib import Path

import pytest

import eval_may
from common import MONTH_END, ROOT, load_json, load_rules, month_config, write_json
from run import output_files, run_stages
from stage_eval import as_json
from tracer import Tracer

ENGINE = ROOT / "engine"
# Every module the engine runs to close a month. None may mention the expectation file: it is graded
# against, never read (Phase 6: an independent second reading).
PIPELINE = ("load", "match", "readings", "read", "resolve", "compute", "month_end", "pnl", "run", "integrity",
            "checks", "tracer", "common", "explain")


@pytest.fixture(scope="module")
def files(tmp_path_factory):
    """May's four graded files as the portal would read them, built from the fixture readings (no API)."""
    rules = load_rules()
    t = Tracer("may", read_mode="fixture", runs_dir=tmp_path_factory.mktemp("runs"))
    with t:
        outs = run_stages("may", t, rules)
        t.finish("passed")
    return as_json(output_files(month_config("may"), outs))


def split_sides(lines):
    """Engine lines -> expectation lines, one side each, summed per account (the grader compares this way)."""
    tot = {}
    for ln in lines:
        d, c = tot.get(ln["account"], (0, 0))
        tot[ln["account"]] = (round(d + (ln["debit"] or 0), 2), round(c + (ln["credit"] or 0), 2))
    out = []
    for acct, (d, c) in tot.items():
        out += ([{"account": acct, "debit": d}] if d else []) + ([{"account": acct, "credit": c}] if c else [])
    return out


def mirror(files):
    """An expectation that says exactly what the engine did: every booked source, non-entry, message
    conflict, month-end entry, P&L line and balance. Used only to test the grader."""
    entries, review, close = files["entries.json"], files["review.json"], files["close.json"]
    by_src = {}
    for ln in entries:
        if ln["source_tab"] != MONTH_END:
            by_src.setdefault(ln["source_id"], []).append(ln)
    sources = {}
    for sid, lines in by_src.items():
        rec = {"entries": split_sides(lines), "date": lines[0]["date"], "reason": "mirror", "confidence": "sure"}
        if all(ln["decided_by"] == "Ask Client" for ln in lines):
            rec.update(decided_by="Ask Client", question="what is it?")
        else:
            ids = [eval_may.leading_id(ln["reason"]) for ln in lines]
            rec["decided_by"] = ids[0]
            for e in rec["entries"]:
                e["decided_by"] = next(i for ln, i in zip(lines, ids) if ln["account"] == e["account"])
        sources[sid] = rec
    deferred = {r["source_id"]: r["month"] for r in review if r["kind"] == "deferred"}
    non_entries = {sid: {"state": state, **({"month": deferred[sid]} if sid in deferred else {}),
                         "reason": "mirror", "confidence": "sure"}
                   for state, ids in close["coverage"].items() if state in eval_may.NON_ENTRY_STATES for sid in ids}
    flags = [{"source_id": r["source_id"], "message": r["message_id"], "reason": "mirror", "confidence": "sure"}
             for r in review if r["kind"] == "message_conflict"]
    by_entry = {}
    for ln in entries:
        if ln["source_tab"] == MONTH_END:
            by_entry.setdefault(ln["entry"], []).append(ln)
    month_end = [{"description": e, "entries": split_sides(lines), "decided_by": eval_may.leading_id(lines[0]["reason"]),
                  "reason": "mirror", "confidence": "sure"} for e, lines in by_entry.items()]
    pnl = {**files["pnl.json"]["lines"], **files["pnl.json"]["totals"]}
    balances = {k: round(f(close["closing"]), 2) for k, f in eval_may.BALANCES.items()}
    return {"month": "may", "sources": sources, "non_entries": non_entries, "flags": flags,
            "month_end": month_end, "totals": {"pnl": pnl, "balances": balances}}


def grade(exp, files, bill_numbers=None):
    """grade_may with the real rules, on a copy of the files so a test may mutate them."""
    return eval_may.grade_may(exp, copy.deepcopy(files), load_rules(), bill_numbers)


def disagreeing(res):
    """{(id, what)} of every disagreement: the exact set a test expects."""
    return {(d["id"], d["what"]) for d in res["disagree"]}


# ---------- agreement ----------

def test_the_engine_agrees_with_its_own_mirror(files):
    """A reading that says what the engine did grades clean: nothing disagrees, nothing is left uncovered,
    no flag is unexpected, and the engine's own checks pass on the May lines."""
    res = grade(mirror(files), files)
    assert res["problems"] == [] and res["disagree"] == []
    assert res["uncovered"] == [] and res["unexpected_flags"] == []
    assert not any(res["checks"].values())
    assert res["agreed"] == res["graded"] > 100


def test_line_order_and_splitting_do_not_matter(files):
    """Lines are compared per account: the same amounts written in another order, or one debit written as
    two, still agree."""
    exp = mirror(files)
    rec = exp["sources"]["K-508"]
    rec["entries"].reverse()
    first = rec["entries"][0]
    side = "debit" if "debit" in first else "credit"
    half = round(first[side] / 2, 2)
    rec["entries"][0:1] = [dict(first, **{side: half}), dict(first, **{side: round(first[side] - half, 2)})]
    assert grade(exp, files)["disagree"] == []


# ---------- one disagreement per kind ----------

def test_a_wrong_amount_is_one_disagreement(files):
    """K-508 expected all 760 to interest (April's first-close error): exactly K-508's lines disagree, with
    both readings and both reasons in the item."""
    exp = mirror(files)
    exp["sources"]["K-508"].update(entries=[{"account": 6150, "debit": 760.0}, {"account": 1000, "credit": 760.0}],
                                   reason="all interest")
    res = grade(exp, files)
    assert disagreeing(res) == {("K-508", "lines")}
    d = res["disagree"][0]
    assert d["expected"] == "Dr 6150 760.00, Cr 1000 760.00"
    assert d["engine"] == "Dr 2500 584.35, Dr 6150 175.65, Cr 1000 760.00"
    assert d["reason"] == "all interest" and d["engine_reason"].startswith("C-02")


def test_a_different_rule_is_a_disagreement(files):
    """Same numbers, different provenance: expecting C-05 on CC-514 (it was that transaction only) disagrees."""
    exp = mirror(files)
    exp["sources"]["CC-514"]["decided_by"] = "C-05"
    for e in exp["sources"]["CC-514"]["entries"]:
        e.pop("decided_by", None)
    assert disagreeing(grade(exp, files)) == {("CC-514", "decided_by")}


def test_ask_client_where_the_engine_booked(files):
    """Expecting Ask Client on a row the engine booked by a rule disagrees on the lines and the decider."""
    exp = mirror(files)
    exp["sources"]["K-514"] = {"entries": [{"account": 1900, "debit": 1500.0}, {"account": 1000, "credit": 1500.0}],
                               "decided_by": "Ask Client", "question": "What is this?", "confidence": "sure"}
    res = grade(exp, files)
    assert disagreeing(res) == {("K-514", "lines"), ("K-514", "decided_by")}
    assert {"id": "K-514", "expected": "What is this?", "engine": None} in res["questions"]


def test_ask_client_questions_are_shown_side_by_side(files):
    """Agreeing Ask Client lines still list both questions, wording ungraded."""
    res = grade(mirror(files), files)
    qs = {q["id"]: q for q in res["questions"]}
    assert set(qs) == {"K-518", "CC-516"}
    assert qs["K-518"]["expected"] == "what is it?" and "1,840.00" in qs["K-518"]["engine"]


def test_a_wrong_date_is_a_disagreement(files):
    """W-1050 is income on its ship date (C-12): expecting the April invoice date disagrees on the date only."""
    exp = mirror(files)
    exp["sources"]["W-1050"]["date"] = "2026-04-28"
    assert disagreeing(grade(exp, files)) == {("W-1050", "date")}


def test_a_non_entry_the_engine_books(files):
    """Expecting K-514 deferred, while the engine books it, disagrees and shows what was booked."""
    exp = mirror(files)
    del exp["sources"]["K-514"]
    exp["non_entries"]["K-514"] = {"state": "deferred", "month": "2026-06", "confidence": "sure"}
    res = grade(exp, files)
    assert disagreeing(res) == {("K-514", "non-entry")}
    assert res["disagree"][0]["engine"] == "booked, but books Dr 3000 1,500.00, Cr 1000 1,500.00"


def test_a_deferral_to_the_wrong_month(files):
    """B-515 is deferred to June; expecting July disagrees."""
    exp = mirror(files)
    exp["non_entries"]["B-515"]["month"] = "2026-07"
    assert disagreeing(grade(exp, files)) == {("B-515", "non-entry")}


def test_a_missing_flag(files):
    """Expecting a message conflict the engine did not raise (CC-509 agreed with M-503) disagrees."""
    exp = mirror(files)
    exp["flags"].append({"source_id": "CC-509", "message": "M-503", "confidence": "sure"})
    res = grade(exp, files)
    assert disagreeing(res) == {("CC-509", "flag")}
    assert res["disagree"][0]["engine"] == "none (no review item)"


def test_a_flag_of_another_kind_can_be_expected(files):
    """kind is free: the possible double charge on CC-507 is a 'match' review item."""
    exp = mirror(files)
    exp["flags"].append({"source_id": "CC-507", "kind": "match", "confidence": "sure"})
    assert grade(exp, files)["disagree"] == []


def test_an_unexpected_flag_is_listed_not_counted(files):
    """A message conflict the file does not expect is listed for review, not a disagreement."""
    exp = mirror(files)
    exp["flags"] = []
    res = grade(exp, files)
    assert res["disagree"] == [] and [f.split(" ")[0] for f in res["unexpected_flags"]] == ["CC-508"]


def test_month_end_is_pooled_per_account(files):
    """Month-end entries are compared pooled per account (ADJ-n is a counter): the two prepaid releases
    written as one entry still agree (R-09 kept as a per-line decider); a wrong release amount disagrees on
    the pooled lines only."""
    exp = mirror(files)
    me = exp["month_end"]
    assert [r["decided_by"] for r in me] == ["C-01", "R-09", "R-10"]
    second = [dict(e, decided_by="R-09") for e in me[1]["entries"]]
    merged = {"description": "both releases", "entries": me[0]["entries"] + second,
              "decided_by": "C-01", "confidence": "sure"}
    assert grade(dict(exp, month_end=[merged, me[2]]), files)["disagree"] == []
    for e in me[0]["entries"]:
        e["debit" if "debit" in e else "credit"] = 550.0
    assert disagreeing(grade(exp, files)) == {("Month end", "lines")}


def test_month_end_deciders_are_compared(files):
    """Expecting the insurance release under R-09 instead of C-01 disagrees on the month-end deciders."""
    exp = mirror(files)
    exp["month_end"][0]["decided_by"] = "R-09"
    assert disagreeing(grade(exp, files)) == {("Month end", "decided_by")}


def test_totals(files):
    """A P&L line, a P&L total and a closing balance each disagree on their own."""
    exp = mirror(files)
    exp["totals"]["pnl"]["4000"] += 1
    exp["totals"]["pnl"]["Net Income"] += 0.01
    exp["totals"]["balances"]["checking"] += 5
    assert disagreeing(grade(exp, files)) == {("P&L 4000", "amount"), ("P&L Net Income", "amount"),
                                              ("balance checking", "5/31")}


def test_a_pnl_account_the_engine_never_used_is_zero(files):
    """Expecting 0 on an account with no May activity (6050 Contract Labor) agrees."""
    exp = mirror(files)
    exp["totals"]["pnl"] = {"6050": 0}
    assert grade(exp, files)["disagree"] == []


# ---------- listed, not counted ----------

def test_unsure_records_are_listed_even_when_they_agree(files):
    """An unsure record that agrees is listed with its why; it is not a disagreement."""
    exp = mirror(files)
    exp["sources"]["B-512"].update(confidence="unsure", why_unsure="is the freight split right?")
    res = grade(exp, files)
    assert res["disagree"] == [] and res["unsure"] == [{"id": "B-512", "why_unsure": "is the freight split right?",
                                                        "reason": "mirror"}]


def test_sources_left_out_are_listed_not_counted(files):
    """The file may cover a subset: the rest is listed as not covered, never a disagreement."""
    exp = mirror(files)
    exp["sources"] = {k: v for k, v in exp["sources"].items() if k == "K-508"}
    exp["non_entries"] = {}
    res = grade(exp, files)
    assert res["disagree"] == [] and "B-515" in res["uncovered"] and "K-508" not in res["uncovered"]


# ---------- the file itself ----------

@pytest.mark.parametrize("change, problem", [
    (lambda e: e["sources"]["K-508"]["entries"].pop(), "do not balance"),
    (lambda e: e["sources"]["K-508"].update(confidence="unsure"), "unsure needs why_unsure"),
    (lambda e: e["sources"]["K-508"].update(confidence="maybe"), "confidence must be"),
    (lambda e: e["sources"]["K-508"].update(decided_by="C-99"), "is not a rule, correction"),
    (lambda e: e["sources"]["K-518"].pop("question"), "Ask Client needs the question"),
    (lambda e: e["sources"]["K-508"]["entries"][0].update(account=9999), "not in the Chart of Accounts"),
    (lambda e: e["sources"]["K-508"]["entries"][0].update(debit=1.0, credit=1.0), "exactly one of debit or credit"),
    (lambda e: e["sources"]["K-508"]["entries"].append({"account": 6150, "debit": 0}), "exactly one of"),
    (lambda e: e["sources"]["K-508"]["entries"].append({"account": 6150, "debit": 1.005}), "at most 2 decimals"),
    (lambda e: e["sources"]["K-508"]["entries"].append({"account": 6150, "debit": "1.00"}), "positive amount"),
    (lambda e: e["sources"].update({"K-999": e["sources"]["K-508"]}), "K-999 is not a May source id"),
    (lambda e: e["non_entries"]["B-515"].update(state="later"), "state must be one of"),
    (lambda e: e["non_entries"].update({"K-508": {"state": "deferred", "confidence": "sure"}}), "in both"),
    (lambda e: e["flags"].append({"source_id": "M-502", "confidence": "sure"}), "M-502 is not a May source id"),
    (lambda e: e["month_end"][0].pop("decided_by"), "decided_by None"),
    (lambda e: e["totals"]["pnl"].update({"Profit": 1}), "totals.pnl.Profit"),
    (lambda e: e["totals"]["balances"].update({"cash": 1}), "totals.balances.cash"),
])
def test_file_problems_are_reported_first(files, change, problem):
    """A malformed expectation is a problem with the file, reported before (and instead of) any grading."""
    exp = mirror(files)
    change(exp)
    res = grade(exp, files)
    assert any(problem in p for p in res["problems"]), res["problems"]
    assert res["disagree"] == [] and res["graded"] == 0


def test_a_bill_number_gets_a_hint(files):
    """Keys are source ids: HB-2231 is a bill number, and the problem says which source it is."""
    exp = mirror(files)
    exp["non_entries"]["HB-2231"] = exp["non_entries"].pop("B-515")
    res = grade(exp, files, eval_may.bill_number_ids())
    assert any("HB-2231 is not a May source id (bill HB-2231 is source B-515)" in p for p in res["problems"])


def test_an_empty_file_grades_nothing(files):
    """The skeleton as committed expects nothing: the grader refuses rather than passing vacuously."""
    with pytest.raises(eval_may.NothingExpected):
        grade({"month": "may", "sources": {}, "non_entries": {}, "flags": [], "month_end": [],
               "totals": {"pnl": {}, "balances": {}}}, files)


def test_engine_checks_run_on_the_may_lines(files):
    """The gate's balance, contract and reasons checks also run here: an unbalanced engine entry fails even
    where the file says nothing about it."""
    exp = mirror(files)
    exp["sources"] = {"K-508": exp["sources"]["K-508"]}
    exp["non_entries"], exp["flags"], exp["month_end"], exp["totals"] = {}, [], [], {"pnl": {}, "balances": {}}
    broken = copy.deepcopy(files)
    next(ln for ln in broken["entries.json"] if ln["source_id"] == "K-501" and ln["credit"])["credit"] = 3200.01
    res = grade(exp, broken)
    assert res["disagree"] == [] and res["checks"]["balance"]


# ---------- the CLI ----------

def test_cli_exit_codes(files, tmp_path, capsys):
    """run_may: 2 when a file is missing or nothing is expected, 0 on agreement, 1 on a disagreement."""
    folder = tmp_path / "may"
    for name, obj in files.items():
        write_json(folder / name, obj)
    path = tmp_path / "expected.json"
    assert eval_may.run_may(path, folder) == 2                                 # no expectation file
    write_json(path, {"month": "may", "sources": {}, "totals": {}})
    assert eval_may.run_may(path, folder) == 2                                 # nothing expected yet
    write_json(path, mirror(files))
    assert eval_may.run_may(path, folder) == 0
    assert "AGREED" in capsys.readouterr().out
    exp = mirror(files)
    exp["sources"]["K-508"]["entries"] = [{"account": 6150, "debit": 760.0}, {"account": 1000, "credit": 760.0}]
    write_json(path, exp)
    assert eval_may.run_may(path, folder) == 1
    assert "DISAGREEMENTS (1)" in capsys.readouterr().out
    (folder / "pnl.json").unlink()
    assert eval_may.run_may(path, folder) == 2


# ---------- the expectation file stays the accountant's ----------

def test_no_pipeline_module_reads_the_expectation_file():
    """The engine and the model never see may_expected.json: no module the engine runs mentions it."""
    for mod in PIPELINE:
        text = (ENGINE / f"{mod}.py").read_text(encoding="utf-8")
        assert "may_expected" not in text, f"engine/{mod}.py mentions may_expected"


def test_the_committed_file_has_the_documented_shape():
    """engine/may_expected.json parses and has every section the grader reads, each documented in its
    field_guide (its content is the accountant's and is not graded here)."""
    exp = load_json(ENGINE / "may_expected.json")
    assert exp["month"] == "may"
    for section in eval_may.SECTIONS:
        assert section in exp
        assert any(k == section or k.startswith(section + ".") for k in exp["field_guide"]), section
    assert set(exp["totals"]) <= {"pnl", "balances"}
