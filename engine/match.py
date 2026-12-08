"""Match stage: link rows to each other and to the opening balances before anything is categorized.

CLAUDE.md: match bank lines to bills, invoices, payouts and open items before categorizing; detect
duplicate documents; group related documents before applying thresholds. Everything here is exact,
deterministic code: document numbers, amounts, dates, and names that rules.json spells out.
Reading free text (what a message is about, what a vendor sells) is the model's job (read.py).

What it finds, in this order (each step only sees rows the previous ones left in play):
  1. duplicates   bills: same vendor, amount, received date and bill number once normalized
                  (B-505 'HB2217R' re-sends B-501 'HB-2217'); a duplicate bill is never booked.
                  card: identical same-day charges (CC-507 repeats CC-506); booked later (R-13 if
                  recoverable), so here it is only marked. Both sides are marked: the repeat with
                  duplicate_of, the first charge with repeated_by, so the reader of either row knows which
                  of the two it is (M-501 says "the second $89 comes back": the reader of CC-506 needs to
                  know CC-506 is the first).
  2. groups       bills from one vendor under one bill number (ME-319: grinder 2,350 + install 240).
                  C-10 tests the $2,500 equipment threshold on the group total, not each line.
  3. references   document numbers in bank descriptions ('HARBOR BEAN IMPORTS HB-2211').
  4. settlements  each referenced bank line is tied to what it pays or collects: an open item carried
                  in (HB-2211 from April), this month's bill group, invoice or payout. A line can name
                  several documents: the bank amount is checked against their combined amount (bills
                  out, invoices and payouts in), and the payment is allocated per document. A mismatch
                  is flagged, never forced.
  5. booked earlier  a payout row whose sales were booked last month (S-0427: April sales, in May's tab
                  because it paid out on May 2) is covered 'booked_earlier'; only its cash moves now.
  6. patterns     card payment (to the card ending in Open Items), loan payment (with the loan balance
                  before it, for C-02), and counterparties named in rules.json (C-04: N Reyes).
  7. accruals     a bill whose number matches an accrued item (CP-0426) trues up that accrual (R-10).
  8. mentions     document numbers written in messages (M-505 names W-1056).

Coverage: match sets the coverage state only for rows it takes out of booking (duplicate bills,
booked_earlier payouts). Every other row is covered later by the stage that books or defers it;
the coverage hard check fails the run if any row is left without a state.

Result of match_month():
  {"rows":   {source_id: {"refs": [...], "settles": [settlement, ...], "settlement": total,
                          "settled_by": [bank id, ...],
                          "duplicate_of": id, "duplicate_basis": str, "repeated_by": [card ids],
                          "group": key, "pattern": str,
                          "counterparty": str, "loan_balance_before_c": int, "trues_up_accrual": ref,
                          "mentioned_in": [message id, ...], "booked_earlier": month, "flags": [str, ...]}},
   "groups": {key: {"key", "vendor", "bill_number", "members": [bill ids], "total_c"}},
   "opening_settled": {open item ref: bank id},       # open items this month's cash cleared
   "messages": {message id: {"mentions": [ids]}}}
  settlement = {"ref", "target": "open_bill|bill|open_invoice|invoice|payout_in_transit|payout",
                "ids": [document row ids, empty for open items], "expected_c": the document's amount,
                "allocated_c": the part of the bank line applied to it (None if it cannot be split),
                "matches": bool, the document is settled in full}
  total      = {"bank_c": the bank amount, "documents_c": the documents' combined amount, signed like the
                bank (bills negative), "matches": bool, "allocated": "in full|in the order named|not allocated"}
                (Matcher.allocate says how each allocation is made)

Run: imported by engine/run.py (Phase 5); tested by engine/tests/test_match.py.
"""
import re
from collections import defaultdict

from common import money

# Document numbers as they appear in bank descriptions and messages: 1-3 letters, a dash, digits
# (HB-2211, W-1050, S-0427, CP-0426, ME-302, BR-131, PW-90).
DOC_REF = re.compile(r"\b([A-Z]{1,3}-\d{2,5})\b")
# A bill number's identity is its letters and digits. Reissued bills drop the dash or add a suffix
# ('HB2217R' for 'HB-2217'), so both reduce to 'HB-2217' before comparing.
BILL_NUMBER = re.compile(r"^([A-Z]+)-?(\d+)")
# Fixed bank wordings for the two transfers code can recognise without reading.
CARD_PAYMENT = re.compile(r"\bCARD PAYMENT (\d{4})\b")
LOAN_PAYMENT = re.compile(r"\bLOAN PAYMENT\b")

