"""Tests for engine/compute.py: every handler's arithmetic, Decided By labels, flags, and error isolation.

Real-workbook cases read the session fixture `closed`; what-if cases re-run compute on deep copies of the
real inputs with one thing changed (recompute), so the math is tested beyond the two months we have.
Run: .venv/bin/pytest engine/tests/test_compute.py
"""
import copy

from checks import check_balance, check_contract, check_reasons
from common import month_config
from compute import Computer, compute_month
from integrity import check_booked
from readings import load_fixture
from stage_eval import bank_whatif, grade, run_stages
from tracer import Tracer


def recompute(closed, month, tmp_path, rules, mutate):
    """Re-run compute for a month on deep copies of its loaded, matched, readings and decisions, after
    mutate(inputs) changes them. Returns (compute result, tracer)."""
    o = copy.deepcopy({k: closed[month][k] for k in ("loaded", "matched", "readings", "decisions")})
    mutate(o)
    t = Tracer(month, runs_dir=tmp_path / "runs")
    return compute_month(month_config(month), o["loaded"], o["matched"], o["readings"], o["decisions"], rules, t), t


def cents_of(out, sid):
    """{account: (debit cents, credit cents)} of one source's entry in a compute result."""
    e = next(e for e in out["entries"] if e["source_id"] == sid)
    return {ln["account"]: (ln["dr_c"], ln["cr_c"]) for ln in e["lines"]}


def row(o, sid):
    """One loaded row (to mutate) by id."""
    return next(r for rs in o["loaded"]["rows"].values() for r in rs if r["id"] == sid)


def provenance(outs, sid):
    """(decided_by, first word of the reason) of a source's first line."""
    ln = next(ln for ln in outs["lines"] if ln["source_id"] == sid)
    return ln["decided_by"], ln["reason"].split(":")[0]


# ----- C-02 loan split -----

def test_loan_split(closed, entry):
    """Interest = balance before x 9% / 12: 24,000 -> 180 / 580 in April, 23,420 -> 175.65 / 584.35 in May."""
    assert entry(closed["apr"], "K-408") == {1000: (None, 760.0), 6150: (180.0, None), 2500: (580.0, None)}
    assert entry(closed["may"], "K-508") == {1000: (None, 760.0), 6150: (175.65, None), 2500: (584.35, None)}


def test_loan_interest_rounds_half_up(closed, tmp_path, rules):
    """100,006.00 x 0.75% = 750.045: half up gives 750.05 (banker's rounding would give 750.04)."""
    out, _ = recompute(closed, "may", tmp_path, rules,
                       lambda o: o["matched"]["rows"]["K-508"].update(loan_balance_before_c=10000600))
    assert cents_of(out, "K-508")[6150] == (75005, 0)


# ----- R-04 + C-07 payouts -----

def test_payout_split_equals_apr_entries(closed, entry):
    """S-0401 reproduces A-044: net to in transit, gross - gift cards sold to Online Sales, sold - used to
    Gift Cards Outstanding, discounts + refunds to 4900, fees to 6300."""
    assert entry(closed["apr"], "S-0401") == {1050: (2574.26, None), 4000: (None, 2740.0), 2200: (None, 60.0),
                                              4900: (147.0, None), 6300: (78.74, None)}


def test_gift_cards_used_more_than_sold_is_a_net_debit(closed, entry):
    """S-0413: sold 50, used 60 -> Dr 10 (one net line, as Apr Entries shows it)."""
    assert entry(closed["apr"], "S-0413")[2200] == (10.0, None)
    assert entry(closed["may"], "S-0501")[2200] == (20.0, None)


# ----- R-09 / C-01 prepaids -----

def test_prepaid_month_one(closed):
    """Start by the 15th: that month is month one (K-403 Apr 1, CC-403 Apr 6); later: next month (CC-511 May 18)."""
    firsts = {p["ref"]: p["month_one"] for m in ("apr", "may") for p in closed[m]["computed"]["prepaids"]}
    assert firsts == {"K-403": "2026-04", "CC-403": "2026-04", "CC-511": "2026-06", "K-525": "2026-06"}


