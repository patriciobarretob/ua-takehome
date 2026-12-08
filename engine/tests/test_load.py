"""Tests for engine/load.py: month inputs, validation and quarantine, carry-in, opening balances.

Tests that break a row work on a copy of data/csv/ in a temp folder; data/ is never touched.
Run: .venv/bin/pytest engine/tests/test_load.py
"""
import csv
import shutil
from datetime import date

import pytest

from common import CSV_DIR, month_config
from load import LoadError, document_date, load_month, opening_state


def csv_copy(tmp_path):
    """A writable copy of every tab export."""
    dst = tmp_path / "csv"
    shutil.copytree(CSV_DIR, dst)
    return dst


def edit_tab(csv_dir, name, change):
    """Rewrite one tab: change(rows) gets every CSV row (title block included) as lists and edits them."""
    path = csv_dir / name
    rows = list(csv.reader(path.open(newline="", encoding="utf-8")))
    change(rows)
    with path.open("w", newline="", encoding="utf-8") as f:
        csv.writer(f).writerows(rows)


def set_cell(csv_dir, name, row_id, column, value):
    """Set one cell, found by the row's id (first column) and the header name."""
    def change(rows):
        """Find the header (row 3) and the row, then overwrite the cell."""
        col = rows[3].index(column)
        next(r for r in rows[4:] if r and r[0] == row_id)[col] = value
    edit_tab(csv_dir, name, change)


def by_id(loaded, kind):
    """{id: row} for one tab kind of a loaded month."""
    return {r["id"]: r for r in loaded["rows"][kind]}


# ----- opening balances -----

def test_april_opening_equals_open_items_3_31():
    """April starts from the Open Items rows dated 2026-03-31, amounts in cents."""
    o = opening_state(month_config("apr"))
    assert o["as_of"] == "2026-03-31"
    assert {k: v["amount_c"] for k, v in o["open_bills"].items()} == {"HB-2198": 412000, "BX-7710": 61200}
    assert {k: v["amount_c"] for k, v in o["open_invoices"].items()} == {"W-1041": 148000, "W-1043": 226000}
    assert o["payouts_in_transit"]["S-0330"]["amount_c"] == 101236
    assert o["accrued_electric"]["CP-0326"]["amount_c"] == 39500
    assert o["prepaids"] == {}
    assert (o["loan_c"], o["gift_cards_c"], o["card_c"], o["checking_c"]) == (2400000, 64000, 243118, 1824055)
    assert o["card_ending"] == "5512"


def test_may_opening_equals_open_items_4_30():
    """May starts from April's closing Open Items (there is no May Open Items tab), prepaids with months left."""
    o = opening_state(month_config("may"))
    assert set(o["open_bills"]) == {"HB-2211", "BX-7790", "AF-0426", "ME-302"}
    assert o["open_bills"]["ME-302"]["amount_c"] == 262000
    assert set(o["open_invoices"]) == {"W-1045", "W-1048", "W-1049"}
    assert {k: (v["amount_c"], v["months_left"]) for k, v in o["prepaids"].items()} == \
        {"K-403": (550000, 11), "CC-403": (110000, 11)}
    assert (o["loan_c"], o["gift_cards_c"], o["card_c"], o["checking_c"]) == (2342000, 90000, 432198, 1318982)


def test_bad_opening_row_raises(tmp_path):
    """An unknown Open Items type stops the run: wrong opening balances would make every roll-forward wrong."""
    d = csv_copy(tmp_path)
    edit_tab(d, "Apr_Open_Items.csv", lambda rows: rows.append(["2026-03-31", "Mystery", "X-1", "", "", "5"]))
    with pytest.raises(LoadError, match="unknown Open Items type"):
        opening_state(month_config("apr"), d)


# ----- month inputs -----

