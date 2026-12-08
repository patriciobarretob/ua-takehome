"""Compute stage: turn every decision into a balanced journal entry, in integer cents.

CLAUDE.md: code does the math (splits, loan interest, proration, debits equal credits). Each handler
below applies one rules.json action and writes its arithmetic to the row's trail, so the portal can show
"9% / 12 on 23,420.00 = 175.65". Amounts are integer cents end to end; only flatten() turns them into
2-decimal numbers for the output.

Decided By (decisions made with the accountant, see the Phase 3 review):
  Rule / Correction  the governing item picks the account; the amount is the row's own
  Computation        code computed the amount from a formula (loan split C-02, payout split C-07,
                     electric true-up R-10, partial shipment R-03, month-end releases and estimates)
  Tag                no rule or correction covers the tag; the firm's standing default for it (T-<tag>,
                     rules.json tag_defaults) picks the account. The model never picks an account.
  Ask Client         R-14: unknown or read below high confidence (ambiguity a person resolves); the
                     line goes to 1900 with a written question. No usable reading (refused, unusable
                     after the re-ask, never reached) or a tag no rule covers is a failure instead: a
                     ComputeError, so the row is not booked and integrity.check_booked blocks the publish
  Settlements cite R-01 (a payment clears what accrual basis booked earlier) or R-04 (a payout deposit).
Reasons always open with the deciding id (checks.check_reasons), then the rule's own words and any code
detail, e.g. "C-09: Any carrier, inbound coffee only: Coffee Beans". A row that was read ends its Reason with
one fixed suffix naming the tag and who read it (read_suffix): "; read as coffee_purchase by model",
"; read as owner_money by model, M-402" (the client messages the reading rests on), or "; read as
outbound_freight by alias V-shiplane" (a vendor alias in code). Quotes and the model's own explanation stay
in decisions.json and close.json; the Reason carries only the tag and the reader. Every line also carries
read_by ("model", "alias", or None when nothing was read) and tag, so the portal can show the AI step apart
without joining decisions.json.

Every decided row ends booked, or with nothing to book (NothingToBook: an invoice none of whose units
shipped is covered 'unshipped' and reviewed), or as an isolated 'error' (ComputeError, an empty entry
included). Deferred rows are covered from their resolve decision.

Lines on subledger accounts (Accounts Payable, Accounts Receivable, Store Payouts in Transit, Prepaid
Expenses, Accrued Expenses) carry a "ref" (bill number, invoice id, payout id, prepaid or accrual ref):
month_end.closing_state rolls the open items forward from them.

Result of compute_month():
  {"entries": [{"source_tab","source_id","date","description","kind","lines": [line]}],
   "review": [{"source_id","kind","message", ...}],   # what the accountant must look at; kinds include
             # ask_client, message_conflict, partial, deferred, date, reading, read_match, settlement, match (match.py's
             # flags), quarantined (bad input rows, load.py) and error
   "prepaids": [schedule item], "electric_bills": [{"ref","amount_c","bill_date","source_id"}]}
  internal line: {"account","dr_c","cr_c","decided_by","reason","question","ref","read_by","tag"}
                 (read_by and tag are set by stamp(); a split part sets its own tag)
Run: imported by engine/run.py and engine/stage_eval.py; tested by engine/tests/test_compute.py.
"""
import re
from decimal import ROUND_HALF_UP, Decimal

from common import cents, money, to_amount
from match import OUTFLOW_TARGETS, norm_bill_number
from resolve import all_items, service_period, tag_default

# The month a rent payment covers: 'HARBORVIEW PROPERTIES JUN RENT' (R-15: cost of the month it covers).
MONTH_ABBR = {m: i for i, m in enumerate(
    ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], start=1)}
RENT_MONTH = re.compile(r"\b(" + "|".join(MONTH_ABBR) + r")\s+RENT\b")
# Units and unit price in an invoice description: '60 bags at $30' (R-03: recognise shipped quantity only).
QTY_AT_PRICE = re.compile(r"\b(\d+)\s+[A-Za-z]+\s+at\s+\$(\d+(?:\.\d{1,2})?)\b")

# Settlement target (match.py) -> the rules.json account name the bank line clears.
SETTLEMENT_ACCOUNT = {"open_bill": "accounts_payable", "bill": "accounts_payable",
                      "open_invoice": "accounts_receivable", "invoice": "accounts_receivable",
                      "payout_in_transit": "store_payouts_in_transit", "payout": "store_payouts_in_transit"}
# Order entries are written in: the workbook's Apr Entries order (bank, card, payouts, invoices, bills).
KIND_ORDER = ("bank", "card", "payouts", "invoices", "bills")


