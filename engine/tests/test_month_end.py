"""Tests for engine/month_end.py: prepaid releases, the electric estimate, and the closing state.

Run: .venv/bin/pytest engine/tests/test_month_end.py
"""
import copy

from common import MONTH_END, month_config
from compute import Entry
from month_end import closing_state, month_end
from stage_eval import closing_open_items, normalized
from tracer import Tracer


def adj(outs):
    """Month-end lines as {(account, side): amount} plus their (decided_by, reason id) set."""
    lines = [ln for ln in outs["lines"] if ln["source_tab"] == MONTH_END]
    got = {}
    for ln in lines:
        side = "dr" if ln["debit"] else "cr"
        got[(ln["account"], side)] = got.get((ln["account"], side), 0) + (ln["debit"] or ln["credit"])
    return got, {(ln["decided_by"], ln["reason"][:4]) for ln in lines}


def test_april_month_end(closed):
    """April: insurance 500 (C-01), Rooted Email 100 (R-09), electric estimate 410 (R-10), all Computation."""
    got, who = adj(closed["apr"])
    assert got == {(6100, "dr"): 500, (6500, "dr"): 100, (1200, "cr"): 600, (6550, "dr"): 410, (2050, "cr"): 410}
    assert who == {("Computation", "C-01"), ("Computation", "R-09"), ("Computation", "R-10")}


def test_may_month_end(closed):
    """May: the April prepaids release 500 and 100 again, the estimate is May's actual bill 432; Shelfsense
    (month one June) and June rent release nothing yet."""
    got, _ = adj(closed["may"])
    assert got == {(6100, "dr"): 500, (6500, "dr"): 100, (1200, "cr"): 600, (6550, "dr"): 432, (2050, "cr"): 432}
    refs = {ln["ref"] for ln in closed["may"]["lines"] if ln["source_tab"] == MONTH_END and ln["ref"]}
    assert refs == {"K-403", "CC-403", "CP-0526"}


def test_april_closes_at_open_items_4_30(closed):
    """Every Open Items type at 4/30, per reference, comes out of April's entries."""
    exp = closing_open_items(month_config("apr"), None)
    got = closed["apr"]["closing"]
    for item in ("open_bills", "open_invoices", "payouts_in_transit", "accrued_electric", "prepaids",
                 "loan_c", "gift_cards_c", "card_c", "checking_c"):
        assert normalized(item, got[item]) == normalized(item, exp[item]), item
    assert got["prepaid_months_left"] == {"K-403": 11, "CC-403": 11}
    assert got["problems"] == []


def test_may_closing_projection(closed):
    """What June would open from: prepaids with months left, the loan after C-02, the May estimate."""
    c = closed["may"]["closing"]
    assert c["prepaids"] == {"CC-403": 100000, "CC-511": 144000, "K-403": 500000, "K-525": 335000}
    assert c["prepaid_months_left"] == {"CC-403": 10, "CC-511": 12, "K-403": 10, "K-525": 1}
    assert c["accrued_electric"] == {"CP-0526": 43200}
    assert c["loan_c"] == 2283565
    assert c["open_invoices"]["W-1056"] == 120000 and "W-1050" not in c["open_invoices"]


def test_prepaid_without_a_reading_is_not_released(closed, rules, tmp_path):
    """An opening prepaid nobody read has no known expense: nothing is released and it is reviewed."""
    may = closed["may"]
    readings = copy.deepcopy(may["readings"])
    readings["open_items"].pop("CC-403")
    t = Tracer("may", runs_dir=tmp_path / "runs")
    out = month_end(month_config("may"), may["loaded"], may["computed"], readings, rules, t)
    assert {ln["ref"] for e in out["entries"] for ln in e["lines"] if ln["ref"]} == {"K-403", "CP-0526"}
    assert out["prepaid_months_left"]["CC-403"] == 11
    assert any(r["source_id"] == "CC-403" and r["kind"] == "error" for r in out["review"])


# A valid model reading of Rooted Email's prepaid that does not say what it is (R-14): quotes a field of the
# Open Items row, tag unknown, low confidence, and the question readings.reading_problems requires.
UNKNOWN_PREPAID = {"tag": "unknown", "confidence": "low", "evidence": [{"source": "row", "quote": "Annual plan"}],
                   "question": "What is the Rooted Email annual plan for?", "why": "an annual plan, nothing says of what"}


