"""Load stage: read one month's inputs, validate every row, and build the opening balances.

Reads (data/csv/, written by engine/export_csv.py):
  {Prefix}_Bank, _Card, _Store_Payouts, _Wholesale_Invoices, _Bills, _Messages   this month's inputs
  {Prior}_Wholesale_Invoices, {Prior}_Bills   only rows the prior month deferred into this one
                                              (W-1050: invoiced in April, shipped May 2, so May income)
  Apr_Open_Items                              opening balances, rows dated month.opening_as_of
Writes: nothing. Returns a dict (below); every row and problem is also written to the run trace.

Why validate here: a malformed row must never reach the math. A bad row is quarantined
(kept out of matching and booking, marked 'quarantined' in the coverage ledger, listed for the
accountant) and the run goes on. A broken tab (missing file or column) or a bad opening balance
raises LoadError instead, because then the whole close would be wrong.

Row shape (plain dicts, so they serialize straight into the trace):
  every row   id, kind, source_tab, date (the row's own date), description, raw (the CSV strings),
              carried_in_from (prior month key, only on rows pulled in from the prior month's tabs)
  bank        amount_c: signed cents, negative = money out of checking
  card        amount_c: cents charged (positive)
  payouts     sales_from, sales_to, payout_date, status, gross_c, gc_sold_c, gc_used_c,
              discounts_c, refunds_c, fees_c, net_c   (date = payout date)
  invoices    invoice_date, ship_date, customer, amount_c   (date = invoice date)
  bills       bill_date, vendor, bill_number, received (date or None), period ('2026-03' or None),
              amount_c   (date = bill date)
  messages    id, date, sender, text   (evidence for the model, not transactions)

Result of load_month():
  {"month": "may", "rows": {kind: [row, ...]}, "messages": [...], "quarantined": [...],
   "opening": opening_state(...), "source_ids": [every transaction row's ledger key, quarantined included]}
  quarantined entries: {"id": ledger key, "claimed_id": the repeated id (duplicates only), "kind",
   "source_tab", "problems", "raw"}. A row with no id or a repeated id is keyed by its position
   ('May_Card.csv:row21'), so source_ids never holds the same key twice.

Run: imported by engine/run.py (Phase 5); tested by engine/tests/test_load.py.
"""
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from common import CSV_DIR, cents, month_config, parse_date, read_table


class LoadError(Exception):
    """A problem that makes the whole month unloadable (missing tab or column, bad opening balance)."""


# Transaction tabs in the order they are loaded; messages are loaded separately.
TRANSACTION_KINDS = ("bank", "card", "payouts", "invoices", "bills")

# Column holding each tab's row id.
ID_COLUMN = {"bank": "ID", "card": "ID", "payouts": "ID", "invoices": "Invoice", "bills": "ID", "messages": "ID"}

# Columns every tab must have (from the workbook headers). Missing one is a LoadError.
REQUIRED_COLUMNS = {
    "bank": ["ID", "Date", "Description", "Amount"],
    "card": ["ID", "Date", "Description", "Amount"],
    "payouts": ["ID", "Sales From", "Sales To", "Payout Date", "Status", "Gross Sales", "Gift Cards Sold",
                "Gift Cards Used", "Discounts", "Refunds", "Fees", "Net Payout"],
    "invoices": ["Invoice", "Invoice Date", "Ship Date", "Customer", "Description", "Amount"],
    "bills": ["ID", "Bill Date", "Vendor", "Bill Number", "Description", "Received or Period", "Amount"],
    "messages": ["ID", "Date", "From", "Message"],
    "opening": ["As Of", "Type", "Reference", "Who", "Description", "Amount"],
}

# Store payout statuses the workbook uses. Pending = money not yet in the bank (still in transit).
PAYOUT_STATUSES = ("Paid", "Pending")

# 'Received or Period' holds either an ISO date or a service period such as "March 2026".
MONTH_NAMES = {name: i for i, name in enumerate(
    ["January", "February", "March", "April", "May", "June", "July", "August", "September",
     "October", "November", "December"], start=1)}
PERIOD = re.compile(r"^([A-Z][a-z]+) (\d{4})$")

# Open Items 'Type' -> where it goes in the opening state. List types hold several items keyed
# by Reference; balance types hold one amount.
OPEN_ITEM_LISTS = {"Unpaid bill": "open_bills", "Unpaid invoice": "open_invoices",
                   "Payout in transit": "payouts_in_transit", "Accrued electric": "accrued_electric",
                   "Prepaid": "prepaids"}
