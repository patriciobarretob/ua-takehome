"""Shared helpers for every engine stage and for eval.py.

What lives here: repo paths, money in integer cents, reading the workbook's CSV exports,
the Chart of Accounts, JSON in and out (atomic writes), and the month configuration
(which tabs belong to April and May, and where each month's opening balances come from).

Reads:  data/csv/*.csv (written by engine/export_csv.py), engine/rules.json.
Writes: nothing by itself; write_json() is the one writer other modules use.
Run:    not a script. Imported as `from common import ...` (scripts in engine/ put engine/ on
        sys.path when run as `python engine/<script>.py`; engine/tests/conftest.py does the same for pytest).
"""
import csv
import json
import os
import tempfile
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

# Paths are resolved from this file, so every script works from any working directory.
ROOT = Path(__file__).resolve().parent.parent
CSV_DIR = ROOT / "data" / "csv"
RULES_PATH = ROOT / "engine" / "rules.json"
RUNS_DIR = ROOT / "engine" / "runs"            # one folder per run (engine/tracer.py)
PUBLISH_DIR = ROOT / "portal" / "public" / "data"  # what the portal reads, one folder per month

# Every workbook tab has a 3-line title block (title, subtitle, blank), so the header is row 3 (0-based).
HEADER_ROW = 3
# Source Tab the workbook uses for entries with no source row (CLAUDE.md, May Entries subtitle).
MONTH_END = "Month end"

# Input tabs of a month, as (CSV file suffix, Source Tab suffix). The Source Tab value written into
# entries is "<prefix> <name>", the way Apr Entries spells it ("Apr Bank", "Apr Store Payouts").
INPUT_TABS = {
    "bank": ("Bank", "Bank"),
    "card": ("Card", "Card"),
    "payouts": ("Store_Payouts", "Store Payouts"),
    "invoices": ("Wholesale_Invoices", "Wholesale Invoices"),
    "bills": ("Bills", "Bills"),
    "messages": ("Messages", "Messages"),
}


# ---------- money ----------

def cents(x):
    """Money -> integer cents.

    Why integers: float sums drift (0.1 + 0.2 != 0.3), and the books must balance to the cent.
    Decimal(str(x)) reads the number as written, so 175.65 is exactly 17565 cents.
    Sub-cent values round half up (the accounting convention, not Python's banker's rounding);
    the contract check in engine/checks.py separately rejects outputs with more than 2 decimals.
    Blank cells (None or "") count as zero.
    """
    if x in (None, ""):
        return 0
    return int((Decimal(str(x)) * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def money(c):
    """Integer cents -> '1,234.56' for display (reports, explain output)."""
    return f"{c / 100:,.2f}"


def to_amount(c):
    """Integer cents -> a JSON number with at most 2 decimals (17565 -> 175.65, 300 -> 3.0).
    Engine outputs carry amounts as numbers so the workbook's SUMIFS can add them."""
    return round(c / 100, 2)


# ---------- reading the workbook exports ----------

def read_table(name, header_row=HEADER_ROW, csv_dir=None):
    """Read one tab export (e.g. 'Apr_Bank.csv') as a list of dicts keyed by the header row.
    Blank rows are skipped. csv_dir lets tests point at fixture CSVs instead of data/csv/."""
    path = Path(csv_dir or CSV_DIR) / name
    with path.open(newline="", encoding="utf-8") as f:
        rows = list(csv.reader(f))
    header = rows[header_row]
    return [dict(zip(header, r)) for r in rows[header_row + 1:] if any(r)]


def account_names():
    """Account number -> name, from the Chart of Accounts tab (used for Account Name and readable reports)."""
    return {int(r["Account"]): r["Name"] for r in read_table("Chart_of_Accounts.csv")}


def parse_date(s):
    """ISO 'YYYY-MM-DD' text (how export_csv.py writes dates) -> datetime.date. Raises ValueError if malformed."""
    return date.fromisoformat(s.strip())


# ---------- JSON ----------

def load_json(path):
    """Read a JSON file (rules.json, engine output, a cached reading)."""
    return json.loads(Path(path).read_text(encoding="utf-8"))


def load_rules():
    """engine/rules.json: firm rules, corrections, accounts and the allowed Decided By labels."""
    return load_json(RULES_PATH)


def write_json(path, obj):
    """Write JSON atomically: to a temp file in the same folder, then os.replace().

    Why: a crash mid-write must never leave a half-written run.json or a truncated file the
    portal would try to read. os.replace is atomic on the same filesystem, so a reader sees
    either the old file or the new one. Dates and Decimals are written as strings (default=str).
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, indent=2, default=str)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)  # leave no temp file behind on failure
        raise


# ---------- months ----------

@dataclass(frozen=True)
class Month:
    """Everything the engine needs to know about one month to close it.

    key:            'apr' or 'may' (CLI flag, publish folder name).
    prefix:         tab prefix in the workbook ('Apr', 'May').
    start, end:     first and last day. Dates decide the month (CLAUDE.md): a line belongs here
                    only if its deciding date (ship date, sales period, service period, received
                    date) falls in [start, end]; otherwise it is deferred.
    opening_tab /   where the opening balances come from: the Open Items rows dated opening_as_of.
    opening_as_of   There is no May Open Items tab, so May opens from April's 4/30 rows.
    closing_as_of:  Open Items date the month's roll-forward must tie to (April only; None for May,
                    whose closing balances nobody has published yet).
    answer_key:     the approved entries tab (April only), graded by eval.py.
    prior:          the month whose approved entries are the model's precedent (closed months only).
    entry_prefix:   letter of the Entry column ids, '<prefix>-001'. April's answer key uses 'A'; May
                    uses 'E' (entry), since 'M-' already names May's client messages (M-501 ...).
    """
    key: str
    prefix: str
    start: date
    end: date
    opening_tab: str
    opening_as_of: str
    closing_as_of: str | None
    answer_key: str | None
    prior: str | None
    entry_prefix: str

    def tab_file(self, kind):
        """CSV file of one input tab: tab_file('bank') -> 'May_Bank.csv'."""
        return f"{self.prefix}_{INPUT_TABS[kind][0]}.csv"

    def source_tab(self, kind):
        """Source Tab value written into entries: source_tab('payouts') -> 'May Store Payouts'."""
        return f"{self.prefix} {INPUT_TABS[kind][1]}"

    def contains(self, d):
        """True if date d (datetime.date) falls inside this month."""
        return self.start <= d <= self.end


MONTHS = {
    "apr": Month(key="apr", prefix="Apr", start=date(2026, 4, 1), end=date(2026, 4, 30),
                 opening_tab="Apr_Open_Items.csv", opening_as_of="2026-03-31",
                 closing_as_of="2026-04-30", answer_key="Apr_Entries.csv", prior=None, entry_prefix="A"),
    "may": Month(key="may", prefix="May", start=date(2026, 5, 1), end=date(2026, 5, 31),
                 opening_tab="Apr_Open_Items.csv", opening_as_of="2026-04-30",
                 closing_as_of=None, answer_key=None, prior="apr", entry_prefix="E"),
}


def month_config(key):
    """The Month for 'apr' or 'may'. Raises ValueError naming the valid keys for anything else."""
    try:
        return MONTHS[key]
    except KeyError:
        raise ValueError(f"unknown month {key!r}; expected one of {sorted(MONTHS)}") from None