def round_cents(x):
    """A Decimal amount of cents -> int, rounding half up (the accounting convention, not banker's rounding)."""
    return int(Decimal(x).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def month_key_of(d):
    """date -> 'YYYY-MM'."""
    return f"{d.year}-{d.month:02d}"


def add_months(year, month, n):
    """(year, month) shifted by n months."""
    k = year * 12 + month - 1 + n
    return k // 12, k % 12 + 1


def read_suffix(reading, tag=None):
    """The fixed Reason suffix for a row that was read: 'read as <tag> by <source>'. source is 'alias V-xxx'
    for a vendor alias (code) or 'model'; a model reading that rests on client messages names them
    ('by model, M-402'). tag: the line's own tag when it differs from the reading's (a split part)."""
    tag = tag or reading["tag"]
    if reading.get("alias"):
        return f"read as {tag} by alias {reading['alias']}"
    messages = list(dict.fromkeys(e["source"] for e in reading.get("evidence", []) if e.get("source") not in (None, "row")))
    return f"read as {tag} by model" + "".join(f", {m}" for m in messages)


def stamp(entry, reading):
    """Mark every line of an entry with what read its row: read_by and tag fields, and the read_suffix on the
    Reason. reading: the row's reading (None when nothing was read: read_by and tag stay None, the Reason is
    untouched). Called once per entry, after its handler built it (Computer.run, month_end)."""
    for ln in entry.lines:
        tag = ln.get("tag") or (reading or {}).get("tag")
        ln["read_by"] = ("alias" if reading.get("alias") else "model") if reading else None
        ln["tag"] = tag if reading else None
        if reading:
            ln["reason"] = f"{ln['reason']}; {read_suffix(reading, tag)}"
    return entry


class Entry:
    """One journal entry being built. Every line carries who decided it and why; a line may override the
    entry's provenance (the parts of a split bill each cite their own correction)."""

    def __init__(self, row, date_, description, decided_by, reason, question=""):
        """row: the source row (None for month-end entries, which set source_tab/source_id themselves)."""
        self.source_tab = row["source_tab"] if row else None
        self.source_id = row["id"] if row else None
        self.kind = row["kind"] if row else "month_end"
        self.date = date_
        self.description = description
        self.who = {"decided_by": decided_by, "reason": reason, "question": question}
        self.lines = []

    def dr(self, account, c, ref=None, **who):
        """Add a debit line of c cents (skipped when c is 0: the workbook never shows zero lines)."""
        if c:
            self.lines.append({"account": account, "dr_c": c, "cr_c": 0, "ref": ref, **self.who, **who})
        return self

    def cr(self, account, c, ref=None, **who):
        """Add a credit line of c cents (skipped when c is 0)."""
        if c:
            self.lines.append({"account": account, "dr_c": 0, "cr_c": c, "ref": ref, **self.who, **who})
        return self

    def signed(self, account, c, ref=None, **who):
        """Debit a positive c, credit a negative one (a true-up can go either way)."""
        return self.dr(account, c, ref, **who) if c > 0 else self.cr(account, -c, ref, **who)

    def imbalance(self):
        """Debits minus credits, in cents: anything but 0 is a bug in a handler."""
        return sum(ln["dr_c"] - ln["cr_c"] for ln in self.lines)

    def as_dict(self):
        """The entry as plain data (cents still integers)."""
        return {"source_tab": self.source_tab, "source_id": self.source_id, "date": self.date,
                "description": self.description, "kind": self.kind, "lines": self.lines}


class ComputeError(Exception):
    """A row the handlers cannot book safely; it becomes an 'error' review item, never a guess."""


class NothingToBook(Exception):
    """A valid row with nothing to book this month. Not an engine error: run() covers it with `state`
    (one of checks.COVERAGE_STATES), puts it in front of the accountant as a `kind` review item with
    the message, and traces the decision. data: extra fields for both (not_booked, ...)."""

    def __init__(self, state, kind, message, **data):
        """state: coverage state; kind: review kind; message: what the accountant reads."""
        super().__init__(message)
        self.state, self.kind, self.data = state, kind, data


class Computer:
    """Holds one month's inputs and decisions; one method per rules.json handler."""

    def __init__(self, month, loaded, matched, readings, decisions, rules, tracer):
        """Inputs are the earlier stages' results (load, match, read, resolve) and rules.json."""
        self.month, self.loaded, self.matched = month, loaded, matched
        self.readings, self.decisions, self.rules, self.t = readings, decisions, rules, tracer
        self.acc = rules["accounts"]
        self.items = {i["id"]: i for i in all_items(rules)}
        self.defaults = {t["id"]: t for t in rules["tag_defaults"]}
        self.out = {"entries": [], "review": [], "prepaids": [], "electric_bills": []}

    # ----- small helpers -----

    def review(self, sid, kind, message, **data):
        """Put something in front of the accountant (portal section 'What needs the accountant')."""
        self.out["review"].append({"source_id": sid, "kind": kind, "message": message, **data})
        if sid:
            # 'review', not 'kind': Tracer.event() already uses kind for the event type.
            self.t.trail(sid, "flag", review=kind, message=message)

    def item_reason(self, item_id, detail=None):
        """'R-05: Coffee and packaging: Cost when received' (+ '; detail'): the item's own words first."""
        it = self.items[item_id]
        return f"{item_id}: {it['trigger']}: {it['treatment']}" + (f"; {detail}" if detail else "")

    def provenance(self, item_id, detail=None):
        """(decided_by, reason) for an item that picked the account: Rule or Correction by its kind."""
        label = "Correction" if self.items[item_id]["kind"] == "correction" else "Rule"
        return label, self.item_reason(item_id, detail)

    @staticmethod
    def entry_date(row):
        """The date written on the entry: sales period end for payouts (R-04), ship date for invoices (R-03),
        bill date for bills, transaction date for bank and card lines (as in Apr Entries)."""
        return {"payouts": "sales_to", "invoices": "ship_date", "bills": "bill_date"}.get(row["kind"], "date")

    @staticmethod
    def description(row):
        """Entry description the way Apr Entries writes it."""
        if row["kind"] == "payouts":
            return "Online store sales"
        if row["kind"] == "invoices":
            return f"{row['customer']} {row['id']}"
        if row["kind"] == "bills":
            return f"{row['vendor']}: {row['description']}"
        return row["description"]

    def new_entry(self, row, decided_by, reason, question=""):
        """A fresh Entry for a row, dated and described the workbook's way."""
        return Entry(row, row[self.entry_date(row)].isoformat(), self.description(row), decided_by, reason, question)

    def simple(self, row, account, decided_by, reason, question="", ref=None):
        """The two-line entry most rows get: the row's own side (Checking, Credit Card, Accounts Payable)
        against one account. Money out of checking credits 1000; a card charge credits 2100; a bill
        credits 2000 under its bill number. Line order follows Apr Entries (Checking first on bank lines)."""
        e = self.new_entry(row, decided_by, reason, question)
        amt = row["amount_c"]
        if row["kind"] == "bank":
            if amt < 0:
                e.cr(self.acc["checking"], -amt).dr(account, -amt, ref)
            else:
                e.dr(self.acc["checking"], amt).cr(account, amt, ref)
        elif row["kind"] == "card":
            if amt > 0:
                e.dr(account, amt, ref).cr(self.acc["credit_card"], amt)
            else:  # a refund on the card
                e.dr(self.acc["credit_card"], -amt).cr(account, -amt, ref)
        elif row["kind"] == "bills":
            e.dr(account, amt, ref).cr(self.acc["accounts_payable"], amt, norm_bill_number(row["bill_number"]))
        else:
            raise ComputeError(f"no simple entry for a {row['kind']} row")
        return e

    def ask_client(self, row, question, why, cite="R-14", detail=None):
        """R-14: we do not know what it is. Ask Client (1900, balance sheet) with a written question.
        why: shown to the accountant in the review item. detail: what the Reason says after the rule's words
        (default: why). Callers whose why holds the model's own explanation pass a code-made detail instead:
        the Reason carries only the tag and who read it (stamp)."""
        reason = self.item_reason(cite, why if detail is None else detail)
        e = self.simple(row, self.acc["ask_client"], "Ask Client", reason, question)
        self.review(row["id"], "ask_client", question, why=why)
        return e

    # ----- paths that are not a rules.json handler -----

    def settlement(self, row, d):
        """A bank line that pays bills, collects invoices or deposits payouts (match.py found which).
        Each document's subledger item is cleared by match's allocation (Matcher.allocate): its full
        amount when the bank amount equals the documents' combined amount, otherwise the split match
        flagged. R-01 (accrual basis: booked when it happened) for bills and invoices, R-04 for payout
        deposits (sales were booked by sales period)."""
        settles = d["settles"]
        if any(s["allocated_c"] is None for s in settles):
            total = d.get("settlement") or {}
            raise ComputeError(f"names {[s['ref'] for s in settles]}, which net to "
                               f"{money(total.get('documents_c', 0))}, but the bank shows {money(row['amount_c'])}: "
                               "no safe split between them")
        first = settles[0]
        cite = "R-04" if first["target"].startswith("payout") else "R-01"
        what = {"open_bill": "pays open bill {ref} carried in from {asof}", "bill": "pays bill {ref} of this month",
                "open_invoice": "collects open invoice {ref} carried in from {asof}", "invoice": "collects invoice {ref}",
                "payout_in_transit": "deposit of payout {ref}, in transit at {asof}", "payout": "deposit of payout {ref}"}
        detail = "; ".join(what[s["target"]].format(ref=s["ref"], asof=self.loaded["opening"]["as_of"]) for s in settles)
        if d.get("matched_by") == "reading":
            # The line names no document: the model picked it from candidates code filtered by amount.
            detail += "; matched by the model's reading (the bank line names no document)"
            self.review(row["id"], "read_match", f"matched by the model to {' + '.join(s['ref'] for s in settles)}: confirm")
        e = self.new_entry(row, "Rule", self.item_reason(cite, detail))
        cash = self.acc["checking"]
        if row["amount_c"] < 0:
            e.cr(cash, -row["amount_c"])
        else:
            e.dr(cash, row["amount_c"])
        for s in settles:
            account = self.acc[SETTLEMENT_ACCOUNT[s["target"]]]
            ref = norm_bill_number(s["ref"]) if account == self.acc["accounts_payable"] else s["ref"]
            a = s["allocated_c"]
            # Paying a bill reduces Accounts Payable (debit); collecting an invoice or payout reduces the
            # receivable (credit). A negative allocation (money that went the wrong way) flips the side.
            # The side follows each document, not the bank line, so a bill and an invoice netted in one
            # transfer still balance: the allocations' signed sum is the bank amount (Matcher.allocate).
            debit = (s["target"] in OUTFLOW_TARGETS) == (a > 0)
            (e.dr if debit else e.cr)(account, abs(a), ref)
            if not s["matches"]:
                self.review(row["id"], "settlement", f"{s['ref']}: {money(a)} of this payment applied, document "
                            f"is {money(s['expected_c'])}; booked what the bank shows")
        return e

    def default_reason(self, tid):
        """'T-outbound_freight: outbound_freight -> 5200 Shipping and Fulfillment' (who read the tag is added by
        stamp())."""
        t = self.defaults[tid]
        return f"{tid}: {t['tag']} -> {t['account']} {t['account_name']}"

    def by_default(self, row, d):
        """No rule or correction covers the tag: the tag default picks the account (Decided By Tag)."""
        tid = d["winner"]
        return self.simple(row, self.defaults[tid]["account"], "Tag", self.default_reason(tid))

    # ----- rules.json handlers -----

    def h_account(self, row, d, item_id):
        """Handler 'account': the item names the account (C-03, C-04, C-05, C-06, C-08, C-11, C-13, R-06, R-07,
        R-12, R-13). C-09 with a split reading is handled by split()."""
        return self.simple(row, self.items[item_id]["action"]["account"], *self.provenance(item_id))

    def h_cost_when_received(self, row, d, item_id):
        """R-05: coffee and packaging are cost when received; the tag says which of the two accounts."""
        a = self.items[item_id]["action"]
        account = a["coffee"] if "coffee_purchase" in d["tags"] else a["packaging"]
        return self.simple(row, account, *self.provenance(item_id))

    def h_transfer(self, row, d, item_id):
        """R-11: a card payment is a transfer (Dr Credit Card, Cr Checking); owner money and personal
        spending go to Owner Draws and Contributions (3000) on either side."""
        a = self.items[item_id]["action"]
        if "card_payment" in d["tags"]:
            amt = -row["amount_c"]
            e = self.new_entry(row, *self.provenance(item_id, f"pays the card ending {self.loaded['opening']['card_ending']}"))
            return e.cr(self.acc["checking"], amt).dr(a["card_payment"]["debit"], amt)
        return self.simple(row, a["owner_money_and_personal"], *self.provenance(item_id))

    def h_loan_split(self, row, d, item_id):
        """C-02: interest = balance before the payment x annual rate / 12, rounded half up to the cent;
        the rest of the payment reduces the Equipment Loan. 24,000 -> 180 / 580; 23,420 -> 175.65 / 584.35."""
        a = self.items[item_id]["action"]
        paid = -row["amount_c"]
        before = self.matched["rows"][row["id"]]["loan_balance_before_c"]
        interest = round_cents(Decimal(before) * Decimal(str(a["annual_rate"])) / Decimal(a["periods_per_year"]))
        principal = paid - interest
        if principal < 0:
            raise ComputeError(f"payment {money(paid)} is less than the interest {money(interest)}")
        formula = (f"{Decimal(str(a['annual_rate'])) * 100:g}% / {a['periods_per_year']} on balance {money(before)} "
                   f"= interest {money(interest)}; principal {money(paid)} - {money(interest)} = {money(principal)}")
        self.t.trail(row["id"], "math", formula=formula, balance_before=before / 100, interest=interest / 100,
                     principal=principal / 100)
        e = self.new_entry(row, "Computation", f"{item_id}: {formula}")
        return e.cr(a["cash"], paid).dr(a["interest"], interest).dr(a["principal"], principal)

    def h_payout(self, row, d, item_id):
        """R-04 + C-07: a payout's sales are booked by sales period, net to Store Payouts in Transit.
        Online Sales = gross - gift cards sold (C-07: not income until used); Gift Cards Outstanding moves
        by sold - used (S-0413: used 60 > sold 50 -> Dr 10); discounts + refunds to 4900; fees to 6300."""
        r4 = self.items["R-04"]["action"]
        gc_live = "C-07" in d["live"]
        sold, used = row["gc_sold_c"], row["gc_used_c"]
        sales = row["gross_c"] - (sold if gc_live else 0)
        gc_change = (sold - used) if gc_live else -used  # credit-positive change in the liability
        formula = (f"sales {row['sales_from']} to {row['sales_to']}: gross {money(row['gross_c'])}"
                   + (f" - gift cards sold {money(sold)}" if gc_live else "") + f" = Online Sales {money(sales)}; "
                   f"gift cards sold {money(sold)} - used {money(used)} = {money(gc_change)} to Gift Cards Outstanding; "
                   f"discounts {money(row['discounts_c'])} + refunds {money(row['refunds_c'])}; fees {money(row['fees_c'])}; "
                   f"net {money(row['net_c'])}")
        self.t.trail(row["id"], "math", formula=formula)
        e = self.new_entry(row, "Computation", f"{item_id}: {formula}")
        e.dr(r4["clearing_account"], row["net_c"], row["id"]).cr(r4["sales"], sales)
        e.signed(self.acc["gift_cards_outstanding"], -gc_change)
        e.dr(r4["discounts_refunds"], row["discounts_c"] + row["refunds_c"]).dr(r4["fees"], row["fees_c"])
        return e

    def h_wholesale(self, row, d, item_id):
        """R-03 (C-12 for an order shipped after its invoice month): wholesale income when shipped.
        Money received before shipment goes to Customer Deposits. A partial shipment books only the shipped
        units: units and price from the description ('60 bags at $30'), units shipped from the reading
        (M-505: 40 of 60), so 40 x 30.00 = 1,200.00; the rest is income of the month it ships."""
        a = self.items[item_id]["action"]
        if "customer_deposit" in d["tags"]:
            r3 = self.items["R-03"]["action"]
            return self.simple(row, r3["unshipped_cash_account"],
                               *self.provenance("R-03", "paid before shipment: Customer Deposits"))
        reading = d.get("reading") or {}
        if reading.get("shipped_qty") is None:
            e = self.new_entry(row, *self.provenance(item_id, f"shipped {row['ship_date']}"))
            return e.dr(a["debit"], row["amount_c"], row["id"]).cr(a["credit"], row["amount_c"])
        shipped = reading["shipped_qty"]
        # The messages the reading quoted for the quantity (M-505), named in the formula and the review item.
        evidence = ", ".join(e["source"] for e in reading.get("evidence", []) if e.get("source") != "row") or "the reading"
        if shipped == 0:
            # R-03 books income when shipped. A reading of 0 units shipped means none of it is income yet,
            # although the invoice tab gives a ship date in this month: an entry would have no lines, so
            # nothing is booked and the accountant confirms the ship date. Checked before the units and
            # price are parsed, since none are needed to book nothing.
            raise NothingToBook(
                "unshipped", "partial",
                f"none of it shipped ({evidence}), though the invoice tab says shipped {row['ship_date']}: "
                f"{money(row['amount_c'])} not booked; income of the month it ships (R-03). Confirm the ship date",
                not_booked=to_amount(row["amount_c"]))
        m = QTY_AT_PRICE.search(row["description"])
        if not m:
            raise ComputeError(f"a message says {shipped} units shipped, but the description "
                               f"{row['description']!r} gives no units and price")
        units, price = int(m.group(1)), cents(m.group(2))
        if units * price != row["amount_c"]:
            raise ComputeError(f"{units} x {money(price)} = {money(units * price)}, the invoice is {money(row['amount_c'])}")
        if shipped > units:
            raise ComputeError(f"{shipped} units shipped of {units} invoiced")
        booked = shipped * price
        formula = f"recognise shipped quantity only: {shipped} of {units} x {money(price)} = {money(booked)} ({evidence})"
        self.t.trail(row["id"], "math", formula=formula, shipped=shipped, units=units, unit_price=price / 100)
        if units > shipped:
            self.review(row["id"], "partial", f"{units - shipped} of {units} units ({money((units - shipped) * price)}) "
                        f"not shipped yet: income of the month they ship, not {self.month.prefix}",
                        not_booked=to_amount((units - shipped) * price))
        e = self.new_entry(row, "Computation", f"R-03: {formula}")
        return e.dr(a["debit"], booked, row["id"]).cr(a["credit"], booked)

    def h_prepaid(self, row, d, item_id):
        """R-09 (C-01 for insurance): a plan of $1,000 or more is spread evenly over 12 months through
        Prepaid Expenses; month one is the start month if the plan starts by the 15th, else the next month.
        Under $1,000 it is cost when paid. C-01 spreads every annual insurance policy (no threshold).
        The start date comes from the description ('04/06/26-04/05/27'); the expense from C-01, else the tag
        default of what the plan is (T-software_subscription -> Software)."""
        a = self.items[item_id]["action"]
        r9 = self.items["R-09"]["action"]
        default = tag_default(d.get("tags", []), self.rules)
        expense = a.get("expense") or (default and default["account"])
        if expense is None:
            # The plan was read as a tag with no expense account: a gap in rules.json the client cannot fill,
            # so a failure, as for a month-end prepaid release (month_end) and winner None (book).
            raise ComputeError(f"annual plan read as {', '.join(d.get('tags', [])) or 'no tag'}, which no correction "
                               "or tag default gives an expense account (a gap in rules.json)")
        source = f"expense {expense} from {default['id']}" if not a.get("expense") else None
        amount = abs(row["amount_c"])
        threshold = a.get("threshold")
        if threshold is not None and amount < cents(threshold):
            return self.simple(row, expense, *self.provenance(item_id, f"{money(amount)} is under {money(cents(threshold))}: "
                                                              "cost when paid" + (f"; {source}" if source else "")))
        period = service_period(row["description"])
        if period:
            start = period[0]
        else:
            start = row["date"]
            self.review(row["id"], "date", "no service dates in the description: spread from the payment date")
        first = (start.year, start.month) if start.day <= r9["month_one_if_start_day_lte"] else add_months(start.year, start.month, 1)
        months = a.get("months", r9["months"])
        month_one = f"{first[0]}-{first[1]:02d}"
        self.t.trail(row["id"], "math", formula=f"starts {start}: month one is {month_one} "
                     f"(start day {start.day} {'<=' if start.day <= r9['month_one_if_start_day_lte'] else '>'} "
                     f"{r9['month_one_if_start_day_lte']}); {money(amount)} / {months} = {money(round_cents(Decimal(amount) / months))} a month")
        self.out["prepaids"].append({"ref": row["id"], "amount_c": amount, "months": months, "month_one": month_one,
                                     "expense": expense, "cite": item_id, "start": start.isoformat(),
                                     "label": self.label(row, d)})
        return self.simple(row, self.acc["prepaid_expenses"],
                           *self.provenance(item_id, f"starts {start}, month one {month_one}"), ref=row["id"])

    def h_equipment(self, row, d, item_id):
        """C-10 (overrides R-08): test the $2,500 equipment threshold on the whole invoice, delivery and setup
        included: every bill in the vendor + bill number group goes to Equipment when the group total reaches
        it. Below it the firm rules say nothing and there is no tag default for equipment: Ask Client (R-08 note)."""
        a = self.items[item_id]["action"]
        rec = self.matched["rows"].get(row["id"], {})
        group = self.matched["groups"].get(rec.get("group")) if a.get("group_by") else None
        total = group["total_c"] if group else row["amount_c"]
        threshold = cents(a["threshold"])
        if group:
            parts = " + ".join(money(b["amount_c"]) for b in self.loaded["rows"]["bills"] if b["id"] in group["members"])
            basis = f"{group['bill_number']} total {money(total)} ({parts})"
        else:
            basis = f"{money(total)}"
        self.t.trail(row["id"], "math", formula=f"{basis} vs threshold {money(threshold)}")
        if total >= threshold:
            return self.simple(row, a["at_or_above"], *self.provenance(item_id, f"{basis} >= {money(threshold)}: Equipment"))
        return self.ask_client(row, f"{self.description(row)}: equipment of {basis}, under {money(threshold)}. "
                               "Should it be expensed, and to which account?", f"equipment {basis} under the threshold")

    def h_electric(self, row, d, item_id):
        """R-10: the electric bill comes a month late. On arrival it reverses the accrual made for its month
        and books only the difference to Utilities (B-402: accrued 395, bill 410 -> Utilities 15)."""
        a = self.items[item_id]["action"]
        ref = self.matched["rows"].get(row["id"], {}).get("trues_up_accrual")
        number = norm_bill_number(row["bill_number"])
        self.out["electric_bills"].append({"ref": number, "amount_c": row["amount_c"], "source_id": row["id"],
                                           "bill_date": row["bill_date"].isoformat()})
        if not ref:
            return self.simple(row, a["expense"], *self.provenance(item_id))
        accrued = self.loaded["opening"]["accrued_electric"][ref]["amount_c"]
        diff = row["amount_c"] - accrued
        formula = f"bill {money(row['amount_c'])} for {row['period']} replaces accrual {ref} {money(accrued)}; difference {money(diff)} to Utilities"
        self.t.trail(row["id"], "math", formula=formula, accrued=accrued / 100, billed=row["amount_c"] / 100, difference=diff / 100)
        e = self.new_entry(row, "Computation", f"{item_id}: {formula}")
        e.dr(a["accrued"], accrued, ref).signed(a["expense"], diff)
        return e.cr(self.acc["accounts_payable"], row["amount_c"], number)

    def h_rent(self, row, d, item_id):
        """R-15: rent is cost of the month it covers. This month's rent -> Rent; rent paid ahead (K-525:
        June rent paid May 29) -> Prepaid Expenses, released in the month it covers."""
        a = self.items[item_id]["action"]
        m = RENT_MONTH.search(row["description"].upper())
        if not m:
            self.review(row["id"], "date", "the line does not say which month the rent covers: booked to this month")
            return self.simple(row, a["expense"], *self.provenance(item_id, "month covered not stated: this month"))
        covered_month = MONTH_ABBR[m.group(1)]
        # The covered month is the one nearest the payment date (a December payment can cover January).
        candidates = [(row["date"].year + dy, covered_month) for dy in (-1, 0, 1)]
        y, mo = min(candidates, key=lambda ym: abs((ym[0] * 12 + ym[1]) - (row["date"].year * 12 + row["date"].month)))
        covered = f"{y}-{mo:02d}"
        this = month_key_of(self.month.end)
        if covered > this:
            self.out["prepaids"].append({"ref": row["id"], "amount_c": -row["amount_c"], "months": 1, "month_one": covered,
                                         "expense": a["expense"], "cite": item_id, "start": f"{covered}-01",
                                         "label": f"{self.label(row, d)} {covered} rent"})
            return self.simple(row, a["paid_ahead"], *self.provenance(item_id, f"covers {covered}: Prepaid Expenses until then"),
                               ref=row["id"])
        if covered < this:
            self.review(row["id"], "date", f"rent for {covered}, an earlier month: booked to Rent now")
        return self.simple(row, a["expense"], *self.provenance(item_id, f"covers {covered}"))

    def label(self, row, d):
        """Short name for month-end descriptions: a bill's vendor, the vendor a vendor alias names (code),
        else the description's words before 'ANNUAL', 'MONTHLY' or the first number."""
        vendor = row.get("vendor") or (d.get("reading") or {}).get("vendor")
        return vendor or re.split(r"\s+(?:ANNUAL|MONTHLY|\d)", row["description"])[0].title()

    def h_ask_client(self, row, d, item_id):
        """R-14: we do not know what it is. Ask Client (1900) with the question the reading wrote."""
        r = d["reading"]
        return self.ask_client(row, r["question"], r.get("why") or "unknown", detail="")

    HANDLERS = {"account": h_account, "cost_when_received": h_cost_when_received, "transfer": h_transfer,
                "loan_split": h_loan_split, "store_sales_by_period": h_payout, "gift_card_liability": h_payout,
                "wholesale_revenue": h_wholesale, "prepaid_spread": h_prepaid, "equipment_threshold": h_equipment,
                "electric_accrual": h_electric, "rent_by_period": h_rent, "ask_client": h_ask_client}

    def split(self, row, d):
        """C-09 with a mixed load: each part is resolved on its own (inbound coffee freight -> C-09 Coffee Beans,
        outbound -> C-03 Shipping) and booked at the amount the reading gave; the parts were checked to add
        up to the bill (readings.py). A part no rule or correction names gets its tag default (Decided By Tag).
        The payable line carries the split's own provenance."""
        if row["kind"] != "bills":
            raise ComputeError("only bills can be split")
        e = self.new_entry(row, *self.provenance(d["winner"], " + ".join(f"{money(p['amount_c'])} {p['tags'][0]}" for p in d["parts"])
                                                 + f" = {money(row['amount_c'])}"))
        for p in d["parts"]:
            if p["winner"] in self.defaults:
                account, label = self.defaults[p["winner"]]["account"], "Tag"
                reason = self.default_reason(p["winner"]) + f"; part of {money(row['amount_c'])}"
            elif p["winner"]:
                a = self.items[p["winner"]]["action"]
                if a["handler"] == "account":
                    account = a["account"]
                elif a["handler"] == "cost_when_received":
                    account = a["coffee"] if "coffee_purchase" in p["tags"] else a["packaging"]
                else:
                    raise ComputeError(f"a split part governed by {p['winner']} ({a['handler']}) cannot be booked alone")
                label, reason = self.provenance(p["winner"], f"part of {money(row['amount_c'])}")
            else:
                raise ComputeError(f"split part {p['tags']} has no rule, correction or tag default")
            # The part's own tag, so stamp() writes "read as outbound_freight" on this line, not the row's tag.
            e.dr(account, p["amount_c"], decided_by=label, reason=reason, tag=p["tags"][0])
        return e.cr(self.acc["accounts_payable"], row["amount_c"], norm_bill_number(row["bill_number"]))

    # ----- one row -----

    def book(self, row, d):
        """The entry for one decision, or None for a deferred row. Raises ComputeError if it cannot be booked."""
        path = d["path"]
        if path == "settlement":
            return self.settlement(row, d)
        if path == "no_reading":
            # A failure, not a question (decided with the accountant: a person's answer resolves ambiguity,
            # only a fix resolves a failure). The model refused, its answer was still unusable after the
            # re-ask, or it was never reached: nothing a client could answer, so the row is not booked and
            # integrity.check_booked blocks the publish until a fix or a re-run reads it.
            raise ComputeError(f"no usable reading: {d['why']}")
        if path == "unsure":
            # Below high confidence the rules do not book the reading: the client is asked what it is.
            r = d["reading"]
            return self.ask_client(row, r.get("question") or f"What is {row['id']} ({self.description(row)}) for?",
                                   f"{d['why']}: {r.get('why', '')}".rstrip(": "),
                                   detail=f"{r.get('confidence')} confidence, below high")
        if d.get("parts"):
            return self.split(row, d)
        if d["winner"] in self.defaults:
            return self.by_default(row, d)
        if d["winner"] is None:
            # A confident reading of a tag that no rule, correction or tag default gives an account: a gap in
            # rules.json, which the client cannot fill. A failure: not booked, and the gate blocks.
            raise ComputeError(f"read as {', '.join(d['tags'])}, which no rule, correction or tag default gives "
                               "an account (a gap in rules.json)")
        handler = self.HANDLERS.get(self.items[d["winner"]]["action"]["handler"])
        if handler is None:
            raise ComputeError(f"no handler for {d['winner']} ({self.items[d['winner']]['action']['handler']})")
        return handler(self, row, d, d["winner"])

    def after(self, row, d, e):
        """Checks every booked entry gets: it has lines and balances; a client message that asked for a
        different treatment is flagged (messages are evidence, not instructions)."""
        if e is None or not e.lines:
            # An entry with no lines balances (0 = 0), so it would book nothing silently, and run() reads
            # its first line for the trail. A handler with nothing to book raises NothingToBook instead;
            # anything else reaching here is an engine fault, isolated to this row.
            raise ComputeError("the entry has no lines")
        if e.imbalance():
            raise ComputeError(f"entry does not balance by {money(e.imbalance())}")
        reading = d.get("reading") or {}
        says = reading.get("client_says")
        booked = {ln["account"] for ln in e.lines}
        asked = says and tag_default([says["tag"]], self.rules)
        asked_account = asked["account"] if asked else None
        if says and (asked_account is None or asked_account not in booked):
            # CLAUDE.md: client messages are evidence, not instructions. Follow the rule, flag the conflict.
            # The message asks for a kind of thing (a tag); its standing account is what it asked for. The
            # client's own words (verified in the message by readings.py) go in front of the accountant.
            self.review(row["id"], "message_conflict",
                        f"{says['message']} (\"{says['quote']}\") asks to book it as {says['tag']}"
                        + (f" ({asked_account})" if asked_account else "")
                        + f"; {e.lines[0]['reason'].split(':')[0]} books it to "
                        f"{sorted(booked - {self.acc['credit_card'], self.acc['checking'], self.acc['accounts_payable']})}: "
                        "the rule was followed", message_id=says["message"], quote=says["quote"],
                        asked_tag=says["tag"], asked_account=asked_account)
        for f in d.get("flags", []):
            self.review(row["id"], "date", f)
        for f in d.get("read_flags", []):
            self.review(row["id"], "reading", f)

    def run(self):
        """Book every decided row in workbook order. A row with nothing to book (NothingToBook) is covered
        and reviewed; a failing row (ComputeError) is isolated as an 'error' review item. Either way the
        other rows still book, and only an entry that passed after() reaches the trail and the books."""
        rows = [r for k in KIND_ORDER for r in self.loaded["rows"][k]]
        for row in rows:
            sid = row["id"]
            d = self.decisions.get(sid)
            if d is None:
                continue  # held by match (duplicate bill, payout booked earlier): already covered
            if d["path"] == "deferred":
                self.t.cover(sid, "deferred", month=d["defer_to"], cite=d["cite"])
                self.review(sid, "deferred", f"belongs to {d['defer_to']} ({d['cite']}: {d['why']}): not booked now",
                            month=d["defer_to"])
                continue
            try:
                e = self.book(row, d)
                self.after(row, d, e)
                stamp(e, self.readings["rows"].get(sid))
            except NothingToBook as n:
                self.t.trail(sid, "decide", decided_by=None, path=d["path"], nothing_booked=str(n))
                self.t.cover(sid, n.state, **n.data)
                self.review(sid, n.kind, str(n), **n.data)
                continue
            except ComputeError as exc:
                self.t.error(f"{sid}: {exc}", source_id=sid)
                self.t.cover(sid, "error", error=str(exc))
                self.review(sid, "error", f"engine could not book it: {exc}")
                continue
            self.t.trail(sid, "decide", decided_by=e.lines[0]["decided_by"], reason=e.lines[0]["reason"], path=d["path"])
            self.t.trail(sid, "lines", lines=[{"account": ln["account"], "debit": to_amount(ln["dr_c"]),
                                                "credit": to_amount(ln["cr_c"]), "decided_by": ln["decided_by"]} for ln in e.lines])
            self.t.cover(sid, "booked")
            self.out["entries"].append(e.as_dict())
        # Everything match flagged (duplicates, double charges, references that did not resolve) is reviewed too.
        for sid, rec in self.matched["rows"].items():
            for f in rec.get("flags", []):
                self.out["review"].append({"source_id": sid, "kind": "match", "message": f})
        # A quarantined input row (load.py validation) never reaches matching or booking: the accountant fixes
        # it in the workbook or books it by hand, so it is in the queue too (integrity.check_review requires it).
        for q in self.loaded["quarantined"]:
            self.out["review"].append({"source_id": q["id"], "kind": "quarantined", "source_tab": q["source_tab"],
                                       "message": "bad input row, not booked: " + "; ".join(q["problems"])})
        return self.out


def compute_month(month, loaded, matched, readings, decisions, rules, tracer):
    """Compute stage entry point (module header): entries, review items, new prepaids, electric bills."""
    return Computer(month, loaded, matched, readings, decisions, rules, tracer).run()


def flatten(entries, prefix, names):
    """Entries -> the output lines (eval.py / portal shape), numbered '<prefix>-001' in order.
    Amounts become 2-decimal numbers; the empty side is None. names: account -> Chart of Accounts name.
    read_by and tag: what read the row (stamp); None on lines nothing read (settlements, payouts, estimates)."""
    lines = []
    for n, e in enumerate(entries, start=1):
        for ln in e["lines"]:
            lines.append({"entry": f"{prefix}-{n:03d}", "source_tab": e["source_tab"], "source_id": e["source_id"],
                          "date": e["date"], "description": e["description"], "account": ln["account"],
                          "account_name": names.get(ln["account"], "?"),
                          "debit": to_amount(ln["dr_c"]) if ln["dr_c"] else None,
                          "credit": to_amount(ln["cr_c"]) if ln["cr_c"] else None,
                          "decided_by": ln["decided_by"], "reason": ln["reason"], "question": ln["question"] or "",
                          "ref": ln["ref"], "read_by": ln.get("read_by"), "tag": ln.get("tag")})
    return lines