OPEN_ITEM_BALANCES = {"Loan balance": "loan_c", "Gift cards outstanding": "gift_cards_c",
                      "Credit card balance": "card_c", "Checking balance": "checking_c"}
# Prepaid descriptions say how many months are left: "Insurance, 11 months left".
MONTHS_LEFT = re.compile(r"(\d+) months? left")
# The company card's last 4 digits, from "Card ending 5512"; match.py checks card payments against it.
CARD_ENDING = re.compile(r"ending (\d{4})")


# ---------- field parsers: each returns (value, problem or None) ----------

def parse_amount(text, field):
    """Money text -> (cents, None), or (None, problem) if it is not a number with at most 2 decimals.
    Sub-cent input is rejected rather than rounded: the workbook never has it, so it means a bad row."""
    try:
        d = Decimal(text.strip())
    except (InvalidOperation, AttributeError):
        return None, f"{field}: {text!r} is not a number"
    if d != d.quantize(Decimal("0.01")):
        return None, f"{field}: {text!r} has more than 2 decimals"
    return cents(d), None


def parse_day(text, field):
    """ISO date text -> (date, None), or (None, problem)."""
    try:
        return parse_date(text), None
    except (ValueError, AttributeError):
        return None, f"{field}: {text!r} is not a date (expected YYYY-MM-DD)"


def parse_received(text):
    """'Received or Period' -> (received date, period, problem).
    A date means goods received that day (R-05 books cost when received). A period such as
    'March 2026' is a service month ('2026-03'); R-10 uses it to find the accrual a bill trues up."""
    t = (text or "").strip()
    try:
        return date.fromisoformat(t), None, None
    except ValueError:
        pass
    m = PERIOD.match(t)
    if m and m.group(1) in MONTH_NAMES:
        return None, f"{m.group(2)}-{MONTH_NAMES[m.group(1)]:02d}", None
    return None, None, f"Received or Period: {text!r} is neither a date nor a period like 'May 2026'"


# ---------- one row per tab kind ----------

def build_row(kind, raw, source_tab):
    """Validate one CSV row and build its normalized dict. Returns (row, problems).
    Problems are collected, not raised, so one bad field does not hide another."""
    probs = []

    def amount(col):
        """Parse a money column, recording any problem."""
        v, p = parse_amount(raw.get(col, ""), col)
        if p:
            probs.append(p)
        return v

    def day(col):
        """Parse a date column, recording any problem."""
        v, p = parse_day(raw.get(col, ""), col)
        if p:
            probs.append(p)
        return v

    row = {"id": raw[ID_COLUMN[kind]].strip(), "kind": kind, "source_tab": source_tab, "raw": dict(raw)}
    if not row["id"]:
        probs.append(f"{ID_COLUMN[kind]} is empty")

    if kind in ("bank", "card"):
        row.update(date=day("Date"), description=raw["Description"].strip(), amount_c=amount("Amount"))
        if row["amount_c"] == 0:
            probs.append("Amount is zero")
    elif kind == "payouts":
        row.update(sales_from=day("Sales From"), sales_to=day("Sales To"), payout_date=day("Payout Date"),
                   status=raw["Status"].strip(), gross_c=amount("Gross Sales"), gc_sold_c=amount("Gift Cards Sold"),
                   gc_used_c=amount("Gift Cards Used"), discounts_c=amount("Discounts"), refunds_c=amount("Refunds"),
                   fees_c=amount("Fees"), net_c=amount("Net Payout"))
        row["date"] = row["payout_date"]
        row["description"] = f"Online store sales {raw['Sales From']} to {raw['Sales To']}"
        if row["status"] not in PAYOUT_STATUSES:
            probs.append(f"Status: {row['status']!r} is not one of {PAYOUT_STATUSES}")
        parts = [row[k] for k in ("gross_c", "gc_used_c", "discounts_c", "refunds_c", "fees_c", "net_c")]
        if None not in parts:
            # R-04 note: net payout = gross - gift cards used - discounts - refunds - fees.
            # Gift cards sold are not subtracted: the customer paid cash for them.
            gross, used, disc, refunds, fees, net = parts
            if gross - used - disc - refunds - fees != net:
                probs.append(f"Net Payout {net / 100:.2f} != gross - gift cards used - discounts - refunds - fees "
                             f"= {(gross - used - disc - refunds - fees) / 100:.2f}")
        if row["sales_from"] and row["sales_to"] and row["sales_from"] > row["sales_to"]:
            probs.append("Sales From is after Sales To")
    elif kind == "invoices":
        row.update(invoice_date=day("Invoice Date"), ship_date=day("Ship Date"), customer=raw["Customer"].strip(),
                   description=raw["Description"].strip(), amount_c=amount("Amount"))
        row["date"] = row["invoice_date"]
        if row["amount_c"] is not None and row["amount_c"] <= 0:
            probs.append("Amount must be positive")
    elif kind == "bills":
        received, period, p = parse_received(raw["Received or Period"])
        if p:
            probs.append(p)
        row.update(bill_date=day("Bill Date"), vendor=raw["Vendor"].strip(), bill_number=raw["Bill Number"].strip(),
                   description=raw["Description"].strip(), received=received, period=period, amount_c=amount("Amount"))
        row["date"] = row["bill_date"]
        if not row["bill_number"]:
            probs.append("Bill Number is empty")
        if row["amount_c"] is not None and row["amount_c"] <= 0:
            probs.append("Amount must be positive")
    elif kind == "messages":
        row.update(date=day("Date"), sender=raw["From"].strip(), text=raw["Message"].strip(), description=raw["Message"].strip())
        if not row["text"]:
            probs.append("Message is empty")
    return row, probs