def test_a_prepaid_read_as_unknown_is_released_to_ask_client(closed, rules, tmp_path):
    """R-14: CC-403 read as unknown is ambiguity, not a failure. Its spread is still code's math (1,100 over 11
    months left = 100), released into Ask Client (Dr 1900, Cr Prepaid Expenses with its ref) with the
    reading's question on every line, and queued as ask_client under the entry's own ADJ id."""
    may = closed["may"]
    readings = copy.deepcopy(may["readings"])
    readings["open_items"]["CC-403"] = UNKNOWN_PREPAID
    t = Tracer("may", runs_dir=tmp_path / "runs")
    out = month_end(month_config("may"), may["loaded"], may["computed"], readings, rules, t)
    (e,) = [e for e in out["entries"] if any(ln["ref"] == "CC-403" for ln in e["lines"])]
    assert [(ln["account"], ln["dr_c"], ln["cr_c"], ln["ref"]) for ln in e["lines"]] == [
        (1900, 10000, 0, None), (1200, 0, 10000, "CC-403")]
    assert {(ln["decided_by"], ln["question"]) for ln in e["lines"]} == {("Ask Client", UNKNOWN_PREPAID["question"])}
    assert all(ln["reason"].startswith("R-14: ") and "1,100.00 over 11 months left = 100.00" in ln["reason"]
               for ln in e["lines"])
    (item,) = [r for r in out["review"] if r.get("ref") == "CC-403"]
    assert (item["source_id"], item["kind"], item["message"]) == (e["source_id"], "ask_client", UNKNOWN_PREPAID["question"])
    assert out["prepaid_months_left"]["CC-403"] == 10
    assert not [r for r in out["review"] if r["kind"] == "error"]


def test_a_prepaid_with_no_usable_reading_says_why(closed, rules, tmp_path):
    """A failure, not a question: CC-403 is not released, and the error item says which failure the read stage
    recorded: never reached, unusable after the re-ask (with its problems), or no answer (a refusal)."""
    may = closed["may"]
    cases = {"unreached": "the model was never reached for it (re-run with --read live)",
             "invalid": "the model's reading was unusable (quote 'x' is not in the row)",
             "refused": "no reading came back (the model refused, or the reader has no answer for it)"}
    for case, why in cases.items():
        readings = copy.deepcopy(may["readings"])
        readings["open_items"].pop("CC-403")
        readings["missing"].append("CC-403")
        if case == "unreached":
            readings["unreached"].append("CC-403")
        if case == "invalid":
            readings["invalid"]["CC-403"] = ["quote 'x' is not in the row"]
        t = Tracer("may", runs_dir=tmp_path / case)
        out = month_end(month_config("may"), may["loaded"], may["computed"], readings, rules, t)
        assert [(r["kind"], r["message"]) for r in out["review"] if r["source_id"] == "CC-403"] == [
            ("error", f"prepaid CC-403: {why}, so its expense is unknown and nothing was released")], case
        assert out["prepaid_months_left"]["CC-403"] == 11, case


def test_no_electric_bill_repeats_the_last_estimate(closed, rules, tmp_path):
    """R-10 needs the most recent actual bill; with none this month the last estimate is repeated and flagged."""
    may = closed["may"]
    computed = dict(may["computed"], electric_bills=[])
    t = Tracer("may", runs_dir=tmp_path / "runs")
    out = month_end(month_config("may"), may["loaded"], computed, may["readings"], rules, t)
    electric = [ln for e in out["entries"] for ln in e["lines"] if ln["account"] == 2050]
    assert [(ln["cr_c"], ln["ref"]) for ln in electric] == [(41000, "CP-0526")]
    assert any(r["kind"] == "estimate" for r in out["review"])


def test_closing_state_catches_missing_refs_and_overpayment(closed, rules):
    """A payable line without a reference, and a bill paid twice (below zero), are problems, not silence."""
    may = closed["may"]
    e = Entry(None, "2026-05-31", "test", "Rule", "R-01: test")
    e.dr(rules["accounts"]["accounts_payable"], 100).cr(rules["accounts"]["checking"], 100)          # no ref
    e.dr(rules["accounts"]["accounts_payable"], 500000, "HB-2211").cr(rules["accounts"]["checking"], 500000)
    entries = may["computed"]["entries"] + may["month_end"]["entries"] + [e.as_dict()]
    probs = closing_state(month_config("may"), may["loaded"]["opening"], entries,
                          may["month_end"]["prepaid_months_left"], rules)["problems"]
    assert any("has no reference" in p for p in probs)
    assert any("HB-2211" in p and "below zero" in p for p in probs)
