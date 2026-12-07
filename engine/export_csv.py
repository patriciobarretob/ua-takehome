"""Export every workbook tab to data/csv/<tab>.csv.

Why: the engine and eval.py read plain CSVs (stdlib only) instead of opening the
.xlsx, so they stay fast, diffable in git, and free of an openpyxl dependency.
This script is the only place openpyxl is used.

What it writes:
  - Cached cell VALUES (data_only=True), so formula cells such as the P&L and the
    store payout "Net Payout" column export as numbers, not "=SUMIFS(...)" text.
  - Dates as ISO strings (2026-04-01); whole-number floats without a trailing ".0".
  - Trailing blank rows/columns trimmed (the sheets are padded to 1000 x 26).

Cached values only exist if the workbook was last saved by a spreadsheet app (Excel, Numbers,
LibreOffice, Google Sheets). A file saved by openpyxl keeps the formulas but drops their results,
so those cells would export blank. The script warns about every tab where that happens.

The workbook (data/workbook.xlsx) is read-only input and is never modified.

Run: .venv/bin/python engine/export_csv.py
"""
import csv
import datetime as dt
import re
from pathlib import Path

import openpyxl

# Paths are resolved from this file, so the script works from any working directory.
ROOT = Path(__file__).resolve().parent.parent
WORKBOOK = ROOT / "data" / "workbook.xlsx"
OUT = ROOT / "data" / "csv"


def slug(title: str) -> str:
    """Tab title -> safe filename: 'Apr P&L' -> 'Apr_P_L', 'April >>>' -> 'April'."""
    return re.sub(r"[^A-Za-z0-9]+", "_", title).strip("_")


def fmt(v):
    """Convert one cell value to its CSV text form."""
    if v is None:
        return ""
    if isinstance(v, dt.datetime):
        # Midnight datetimes are really plain dates; keep the time only if it carries information.
        return v.date().isoformat() if v.time() == dt.time(0) else v.isoformat()
    if isinstance(v, dt.date):
        return v.isoformat()
    if isinstance(v, float) and v.is_integer():
        return str(int(v))  # 3200.0 -> "3200"; non-integers (1012.36) keep their decimals
    return str(v)


def uncached_formulas(ws_formulas, ws_values):
    """Count formula cells in one tab that have no cached value (they would export blank).
    Takes the same tab loaded twice: once with formulas, once with cached values."""
    n = 0
    for row_f, row_v in zip(ws_formulas.iter_rows(values_only=True), ws_values.iter_rows(values_only=True)):
        for f, v in zip(row_f, row_v):
            if isinstance(f, str) and f.startswith("=") and v is None:
                n += 1
    return n


def main():
    """Write one CSV per tab and warn about formula cells that exported blank."""
    OUT.mkdir(parents=True, exist_ok=True)
    wb = openpyxl.load_workbook(WORKBOOK, data_only=True)  # cached values: what gets exported
    wb_formulas = openpyxl.load_workbook(WORKBOOK)          # formulas: only to detect blanks
    blank_tabs = []
    for ws in wb:
        missing = uncached_formulas(wb_formulas[ws.title], ws)
        if missing:
            blank_tabs.append((ws.title, missing))
        rows = [[fmt(c) for c in r] for r in ws.iter_rows(values_only=True)]

        # Drop the empty padding rows at the bottom of the sheet.
        while rows and not any(rows[-1]):
            rows.pop()

        # Width = the right-most non-empty column on any row; cut every row to it.
        width = max((max((i for i, c in enumerate(r) if c), default=-1) + 1 for r in rows), default=0)
        rows = [r[:width] for r in rows]

        path = OUT / f"{slug(ws.title)}.csv"
        with path.open("w", newline="", encoding="utf-8") as f:
            csv.writer(f).writerows(rows)
        print(f"{ws.title!r:32} -> {path.name:34} {len(rows):4} rows x {width} cols")

    # Blank formula results would make the P&L CSVs look like zeros, so say so loudly.
    for title, n in blank_tabs:
        print(f"WARNING: {title!r} has {n} formula cells with no saved result; they exported blank")
    if blank_tabs:
        print("Open data/workbook.xlsx in a spreadsheet app, save it, and run this script again.")


if __name__ == "__main__":
    main()
