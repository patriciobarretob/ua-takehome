"""Tests for engine/match.py: settlements, duplicates, groups, patterns, accruals and mentions.

Most tests run the real April and May inputs (loaded and matched once per module). The last few
change one bank line in a copy to prove mismatches and unknown references are flagged, not forced.
Run: .venv/bin/pytest engine/tests/test_match.py
"""
import copy

import pytest

from common import load_rules
from load import load_month
from match import match_month, norm_bill_number
from tracer import Tracer


@pytest.fixture(scope="module")
def months(tmp_path_factory):
    """{month: (loaded, matched, tracer)} for April and May, built once for the whole module."""
    out = {}
    for key in ("apr", "may"):
        t = Tracer(key, runs_dir=tmp_path_factory.mktemp(key))
        loaded = load_month(key, t)
        out[key] = (loaded, match_month(loaded, load_rules(), t), t)
    return out


def rec(months, key, sid):
    """The match record of one row ({} if match found nothing for it)."""
    return months[key][1]["rows"].get(sid, {})


def settlement(months, key, sid):
    """The single settlement of a bank line."""
    (s,) = rec(months, key, sid)["settles"]
    return s


# ----- settlements -----

def test_k404_settles_march_bill(months):
    """K-404 pays HB-2198, a bill still open at 3/31: Dr Accounts Payable, no new expense."""
    s = settlement(months, "apr", "K-404")
    assert (s["ref"], s["target"], s["expected_c"], s["matches"]) == ("HB-2198", "open_bill", 412000, True)
    assert months["apr"][1]["opening_settled"]["HB-2198"] == "K-404"


def test_k414_settles_this_months_bill(months):
    """K-414 pays B-401 (bill number HB-2204), billed and paid in April."""
    s = settlement(months, "apr", "K-414")
    assert (s["target"], s["ids"], s["matches"]) == ("bill", ["B-401"], True)
    assert rec(months, "apr", "B-401")["settled_by"] == ["K-414"]


def test_s0330_cash_settles_march_in_transit_payout(months):
    """K-402 deposits S-0330, in transit at 3/31: its sales were March's, so the row is booked_earlier."""
    s = settlement(months, "apr", "K-402")
    assert (s["target"], s["ids"], s["matches"]) == ("payout_in_transit", ["S-0330"], True)
    assert rec(months, "apr", "S-0330")["booked_earlier"] == "2026-03"
    assert months["apr"][2].decisions["S-0330"]["coverage"] == {"state": "booked_earlier", "month": "2026-03"}


def test_s0427_is_april_sales_paid_in_may(months):
    """S-0427 is in May's payout tab but its sales (Apr 27-30) were booked in April; K-502 clears it."""
    assert rec(months, "may", "S-0427")["booked_earlier"] == "2026-04"
    assert settlement(months, "may", "K-502")["target"] == "payout_in_transit"


def test_k517_settles_carried_in_w1050(months):
    """K-517 collects W-1050, the April invoice that became May income when it shipped."""
    s = settlement(months, "may", "K-517")
    assert (s["target"], s["ids"], s["matches"]) == ("invoice", ["W-1050"], True)


def test_k513_pays_the_bill_not_the_accrual(months):
    """K-513 pays B-502 (432), the actual bill; the 410 accrual is trued up by the bill itself (R-10)."""
    s = settlement(months, "may", "K-513")
    assert (s["target"], s["ids"], s["expected_c"]) == ("bill", ["B-502"], 43200)
    assert rec(months, "may", "B-502")["trues_up_accrual"] == "CP-0426"
    assert rec(months, "apr", "B-402")["trues_up_accrual"] == "CP-0326"


@pytest.mark.parametrize("key", ["apr", "may"])
def test_every_reference_resolves_with_matching_amounts(months, key):
    """Every bank line that names a document is settled at the exact amount, and nothing is flagged."""
    loaded, matched, _ = months[key]
    for k in loaded["rows"]["bank"]:
        r = matched["rows"].get(k["id"], {})
        for s in r.get("settles", []):
            assert s["matches"], (k["id"], s)
        assert not r.get("flags"), (k["id"], r.get("flags"))
    assert sum(len(r.get("refs", [])) for r in matched["rows"].values()) == \
        sum(len(r.get("settles", [])) for r in matched["rows"].values())


def test_open_items_left_open(months):
    """April clears all its opening items; in May, W-1048 is still unpaid at 5/31."""
    apr_open = months["apr"][0]["opening"]
    assert set(months["apr"][1]["opening_settled"]) == \
        set(apr_open["open_bills"]) | set(apr_open["open_invoices"]) | set(apr_open["payouts_in_transit"])
    may_settled = set(months["may"][1]["opening_settled"])
    assert "W-1048" not in may_settled
    assert {"HB-2211", "BX-7790", "AF-0426", "ME-302", "W-1045", "W-1049", "S-0427"} <= may_settled


