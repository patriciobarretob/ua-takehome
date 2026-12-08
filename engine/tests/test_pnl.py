"""Tests for engine/pnl.py: the workbook's sign convention and layout.

Run: .venv/bin/pytest engine/tests/test_pnl.py
"""
from eval import diff_pnl, expected_lines, expected_pnl
from pnl import build_pnl, chart


def test_answer_key_gives_the_corrected_pnl():
    """Apr Entries, run through build_pnl, gives every line and total of the Corrected column of Apr P&L."""
    lines, totals = expected_pnl()
    assert diff_pnl(lines, totals, build_pnl(expected_lines(), chart())) == []


def test_sign_convention():
    """Income credit-positive (4900 debits show negative), COGS and expenses debit-positive."""
    lines = [{"account": 4000, "debit": None, "credit": 100}, {"account": 4900, "debit": 10, "credit": None},
             {"account": 5000, "debit": 30, "credit": None}, {"account": 6300, "debit": 5, "credit": None},
             {"account": 1000, "debit": 55, "credit": None}]  # a balance-sheet line never reaches the P&L
    p = build_pnl(lines, chart())
    assert (p["lines"]["4000"], p["lines"]["4900"], p["lines"]["5000"], p["lines"]["6300"]) == (100.0, -10.0, 30.0, 5.0)
    assert p["totals"] == {"Total Income": 90.0, "Total Cost of Goods Sold": 30.0, "Gross Profit": 60.0,
                           "Total Expenses": 5.0, "Net Income": 55.0}
    assert "1000" not in p["lines"]


def test_layout_lists_every_account():
    """Every P&L account appears, zeros included (6050 Contract Labor), in the workbook's section order."""
    p = build_pnl([], chart())
    assert p["lines"]["6050"] == 0.0
    labels = [r["label"] for r in p["rows"]]
    assert labels[0] == "Income" and labels[-1] == "Net Income"
    assert labels.index("Total Income") < labels.index("Cost of Goods Sold") < labels.index("Gross Profit") < labels.index("Expenses")