def test_prepaid_month_one_boundary(closed, tmp_path, rules):
    """The 15th still counts as month one; the 16th does not (R-09)."""
    for start, want in (("05/15/26-05/14/27", "2026-05"), ("05/16/26-05/15/27", "2026-06")):
        out, _ = recompute(closed, "may", tmp_path / start[:5].replace("/", ""), rules,
                           lambda o: row(o, "CC-511").update(description=f"SHELFSENSE INVENTORY ANNUAL {start}"))
        assert next(p for p in out["prepaids"] if p["ref"] == "CC-511")["month_one"] == want


def test_plan_under_1000_is_cost_when_paid(closed, entry):
    """R-09: under $1,000 the plan is expensed when paid (Domain Harbor 96, Webnest 940), not spread."""
    assert entry(closed["apr"], "CC-414") == {6500: (96.0, None), 2100: (None, 96.0)}
    assert entry(closed["may"], "CC-520") == {6500: (940.0, None), 2100: (None, 940.0)}
    assert provenance(closed["may"], "CC-520") == ("Rule", "R-09")


# ----- R-10 electric -----

def test_electric_bill_trues_up_the_accrual(closed, entry):
    """The bill reverses its month's accrual and books the difference: 395 -> 410 (15), 410 -> 432 (22)."""
    assert entry(closed["apr"], "B-402") == {2050: (395.0, None), 6550: (15.0, None), 2000: (None, 410.0)}
    assert entry(closed["may"], "B-502") == {2050: (410.0, None), 6550: (22.0, None), 2000: (None, 432.0)}


def test_electric_bill_below_the_accrual_credits_utilities(closed, tmp_path, rules):
    """A bill of 400 against a 410 accrual: Utilities is credited 10."""
    out, _ = recompute(closed, "may", tmp_path, rules, lambda o: row(o, "B-502").update(amount_c=40000))
    assert cents_of(out, "B-502") == {2050: (41000, 0), 6550: (0, 1000), 2000: (0, 40000)}


# ----- R-03 wholesale -----

def test_partial_shipment(closed, entry):
    """W-1056: 60 bags at $30, M-505 says 40 shipped: 40 x 30.00 = 1,200.00 now; 600.00 is listed for review."""
    assert entry(closed["may"], "W-1056") == {1100: (1200.0, None), 4100: (None, 1200.0)}
    assert provenance(closed["may"], "W-1056") == ("Computation", "R-03")
    partial = next(r for r in closed["may"]["review"] if r["kind"] == "partial")
    assert (partial["source_id"], partial["not_booked"]) == ("W-1056", 600.0)


def test_customer_deposit(closed, entry):
    """R-03: money received before shipment (Birch Hotel's June event deposit) goes to Customer Deposits."""
    assert entry(closed["may"], "K-523") == {1000: (1000.0, None), 2300: (None, 1000.0)}


# ----- R-01 settlements of several documents in one bank line -----

def whatif(tmp_path, rules, changes):
    """Every May stage re-run on a copy of the CSVs with bank lines changed (stage_eval.bank_whatif)."""
    d = bank_whatif(tmp_path / "csv", "may", changes)
    t = Tracer("may", runs_dir=tmp_path / "runs")
    return run_stages("may", t, rules, csv_dir=d), t


def by_ref(outs, sid):
    """{(account, ref): (debit, credit)} of one source's lines, so two lines on 2000 stay apart."""
    return {(ln["account"], ln["ref"]): (ln["debit"], ln["credit"]) for ln in outs["lines"] if ln["source_id"] == sid}


def test_one_payment_for_two_bills_clears_each(tmp_path, rules):
    """K-519 paying BX-7815 and BX-7816 as one 972 transfer: one Rule entry (R-01) clearing each bill at
    486; neither is open at 5/31 and nothing goes to review."""
    outs, _ = whatif(tmp_path, rules, {"K-519": ("BOXLINE PACKAGING BX-7815 BX-7816", "-972"), "K-520": None})
    assert by_ref(outs, "K-519") == {(1000, None): (None, 972.0), (2000, "BX-7815"): (486.0, None),
                                     (2000, "BX-7816"): (486.0, None)}
    assert provenance(outs, "K-519") == ("Rule", "R-01")
    assert {"BX-7815", "BX-7816"}.isdisjoint(outs["closing"]["open_bills"])
    assert not [r for r in outs["review"] if r["source_id"] == "K-519"]


