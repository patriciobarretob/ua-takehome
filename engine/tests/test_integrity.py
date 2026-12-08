"""Tests for engine/integrity.py: the checks every month must pass to be published (run.py's gate).

Engine invariants block (among them a row the engine could not book); conditions that need a person (a short
payment, a quarantined row, an Ask Client line) only have to be in the review queue. Uses the session's `closed` May (conftest.py), copied before any
change. The end-to-end gate cases (offline May, refusal, short payment, quarantined row) are in test_run.py.
Run: .venv/bin/pytest engine/tests/test_integrity.py
"""
import copy

from common import month_config
from integrity import (INTEGRITY_CHECKS, check_booked, check_reached, check_review, integrity_problems,
                       settlement_conditions)


def may(closed):
    """A deep copy of May's stage outputs (the tracer is left out: it is not copyable and not needed)."""
    return copy.deepcopy({k: v for k, v in closed["may"].items() if k != "tracer"})


def test_the_real_months_pass(closed, rules):
    """April and May as the engine closes them: no integrity problem, in INTEGRITY_CHECKS order."""
    for key in ("apr", "may"):
        got = integrity_problems(month_config(key), closed[key], rules)
        assert list(got) == list(INTEGRITY_CHECKS) and not any(got.values()), (key, got)


def test_an_unreached_row_blocks_and_says_how_to_fix_it():
    """A row the model was never reached for is an outage: one problem per row, telling to re-run live.
    A missing reading the model did answer (a refusal) is not listed by read_month, so it does not block."""
    assert check_reached({"unreached": ["CC-516"], "missing": ["CC-516", "CC-509"]}) == [
        "CC-516: the model was never reached for it (no cached answer offline, a rejected key or a failed call); "
        "re-run with --read live"]
    assert check_reached({"missing": ["CC-509"], "unreached": []}) == []


def test_a_short_settlement_must_be_queued(closed):
    """K-504 settled short: a condition for the accountant. Queued under its bank line it passes; not
    queued it fails."""
    outs = may(closed)
    outs["matched"]["rows"]["K-504"]["settles"][0]["matches"] = False
    assert [sid for sid, _ in settlement_conditions(outs["loaded"], outs["matched"])] == ["K-504"]
    assert check_review(outs)[0].startswith("K-504: settlement: ")
    outs["review"].append({"source_id": "K-504", "kind": "match", "message": "short"})
    assert check_review(outs) == []


def test_a_flagged_bank_line_must_be_queued(closed):
    """A match flag with nothing short (a reference that did not resolve) is a condition too: K-501 flagged
    but not queued fails the review check."""
    outs = may(closed)
    outs["matched"]["rows"].setdefault("K-501", {})["flags"] = ["HB-9999 named in the description is not an open bill"]
    assert check_review(outs) == ["K-501: settlement: flagged: HB-9999 named in the description is not an open "
                                  "bill, but it is not in the review queue"]


def test_quarantined_rows_and_ask_client_lines_must_be_queued(closed):
    """A quarantined row and an Ask Client line each need a review item under their source id."""
    outs = may(closed)
    outs["loaded"]["quarantined"].append({"id": "CC-599", "kind": "card", "source_tab": "May Card",
                                          "problems": ["Amount '2x' is not a number"]})
    outs["review"] = [r for r in outs["review"] if r["source_id"] != "CC-516"]
    assert check_review(outs) == [
        "CC-516: booked to Ask Client, but it is not in the review queue",
        "CC-599: quarantined: Amount '2x' is not a number, but it is not in the review queue"]


def test_a_row_the_engine_cannot_book_blocks_but_an_ask_client_row_does_not(closed, rules):
    """The two cases where the engine has no account for a row, split. CC-516 and K-518 are booked to Ask
    Client (R-14): lines on 1900 with a question, queued; May as closed has them and nothing fires. B-514
    failing in compute (coverage "error" and its review item) and CC-403's release failing in month end
    (review kind "error") leave the books short: `booked` blocks and names each, with the engine's message."""
    outs = may(closed)
    asked = {ln["source_id"] for ln in outs["lines"] if ln["decided_by"] == "Ask Client"}
    assert asked == {"CC-516", "K-518"}
    assert check_booked(outs) == []
    outs["coverage"]["B-514"] = {"state": "error", "error": "drill: handler failed"}
    outs["review"] += [
        {"source_id": "B-514", "kind": "error", "message": "engine could not book it: drill: handler failed"},
        {"source_id": "CC-403", "kind": "error", "message": "prepaid CC-403: no reading of what it is"}]
    fix = "a month is never published with a row missing from its books: fix the cause and re-run"
    assert check_booked(outs) == [
        f"B-514: the engine could not book it (drill: handler failed); {fix}",
        f"CC-403: the engine could not book it (prepaid CC-403: no reading of what it is); {fix}"]
    got = {c for c, p in integrity_problems(month_config("may"), outs, rules).items() if p}
    assert got == {"booked"}


def test_engine_invariants_fire(closed, rules):
    """A sample of the blocking checks: an unbalanced P&L, a checking balance off the bank tab, a June row
    booked in May, a duplicate of nothing. Each fires its own check."""
    outs = may(closed)
    outs["pnl"]["totals"]["Net Income"] += 0.01
    outs["closing"]["checking_c"] += 1
    outs["coverage"]["W-1057"] = {"state": "booked"}
    outs["matched"]["rows"]["B-505"]["duplicate_of"] = "B-999"
    got = {c for c, p in integrity_problems(month_config("may"), outs, rules).items() if p}
    assert got == {"pnl", "ledger", "sources", "duplicates"}
