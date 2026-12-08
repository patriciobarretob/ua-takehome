"""Month-end stage: entries with no source row, and the closing balances the next month opens from.

Entries (Source Tab "Month end", Source ID ADJ-1, ADJ-2, ...; Decided By Computation):
  prepaid releases  R-09 / C-01: each prepaid spreads evenly over its months. Opening prepaids release
                    amount / months left (5,500 / 11 = 500); a plan bought this month releases amount / 12
                    if this month is its month one (start by the 15th), else nothing yet (CC-511 starts
                    May 18, so June is month one). Rent paid ahead (R-15, K-525) releases in the month it
                    covers. The expense comes from C-01 (insurance), else the tag default of what the plan is.
                    An opening prepaid read as unknown or below high confidence is released to Ask Client
                    (R-14, Decided By Ask Client, the reading's question; queued under its ADJ id). One with no
                    usable reading (refused, invalid, never reached) is not released: a review item of kind
                    "error", which integrity.check_booked will not publish.
  electric estimate R-10: estimate the current month with the most recent actual bill; the bill that
                    arrives next month reverses it and books only the difference (compute.h_electric).
Not booked here on purpose: depreciation (R-08: once a year), loan interest accrual (C-02 books interest
when paid), June rent expense, anything for prepaids whose month one is later.

Closing state (closing_state): the Open Items the next month starts from, rolled forward from the
opening balances and this month's lines. Subledger lines carry a ref (compute.py), so open bills,
invoices, payouts in transit, accruals and prepaids are rolled per reference; loan, gift cards, card and
checking per account. A subledger line without a ref, or a reference driven below zero (paid twice), is a
problem the stage eval reports.

Also here: the tie of a closing state to the Open Items rows dated at the close (check_rollforward),
April's roll-forward gate in run.py and a stage-eval check.
Run: imported by engine/run.py and engine/stage_eval.py; tested by engine/tests/test_month_end.py.
"""
import dataclasses
import re
from collections import defaultdict
from decimal import Decimal

from common import MONTH_END, money
from compute import Entry, month_key_of, round_cents, stamp
from load import opening_state
from match import norm_bill_number
from readings import is_asked, no_reading_why
from resolve import all_items, resolve_facts, tag_default

# The Decided By label of R-14 lines (one of rules.json decided_by_values), as compute.ask_client writes it.
ASK_CLIENT = "Ask Client"

# Open Items list -> (rules.json account name, side that increases it). The lists are rolled per reference.
SUBLEDGERS = {"open_bills": ("accounts_payable", "credit"), "open_invoices": ("accounts_receivable", "debit"),
              "payouts_in_transit": ("store_payouts_in_transit", "debit"),
              "accrued_electric": ("accrued_expenses", "credit"), "prepaids": ("prepaid_expenses", "debit")}
# Open Items single balances -> (rules.json account name, side that increases it).
BALANCES = {"loan_c": ("equipment_loan", "credit"), "gift_cards_c": ("gift_cards_outstanding", "credit"),
            "card_c": ("credit_card", "credit"), "checking_c": ("checking", "debit")}
# An electric bill number names the month it bills: CP-0326 = March 2026. The estimate for a month is named
# the same way (Open Items 4/30: 'CP-0426, April estimate'), so next month's bill trues it up by number.
BILL_MONTH_REF = re.compile(r"^([A-Z]+)-(\d{2})(\d{2})$")