def document_date(row):
    """The date that decides which month a document belongs to (CLAUDE.md: dates decide the month).
      invoices  ship date (R-03, C-12: income when shipped)
      bills     received date (R-05: cost when received); a period bill (electric, services) is booked
                when it arrives, i.e. its bill date (R-10: the electric bill comes a month late)
      payouts   last day of the sales period (R-04: use the sales dates, not the payout date)
      bank/card the transaction date. Rent and prepaid plans are re-dated in Phase 3 from what they cover.
    """
    if row["kind"] == "invoices":
        return row["ship_date"]
    if row["kind"] == "bills":
        return row["received"] or row["bill_date"]
    if row["kind"] == "payouts":
        return row["sales_to"]
    return row["date"]


# ---------- tabs ----------

def read_tab(file_name, kind, csv_dir):
    """Read one tab and check its columns. Raises LoadError if the file or a required column is missing."""
    path = Path(csv_dir) / file_name
    if not path.exists():
        raise LoadError(f"missing tab export {path.name}: run engine/export_csv.py")
    rows = read_table(file_name, csv_dir=csv_dir)
    header = set(rows[0]) if rows else set()
    missing = [c for c in REQUIRED_COLUMNS[kind] if c not in header]
    if rows and missing:
        raise LoadError(f"{file_name}: missing columns {missing}")
    return rows


def load_tab(month, kind, tracer, csv_dir, seen, quarantined, tab_month=None, keep=None):
    """Load and validate one tab. Returns the good rows; bad ones go to `quarantined`.
    seen: ledger keys already used this month, to catch duplicate ids (a second row with an id is
    quarantined, since every later stage keys on the id). tab_month/keep: read the prior month's tab and
    keep only rows for which keep(row) is true (the carry-in of deferred documents).

    Ledger key: a row's id, except for a row that has no id or repeats one. Those are keyed by their
    position ('May_Card.csv:row21'). Why not reuse the repeated id: coverage is keyed by id, so the
    duplicate's 'quarantined' state would be overwritten when the original row is booked, and the extra
    row would vanish from the ledger while coverage still looked complete."""
    src = tab_month or month
    good = []
    for i, raw in enumerate(read_tab(src.tab_file(kind), kind, csv_dir)):
        row, probs = build_row(kind, raw, src.source_tab(kind))
        if keep is not None and (probs or not keep(row)):
            continue  # prior-month rows: only clean rows that belong to this month are pulled in
        if tab_month is not None:
            row["carried_in_from"] = tab_month.key
        position = f"{src.tab_file(kind)}:row{i + 1}"  # n-th data row of the tab: unique within the month
        rid = row["id"] or position
        claimed = {}
        if rid in seen:
            probs.append(f"duplicate id {rid}: another row of this month already uses it")
            claimed, rid = {"claimed_id": rid}, position
        if probs:
            q = {"id": rid, **claimed, "kind": kind, "source_tab": row["source_tab"], "problems": probs,
                 "raw": dict(raw)}
            quarantined.append(q)
            if kind != "messages":
                tracer.trail(rid, "input", tab=row["source_tab"], raw=dict(raw), problems=probs, **claimed)
                tracer.cover(rid, "quarantined", problems=probs, **claimed)
            tracer.warn(f"{rid} quarantined: {'; '.join(probs)}", source_id=rid)
            seen.add(rid)
            continue
        seen.add(rid)
        good.append(row)
        if kind != "messages":
            note = {"carried_in_from": tab_month.key} if tab_month else {}
            tracer.trail(rid, "input", tab=row["source_tab"], raw=dict(raw), **note)
    return good