def test_short_combined_payment_leaves_the_rest_open(tmp_path, rules):
    """800 for 972: BX-7815 cleared, 314 applied to BX-7816, which stays open at 172 and is reviewed."""
    outs, _ = whatif(tmp_path, rules, {"K-519": ("BOXLINE PACKAGING BX-7815 BX-7816", "-800"), "K-520": None})
    assert by_ref(outs, "K-519") == {(1000, None): (None, 800.0), (2000, "BX-7815"): (486.0, None),
                                     (2000, "BX-7816"): (314.0, None)}
    assert outs["closing"]["open_bills"]["BX-7816"] == 17200 and "BX-7815" not in outs["closing"]["open_bills"]
    assert {r["kind"] for r in outs["review"] if r["source_id"] == "K-519"} == {"match", "settlement"}


def test_netted_transfer_books_each_side(tmp_path, rules):
    """Pays HB-2211 and collects W-1045 in one 1,820 transfer: Dr Accounts Payable 4,130, Cr Accounts
    Receivable 2,310, Cr Checking 1,820; balanced, both items closed."""
    outs, _ = whatif(tmp_path, rules, {"K-504": ("HARBOR BEAN IMPORTS HB-2211 W-1045", "-1820"), "K-506": None})
    assert by_ref(outs, "K-504") == {(1000, None): (None, 1820.0), (2000, "HB-2211"): (4130.0, None),
                                     (1100, "W-1045"): (None, 2310.0)}
    assert "HB-2211" not in outs["closing"]["open_bills"] and "W-1045" not in outs["closing"]["open_invoices"]


def test_mixed_documents_that_do_not_net_go_to_review(tmp_path, rules):
    """A bill and an invoice that do not net to the payment cannot be split safely: the row is an
    'error' review item and coverage state, not a guessed entry."""
    outs, t = whatif(tmp_path, rules, {"K-504": ("HARBOR BEAN IMPORTS HB-2211 W-1045", "-4130"), "K-506": None})
    assert t.decisions["K-504"]["coverage"]["state"] == "error"
    assert not by_ref(outs, "K-504")
    assert any(r["source_id"] == "K-504" and r["kind"] == "error" for r in outs["review"])


# ----- C-09 split and C-10 groups -----

def test_mixed_load_split(closed):
    """B-512: coffee 260 under C-09, outbound 130 under C-03, one payable of 390; each part cites its own id."""
    lines = [ln for ln in closed["may"]["lines"] if ln["source_id"] == "B-512"]
    got = {ln["account"]: (ln["debit"], ln["credit"], ln["reason"][:4]) for ln in lines}
    assert got == {5000: (260.0, None, "C-09"), 5200: (130.0, None, "C-03"), 2000: (None, 390.0, "C-09")}


def test_split_that_does_not_add_up_is_not_booked(tmp_path, rules):
    """A split of 260 + 120 on a 390 bill is rejected (readings.py). An answer still unusable is a failure,
    not a question for the client: B-512 is not booked, it is covered "error" naming the problem and queued
    as an error, and the gate's booked check blocks the month."""
    src = copy.deepcopy(load_fixture("may"))
    src["rows"]["B-512"]["split"][1]["amount"] = 120
    t = Tracer("may", runs_dir=tmp_path / "runs")
    outs = run_stages("may", t, rules, source=src)
    assert "B-512" in outs["readings"]["invalid"]
    assert not [ln for ln in outs["lines"] if ln["source_id"] == "B-512"]
    cov = outs["coverage"]["B-512"]
    assert cov["state"] == "error" and cov["error"].startswith("no usable reading: the model's reading was unusable (")
    assert [r["kind"] for r in outs["review"] if r["source_id"] == "B-512"] == ["error"]
    assert check_booked(outs)[0].startswith("B-512: the engine could not book it (no usable reading: ")


