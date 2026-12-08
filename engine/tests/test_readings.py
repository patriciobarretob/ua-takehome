"""Tests for engine/readings.py: which rows need a reading, aliases vs the model, the context each row gets,
what makes a reading unusable, and the fixtures.

Run: .venv/bin/pytest engine/tests/test_readings.py
"""
import copy
import re
import tempfile

from common import account_names, month_config
from readings import (FixtureReader, candidates_for, load_fixture, read_month, reading_problems, vendor_history,
                      vendor_key)
from stage_eval import bank_whatif, run_stages
from tracer import Tracer


def test_vocabulary_is_closed_and_complete(rules):
    """Every tag a rule, correction, tag default or alias uses is in the vocabulary; 'unknown' is there for
    R-14; every default's account is in the Chart of Accounts; no definition leaks an account number."""
    used = set()
    for item in rules["rules"] + rules["corrections"]:
        tag = item["match"].get("tag")
        used |= set(tag if isinstance(tag, list) else [tag] if tag and tag != "*" else [])
    used |= {d["tag"] for d in rules["tag_defaults"]} | {a["tag"] for a in rules["vendor_aliases"]}
    assert used - set(rules["tags"]) == set() and "unknown" in rules["tags"]
    coa = account_names()
    assert all(d["account"] in coa and coa[d["account"]] == d["account_name"] for d in rules["tag_defaults"])
    assert not [t for t, d in rules["tags"].items() if re.search(r"\b\d{4}\b", d["means"])]
    assert {d["id"] for d in rules["tag_defaults"]} == {f"T-{d['tag']}" for d in rules["tag_defaults"]}


def test_rows_needing_a_reading(closed):
    """April: 32 rows (4 bank, 17 card, 11 bills); May: 38 rows plus the 2 opening prepaids."""
    apr, may = closed["apr"]["readings"], closed["may"]["readings"]
    assert len(apr["needed"]) == 32 and len(may["needed"]) == 38
    assert sorted(may["open_items"]) == ["CC-403", "K-403"]


def test_aliases_take_recurring_vendors_and_the_model_the_rest(closed):
    """Recurring vendors are tagged by their alias in code; the model reads only what the fixture holds.
    The alias is skipped when a message names the vendor (M-506 Harborview, M-501 Pingmail)."""
    for key in ("apr", "may"):
        r = closed[key]["readings"]
        model = {sid for sid, b in r["by"].items() if b == "model"}
        assert model == set(load_fixture(key)["rows"]), key
    apr, may = closed["apr"]["readings"], closed["may"]["readings"]
    assert apr["by"]["K-401"] == "alias" and apr["rows"]["K-401"]["alias"] == "V-harborview"
    assert may["by"]["K-501"] == "model" and may["by"]["CC-506"] == "model" and may["by"]["CC-501"] == "alias"
    assert may["open_items"]["K-403"]["alias"] == "V-pacific_mutual"   # the Open Items 'Who' carries the alias


def test_code_decides_structured_and_matched_rows(closed):
    """Settlements, the loan, the card payment, N Reyes, the electric bill, payouts and plain invoices need
    no reading; an invoice a message talks about (W-1056, M-505) does."""
    needed = closed["apr"]["readings"]["needed"]
    for sid in ("K-404", "K-408", "K-409", "K-413", "B-402", "S-0401", "W-1044"):
        assert sid not in needed, sid
    assert "M-505" in closed["may"]["readings"]["needed"]["W-1056"]


def test_held_and_deferred_rows_are_not_read(closed):
    """A duplicate bill, a payout booked in April, and documents of June are never read in May."""
    needed = closed["may"]["readings"]["needed"]
    for sid in ("B-505", "S-0427", "B-515", "W-1057"):
        assert sid not in needed, sid


def test_fixture_readings_are_all_used_and_valid(closed):
    """Both fixtures cover exactly the rows the model reads, and every reading passes validation."""
    for key in ("apr", "may"):
        r = closed[key]["readings"]
        assert (r["missing"], r["invalid"], r["unused"]) == ([], {}, []), key


def test_context_holds_evidence_not_answers(closed):
    """A row's context: linked messages with why, grouped bills, offered tags; history only from a closed
    earlier month (none for April, so the replay tests reading, not recall)."""
    may = closed["may"]["readings"]["contexts"]
    links = {m["id"]: m["link"] for m in may["CC-508"]["messages"]}
    assert links["M-502"] == "names the vendor Circuitbay" and links["M-501"].startswith("is dated within")
    assert [m["link"] for m in may["W-1056"]["messages"] if m["id"] == "M-505"] == ["names this document"]
    assert list(may["W-1056"]["tags"]) == ["wholesale_sale"]
    assert "store_payout" not in may["CC-508"]["tags"]                 # code tags are never offered
    assert [b["id"] for b in may["B-513"]["related"]] == ["B-508"]     # ME-319 grinder seen with its install
    assert [h["id"] for h in may["B-513"]["history"]] == ["B-411", "B-412"]
    assert all(not c["history"] for c in closed["apr"]["readings"]["contexts"].values())
    assert may["CC-507"]["notes"] and "CC-506" in may["CC-507"]["notes"][0]


