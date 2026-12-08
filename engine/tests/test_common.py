"""Tests for engine/common.py: money in cents, reading the CSV exports, JSON writes, month config.

Run: .venv/bin/pytest engine/tests/test_common.py
"""
import json
from datetime import date

import pytest

from common import (CSV_DIR, MONTHS, account_names, cents, money, month_config, parse_date, read_table,
                    to_amount, write_json)


def test_cents_reads_numbers_as_written():
    """175.65 is exactly 17565 cents, from text, float or int; blanks are zero."""
    assert cents("175.65") == 17565
    assert cents(175.65) == 17565
    assert cents(3200) == 320000
    assert cents("-936") == -93600
    assert cents("") == 0 and cents(None) == 0


def test_cents_has_no_float_noise():
    """0.1 + 0.2 is 0.30000000000000004 as a float; in cents it is exactly 30."""
    assert cents(0.1 + 0.2) == 30
    assert cents(175.64999999999998) == 17565


def test_cents_rounds_half_up():
    """Sub-cent values round half up (accounting), not to even (Python's default)."""
    assert cents("0.125") == 13
    assert cents("0.135") == 14
    assert cents("-0.125") == -13


def test_money_and_amount_formatting():
    """Cents -> display text and -> a 2-decimal JSON number."""
    assert money(123456) == "1,234.56"
    assert money(-93600) == "-936.00"
    assert to_amount(17565) == 175.65
    assert to_amount(58435) == 584.35


def test_read_table_uses_header_row():
    """Tabs have a 3-line title block; the 4th line is the header and data starts after it."""
    rows = read_table("Chart_of_Accounts.csv")
    assert set(rows[0]) == {"Account", "Name", "Type"}
    assert rows[0]["Account"] == "1000"
    assert len(rows) == 32


def test_read_table_skips_blank_rows(tmp_path):
    """Blank rows inside a tab are dropped, so callers never see empty dicts."""
    (tmp_path / "T.csv").write_text("Title\nSub\n\nID,Amount\nA,1\n,\nB,2\n", encoding="utf-8")
    assert read_table("T.csv", csv_dir=tmp_path) == [{"ID": "A", "Amount": "1"}, {"ID": "B", "Amount": "2"}]


def test_account_names_cover_the_chart():
    """Account names come from the Chart of Accounts tab."""
    names = account_names()
    assert names[1900] == "Ask Client"
    assert names[6150] == "Interest"


def test_parse_date():
    """ISO dates parse; anything else raises so load.py can quarantine the row."""
    assert parse_date("2026-05-31") == date(2026, 5, 31)
    with pytest.raises(ValueError):
        parse_date("5/31/2026")


def test_write_json_is_atomic(tmp_path):
    """write_json leaves only the final file (no temp file) and round-trips dates as strings."""
    p = tmp_path / "sub" / "out.json"
    write_json(p, {"a": 1, "d": date(2026, 5, 1)})
    assert json.loads(p.read_text()) == {"a": 1, "d": "2026-05-01"}
    assert [f.name for f in p.parent.iterdir()] == ["out.json"]


def test_write_json_failure_keeps_old_file(tmp_path):
    """If serialisation fails mid-write, the previous file is untouched and no temp file is left."""
    p = tmp_path / "out.json"
    write_json(p, {"v": 1})

    class Boom:
        """An object whose str() raises, so json.dump fails half way."""
        def __str__(self):
            """Raise to simulate a crash during the write."""
            raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        write_json(p, {"v": Boom()})
    assert json.loads(p.read_text()) == {"v": 1}
    assert [f.name for f in tmp_path.iterdir()] == ["out.json"]


def test_month_config():
    """April opens from Open Items 3/31 and ties to 4/30; May opens from 4/30 with April as precedent."""
    apr, may = month_config("apr"), month_config("may")
    assert (apr.opening_as_of, apr.closing_as_of, apr.prior) == ("2026-03-31", "2026-04-30", None)
    assert (may.opening_as_of, may.closing_as_of, may.prior) == ("2026-04-30", None, "apr")
    assert may.tab_file("payouts") == "May_Store_Payouts.csv"
    assert apr.source_tab("invoices") == "Apr Wholesale Invoices"
    assert may.contains(date(2026, 5, 31)) and not may.contains(date(2026, 6, 1))
    with pytest.raises(ValueError, match="unknown month"):
        month_config("jun")


@pytest.mark.parametrize("key", sorted(MONTHS))
def test_every_month_tab_exists(key):
    """Every input tab a month names was exported, so load.py will not hit a missing file."""
    m = month_config(key)
    for kind in ("bank", "card", "payouts", "invoices", "bills", "messages"):
        assert (CSV_DIR / m.tab_file(kind)).exists(), m.tab_file(kind)
    assert (CSV_DIR / m.opening_tab).exists()