def test_a_tag_no_rule_covers_is_not_booked(closed, tmp_path, rules):
    """A confident reading whose tag no rule, correction or tag default gives an account (winner None) is a
    gap in rules.json, which the client cannot fill: CC-506 is not booked, covered "error" with the reason,
    and queued as an error (integrity.check_booked blocks it). Every reading tag has an account today, so the
    decision is edited to what resolve would give if rules.json lost T-software_subscription."""
    out, t = recompute(closed, "may", tmp_path, rules, lambda o: o["decisions"]["CC-506"].update(winner=None))
    assert t.decisions["CC-506"]["coverage"] == {
        "state": "error", "error": "read as software_subscription, which no rule, correction or tag default gives "
                                   "an account (a gap in rules.json)"}
    assert not [e for e in out["entries"] if e["source_id"] == "CC-506"]
    assert [r["kind"] for r in out["review"] if r["source_id"] == "CC-506"] == ["error"]


def test_equipment_threshold_on_the_group(closed, entry, tmp_path, rules):
    """C-10: ME-319 grinder 2,350 + install 240 = 2,590 >= 2,500, so both are Equipment. Alone, the 2,350
    grinder is under the threshold, where the firm rules say nothing: Ask Client."""
    assert entry(closed["may"], "B-508")[1500] == (2350.0, None)
    assert entry(closed["may"], "B-513")[1500] == (240.0, None)

    def ungroup(o):
        """Take B-508 out of its group, as if match had not grouped it."""
        o["matched"]["rows"]["B-508"].pop("group")
    out, _ = recompute(closed, "may", tmp_path, rules, ungroup)
    assert cents_of(out, "B-508") == {1900: (235000, 0), 2000: (0, 235000)}


# ----- transfers, rent, Ask Client, messages -----

def test_rent_by_month_covered(closed, entry):
    """R-15: May rent is Rent; June rent paid May 29 is Prepaid Expenses until June."""
    assert entry(closed["may"], "K-501") == {1000: (None, 3200.0), 6400: (3200.0, None)}
    assert entry(closed["may"], "K-525") == {1000: (None, 3350.0), 1200: (3350.0, None)}


def test_unknown_goes_to_ask_client_with_its_question(closed, entry):
    """R-14: K-518 (money in) and CC-516 (a charge) go to 1900, every line carrying the written question."""
    assert entry(closed["may"], "K-518") == {1000: (1840.0, None), 1900: (None, 1840.0)}
    assert entry(closed["may"], "CC-516") == {1900: (212.4, None), 2100: (None, 212.4)}
    for ln in closed["may"]["lines"]:
        if ln["source_id"] in ("K-518", "CC-516"):
            assert ln["decided_by"] == "Ask Client" and ln["question"].endswith("?")


def test_client_message_conflict_is_flagged(closed, entry):
    """CC-508: M-502 asks for Office Supplies; R-11 books personal spending to Owner Draws and flags it,
    showing the accountant the client's own words."""
    assert entry(closed["may"], "CC-508") == {3000: (1149.0, None), 2100: (None, 1149.0)}
    flag = next(r for r in closed["may"]["review"] if r["kind"] == "message_conflict")
    assert (flag["source_id"], flag["message_id"], flag["asked_account"]) == ("CC-508", "M-502", 6250)
    assert flag["quote"] == "Please book the CircuitBay laptop to office supplies." and flag["quote"] in flag["message"]


def test_recoverable_duplicate_charge(closed, entry):
    """R-13: CC-507, Pingmail's double charge coming back in June, is Vendor Refunds Receivable."""
    assert entry(closed["may"], "CC-507") == {1150: (89.0, None), 2100: (None, 89.0)}


# ----- labels and contract -----