def test_the_first_of_two_identical_charges_is_told_it_is_the_first(closed):
    """M-501: "Pingmail charged us twice on the 11th... the second $89 comes back." The reader of CC-506 must
    know CC-506 is the first charge and CC-507 the repeat, or it cannot tell the plan from the refund (May's
    live run sent CC-506 to Ask Client at medium confidence for exactly that). April has no such pair, so
    none of April's prompts change and its committed answers keep their cache keys."""
    may = closed["may"]["readings"]["contexts"]
    assert may["CC-506"]["notes"] == ["code found the same date, description and amount again on CC-507: this row "
                                      "is the first of these identical charges, and CC-507 is the repeat"]
    assert len(may["CC-507"]["notes"]) == 2 and "repeat" not in may["CC-507"]["notes"][0]   # the repeat: unchanged
    assert all(not c["notes"] or "is the first" not in c["notes"][0] for c in closed["apr"]["readings"]["contexts"].values())


def test_vendor_history_is_april_as_apr_entries_booked_it(rules):
    """May's history is April's rows by vendor as Apr Entries booked them, after corrections: the account
    other than the row's own side (Checking, the card, Accounts Payable), and the Correction column's ids.
    The same rows April had to read (30, 21 vendors). April has none; a bare transfer has no vendor."""
    assert vendor_history(month_config("apr"), rules) == {}
    hist = vendor_history(month_config("may"), rules)
    assert (len(hist), sum(len(v) for v in hist.values())) == (21, 30)

    def booked(vendor):
        """(id, [(account, name)], corrections) of a vendor's April rows."""
        return [(h["id"], [(b["account"], b["name"]) for b in h["booked"]], h["corrections"]) for h in hist[vendor]]
    assert booked("HARBORVIEW") == [("K-401", [(6400, "Rent")], [])]
    assert booked("TOYLAND") == [("CC-408", [(3000, "Owner Draws and Contributions")], ["C-05"])]
    assert booked("NORTHWAY") == [("B-404", [(5000, "Coffee Beans")], ["C-03", "C-09"]),
                                  ("B-405", [(5200, "Shipping and Fulfillment")], ["C-03"])]
    assert booked("PACIFIC") == [("K-403", [(1200, "Prepaid Expenses")], ["C-01"])]
    assert vendor_key({"description": "ONLINE TRANSFER REF 88213"}) is None


def test_booked_history_nets_a_split_and_skips_an_unbooked_row(closed, rules):
    """A row booked to two accounts shows both with their amounts; a row the approved entries do not book
    (deferred) is left out. Synthetic entries for two real April card rows."""
    from readings import booked_history
    apr = closed["apr"]
    entries = [
        {"Source Tab": "Apr Card", "Source ID": "CC-407", "Account": "6250", "Account Name": "Office Supplies",
         "Debit": "50", "Credit": "", "Correction": ""},
        {"Source Tab": "Apr Card", "Source ID": "CC-407", "Account": "6200", "Account Name": "Meals and Travel",
         "Debit": "37.40", "Credit": "", "Correction": "C-99"},
        {"Source Tab": "Apr Card", "Source ID": "CC-407", "Account": "2100", "Account Name": "Credit Card",
         "Debit": "", "Credit": "87.40", "Correction": ""}]
    hist = booked_history(month_config("apr"), apr["loaded"], apr["matched"], entries, rules)
    assert list(hist) == ["PINE"]
    (h,) = hist["PINE"]
    assert h["booked"] == [{"account": 6250, "name": "Office Supplies", "amount": 50.0},
                           {"account": 6200, "name": "Meals and Travel", "amount": 37.4}]
    assert h["corrections"] == ["C-99"]