@pytest.mark.parametrize("key, counts, n_messages, n_sources", [
    ("apr", {"bank": 26, "card": 17, "payouts": 6, "invoices": 7, "bills": 12}, 4, 68),
    ("may", {"bank": 26, "card": 20, "payouts": 6, "invoices": 8, "bills": 15}, 7, 75),  # invoices: 7 + W-1050
])
def test_row_counts(key, counts, n_messages, n_sources, tracer):
    """Every row of every tab loads clean; source ids are unique and cover every transaction row."""
    d = load_month(key, tracer)
    assert {k: len(v) for k, v in d["rows"].items()} == counts
    assert len(d["messages"]) == n_messages
    assert d["quarantined"] == []
    assert len(d["source_ids"]) == len(set(d["source_ids"])) == n_sources


def test_w1050_is_carried_into_may(tracer):
    """W-1050 was invoiced in April but ships May 2 (M-404): May loads it from April's tab (C-12)."""
    w = by_id(load_month("may", tracer), "invoices")["W-1050"]
    assert w["source_tab"] == "Apr Wholesale Invoices"
    assert w["carried_in_from"] == "apr"
    assert w["ship_date"] == date(2026, 5, 2)


def test_april_carries_nothing_in(tracer):
    """April has no prior month tabs, so nothing is carried in."""
    d = load_month("apr", tracer)
    assert not any(r.get("carried_in_from") for rows in d["rows"].values() for r in rows)


def test_rows_are_normalized(tracer):
    """Amounts are cents, dates are dates, bills split received date from service period."""
    d = load_month("may", tracer)
    bills, payouts = by_id(d, "bills"), by_id(d, "payouts")
    assert by_id(d, "bank")["K-508"]["amount_c"] == -76000
    assert (bills["B-502"]["received"], bills["B-502"]["period"]) == (None, "2026-04")
    assert (bills["B-515"]["received"], bills["B-515"]["period"]) == (date(2026, 6, 2), None)
    s = payouts["S-0525"]
    assert (s["status"], s["gc_sold_c"], s["net_c"]) == ("Pending", 12500, 405873)


def test_document_date_follows_the_rules(tracer):
    """Ship date for invoices (R-03), received date for bills (R-05), sales period end for payouts (R-04)."""
    d = load_month("may", tracer)
    assert document_date(by_id(d, "invoices")["W-1057"]) == date(2026, 6, 1)
    assert document_date(by_id(d, "bills")["B-515"]) == date(2026, 6, 2)
    assert document_date(by_id(d, "bills")["B-502"]) == date(2026, 5, 6)   # period bill: when it arrives
    assert document_date(by_id(d, "payouts")["S-0525"]) == date(2026, 5, 31)


def test_every_row_has_an_input_trail_step(tracer):
    """Each transaction row starts its decision trail with what was loaded."""
    d = load_month("apr", tracer)
    for sid in d["source_ids"]:
        assert tracer.decisions[sid]["trail"][0]["step"] == "input"


# ----- validation and quarantine -----

def test_bad_amount_is_quarantined_and_the_run_continues(tmp_path, tracer):
    """A non-numeric amount takes that row out (coverage 'quarantined', a warning) and loads the rest."""
    d = csv_copy(tmp_path)
    set_cell(d, "May_Bank.csv", "K-501", "Amount", "abc")
    out = load_month("may", tracer, csv_dir=d)
    assert [q["id"] for q in out["quarantined"]] == ["K-501"]
    assert "not a number" in out["quarantined"][0]["problems"][0]
    assert len(out["rows"]["bank"]) == 25 and "K-501" not in by_id(out, "bank")
    assert "K-501" in out["source_ids"]
    assert tracer.decisions["K-501"]["coverage"]["state"] == "quarantined"
    assert any("K-501 quarantined" in w["message"] for w in tracer.run["warnings"])