def test_decided_by_labels(closed):
    """Rule / Correction when an item picks the account, Computation when code computed the amount,
    Tag (T-<tag>) when no rule covers the tag, Ask Client under R-14; settlements cite R-01 or R-04."""
    want = {("apr", "K-404"): ("Rule", "R-01"), ("apr", "K-402"): ("Rule", "R-04"),
            ("apr", "K-408"): ("Computation", "C-02"), ("apr", "S-0401"): ("Computation", "C-07"),
            ("apr", "B-401"): ("Rule", "R-05"), ("apr", "B-404"): ("Correction", "C-09"),
            ("apr", "CC-401"): ("Tag", "T-outbound_freight"), ("apr", "K-409"): ("Rule", "R-11"),
            ("apr", "K-413"): ("Correction", "C-04"), ("apr", "B-402"): ("Computation", "R-10"),
            ("may", "W-1050"): ("Correction", "C-12"), ("may", "CC-516"): ("Ask Client", "R-14")}
    for (month, sid), label in want.items():
        assert provenance(closed[month], sid) == label, sid


def test_tag_reason_says_where_the_tag_came_from(closed):
    """A Tag line names the default it used, then the fixed suffix: the tag and who read it, a vendor alias
    (code) or the model with the client messages its reading rests on. Quotes stay out of the Reason."""
    def reason(sid):
        """The Reason of a May source's first non-cash line."""
        return next(ln["reason"] for ln in closed["may"]["lines"] if ln["source_id"] == sid and ln["account"] != 2100)
    assert reason("CC-501") == ("T-outbound_freight: outbound_freight -> 5200 Shipping and Fulfillment; "
                                "read as outbound_freight by alias V-shiplane")
    assert reason("CC-506") == ("T-software_subscription: software_subscription -> 6500 Software; "
                                "read as software_subscription by model, M-501")


def first_line(outs, sid, account=None):
    """The first output line of a source (on an account, if given)."""
    return next(ln for ln in outs["lines"] if ln["source_id"] == sid and account in (None, ln["account"]))


def test_rule_lines_say_what_was_read(closed):
    """A rule or correction that books by what the row is (R-05 coffee or packaging, R-11 owner money) says
    which tag put it there, and the model reading that rests on a message names the message (K-417, M-402).
    Both sides of the entry carry it, with read_by and tag as fields."""
    apr = closed["apr"]
    assert first_line(apr, "B-401", 5000)["reason"] == ("R-05: Coffee and packaging: Cost when received; "
                                                        "read as coffee_purchase by model")
    assert first_line(apr, "B-403", 5100)["reason"].endswith("; read as retail_packaging by model")
    for ln in (ln for ln in apr["lines"] if ln["source_id"] == "K-417"):
        assert ln["reason"].endswith("; read as owner_money by model, M-402")
        assert (ln["read_by"], ln["tag"]) == ("model", "owner_money")
    assert (first_line(apr, "CC-401")["read_by"], first_line(apr, "CC-401")["tag"]) == ("alias", "outbound_freight")


def test_lines_nothing_read_carry_no_reading(closed):
    """Settlements, payouts, invoices and the electric estimate were never read: read_by and tag are None
    and the Reason has no suffix."""
    apr = closed["apr"]
    for sid in ("K-404", "K-402", "S-0401", "W-1044"):
        for ln in (ln for ln in apr["lines"] if ln["source_id"] == sid):
            assert (ln["read_by"], ln["tag"]) == (None, None) and "read as" not in ln["reason"], sid
    estimate = next(ln for ln in apr["lines"] if ln["source_tab"] == "Month end" and ln["account"] == 6550)
    assert (estimate["read_by"], estimate["tag"]) == (None, None)


def test_split_parts_carry_their_own_tag(closed):
    """B-512: each part line names its own tag; the payable line names the reading's tag."""
    may = closed["may"]
    assert first_line(may, "B-512", 5000)["reason"].endswith("; read as inbound_coffee_freight by model")
    assert first_line(may, "B-512", 5200)["reason"].endswith("; read as outbound_freight by model")
    assert first_line(may, "B-512", 5200)["tag"] == "outbound_freight"
    assert first_line(may, "B-512", 2000)["tag"] == "inbound_coffee_freight"