# Which settlement targets money flows out to (bills) vs in from (invoices, payouts).
OUTFLOW_TARGETS = ("open_bill", "bill")


def norm_bill_number(s):
    """'HB2217R' and 'HB-2217' -> 'HB-2217'; anything without letters+digits -> its upper-case text."""
    s = (s or "").strip().upper()
    m = BILL_NUMBER.match(s)
    return f"{m.group(1)}-{m.group(2)}" if m else s


def counterparties(rules):
    """Counterparty names that rules.json matches on (C-04: 'N Reyes'), so new ones are data, not code."""
    return sorted({i["match"]["counterparty"] for i in rules["rules"] + rules["corrections"]
                   if i["match"].get("counterparty")})


class Matcher:
    """Holds one month's rows and the result being built; one method per matching step."""

    def __init__(self, loaded, rules, tracer):
        """loaded: load.load_month() result. rules: rules.json. tracer: the run's Tracer."""
        self.rows = loaded["rows"]
        self.opening = loaded["opening"]
        self.messages = loaded["messages"]
        self.rules = rules
        self.t = tracer
        self.out = {"rows": defaultdict(dict), "groups": {}, "opening_settled": {}, "messages": {}}

    # ----- helpers -----

    def rec(self, sid):
        """The match record of one row (created on first use)."""
        return self.out["rows"][sid]

    def link(self, sid, relation, **data):
        """Record one finding on a row: in its match record (by the caller) and in its decision trail."""
        self.t.trail(sid, "match", relation=relation, **data)

    def flag(self, sid, message, **data):
        """Something the accountant should see; kept on the row and in its trail."""
        self.rec(sid).setdefault("flags", []).append(message)
        self.t.trail(sid, "flag", message=message, **data)

    def live_bills(self):
        """This month's bills that are not duplicates (duplicates are never booked or paid)."""
        return [b for b in self.rows["bills"] if "duplicate_of" not in self.out["rows"].get(b["id"], {})]

    # ----- 1. duplicates -----

    def find_duplicate_bills(self):
        """A bill is a duplicate if an earlier bill (or a bill still open from last month) has the same
        vendor, amount, received date or period, and normalized bill number. B-503 and B-504 share vendor,
        amount and date but are different bills (BX-7815 / BX-7816, POs 611 / 612), so they stay."""
        firsts = {}  # identity key -> (original id, how to describe it)
        for ref, item in self.opening["open_bills"].items():
            # Open bills carry no received date; vendor, number and amount identify them.
            firsts[(item["who"].lower(), norm_bill_number(ref), item["amount_c"], None)] = \
                (ref, f"{ref}, still open at {self.opening['as_of']}")
        for b in sorted(self.rows["bills"], key=lambda b: (b["bill_date"], b["id"])):
            number = norm_bill_number(b["bill_number"])
            key = (b["vendor"].lower(), number, b["amount_c"], b["received"] or b["period"])
            loose = (b["vendor"].lower(), number, b["amount_c"], None)  # matches an open bill from last month
            found = firsts.get(key) or firsts.get(loose)
            if found:
                original, label = found
                basis = f"same vendor, amount, received date and bill number ({b['bill_number']!r} reads as {number})"
                self.rec(b["id"]).update(duplicate_of=original, duplicate_basis=basis)
                self.link(b["id"], "duplicate_of", of=original, basis=basis)
                self.flag(b["id"], f"duplicate of {label}: not booked; confirm with the vendor")
                self.t.cover(b["id"], "duplicate", of=original)
            else:
                firsts.setdefault(key, (b["id"], b["id"]))

    def find_duplicate_charges(self):
        """Identical card charges on the same day (same description and amount): the later one is
        marked duplicate_charge_of the first, and the first records it in repeated_by. Whether we get it
        back (R-13) is for the message and the model to say, so the charge is still booked later, not
        dropped. Marking the first too matters when a message says which of the two is refunded ('the
        second $89 comes back'): without it, the first charge's reader cannot tell it is the first."""
        firsts = {}
        for c in sorted(self.rows["card"], key=lambda c: (c["date"], c["id"])):
            key = (c["date"], c["description"].upper(), c["amount_c"])
            if key in firsts:
                self.rec(firsts[key]).setdefault("repeated_by", []).append(c["id"])
                self.rec(c["id"]).update(duplicate_of=firsts[key], duplicate_basis="identical charge on the same day")
                self.link(c["id"], "duplicate_charge_of", of=firsts[key], basis="identical charge on the same day")
                self.flag(c["id"], f"repeats {firsts[key]} on the same day: possible double charge")
            else:
                firsts[key] = c["id"]

    # ----- 2. groups -----

    def group_bills(self):
        """Bills sharing vendor and normalized bill number form one group (one invoice billed in parts).
        Thresholds are tested on the group total (C-10: the packing table plus its delivery and setup)."""
        by_key = defaultdict(list)
        for b in self.live_bills():
            by_key[f"{b['vendor']}|{norm_bill_number(b['bill_number'])}"].append(b)
        for key, members in by_key.items():
            if len(members) < 2:
                continue
            total = sum(b["amount_c"] for b in members)
            g = {"key": key, "vendor": members[0]["vendor"], "bill_number": norm_bill_number(members[0]["bill_number"]),
                 "members": [b["id"] for b in members], "total_c": total}
            self.out["groups"][key] = g
            for b in members:
                self.rec(b["id"])["group"] = key
                self.link(b["id"], "group", key=key, members=g["members"], total=total / 100)

    # ----- 3 + 4. references and settlements -----

    def resolve_ref(self, ref):
        """What a document number in a bank line points to, oldest debt first:
        an open bill or invoice carried in, this month's bills (whole group), invoices, payouts.
        Returns (target, ids, expected cents) or None if nothing carries that number."""
        number = norm_bill_number(ref)
        if ref in self.opening["open_bills"]:
            return "open_bill", [], self.opening["open_bills"][ref]["amount_c"]
        bills = [b for b in self.live_bills() if norm_bill_number(b["bill_number"]) == number]
        if bills:
            return "bill", [b["id"] for b in bills], sum(b["amount_c"] for b in bills)
        if ref in self.opening["open_invoices"]:
            return "open_invoice", [], self.opening["open_invoices"][ref]["amount_c"]
        inv = [i for i in self.rows["invoices"] if i["id"] == ref]
        if inv:
            return "invoice", [ref], inv[0]["amount_c"]
        # A payout still in transit from last month: its sales were booked then, only cash moves now.
        if ref in self.opening["payouts_in_transit"]:
            return "payout_in_transit", [p["id"] for p in self.rows["payouts"] if p["id"] == ref], \
                self.opening["payouts_in_transit"][ref]["amount_c"]
        pay = [p for p in self.rows["payouts"] if p["id"] == ref]
        if pay:
            return "payout", [ref], pay[0]["net_c"]
        return None

    def settle_bank_lines(self):
        """Tie every bank line that names documents to what it pays or collects.
        One bank line can name several documents (one cheque for two bills): the bank amount is compared
        with the documents' combined amount, never with each one alone, and allocate() records the part of
        the payment that goes to each. A combined amount that differs is flagged, never forced."""
        for k in self.rows["bank"]:
            # A number written twice ('HB-2211 ... HB-2211') is one document, settled once.
            refs = list(dict.fromkeys(DOC_REF.findall(k["description"])))
            if not refs:
                continue
            self.rec(k["id"])["refs"] = refs
            found = []
            for ref in refs:
                hit = self.resolve_ref(ref)
                if hit is None:
                    self.flag(k["id"], f"names {ref}, but no open item or document of this month has that number")
                    continue
                found.append((ref, *hit))
            if not found:
                continue
            settles, total = self.allocate(k["amount_c"], found)
            self.rec(k["id"]).update(settles=settles, settlement=total)
            for s in settles:
                self.link(k["id"], "settles", ref=s["ref"], target=s["target"], ids=s["ids"],
                          expected=s["expected_c"] / 100,
                          allocated=None if s["allocated_c"] is None else s["allocated_c"] / 100,
                          matches=s["matches"])
                if s["target"].startswith("open_") or s["target"] == "payout_in_transit":
                    self.out["opening_settled"][s["ref"]] = k["id"]
                for doc in s["ids"]:
                    self.rec(doc).setdefault("settled_by", []).append(k["id"])
                    self.link(doc, "settled_by", bank=k["id"], ref=s["ref"])
            self.link(k["id"], "settlement_total", bank=total["bank_c"] / 100, documents=total["documents_c"] / 100,
                      matches=total["matches"], allocated=total["allocated"])
            if not total["matches"]:
                self.flag(k["id"], self.mismatch_message(settles, total))

    @staticmethod
    def direction(target):
        """-1 for documents paid with money out (bills), +1 for money in (invoices, payouts). Signing each
        document this way lets one sum compare them with the bank amount, which carries the same sign."""
        return -1 if target in OUTFLOW_TARGETS else 1

    @staticmethod
    def allocate(bank_c, found):
        """Split one bank amount across the documents its description names.
        bank_c: the bank line's signed amount. found: [(ref, target, ids, expected_c)] in the order named.
        Returns (settlements, total):
          settlement["allocated_c"]: the part of this bank line applied to that document, in the document's
            own direction (positive reduces what it owes or is owed; None when it cannot be split).
          settlement["matches"]: the document is settled in full (allocated equals its amount).
          total: {"bank_c", "documents_c" (the documents' signed sum), "matches", "allocated"}.
        Allocation:
          in full             the documents' signed sum equals the bank amount: each gets its own amount
                              (this also covers a bill and an invoice netted in one transfer).
          in the order named  all documents go one way but the sum differs: the payment fills them in the
                              order the bank line names them; the last takes what is left (an overpayment,
                              or a negative amount if the money went the wrong way), so the entry still
                              balances and the subledger shows what stays open. Flagged for review.
          not allocated       bills and receipts mixed and not netting: no safe split; compute sends the
                              line to review instead of booking a guess.
        Static (no matcher state): readings.py settles a candidate the reader chose with this same split."""
        direction = Matcher.direction
        documents = sum(direction(t) * exp for _, t, _, exp in found)
        if documents == bank_c:
            how, alloc = "in full", [exp for *_, exp in found]
        elif len({direction(t) for _, t, _, _ in found}) == 1:
            how, alloc = "in the order named", []
            remaining = bank_c * direction(found[0][1])   # the payment seen in the documents' direction
            for i, (*_, exp) in enumerate(found):
                a = remaining if i == len(found) - 1 else max(0, min(remaining, exp))
                alloc.append(a)
                remaining -= a
        else:
            how, alloc = "not allocated", [None] * len(found)
        settles = [{"ref": ref, "target": t, "ids": ids, "expected_c": exp, "allocated_c": a, "matches": a == exp}
                   for (ref, t, ids, exp), a in zip(found, alloc)]
        return settles, {"bank_c": bank_c, "documents_c": documents, "matches": documents == bank_c, "allocated": how}

    @staticmethod
    def mismatch_message(settles, total):
        """The flag for a bank line whose amount differs from the documents it names, with the split used."""
        def flow(c):
            """Signed cents -> '4,130.00 out' / '2,310.00 in'."""
            return f"{money(abs(c))} {'out' if c < 0 else 'in'}"
        if len(settles) == 1:
            s = settles[0]
            named = f"{s['target']} {s['ref']} is {flow(total['documents_c'])}"
        else:
            named = f"{', '.join(s['ref'] for s in settles)} together are {flow(total['documents_c'])}"
        if total["allocated"] == "not allocated":
            how = "bills and receipts named together do not net to the payment, so nothing is allocated"
        elif len(settles) > 1:
            how = "applied in the order named: " + ", ".join(f"{s['ref']} {money(s['allocated_c'])}" for s in settles)
        else:
            how = "booked at what the bank shows"
        return (f"{', '.join(s['ref'] for s in settles)}: bank shows {flow(total['bank_c'])} but {named}; {how}; "
                "check for a partial payment or a wrong reference")

    # ----- 5. payouts booked in an earlier month -----

    def mark_booked_earlier(self):
        """A payout row that was still in transit at the opening date had its sales booked last month
        (R-04 books sales by sales period). It is covered 'booked_earlier'; its bank deposit clears 1050."""
        prior_month = self.opening["as_of"][:7]
        for p in self.rows["payouts"]:
            if p["id"] in self.opening["payouts_in_transit"]:
                self.rec(p["id"])["booked_earlier"] = prior_month
                self.link(p["id"], "booked_earlier", month=prior_month,
                          why=f"in transit at {self.opening['as_of']}: sales {p['sales_from']} to {p['sales_to']} "
                              "were booked in that month (R-04)")
                self.t.cover(p["id"], "booked_earlier", month=prior_month)

    # ----- 6. fixed patterns -----

    def find_patterns(self):
        """Card payment, loan payment and named counterparties: bank wordings code can recognise exactly.
        Card payment: the last 4 digits must be the company card's (Open Items 'Card ending ...').
        Loan payment: records the balance before it, which C-02's interest formula needs.
        Counterparty: names rules.json matches on (C-04 'N Reyes'), found as words in the description."""
        names = counterparties(self.rules)
        for k in self.rows["bank"]:
            d = k["description"].upper()
            m = CARD_PAYMENT.search(d)
            if m:
                ok = m.group(1) == self.opening["card_ending"]
                self.rec(k["id"])["pattern"] = "card_payment"
                self.link(k["id"], "card_payment", card_ending=m.group(1), statement_balance=self.opening["card_c"] / 100,
                          pays_full_balance=-k["amount_c"] == self.opening["card_c"])
                if not ok:
                    self.flag(k["id"], f"card ending {m.group(1)} is not the company card ({self.opening['card_ending']})")
            if LOAN_PAYMENT.search(d):
                self.rec(k["id"]).update(pattern="loan_payment", loan_balance_before_c=self.opening["loan_c"])
                self.link(k["id"], "loan_payment", balance_before=self.opening["loan_c"] / 100)
            for name in names:
                if re.search(rf"\b{re.escape(name.upper())}\b", d):
                    self.rec(k["id"])["counterparty"] = name
                    self.link(k["id"], "counterparty", name=name)

    # ----- 7. accrual true-ups -----

    def find_accrual_trueups(self):
        """A bill whose number is an accrued item's reference replaces that estimate (R-10: the electric
        bill comes a month late; on arrival reverse the accrual and book only the difference)."""
        for b in self.live_bills():
            ref = norm_bill_number(b["bill_number"])
            item = self.opening["accrued_electric"].get(ref)
            if item:
                self.rec(b["id"])["trues_up_accrual"] = ref
                self.link(b["id"], "trues_up_accrual", ref=ref, accrued=item["amount_c"] / 100,
                          billed=b["amount_c"] / 100, period=b["period"])

    # ----- 8. mentions in messages -----

    def find_mentions(self):
        """Document numbers written in messages, linked to the rows that carry them (M-505 -> W-1056).
        Only exact numbers: deciding what an unnumbered message is about is the model's reading."""
        # Row ids (W-1056, S-0427) and bill numbers (ME-319 -> its bills) both identify a row.
        by_number = defaultdict(set)
        for kind, rows in self.rows.items():
            for r in rows:
                by_number[r["id"]].add(r["id"])
                if kind == "bills":
                    by_number[norm_bill_number(r["bill_number"])].add(r["id"])
        for msg in self.messages:
            hits = sorted({sid for x in DOC_REF.findall(msg["text"]) for sid in by_number.get(x, set())})
            if hits:
                self.out["messages"][msg["id"]] = {"mentions": hits}
                for sid in hits:
                    self.rec(sid).setdefault("mentioned_in", []).append(msg["id"])
                    self.link(sid, "mentioned_in", message=msg["id"], text=msg["text"])

    def run(self):
        """Run every step in order and return the result (see module header)."""
        self.find_duplicate_bills()
        self.find_duplicate_charges()
        self.group_bills()
        self.settle_bank_lines()
        self.mark_booked_earlier()
        self.find_patterns()
        self.find_accrual_trueups()
        self.find_mentions()
        out = self.out
        out["rows"] = dict(out["rows"])
        return out


def match_month(loaded, rules, tracer):
    """Match stage entry point. loaded: load.load_month() result; returns the match result (module header)."""
    return Matcher(loaded, rules, tracer).run()