# ----- duplicates -----

def test_b505_is_a_duplicate_of_b501(months):
    """B-505 'HB2217R' re-sends B-501 'HB-2217' (same vendor, amount, received date): never booked."""
    r = rec(months, "may", "B-505")
    assert r["duplicate_of"] == "B-501"
    assert months["may"][2].decisions["B-505"]["coverage"] == {"state": "duplicate", "of": "B-501"}
    assert [s["step"] for s in months["may"][2].decisions["B-505"]["trail"]][-2:] == ["match", "flag"]


def test_b503_and_b504_are_not_duplicates(months):
    """Same vendor, amount and date, but bill numbers BX-7815 / BX-7816 (POs 611 / 612): two real bills."""
    for sid, bank in (("B-503", "K-519"), ("B-504", "K-520")):
        assert "duplicate_of" not in rec(months, "may", sid)
        assert rec(months, "may", sid)["settled_by"] == [bank]


def test_cc507_repeats_cc506(months):
    """CC-507 is an identical same-day Pingmail charge. Marked, not dropped: R-13 decides it later."""
    assert rec(months, "may", "CC-507")["duplicate_of"] == "CC-506"
    assert "duplicate_of" not in rec(months, "may", "CC-506")
    assert rec(months, "may", "CC-506")["repeated_by"] == ["CC-507"]   # the first charge knows its repeat
    assert months["may"][2].decisions["CC-507"]["coverage"] is None


def test_bill_matching_an_open_bill_is_a_duplicate(months):
    """A bill re-sent the month after (same vendor, number, amount as a bill still open) is a duplicate."""
    loaded = copy.deepcopy(months["may"][0])
    resend = dict(loaded["rows"]["bills"][0], id="B-599", vendor="Harbor Bean Imports", bill_number="HB2211",
                  amount_c=413000)
    loaded["rows"]["bills"].append(resend)
    t = Tracer("may", runs_dir=months["may"][2].dir.parent / "resend")
    assert match_month(loaded, load_rules(), t)["rows"]["B-599"]["duplicate_of"] == "HB-2211"


# ----- groups -----

def test_me302_groups_to_2620(months):
    """April: packing table 1,980 + delivery and setup 640 on one bill number = 2,620 (C-10 tests this)."""
    (g,) = months["apr"][1]["groups"].values()
    assert (g["members"], g["total_c"]) == (["B-411", "B-412"], 262000)


def test_me319_groups_to_2590(months):
    """May: grinder 2,350 + installation 240 = 2,590, over the 2,500 threshold although the grinder is under."""
    (g,) = months["may"][1]["groups"].values()
    assert (g["members"], g["total_c"]) == (["B-508", "B-513"], 259000)
    assert "group" not in rec(months, "may", "B-501")   # B-505 is a duplicate, not a second part


# ----- patterns -----

def test_k413_and_k514_hit_n_reyes(months):
    """Transfers to N Reyes are recognised from the counterparty C-04 names in rules.json."""
    assert rec(months, "apr", "K-413")["counterparty"] == "N Reyes"
    assert rec(months, "may", "K-514")["counterparty"] == "N Reyes"


def test_loan_payment_carries_balance_before(months):
    """C-02 needs the balance before the payment: 24,000 in April, 23,420 in May."""
    assert rec(months, "apr", "K-408")["loan_balance_before_c"] == 2400000
    assert rec(months, "may", "K-508")["loan_balance_before_c"] == 2342000


def test_card_payment_pays_the_statement(months):
    """K-510 pays the company card (ending 5512) in full: 4,321.98, the 4/30 balance."""
    assert rec(months, "may", "K-510")["pattern"] == "card_payment"
    step = next(s for s in months["may"][2].decisions["K-510"]["trail"] if s.get("relation") == "card_payment")
    assert step["pays_full_balance"] is True


# ----- mentions -----

def test_messages_link_by_document_number(months):
    """M-505 names W-1056 and M-404 names W-1050; unnumbered messages are left to the model."""
    assert months["may"][1]["messages"] == {"M-505": {"mentions": ["W-1056"]}}
    assert months["apr"][1]["messages"] == {"M-404": {"mentions": ["W-1050"]}}


# ----- mismatches are flagged, not forced -----

def mutated_bank(months, sid, **change):
    """Re-match May with one bank line changed; returns that line's match record."""
    loaded = copy.deepcopy(months["may"][0])
    next(k for k in loaded["rows"]["bank"] if k["id"] == sid).update(change)
    t = Tracer("may", runs_dir=months["may"][2].dir.parent / f"mut-{sid}")
    return match_month(loaded, load_rules(), t)["rows"][sid]


