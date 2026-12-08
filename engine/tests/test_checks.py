"""Tests for engine/checks.py: each hard check passes clean data and catches its own failure.

Run: .venv/bin/pytest engine/tests/test_checks.py
"""
from checks import (COVERAGE_STATES, HARD_CHECKS, check_balance, check_contract, check_coverage, check_reasons,
                    run_hard_checks)


def rent(line, **kw):
    """A balanced two-line entry (K-401 rent, Dr Rent 3,200 / Cr Checking 3,200); kw changes the debit line."""
    return [line(account=6400, debit=3200, **kw), line(account=1000, credit=3200)]


# ----- balance -----

def test_balance_clean(line):
    """Equal sides pass."""
    assert check_balance(rent(line)) == {}


def test_balance_catches_one_cent(line):
    """A one-cent difference is reported with both sides in cents."""
    lines = rent(line)
    lines[1]["credit"] = 3200.01
    assert check_balance(lines) == {"K-401": [320000, 320001]}


def test_balance_groups_by_entry_id(line):
    """Two entries of one source (a bill and its payment) balance separately."""
    lines = [line(entry="A-1", account=5000, debit=100), line(entry="A-1", account=2000, credit=100),
             line(entry="A-2", account=2000, debit=100), line(entry="A-2", account=1000, credit=90)]
    assert set(check_balance(lines)) == {"A-2"}


# ----- contract -----

def test_contract_clean(line, rules):
    """A normal Rule line and an Ask Client line with its question pass."""
    lines = rent(line) + [line(source_id="K-518", account=1900, debit=500, decided_by="Ask Client",
                               reason="R-14: no message explains it", question="What was the $500 to J Ortiz for?")]
    assert check_contract(lines, rules) == {}


def test_contract_needs_one_positive_side(line, rules):
    """Both sides filled, or a zero line, is rejected."""
    bad = check_contract([line(debit=10, credit=10), line(source_id="K-2", debit=0)], rules)
    assert set(bad) == {"K-401", "K-2"}


def test_contract_rejects_sub_cent(line, rules):
    """175.64999999999998 (unrounded float math) is rejected even though it rounds to 175.65."""
    assert "more than 2 decimals" in check_contract([line(debit=175.64999999999998)], rules)["K-401"][0]


def test_contract_rejects_accountant_label(line, rules):
    """'Accountant' is the portal's label (human_decided_by); the engine may never write it."""
    assert rules["human_decided_by"] == "Accountant"
    assert rules["human_decided_by"] not in rules["decided_by_values"]
    assert "decided_by" in check_contract([line(debit=10, decided_by="Accountant")], rules)["K-401"][0]


def test_contract_needs_reason_and_question(line, rules):
    """Empty reason fails; an Ask Client line (by label or by account 1900) without a question fails (R-14)."""
    assert "reason is empty" in check_contract([line(debit=10, reason="")], rules)["K-401"][0]
    by_label = check_contract([line(debit=10, decided_by="Ask Client", reason="R-14: unclear")], rules)
    by_account = check_contract([line(account=1900, debit=10, decided_by="Rule", reason="R-14: unclear")], rules)
    assert "no question" in by_label["K-401"][0] and "no question" in by_account["K-401"][0]


# ----- reasons -----

def test_reasons_clean(line, rules):
    """Rule cites R-nn, Correction cites C-nn, Tag cites its tag default T-<tag>, Computation a rule or correction."""
    lines = [line(decided_by="Rule", reason="R-07: green coffee is Coffee Beans"),
             line(decided_by="Correction", reason="C-09: inbound freight is coffee cost"),
             line(decided_by="Computation", reason="C-02: interest 9% / 12 on the balance before payment"),
             line(decided_by="Tag", reason="T-outbound_freight: outbound_freight -> 5200; tag from vendor alias V-shiplane")]
    assert check_reasons(lines, rules) == {}


def test_tag_lines_cite_a_real_tag_default(line, rules):
    """A Tag line must cite an existing T-<tag>; a Computation line may not hide behind a tag default."""
    assert "expected a T-" in check_reasons([line(decided_by="Tag", reason="R-07: x")], rules)["K-401"][0]
    assert "not in rules.json" in check_reasons([line(decided_by="Tag", reason="T-made_up: x")], rules)["K-401"][0]
    assert "rule or correction" in check_reasons([line(decided_by="Computation", reason="T-bank_fee: x")], rules)["K-401"][0]
    assert "decided_by" in check_contract([line(debit=10, decided_by="Model")], rules)["K-401"][0]  # retired label


def test_reasons_catch_missing_wrong_kind_and_unknown_id(line, rules):
    """No id, the wrong kind of id, and an id not in rules.json are each reported."""
    assert "must start with" in check_reasons([line(reason="rent for May")], rules)["K-401"][0]
    assert "expected a C-" in check_reasons([line(decided_by="Correction", reason="R-07: x")], rules)["K-401"][0]
    assert "not in rules.json" in check_reasons([line(reason="R-99: x")], rules)["K-401"][0]


# ----- coverage -----

def test_coverage_clean():
    """Every row with a valid state and the detail it needs passes (an unshipped invoice included)."""
    cov = {"K-501": {"state": "booked"}, "W-1057": {"state": "deferred", "month": "2026-06"},
           "B-505": {"state": "duplicate", "of": "B-501"}, "W-1056": {"state": "unshipped", "not_booked": 1800.0}}
    assert check_coverage(["K-501", "W-1057", "B-505", "W-1056"], cov) == []


def test_coverage_catches_every_gap():
    """Missing row, unknown state, deferred without month, duplicate without original, and a stray id."""
    cov = {"A": {"state": "lost"}, "B": {"state": "deferred"}, "C": {"state": "duplicate"}, "Z": {"state": "booked"}}
    probs = check_coverage(["A", "B", "C", "D"], cov)
    assert len(probs) == 5
    assert any("D: no coverage state" in p for p in probs)
    assert any("Z: in the coverage ledger" in p for p in probs)
    assert "lost" not in COVERAGE_STATES


def test_coverage_flags_repeated_keys():
    """Two rows loaded under one key share one ledger state, so one could vanish: always a problem."""
    probs = check_coverage(["CC-501", "CC-501", "K-501"], {"CC-501": {"state": "booked"}, "K-501": {"state": "booked"}})
    assert len(probs) == 1 and "CC-501: loaded 2 times" in probs[0]


def test_coverage_flags_refused_overwrite():
    """A held row a later stage tried to book (Tracer.cover refused it) fails the run."""
    cov = {"B-505": {"state": "duplicate", "of": "B-501",
                     "overwrite_refused": [{"state": "booked", "stage": "compute"}]}}
    probs = check_coverage(["B-505"], cov)
    assert len(probs) == 1 and "held as duplicate" in probs[0] and "'booked'" in probs[0]


# ----- all together -----

def test_run_hard_checks_clean_and_dirty(line, rules):
    """run_hard_checks returns every check by name; one bad line lights up only the checks it breaks."""
    res = run_hard_checks(rent(line), rules, ["K-401"], {"K-401": {"state": "booked"}})
    assert tuple(res) == HARD_CHECKS and not any(res.values())
    lines = rent(line, reason="")
    res = run_hard_checks(lines, rules, ["K-401"], {})
    assert {k for k, v in res.items() if v} == {"contract", "reasons", "coverage"}
