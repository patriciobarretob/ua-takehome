"""Synthetic April cases: the paths May needs that April's real rows never take, run through every stage.

April has no re-sent bill, no mixed-load freight bill, no rent paid a month ahead and no partial shipment,
so the April run alone never proves those paths end to end. Here four invented rows (and one message) are
added to a copy of April's CSVs, every stage runs (load, match, read, resolve, compute, month end, P&L), and
each case's lines, coverage, review item and closing balance are asserted from the rules alone:
  B-413   'HB2204R': re-sends B-401 'HB-2204' (same vendor, amount, received date)   held as a duplicate
  B-414   Northway mixed load: coffee in $180 + orders out $90 = $270    C-09 Coffee Beans + C-03 Shipping
  K-427   HARBORVIEW PROPERTIES MAY RENT paid April 29                    R-15 Prepaid until May
  W-1060  50 bags at $30, M-405 says 30 went out                          R-03 30 x 30 = 900, 600 reviewed
Every real April row must still equal Apr Entries, so the cases are tested inside a full month without
disturbing it. The model is not called: the two rows that need reading get hand-written readings below,
on top of April's fixture. The real May rows that follow these patterns (B-505, B-512, K-525, W-1056) keep
their own tests in test_match.py and test_compute.py.
Run: .venv/bin/pytest engine/tests/test_synthetic.py
"""
import csv
import shutil

import pytest

from common import CSV_DIR, MONTH_END, cents, load_rules, month_config
from eval import diff_entries, expected_lines
from integrity import integrity_problems
from readings import load_fixture
from run import run_stages
from tracer import Tracer

# Rows appended to the April tabs (title rows and every real row are kept as they are).
SYNTHETIC_ROWS = {
    "Apr_Bills.csv": [
        ["B-413", "2026-04-12", "Harbor Bean Imports", "HB2204R", "Green coffee, 18 bags", "2026-04-02", "5310"],
        ["B-414", "2026-04-29", "Northway Freight", "NF-5560",
         "Mixed load: 1 pallet green coffee in ($180), 1 pallet wholesale orders out ($90)", "2026-04-29", "270"],
    ],
    "Apr_Bank.csv": [["K-427", "2026-04-29", "HARBORVIEW PROPERTIES MAY RENT", "-3200"]],
    "Apr_Wholesale_Invoices.csv": [["W-1060", "2026-04-27", "2026-04-28", "Fernhill Bakery", "50 bags at $30", "1500"]],
    "Apr_Messages.csv": [["M-405", "2026-04-28", "Theo (warehouse)",
                          "Fernhill W-1060: only 30 of the 50 bags went out today. The other 20 ship May 5."]],
}
SYNTHETIC_IDS = {"B-413", "B-414", "K-427", "W-1060"}
# Hand-written readings for the two synthetic rows that need one (K-427 is read by its vendor alias; B-413 is
# held by match before anything reads it). Quotes are verbatim from the rows and the message.
SYNTHETIC_READINGS = {
    "B-414": {"tag": "inbound_coffee_freight", "confidence": "high",
              "evidence": [{"source": "row", "quote": "Mixed load: 1 pallet green coffee in ($180), 1 pallet wholesale orders out ($90)"}],
              "split": [{"tag": "inbound_coffee_freight", "amount": 180, "quote": "1 pallet green coffee in ($180)"},
                        {"tag": "outbound_freight", "amount": 90, "quote": "1 pallet wholesale orders out ($90)"}],
              "why": "Mixed load: green coffee in ($180) and wholesale orders out ($90)"},
    "W-1060": {"tag": "wholesale_sale", "confidence": "high", "shipped_qty": 30,
               "evidence": [{"source": "M-405", "quote": "only 30 of the 50 bags went out today. The other 20 ship May 5."}],
               "why": "M-405: 30 of the 50 bags went out on April 28; the other 20 ship May 5"},
}


def synthetic_csv(dst):
    """A copy of the CSV export with SYNTHETIC_ROWS appended to the April tabs. Returns dst (a csv_dir)."""
    shutil.copytree(CSV_DIR, dst)
    for name, rows in SYNTHETIC_ROWS.items():
        with (dst / name).open("a", newline="", encoding="utf-8") as f:
            csv.writer(f).writerows(rows)
    return dst


@pytest.fixture(scope="module")
def synth(tmp_path_factory):
    """Every stage run on synthetic April (April's fixture plus SYNTHETIC_READINGS). Returns the stage outputs
    with csv_dir added."""
    d = synthetic_csv(tmp_path_factory.mktemp("synthetic") / "csv")
    fixture = load_fixture("apr")
    source = {"rows": {**fixture["rows"], **SYNTHETIC_READINGS}, "open_items": fixture["open_items"]}
    t = Tracer("apr", read_mode="fixture", runs_dir=tmp_path_factory.mktemp("runs"))
    with t:
        outs = run_stages("apr", t, load_rules(), csv_dir=d, source=source)
        t.finish("passed")
    return {**outs, "csv_dir": d}