def test_reading_problems(closed, rules):
    """Each way a reading can be wrong is caught, so a bad model answer never reaches the books."""
    ctx = closed["may"]["readings"]["contexts"]
    fix = load_fixture("may")["rows"]

    def probs(sid, **change):
        """Problems of the fixture reading of sid with some fields changed (None removes a field)."""
        r = {**copy.deepcopy(fix[sid]), **change}
        return reading_problems({k: v for k, v in r.items() if v is not None}, ctx[sid], rules)

    assert probs("CC-508") == []
    assert "not one of the tags offered" in probs("CC-508", tag="coffe")[0]
    assert "not one of the tags offered" in probs("CC-508", tag="store_payout")[0]       # a code tag
    assert "confidence" in probs("CC-508", confidence="sure")[0]
    assert "no evidence" in probs("CC-508", evidence=[])[0]
    assert "is not in the row" in probs("CC-508", evidence=[{"source": "row", "quote": "MACBOOK"}])[0]
    assert "is not in M-502" in probs("CC-508", evidence=[{"source": "M-502", "quote": "for the office"}])[0]
    assert "not the row or a message shown" in probs("CC-508", evidence=[{"source": "M-507", "quote": "Grinder"}])[0]
    assert "needs a question" in probs("CC-508", confidence="medium")[0]               # below high is asked
    assert "needs a question" in probs("CC-516", question=None)[0]                      # unknown is asked
    says = {"message": "M-502", "quote": "Please book the CircuitBay laptop to office supplies.", "tag": "office_supplies"}
    assert "client_says" in probs("CC-508", client_says={**says, "message": "M-599"})[0]          # not shown
    assert "client_says" in probs("CC-508", client_says={**says, "tag": "store_payout"})[0]        # not offered
    # The request must be the client's own words, in the message it names: a misreported or borrowed
    # request would raise a false conflict for the accountant.
    assert "quote None is not in M-502" in probs("CC-508", client_says={**says, "quote": None})[0]
    assert "is not in M-502" in probs("CC-508", client_says={**says, "quote": "Please book the laptop to equipment."})[0]
    assert "is not in M-502" in probs("CC-508", client_says={**says, "quote": "Pingmail charged us twice"})[0]  # M-501's words
    assert "candidates" in probs("CC-508", match="W-1053")[0]
    assert "history" in probs("CC-508", precedent="CC-408")[0]
    assert "adds up to 380.00, the row is 390.00" in probs("B-512", split=[
        {"tag": "inbound_coffee_freight", "amount": 260, "quote": "($260)"},
        {"tag": "outbound_freight", "amount": 120, "quote": "($130)"}])[-1]             # C-09: the whole bill
    assert "not written in the row" in probs("B-512", split=[
        {"tag": "inbound_coffee_freight", "amount": 290, "quote": "($260)"},
        {"tag": "outbound_freight", "amount": 100, "quote": "($130)"}])[0]
    assert probs("W-1056", shipped_qty=0) == []                                         # none shipped: valid
    assert "not written in the quoted message" in probs("W-1056", shipped_qty=50)[0]
    assert "needs a quoted message" in probs("W-1056", evidence=[{"source": "row", "quote": "60 bags at $30"}])[0]
    for bad in (-1, 2.5, "40", True):
        assert "whole number" in probs("W-1056", shipped_qty=bad)[0], bad


def test_missing_reading_is_a_warning_not_a_crash(closed, tracer, rules):
    """A reading that never arrived is listed and warned about; the row is not read (resolve asks the client)."""
    src = copy.deepcopy(load_fixture("may"))
    src["rows"].pop("CC-516")
    out = read_month(month_config("may"), closed["may"]["loaded"], closed["may"]["matched"], rules, tracer,
                     FixtureReader(src))
    assert out["missing"] == ["CC-516"] and "CC-516" not in out["rows"]
    assert any("CC-516: no reading" in w["message"] for w in tracer.run["warnings"])


def test_candidates_are_open_documents_that_fit_the_amount(closed):
    """An unmatched bank line is offered open documents at its amount, or two or three that sum to it,
    in its direction only (money in: invoices and payouts; money out: bills)."""
    may = closed["may"]
    k518 = next(r for r in may["loaded"]["rows"]["bank"] if r["id"] == "K-518")

    def ids(amount_c):
        """Candidate ids for K-518 at another amount."""
        return [c["id"] for c in candidates_for({**k518, "amount_c": amount_c}, month_config("may"),
                                                may["loaded"], may["matched"])]
    assert ids(184000) == []                                   # the real K-518: nothing fits
    assert ids(104000) == ["W-1053"]                           # Fernhill's open invoice
    assert "W-1053 + W-1054" in ids(302000)                    # two invoices paid in one transfer
    assert ids(-51500) == ["PW-90"]                            # money out: the Palletwise bill
    assert "W-1057" not in str(ids(216000))                    # a June invoice is not on the books yet


def test_a_matched_candidate_is_settled_and_reviewed(tmp_path, rules):
    """If the reader matches K-518 (as 1,040.00 in) to W-1053, code settles it like a document match:
    Dr Checking / Cr Accounts Receivable W-1053, Decided By Rule, and the accountant confirms the match."""
    d = bank_whatif(tmp_path / "csv", "may", {"K-518": ("ONLINE TRANSFER REF 88213", "1040")})
    src = copy.deepcopy(load_fixture("may"))
    src["rows"]["K-518"] = {"tag": "unknown", "confidence": "high", "match": "W-1053", "why": "Fernhill pays W-1053",
                            "evidence": [{"source": "row", "quote": "ONLINE TRANSFER REF 88213"}]}
    with Tracer("may", runs_dir=tempfile.mkdtemp()) as t:
        outs = run_stages("may", t, rules, csv_dir=d, source=src)
        t.finish("passed")
    assert outs["decisions"]["K-518"]["matched_by"] == "reading"
    lines = {(ln["account"], ln["debit"] or -ln["credit"]) for ln in outs["lines"] if ln["source_id"] == "K-518"}
    assert lines == {(1000, 1040.0), (1100, -1040.0)}
    assert any(r["kind"] == "read_match" and r["source_id"] == "K-518" for r in outs["review"])