def test_ask_client_reason_keeps_the_model_explanation_out(closed):
    """K-518: the Reason gives the confidence and the suffix; the model's own explanation stays in the review
    item the accountant reads (and in decisions.json)."""
    ln = first_line(closed["may"], "K-518", 1900)
    assert ln["reason"].startswith("R-14: We do not know what it is: ")
    assert ln["reason"].endswith("; low confidence, below high; read as unknown by model")
    item = next(r for r in closed["may"]["review"] if r["source_id"] == "K-518")
    assert "no message explains it" in item["why"]


def test_month_end_releases_say_what_read_the_prepaid(closed):
    """A prepaid release took its expense from the prepaid's tag: April's Rooted Email release (CC-403, alias)
    and May's insurance release of the Open Items prepaid K-403 (alias) say so."""
    def release(outs, account):
        """The month-end line on an expense account."""
        return next(ln for ln in outs["lines"] if ln["source_tab"] == "Month end" and ln["account"] == account)
    assert release(closed["apr"], 6500)["reason"].endswith("; read as software_subscription by alias V-rooted_email")
    assert release(closed["may"], 6100)["reason"].endswith("; read as insurance by alias V-pacific_mutual")


def test_every_line_passes_the_hard_checks(closed, rules):
    """Both months: every entry balances, every line meets the contract, every reason cites a real id."""
    for month in ("apr", "may"):
        lines = closed[month]["lines"]
        assert check_balance(lines) == {} and check_contract(lines, rules) == {} and check_reasons(lines, rules) == {}


def test_zero_shipment_books_nothing_and_is_reviewed(tmp_path, rules):
    """W-1056 read as 0 of 60 bags shipped (a valid reading): R-03 books no income, the invoice is
    covered 'unshipped' with the full 1,800 not booked and reviewed, and the run stays clean: every May
    stage-eval check passes and no engine error is logged."""
    src = copy.deepcopy(load_fixture("may"))
    src["rows"]["W-1056"]["shipped_qty"] = 0
    t = Tracer("may", runs_dir=tmp_path / "runs")
    outs = run_stages("may", t, rules, source=src)
    assert not [ln for ln in outs["lines"] if ln["source_id"] == "W-1056"]
    assert t.decisions["W-1056"]["coverage"] == {"state": "unshipped", "not_booked": 1800.0}
    (item,) = [r for r in outs["review"] if r["source_id"] == "W-1056"]
    assert (item["kind"], item["not_booked"]) == ("partial", 1800.0) and "Confirm the ship date" in item["message"]
    assert "W-1056" not in outs["closing"]["open_invoices"]
    decide = next(s for s in t.decisions["W-1056"]["trail"] if s["step"] == "decide")
    assert decide["decided_by"] is None and "none of it shipped" in decide["nothing_booked"]
    assert {k: v for k, v in grade("may", outs, rules)["checks"].items() if v} == {}
    assert not [e for e in t.run["errors"] if e.get("source_id") == "W-1056"]


def test_an_empty_entry_is_an_isolated_error(closed, tmp_path, rules, monkeypatch):
    """A handler that returns an entry with no lines (it would balance at 0 and book nothing) makes that
    row an 'error', not a crash; every other row still books."""
    monkeypatch.setitem(Computer.HANDLERS, "loan_split",
                        lambda self, row, d, item_id: self.new_entry(row, "Computation", "C-02: test"))
    out, t = recompute(closed, "may", tmp_path, rules, lambda o: None)
    assert t.decisions["K-508"]["coverage"] == {"state": "error", "error": "the entry has no lines"}
    assert any(r["source_id"] == "K-508" and r["kind"] == "error" for r in out["review"])
    assert len(out["entries"]) == len(closed["may"]["computed"]["entries"]) - 1


def test_a_failing_row_is_isolated(closed, tmp_path, rules):
    """A loan payment smaller than its interest cannot be split: that row becomes an 'error' review item
    and coverage state, and every other row is still booked."""
    out, t = recompute(closed, "may", tmp_path, rules, lambda o: row(o, "K-508").update(amount_c=-10000))
    assert t.decisions["K-508"]["coverage"]["state"] == "error"
    assert any(r["source_id"] == "K-508" and r["kind"] == "error" for r in out["review"])
    assert len(out["entries"]) == len(closed["may"]["computed"]["entries"]) - 1