def test_partial_payment_is_flagged(months):
    """Paying 4,000 against HB-2211's 4,130 settles nothing silently: matches is False and a flag says why."""
    r = mutated_bank(months, "K-504", amount_c=-400000)
    assert r["settles"][0]["matches"] is False
    assert "partial payment" in r["flags"][0]


def test_wrong_direction_is_flagged(months):
    """Money coming in against a bill (a refund, or a wrong reference) does not count as paying it."""
    r = mutated_bank(months, "K-504", amount_c=413000)
    assert r["settles"][0]["matches"] is False


def test_unknown_reference_is_flagged(months):
    """A document number nobody has is flagged for the accountant instead of guessed."""
    r = mutated_bank(months, "K-504", description="HARBOR BEAN IMPORTS HB-9999")
    assert "settles" not in r
    assert "HB-9999" in r["flags"][0]


# ----- one bank line naming several documents -----

def rematch(months, changes):
    """Re-match May with bank lines changed: {bank id: {field: value}, or None to drop the line}.
    Returns the match result."""
    loaded = copy.deepcopy(months["may"][0])
    loaded["rows"]["bank"] = [k for k in loaded["rows"]["bank"] if changes.get(k["id"], {}) is not None]
    for k in loaded["rows"]["bank"]:
        k.update(changes.get(k["id"], {}))
    t = Tracer("may", runs_dir=months["may"][2].dir.parent / f"multi-{len(changes)}-{sorted(changes)[0]}")
    return match_month(loaded, load_rules(), t)


def allocation(r):
    """[(ref, allocated cents, matches)] of a bank line's settlements, in the order named."""
    return [(s["ref"], s["allocated_c"], s["matches"]) for s in r["settles"]]


def test_one_payment_for_two_bills(months):
    """K-519 paying BX-7815 and BX-7816 (486 each) as one 972 transfer: the bank amount is compared with
    the combined 972, not with each bill, so both are settled in full and nothing is flagged."""
    m = rematch(months, {"K-519": {"description": "BOXLINE PACKAGING BX-7815 BX-7816", "amount_c": -97200},
                         "K-520": None})
    r = m["rows"]["K-519"]
    assert allocation(r) == [("BX-7815", 48600, True), ("BX-7816", 48600, True)]
    assert r["settlement"] == {"bank_c": -97200, "documents_c": -97200, "matches": True, "allocated": "in full"}
    assert "flags" not in r
    assert m["rows"]["B-503"]["settled_by"] == m["rows"]["B-504"]["settled_by"] == ["K-519"]


def test_short_combined_payment_is_allocated_in_order(months):
    """800 against 972: BX-7815 is paid in full first, BX-7816 gets the 314 left; flagged, not forced."""
    r = rematch(months, {"K-519": {"description": "BOXLINE PACKAGING BX-7815 BX-7816", "amount_c": -80000},
                         "K-520": None})["rows"]["K-519"]
    assert allocation(r) == [("BX-7815", 48600, True), ("BX-7816", 31400, False)]
    assert r["settlement"]["allocated"] == "in the order named"
    assert "together are 972.00 out" in r["flags"][0] and "partial payment" in r["flags"][0]


def test_bill_and_invoice_netted_in_one_transfer(months):
    """A transfer that pays HB-2211 (4,130 out) and collects W-1045 (2,310 in) moves 1,820 out: the signed
    sum matches, so each document is settled in full in its own direction."""
    r = rematch(months, {"K-504": {"description": "HARBOR BEAN IMPORTS HB-2211 W-1045", "amount_c": -182000},
                         "K-506": None})["rows"]["K-504"]
    assert allocation(r) == [("HB-2211", 413000, True), ("W-1045", 231000, True)]
    assert r["settlement"]["documents_c"] == -182000 and "flags" not in r


def test_mixed_documents_that_do_not_net_are_not_allocated(months):
    """Bills and receipts named together whose signed sum differs from the bank: no safe split, flagged."""
    r = rematch(months, {"K-504": {"description": "HARBOR BEAN IMPORTS HB-2211 W-1045"}})["rows"]["K-504"]
    assert allocation(r) == [("HB-2211", None, False), ("W-1045", None, False)]
    assert "nothing is allocated" in r["flags"][0]


def test_a_number_written_twice_is_one_document(months):
    """'HB-2211 ... HB-2211' settles HB-2211 once, at its own amount."""
    r = rematch(months, {"K-504": {"description": "HB-2211 HARBOR BEAN IMPORTS HB-2211"}})["rows"]["K-504"]
    assert r["refs"] == ["HB-2211"] and allocation(r) == [("HB-2211", 413000, True)]


def test_norm_bill_number():
    """Reissue suffixes and missing dashes reduce to letters-dash-digits."""
    assert norm_bill_number("HB2217R") == norm_bill_number("HB-2217") == "HB-2217"
    assert norm_bill_number("bx-7815") == "BX-7815" != norm_bill_number("BX-7816")