def booked(outs, sid):
    """{account: (debit cents, credit cents)} of one source's lines."""
    got = {}
    for ln in outs["lines"]:
        if ln["source_id"] == sid:
            d, c = got.get(ln["account"], (0, 0))
            got[ln["account"]] = (d + cents(ln["debit"]), c + cents(ln["credit"]))
    return got


def lines_of(outs, sid):
    """The output lines of one source."""
    return [ln for ln in outs["lines"] if ln["source_id"] == sid]


def test_every_real_april_row_still_matches_apr_entries(synth):
    """The synthetic rows change nothing else: every real source and the month-end entries equal Apr Entries,
    every row that needed a reading got one, and the engine's own checks pass on the whole month."""
    real = [ln for ln in synth["lines"] if ln["source_id"] not in SYNTHETIC_IDS]
    assert diff_entries(expected_lines(), real) == {}
    assert not synth["readings"]["missing"] and not synth["readings"]["invalid"]
    probs = integrity_problems(month_config("apr"), synth, load_rules(), synth["csv_dir"])
    assert {k: v for k, v in probs.items() if v} == {}


def test_a_resent_bill_is_held_as_a_duplicate(synth):
    """B-413 'HB2204R' re-sends B-401 'HB-2204': same vendor, amount and received date, the bill number the
    same once normalised. Nothing is booked, the row is covered 'duplicate', the accountant is told, and B-401
    is still the bill K-414 pays."""
    assert synth["matched"]["rows"]["B-413"]["duplicate_of"] == "B-401"
    assert lines_of(synth, "B-413") == []
    assert synth["coverage"]["B-413"]["state"] == "duplicate"
    assert any(r["source_id"] == "B-413" and r["kind"] == "match" and "B-401" in r["message"] for r in synth["review"])
    assert booked(synth, "B-401") == {5000: (531000, 0), 2000: (0, 531000)}
    assert synth["matched"]["rows"]["B-401"]["settled_by"] == ["K-414"]
    assert "HB-2204" not in synth["closing"]["open_bills"]


def test_a_mixed_load_is_split_by_part(synth):
    """B-414: the inbound coffee part is Coffee Beans (C-09), the outbound part Shipping (C-03), one payable of
    270 that stays open at 4/30. Each part names its own correction and its own tag."""
    assert booked(synth, "B-414") == {5000: (18000, 0), 5200: (9000, 0), 2000: (0, 27000)}
    by_account = {ln["account"]: ln for ln in lines_of(synth, "B-414")}
    assert by_account[5000]["reason"].startswith("C-09") and by_account[5000]["tag"] == "inbound_coffee_freight"
    assert by_account[5200]["reason"].startswith("C-03") and by_account[5200]["tag"] == "outbound_freight"
    assert by_account[5200]["reason"].endswith("; read as outbound_freight by model")
    assert synth["closing"]["open_bills"]["NF-5560"] == 27000


def test_next_months_rent_paid_early_is_prepaid(synth):
    """K-427: May rent paid April 29 is Prepaid Expenses (R-15: rent is the cost of the month it covers), read
    by the Harborview vendor alias; nothing is released in April, and it closes as a prepaid with one month."""
    assert booked(synth, "K-427") == {1200: (320000, 0), 1000: (0, 320000)}
    ln = lines_of(synth, "K-427")[0]
    assert ln["reason"].startswith("R-15") and "covers 2026-05" in ln["reason"]
    assert (ln["read_by"], ln["tag"]) == ("alias", "rent")
    assert synth["closing"]["prepaids"]["K-427"] == 320000
    assert synth["closing"]["prepaid_months_left"]["K-427"] == 1
    releases = [x for x in synth["lines"] if x["source_tab"] == MONTH_END and x["account"] == 6400]
    assert releases == []


def test_a_partial_shipment_books_only_what_shipped(synth):
    """W-1060: 50 bags at $30, M-405 says 30 went out: 30 x 30.00 = 900.00 is income now (R-03, shipped
    quantity only); 600.00 waits for the month it ships and is listed for the accountant; the open invoice
    at 4/30 is 900. The Reason names the message the reading rests on."""
    assert booked(synth, "W-1060") == {1100: (90000, 0), 4100: (0, 90000)}
    ln = lines_of(synth, "W-1060")[0]
    assert ln["decided_by"] == "Computation" and ln["reason"].startswith("R-03")
    assert ln["reason"].endswith("; read as wholesale_sale by model, M-405")
    partial = next(r for r in synth["review"] if r["source_id"] == "W-1060")
    assert (partial["kind"], partial["not_booked"]) == ("partial", 600.0)
    assert synth["closing"]["open_invoices"]["W-1060"] == 90000