# ---------- opening balances ----------

def opening_state(month, csv_dir=None):
    """Balances the month starts from, read from Open Items rows dated month.opening_as_of.
    Returns {"as_of", "open_bills", "open_invoices", "payouts_in_transit", "accrued_electric", "prepaids",
    "loan_c", "gift_cards_c", "card_c", "checking_c", "card_ending"}. List items are keyed by Reference:
    {"ref", "who", "description", "amount_c"} (prepaids add "months_left").
    Raises LoadError on an unknown type, a bad amount, or a repeated balance: a wrong opening balance
    would make every roll-forward wrong, so it stops the run instead of being quarantined."""
    csv_dir = csv_dir or CSV_DIR
    rows = [r for r in read_tab(month.opening_tab, "opening", csv_dir) if r["As Of"] == month.opening_as_of]
    if not rows:
        raise LoadError(f"{month.opening_tab} has no rows dated {month.opening_as_of}")
    state = {"as_of": month.opening_as_of, "card_ending": None,
             **{k: {} for k in OPEN_ITEM_LISTS.values()}, **{k: None for k in OPEN_ITEM_BALANCES.values()}}
    for r in rows:
        amt, p = parse_amount(r["Amount"], f"Open Items {r['Reference']} Amount")
        if p:
            raise LoadError(p)
        typ = r["Type"]
        if typ in OPEN_ITEM_LISTS:
            item = {"ref": r["Reference"], "who": r["Who"], "description": r["Description"], "amount_c": amt}
            if typ == "Prepaid":
                m = MONTHS_LEFT.search(r["Description"])
                if not m:
                    raise LoadError(f"prepaid {r['Reference']}: no 'N months left' in {r['Description']!r}")
                item["months_left"] = int(m.group(1))
            state[OPEN_ITEM_LISTS[typ]][r["Reference"]] = item
        elif typ in OPEN_ITEM_BALANCES:
            key = OPEN_ITEM_BALANCES[typ]
            if state[key] is not None:
                raise LoadError(f"two '{typ}' rows dated {month.opening_as_of}")
            state[key] = amt
            if typ == "Credit card balance":
                m = CARD_ENDING.search(r["Description"])
                state["card_ending"] = m.group(1) if m else None
        else:
            raise LoadError(f"unknown Open Items type {typ!r} on {r['Reference']}")
    missing = [k for k in OPEN_ITEM_BALANCES.values() if state[k] is None]
    if missing:
        raise LoadError(f"Open Items {month.opening_as_of} lacks balances: {missing}")
    return state


# ---------- the stage ----------

def load_month(month_key, tracer, csv_dir=None):
    """Load everything one month's close needs (see module header for the result shape).
    tracer: an engine/tracer.py Tracer; every row gets an 'input' trail step, bad rows are quarantined."""
    month = month_config(month_key)
    csv_dir = Path(csv_dir or CSV_DIR)
    seen, quarantined, rows = set(), [], {}

    for kind in TRANSACTION_KINDS:
        rows[kind] = load_tab(month, kind, tracer, csv_dir, seen, quarantined)

    # Carry-in: documents in the prior month's tabs whose deciding date falls in this month.
    # The prior month deferred them; this month books them (W-1050 ships 2026-05-02: May income, C-12).
    if month.prior:
        prior = month_config(month.prior)
        for kind in ("invoices", "bills"):
            rows[kind] += load_tab(month, kind, tracer, csv_dir, seen, quarantined, tab_month=prior,
                                   keep=lambda r: month.contains(document_date(r)))

    messages = load_tab(month, "messages", tracer, csv_dir, seen, quarantined)
    opening = opening_state(month, csv_dir)

    files = [csv_dir / month.tab_file(k) for k in TRANSACTION_KINDS + ("messages",)] + [csv_dir / month.opening_tab]
    if month.prior:
        prior = month_config(month.prior)
        files += [csv_dir / prior.tab_file(k) for k in ("invoices", "bills")]
    tracer.hash_inputs(files)

    source_ids = [r["id"] for k in TRANSACTION_KINDS for r in rows[k]] + \
                 [q["id"] for q in quarantined if q["kind"] != "messages"]
    return {"month": month.key, "rows": rows, "messages": messages, "quarantined": quarantined,
            "opening": opening, "source_ids": source_ids}