def month_end(month, loaded, computed, readings, rules, tracer):
    """Build the month-end entries. Returns {"entries": [entry], "prepaid_months_left": {ref: n},
    "review": [item]}. computed: compute_month() result; readings: read_month() result."""
    items = {i["id"]: i for i in all_items(rules)}
    r9 = items["R-09"]["action"]
    this = month_key_of(month.end)
    out = {"entries": [], "prepaid_months_left": {}, "review": []}

    def adj(description, decided_by, reason, question=""):
        """A new month-end entry, numbered ADJ-n in the order built (eval pools them, so order is cosmetic).
        question: the client question every line carries (Ask Client entries only)."""
        e = Entry(None, month.end.isoformat(), description, decided_by, reason, question)
        e.source_tab, e.source_id = MONTH_END, f"ADJ-{len(out['entries']) + 1}"
        out["entries"].append(e)
        return e

    # ---- prepaids open at the start of the month: release amount / months left ----
    # Three outcomes, on the line integrity.py draws between a question and a failure:
    #   no usable reading (refused, still invalid after the re-ask, or never reached): a failure only a fix
    #     or a re-run resolves. Nothing is released and a review item of kind "error" blocks the publish.
    #   a valid reading the rules do not book (tag unknown, or below high confidence: readings.is_asked):
    #     ambiguity a person resolves. R-14: the release is booked to Ask Client with the reading's question.
    #   a valid reading the rules book: released to the expense its tag and R-09 / C-01 give.
    for ref, item in loaded["opening"]["prepaids"].items():
        reading = readings["open_items"].get(ref)
        left = item["months_left"]
        # The spread is code's math whatever the prepaid is: amount / months left, all of it in the last month.
        release = item["amount_c"] if left <= 1 else round_cents(Decimal(item["amount_c"]) / left)
        if reading is None:
            out["review"].append({"source_id": ref, "kind": "error", "message": f"prepaid {ref}: "
                                  f"{no_reading_why(ref, readings)}, so its expense is unknown and nothing was released"})
            out["prepaid_months_left"][ref] = left
            continue
        if is_asked(reading):
            # R-14: we do not know what it is. The amount is still known (the spread), so it is released
            # into Ask Client (1900) rather than left on Prepaid Expenses; the accountant moves it to the
            # expense once the client answers. The months count is R-09's (an Open Items prepaid is annual).
            total = r9["months"]
            n = total - left + 1
            formula = f"{money(item['amount_c'])} over {left} months left = {money(release)} (month {n} of {total})"
            why = f"read as {reading['tag']} with {reading['confidence']} confidence"
            tracer.event("month_end", what="prepaid release to Ask Client", ref=ref, formula=formula, why=why)
            r14 = items["R-14"]
            e = adj(f"{item['who'] or ref} prepaid {ref}, {n} of {total} months", ASK_CLIENT,
                    f"R-14: {r14['trigger']}: {r14['treatment']}; R-09 spread: {formula}", reading["question"])
            stamp(e.dr(rules["accounts"]["ask_client"], release).cr(rules["accounts"]["prepaid_expenses"], release, ref),
                  reading)
            # Queued under the entry's own id, so the portal answers it on these lines (check_review needs it there).
            out["review"].append({"source_id": e.source_id, "kind": "ask_client", "message": reading["question"],
                                  "why": f"prepaid {ref}: {why}" + (f": {reading['why']}" if reading.get("why") else ""),
                                  "ref": ref})
            out["prepaid_months_left"][ref] = left - 1
            continue
        # An Open Items prepaid is annual by definition (it is being spread), so R-09 or C-01 governs it;
        # the vendor is the Open Items 'Who'. Only the tag comes from the reading (a vendor alias or the model).
        f = {"source_id": ref, "tags": [reading["tag"]], "vendor": item["who"], "annual": True,
             "counterparty": None, "ships_after_invoice_month": False}
        winner = resolve_facts(f, month.end, rules)["winner"]
        if winner not in items:
            winner = "R-09"   # a tag default can name the expense, but the spread itself is R-09's
        action = items[winner]["action"]
        default = tag_default([reading["tag"]], rules)
        expense = action.get("expense") or (default and default["account"])
        if expense is None:
            out["review"].append({"source_id": ref, "kind": "error", "message": f"prepaid {ref}: read as "
                                  f"{reading['tag']}, which has no expense account; nothing was released"})
            out["prepaid_months_left"][ref] = left
            continue
        total = action.get("months", r9["months"])
        n = total - left + 1
        formula = f"{money(item['amount_c'])} over {left} months left = {money(release)} (month {n} of {total})"
        tracer.event("month_end", what="prepaid release", ref=ref, formula=formula)
        label = f"{item['who'] or ref} {reading['tag'].replace('_', ' ')}"
        # The release's expense came from the prepaid's reading (its tag): stamp says who read it.
        stamp(adj(f"{label}, {n} of {total} months", "Computation", f"{winner}: {formula}")
              .dr(expense, release).cr(rules["accounts"]["prepaid_expenses"], release, ref), reading)
        out["prepaid_months_left"][ref] = left - 1

    # ---- prepaids booked this month: release one month if this month is month one ----
    for p in computed["prepaids"]:
        if p["month_one"] > this:
            out["prepaid_months_left"][p["ref"]] = p["months"]
            tracer.event("month_end", what="prepaid not started", ref=p["ref"], month_one=p["month_one"])
            continue
        if p["month_one"] < this:
            out["review"].append({"source_id": p["ref"], "kind": "date", "message": f"month one was {p['month_one']}: "
                                  "only this month is released; earlier months need a catch-up entry"})
        release = round_cents(Decimal(p["amount_c"]) / p["months"])
        formula = f"{money(p['amount_c'])} / {p['months']} months = {money(release)} (month one {p['month_one']}, starts {p['start']})"
        tracer.event("month_end", what="prepaid release", ref=p["ref"], formula=formula)
        # The expense came from the source row's reading: the release says who read it, as the row's entry does.
        stamp(adj(f"{p['label']}, 1 of {p['months']} months", "Computation", f"{p['cite']}: {formula}")
              .dr(p["expense"], release).cr(rules["accounts"]["prepaid_expenses"], release, p["ref"]),
              readings["rows"].get(p["ref"]))
        out["prepaid_months_left"][p["ref"]] = p["months"] - 1

    # ---- electric estimate (R-10): the most recent actual bill ----
    r10 = items["R-10"]["action"]
    bills = sorted(computed["electric_bills"], key=lambda b: (b["bill_date"], b["source_id"]))
    if bills:
        basis, amount, number = f"most recent actual bill {bills[-1]['ref']} ({bills[-1]['source_id']})", \
            bills[-1]["amount_c"], bills[-1]["ref"]
    elif loaded["opening"]["accrued_electric"]:
        ref, last = sorted(loaded["opening"]["accrued_electric"].items())[-1]
        basis, amount, number = f"no bill this month: repeats the last estimate {ref}", last["amount_c"], ref
        out["review"].append({"source_id": None, "kind": "estimate", "message": f"no electric bill arrived: the estimate "
                              f"repeats {ref} ({money(amount)})"})
    else:
        basis = None
    if basis:
        m = BILL_MONTH_REF.match(number)
        ref = f"{m.group(1)}-{month.end.month:02d}{month.end.year % 100:02d}" if m else f"electric {this}"
        formula = f"estimate for {this} = {basis} {money(amount)}"
        tracer.event("month_end", what="electric estimate", ref=ref, formula=formula)
        adj("Electric estimate", "Computation", f"R-10: {formula}").dr(r10["expense"], amount).cr(r10["accrued"], amount, ref)

    for e in out["entries"]:
        if e.imbalance():
            raise AssertionError(f"{e.source_id} does not balance")  # a bug here, never a data problem
    out["entries"] = [e.as_dict() for e in out["entries"]]
    return out