def test_payout_net_mismatch_is_caught(tmp_path, tracer):
    """Net payout must equal gross - gift cards used - discounts - refunds - fees (R-04)."""
    d = csv_copy(tmp_path)
    set_cell(d, "May_Store_Payouts.csv", "S-0501", "Net Payout", "1598.20")
    out = load_month("may", tracer, csv_dir=d)
    assert [q["id"] for q in out["quarantined"]] == ["S-0501"]
    assert "Net Payout 1598.20" in out["quarantined"][0]["problems"][0]


def test_all_problems_of_a_row_are_reported(tmp_path, tracer):
    """One row with a bad date, a sub-cent amount and a bad period lists all three problems."""
    d = csv_copy(tmp_path)
    set_cell(d, "May_Bills.csv", "B-514", "Bill Date", "26/05/2026")
    set_cell(d, "May_Bills.csv", "B-514", "Amount", "650.005")
    set_cell(d, "May_Bills.csv", "B-514", "Received or Period", "sometime in May")
    probs = load_month("may", tracer, csv_dir=d)["quarantined"][0]["problems"]
    assert len(probs) == 3
    assert any("Bill Date" in p for p in probs) and any("2 decimals" in p for p in probs)
    assert any("Received or Period" in p for p in probs)


def add_duplicate_cc501(tmp_path):
    """A csv copy whose May_Card tab has a 21st row reusing CC-501 (a different charge, same id)."""
    d = csv_copy(tmp_path)
    edit_tab(d, "May_Card.csv", lambda rows: rows.append(["CC-501", "2026-05-31", "SHIPLANE POSTAGE", "10"]))
    return d


def test_duplicate_id_is_quarantined_under_its_own_key(tmp_path, tracer):
    """A second row reusing an id is held under its position ('May_Card.csv:row21'), not the id:
    the ledger needs one key per row. The first CC-501 is kept and loads normally."""
    out = load_month("may", tracer, csv_dir=add_duplicate_cc501(tmp_path))
    (q,) = out["quarantined"]
    assert (q["id"], q["claimed_id"]) == ("May_Card.csv:row21", "CC-501")
    assert by_id(out, "card")["CC-501"]["amount_c"] == 22640
    assert len(out["source_ids"]) == len(set(out["source_ids"])) == 76
    assert tracer.decisions["May_Card.csv:row21"]["coverage"]["claimed_id"] == "CC-501"


def test_duplicate_row_stays_visible_after_the_original_is_booked(tmp_path, tracer):
    """Regression: booking the original CC-501 must not hide the duplicate row. Every good row is
    covered 'booked' (standing in for the later stages); the ledger still shows the extra row as
    quarantined, and coverage is complete because both rows are accounted for, not because one vanished."""
    from checks import check_coverage
    out = load_month("may", tracer, csv_dir=add_duplicate_cc501(tmp_path))
    for rows in out["rows"].values():
        for r in rows:
            tracer.cover(r["id"], "booked")
    ledger = {sid: rec["coverage"] for sid, rec in tracer.decisions.items() if rec["coverage"]}
    assert check_coverage(out["source_ids"], ledger) == []
    assert ledger["May_Card.csv:row21"]["state"] == "quarantined"
    assert ledger["CC-501"]["state"] == "booked"
    assert [s for s, c in ledger.items() if c["state"] == "quarantined"] == ["May_Card.csv:row21"]


def test_missing_column_raises(tmp_path, tracer):
    """A tab without a required column cannot be loaded at all."""
    d = csv_copy(tmp_path)
    edit_tab(d, "May_Bank.csv", lambda rows: rows[3].__setitem__(3, "Amt"))
    with pytest.raises(LoadError, match="missing columns"):
        load_month("may", tracer, csv_dir=d)


def test_missing_tab_raises(tmp_path, tracer):
    """A missing tab export is a LoadError that says how to fix it."""
    d = csv_copy(tmp_path)
    (d / "May_Card.csv").unlink()
    with pytest.raises(LoadError, match="export_csv"):
        load_month("may", tracer, csv_dir=d)
