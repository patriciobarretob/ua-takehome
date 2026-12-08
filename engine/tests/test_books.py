"""Checks on the closed-books workbooks in deliverables/, read with openpyxl, apart from the code that wrote them.

portal/lib/closedBooks.ts writes them: Sign off in the portal downloads the signed one, and
`npm run books:baseline` writes the engine's unsigned one. Every .xlsx under deliverables/ is checked:
- the Entries tab ("May Entries"): the 12 columns; Account, Debit and Credit are numbers (the P&L tab's SUMIFS
  skips text) and Date a date; every entry balances; Decided By only from rules.json decided_by_values plus the
  human label; an Ask Client line carries its question, an Accountant line none.
- against the engine run it came from (the Sign-off tab's Engine run and Data rows): the same lines in the same
  order as that run's entries.json, with sources, dates and amounts unchanged; only lines labelled Accountant
  may differ in account and label. A workbook from another run than the one published there fails: sign off
  again on the current run.
- the P&L tab: each formula, evaluated over the rows as a spreadsheet does, equals engine/pnl.py's P&L of the
  same rows, and so does the value cached with it; the Sign-off tab's net income agrees.
- the file recalculates in full when opened (calcPr fullCalcOnLoad="1").
- the name says what it is: "_signed" only with a signature, "PREVIEW_" exactly when built from public/preview/.
With no workbook in deliverables/ yet, every test is skipped.
Run: .venv/bin/pytest engine/tests/test_books.py
"""
import json
import re
import zipfile
from collections import defaultdict
from datetime import datetime
from types import SimpleNamespace

import openpyxl
import pytest

from common import MONTHS, ROOT, cents, load_rules, to_amount
from pnl import build_pnl, chart

DELIVERABLES = ROOT / "deliverables"
WORKBOOKS = sorted(DELIVERABLES.rglob("*.xlsx"))

# The Entries tab's 12 columns as the workbook names them (row 4), the field each holds, and where lines start.
COLUMNS = (("Entry", "entry"), ("Source Tab", "source_tab"), ("Source ID", "source_id"), ("Date", "date"),
           ("Description", "description"), ("Account", "account"), ("Account Name", "account_name"),
           ("Debit", "debit"), ("Credit", "credit"), ("Decided By", "decided_by"), ("Reason", "reason"),
           ("Question", "question"))
HEADER_ROW, FIRST_ROW = 4, 5
SIGNOFF_TAB = "Sign-off"
# The column of the P&L tab holding the month's amounts (A is the row label).
PNL_COLUMN = "B"

pytestmark = pytest.mark.skipif(not WORKBOOKS, reason="no closed books in deliverables/ yet: sign off in the portal "
                                                      "or run npm run books:baseline")


def signoff_values(ws):
    """The Sign-off tab's "About this close" block as {label: value} (column A label, column B value)."""
    return {row[0]: row[1] for row in ws.iter_rows(values_only=True, max_col=2) if isinstance(row[0], str)}


@pytest.fixture(scope="module", params=WORKBOOKS, ids=lambda p: str(p.relative_to(DELIVERABLES)))
def book(request):
    """One workbook, read once per module: formulas, cached values, the Sign-off block, the month it closes
    (from the Data row, "public/{root}/{month}/"), its tab names, and its entry lines as dicts."""
    path = request.param
    wb = openpyxl.load_workbook(path)
    cached = openpyxl.load_workbook(path, data_only=True)
    about = signoff_values(wb[SIGNOFF_TAB])
    m = re.fullmatch(r"public/(\w+)/(\w+)/", about.get("Data", ""))
    assert m, f"{path.name}: the Sign-off tab has no Data row naming public/<root>/<month>/"
    root, month = m.groups()
    prefix = MONTHS[month].prefix
    entries, pnl_tab = wb[f"{prefix} Entries"], f"{prefix} P&L"
    rows = []
    for r in range(FIRST_ROW, entries.max_row + 1):
        values = [entries.cell(r, c + 1).value for c in range(len(COLUMNS))]
        if values[0] is None:
            break
        rows.append(dict(zip((f for _, f in COLUMNS), values)))
    return SimpleNamespace(path=path, wb=wb, cached=cached, about=about, root=root, month=month,
                           entries=entries, pnl_tab=pnl_tab, rows=rows)


def published(book, name):
    """A file of the run the workbook's Data row points at (portal/public/{root}/{month}/{name})."""
    return json.loads((ROOT / "portal" / "public" / book.root / book.month / name).read_text(encoding="utf-8"))


def test_entries_tab_has_the_columns_and_real_numbers(book):
    """The 12 columns in row 4; every line has a whole-number Account, exactly one positive numeric Debit or
    Credit, and a real date: text in those cells would drop out of the P&L's SUMIFS silently."""
    header = [book.entries.cell(HEADER_ROW, c + 1).value for c in range(len(COLUMNS))]
    assert header == [name for name, _ in COLUMNS]
    assert book.rows, "the Entries tab is empty"
    for i, row in enumerate(book.rows, start=FIRST_ROW):
        assert isinstance(row["account"], (int, float)) and row["account"] == int(row["account"]), f"row {i}"
        sides = [row["debit"], row["credit"]]
        assert sum(v is not None for v in sides) == 1, f"row {i}: not exactly one of debit or credit"
        assert all(v is None or (isinstance(v, (int, float)) and v > 0) for v in sides), f"row {i}"
        assert isinstance(row["date"], datetime), f"row {i}: date is {row['date']!r}"