def closing_state(month, opening, entries, prepaid_months_left, rules):
    """Roll the opening state forward with this month's entries (internal, cents). Returns the Open Items
    the next month opens from: {"as_of", list items {ref: cents}, "prepaid_months_left", balances in cents,
    "problems": [...]}. Lists drop references that closed at zero."""
    acc = rules["accounts"]
    out = {"as_of": month.end.isoformat(), "problems": []}
    lines = [ln for e in entries for ln in e["lines"]]
    for item, (name, side) in SUBLEDGERS.items():
        account = acc[name]
        bal = defaultdict(int)
        for ref, it in opening[item].items():
            bal[norm_bill_number(ref) if item == "open_bills" else ref] += it["amount_c"]
        for ln in lines:
            if ln["account"] != account:
                continue
            if not ln["ref"]:
                out["problems"].append(f"a line on {account} has no reference, so {item} cannot be rolled forward")
                continue
            bal[ln["ref"]] += (ln["dr_c"] - ln["cr_c"]) if side == "debit" else (ln["cr_c"] - ln["dr_c"])
        out[item] = {r: c for r, c in sorted(bal.items()) if c}
        out["problems"] += [f"{item} {r} is {money(c)}: below zero (paid or released twice?)" for r, c in out[item].items() if c < 0]
    out["prepaid_months_left"] = {r: prepaid_months_left.get(r) for r in out["prepaids"]}
    for key, (name, side) in BALANCES.items():
        account = acc[name]
        moved = sum((ln["dr_c"] - ln["cr_c"]) if side == "debit" else (ln["cr_c"] - ln["dr_c"])
                    for ln in lines if ln["account"] == account)
        out[key] = opening[key] + moved
    return out


# ---------- tie to Open Items at the close ----------

# Closing-state items in report order: the Open Items lists, then the single balances.
ROLLFORWARD_ITEMS = tuple(SUBLEDGERS) + tuple(BALANCES)


def closing_open_items(month, csv_dir):
    """The Open Items state dated month.closing_as_of, read with load's own parser."""
    return opening_state(dataclasses.replace(month, opening_as_of=month.closing_as_of), csv_dir)


def normalized(item, value):
    """An Open Items list ({ref: {"amount_c", ...}}) or balance as {ref: cents} / cents, bill numbers normalized."""
    if isinstance(value, dict):
        return {norm_bill_number(r) if item == "open_bills" else r: (v["amount_c"] if isinstance(v, dict) else v)
                for r, v in value.items()}
    return value


def check_rollforward(closing, expected):
    """Every closing item equals Open Items at the close: lists per reference, prepaids with months left."""
    probs = []
    for item in ROLLFORWARD_ITEMS:
        want, got = normalized(item, expected[item]), normalized(item, closing[item])
        if isinstance(want, dict):
            for ref in sorted(set(want) | set(got)):
                if want.get(ref) != got.get(ref):
                    w, g = want.get(ref), got.get(ref)
                    probs.append(f"{item} {ref}: Open Items {money(w) if w is not None else 'none'}, "
                                 f"engine {money(g) if g is not None else 'none'}")
        elif want != got:
            probs.append(f"{item}: Open Items {money(want)}, engine {money(got)}")
    for ref, item in expected["prepaids"].items():
        got = closing["prepaid_months_left"].get(ref)
        if got != item["months_left"]:
            probs.append(f"prepaids {ref}: Open Items {item['months_left']} months left, engine {got}")
    return probs
