"""P&L stage: the month's profit and loss, computed from the entry lines alone.

Sign convention is the workbook's (the P&L tabs sum 'Entries' with SUMIFS): income is shown credit
minus debit, so Discounts and Refunds (4900) is negative; cost of goods sold and expenses are shown
debit minus credit. Account types come from the Chart of Accounts tab, not from number ranges, so a
new account lands in the right section by its Type.

Result of build_pnl(): {"lines": {"4000": 17170.0, ...} (every P&L account, zeros included),
  "totals": {"Total Income", "Total Cost of Goods Sold", "Gross Profit", "Total Expenses", "Net Income"},
  "rows": [{"label", "account"?, "amount"?}] in the workbook's P&L layout, for the portal}
eval.py grades it against the Corrected column of Apr P&L.
Run: imported by engine/stage_eval.py (and run.py, Phase 5); tested by engine/tests/test_pnl.py.
"""
from common import cents, read_table, to_amount

# Chart of Accounts Type -> P&L section heading and its total label, in the workbook's order.
SECTIONS = (("Income", "Income", "Total Income"),
            ("Cost of Goods Sold", "Cost of Goods Sold", "Total Cost of Goods Sold"),
            ("Expense", "Expenses", "Total Expenses"))


def chart(csv_dir=None):
    """{account: (name, type)} from the Chart of Accounts tab."""
    return {int(r["Account"]): (r["Name"], r["Type"]) for r in read_table("Chart_of_Accounts.csv", csv_dir=csv_dir)}


def build_pnl(lines, coa):
    """The P&L of a list of output lines (debit/credit as numbers or None). coa: chart()."""
    net = {}
    for ln in lines:
        a = int(ln["account"])
        net[a] = net.get(a, 0) + cents(ln.get("debit")) - cents(ln.get("credit"))
    amounts, totals, rows = {}, {}, []
    for typ, heading, total_label in SECTIONS:
        rows.append({"label": heading})
        total = 0
        for a in sorted(a for a, (_, t) in coa.items() if t == typ):
            # Income is credit-positive; COGS and expenses debit-positive (workbook convention).
            v = -net.get(a, 0) if typ == "Income" else net.get(a, 0)
            amounts[a] = v
            total += v
            rows.append({"label": f"{a} {coa[a][0]}", "account": a, "amount": to_amount(v)})
        totals[total_label] = total
        rows.append({"label": total_label, "amount": to_amount(total)})
        if typ == "Cost of Goods Sold":
            totals["Gross Profit"] = totals["Total Income"] - total
            rows.append({"label": "Gross Profit", "amount": to_amount(totals["Gross Profit"])})
    totals["Net Income"] = totals["Gross Profit"] - totals["Total Expenses"]
    rows.append({"label": "Net Income", "amount": to_amount(totals["Net Income"])})
    return {"lines": {str(a): to_amount(v) for a, v in amounts.items()},
            "totals": {k: to_amount(v) for k, v in totals.items()}, "rows": rows}