def test_every_entry_balances(book):
    """Debits equal credits in every entry, to the cent."""
    net = defaultdict(int)
    for row in book.rows:
        net[row["entry"]] += cents(row["debit"]) - cents(row["credit"])
    assert {e: v for e, v in net.items() if v} == {}


def test_decided_by_and_questions(book):
    """Decided By is an engine label or the human one; Ask Client lines ask, Accountant lines do not."""
    rules = load_rules()
    human = rules["human_decided_by"]
    assert {r["decided_by"] for r in book.rows} <= set(rules["decided_by_values"]) | {human}
    assert all(r["question"] for r in book.rows if r["decided_by"] == "Ask Client")
    assert not [r["source_id"] for r in book.rows if r["decided_by"] == human and r["question"]]


def test_lines_are_the_runs_lines(book):
    """Same lines, same order as the run's entries.json; only Accountant lines may change account and label."""
    run = published(book, "run.json")
    assert book.about.get("Engine run") == run["run_id"], (
        f"{book.path.name} is from run {book.about.get('Engine run')}, but public/{book.root}/{book.month}/ now holds "
        f"{run['run_id']}: sign off again on the current run")
    lines = published(book, "entries.json")
    assert len(book.rows) == len(lines)
    human = load_rules()["human_decided_by"]
    for row, ln in zip(book.rows, lines):
        where = f"{ln['entry']} {ln['source_id']}"
        assert (row["entry"], row["source_tab"], row["source_id"], row["date"].date().isoformat(), row["description"],
                cents(row["debit"]), cents(row["credit"])) == (
               ln["entry"], ln["source_tab"], ln["source_id"], ln["date"], ln["description"],
               cents(ln["debit"]), cents(ln["credit"])), where
        if row["decided_by"] != human:
            assert (row["account"], row["account_name"], row["decided_by"], row["reason"], row["question"] or "") == (
                   ln["account"], ln["account_name"], ln["decided_by"], ln["reason"], ln["question"]), where


def is_number(x):
    """True for a numeric cell value. A spreadsheet's SUMIFS adds only these: text such as "4000" is skipped,
    and so is a boolean (Python counts True as a number, a spreadsheet does not)."""
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def evaluate(formula, book, ws):
    """A P&L formula's value in cents, computed the way a spreadsheet does, for the template's three shapes:
    SUMIFS('Tab'!X:X,'Tab'!F:F,4000) (adds the numeric cells of X whose F is that number: SUMIFS skips text),
    SUM(B6:B8) and B9-B14, joined by + and -."""
    body = formula.lstrip("=")
    terms = re.findall(r"[+-]?(?:SUMIFS\([^)]*\)|SUM\([^)]*\)|[A-Z]+\d+)", body)
    assert "".join(terms) == body, f"unreadable formula {formula}"
    total = 0
    for term in terms:
        sign = -1 if term.startswith("-") else 1
        t = term.lstrip("+-")
        if m := re.fullmatch(r"SUMIFS\('(.+)'!([A-Z]):[A-Z],'.+'!([A-Z]):[A-Z],(\d+)\)", t):
            tab, sum_col, crit_col, crit = m.groups()
            sheet = book.wb[tab]
            v = 0
            for s, c in zip(sheet[sum_col], sheet[crit_col]):
                if is_number(c.value) and c.value == int(crit) and is_number(s.value):
                    v += cents(s.value)
        elif m := re.fullmatch(r"SUM\(([A-Z])(\d+):[A-Z](\d+)\)", t):
            col, a, b = m.groups()
            v = sum(cell_cents(book, ws, f"{col}{r}") for r in range(int(a), int(b) + 1))
        else:
            v = cell_cents(book, ws, t)
        total += sign * v
    return total


def cell_cents(book, ws, ref):
    """A P&L cell's value in cents: its formula evaluated, or its number."""
    v = ws[ref].value
    return evaluate(v, book, ws) if isinstance(v, str) and v.startswith("=") else cents(v)


def test_pnl_formulas_give_the_engines_pnl(book):
    """Every formula row of the P&L tab, run over the written lines, equals engine/pnl.py's P&L of the same lines,
    and so does the value cached with the formula (ExcelJS writes a cached 0 as empty: read as 0)."""
    ws, cached = book.wb[book.pnl_tab], book.cached[book.pnl_tab]
    expected = {r["label"]: r["amount"] for r in build_pnl(book.rows, chart())["rows"] if "amount" in r}
    seen = set()
    for r in range(1, ws.max_row + 1):
        formula = ws[f"{PNL_COLUMN}{r}"].value
        if not (isinstance(formula, str) and formula.startswith("=")):
            continue
        label = ws[f"A{r}"].value
        assert (label, to_amount(evaluate(formula, book, ws))) == (label, expected[label])
        assert (label, cached[f"{PNL_COLUMN}{r}"].value or 0) == (label, expected[label])
        seen.add(label)
    assert seen == set(expected)
    assert book.about.get("Net income") == expected["Net Income"]


def test_recalculates_when_opened(book):
    """The workbook asks for a full recalculation on open, so no stale cached value is ever shown."""
    with zipfile.ZipFile(book.path) as z:
        assert 'fullCalcOnLoad="1"' in z.read("xl/workbook.xml").decode("utf-8")


def test_the_name_says_what_it_is(book):
    """"_signed" only with a signature, "_unsigned" only without; "PREVIEW_" exactly when built from the preview,
    so a preview can never pass for the real closed books."""
    name = book.path.name
    signed = book.about.get("Signed by") not in (None, "not signed")
    assert ("_signed" in name) == signed and ("_unsigned" in name) == (not signed)
    assert name.startswith("PREVIEW_") == (book.root != "data")
