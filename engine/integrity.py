"""Integrity checks every month's close must pass to be published, with or without an answer key.

run.py's gate runs them for every month (April adds eval.py and the roll-forward to Open Items 4/30), and
stage_eval.py grades with the same functions plus its answer-key checks, so the publish gate and the eval
cannot drift apart. Two kinds, decided with the accountant:

Engine invariants: a problem means the engine is wrong, not the inputs, so the month is not published.
  load        every CSV row is loaded or quarantined (none silently dropped), ledger keys are unique, the
              opening state equals the Open Items rows it came from
  sources     dates decide the month: a row dated after the month is deferred to its own month; a row match
              calls booked earlier is dated before the month
  duplicates  every duplicate points at a real original (a loaded row or a bill still open)
  pnl         the P&L equals what its own lines add up to (eval.golden_pnl, an independent sum)
  ledger      the closing state ties to the lines (opening + movement per account), to the bank tab and to
              the card tab; no subledger line without a reference, no reference below zero
  readings    the model was reached for every row it reads. A cache miss offline, a rejected key or a failed
              call is an outage: re-run with --read live. (A refusal or a reading still invalid after the
              re-ask is the model's answer, but no usable one: booked, next, blocks it.)
  booked      no row is missing from the books because the engine failed on it: compute's per-row failures
              (coverage "error": a refusal, a reading still invalid after the re-ask, a tag no rule covers,
              a handler that raised) and opening prepaids month end could not release (review kind "error").
              compute isolates a failing row so the rest of the close is still built and traced, but the
              month is not published until the cause is fixed and the run repeated. A row the model was
              never reached for is left to readings, so an outage is reported once.

Conditions that need a person: they publish, but only if the accountant's queue (review.json) holds them.
  review      every bank line whose settlement is flagged or short (settlement_conditions), every quarantined
              input row, and every source booked to Ask Client has a review item under its source id

The line between the two, decided with the accountant: a person's answer can resolve ambiguity, only a fix
can resolve a failure. Ambiguity is booked to Ask Client (R-14): lines on the ask_client account with a
question, so the books are whole and the accountant answers it at review; it publishes. A failure leaves a
row with no lines, so the books would be short; it blocks (booked, above). Source rows and opening
prepaids follow the same line:
  Ask Client  read as unknown or below high confidence (a prepaid's release goes to 1900), and the one
              judgment the rules leave open (equipment under C-10's threshold: expense it, and where?).
  Blocks      refused, still invalid after the re-ask, or never reached (readings); read as a tag that no
              rule, correction or tag default gives an account, or an annual plan or prepaid whose tag has
              no expense account (a rules.json gap); a handler that raised.
              An invoice or payout is the exception: its document books it, and the unread message is
              flagged for the accountant (resolve's read_flags).

Reads:  data/csv/ (row counts and Open Items, for load), the stage outputs (run.run_stages). Writes nothing.
Run:    imported by engine/run.py (gate) and engine/stage_eval.py. Tested by engine/tests/test_integrity.py.
"""
from collections import Counter, defaultdict

from common import cents, money, read_table
from eval import diff_pnl, golden_pnl
from load import OPEN_ITEM_BALANCES, OPEN_ITEM_LISTS, TRANSACTION_KINDS, document_date
from month_end import BALANCES, SUBLEDGERS

# Check names in report order (run.py's gate puts "hard" first).
INTEGRITY_CHECKS = ("load", "sources", "duplicates", "pnl", "ledger", "readings", "booked", "review")
ASK_CLIENT = "Ask Client"   # the Decided By label of R-14 lines (one of rules.json decided_by_values)
# The coverage state (checks.COVERAGE_STATES) and review kind compute and month_end give a row the engine
# failed on: compute.Computer's ComputeError handler sets both; month_end queues a prepaid it could not
# release (no usable reading, or a tag with no expense account).
ENGINE_ERROR = "error"


def all_rows(loaded):
    """{id: row} over every transaction tab of a loaded month."""
    return {r["id"]: r for k in TRANSACTION_KINDS for r in loaded["rows"][k]}


# ---------- engine invariants ----------

def check_load(month, loaded, csv_dir=None):
    """No row silently dropped (tab rows = loaded + quarantined), ledger keys unique, opening state = its
    Open Items rows. A quarantined row is not a problem here: it is a condition for the accountant (review)."""
    probs = []
    for kind in TRANSACTION_KINDS + ("messages",):
        in_csv = len(read_table(month.tab_file(kind), csv_dir=csv_dir))
        rows = loaded["messages"] if kind == "messages" else loaded["rows"][kind]
        own = sum(1 for r in rows if not r.get("carried_in_from"))
        held = sum(1 for q in loaded["quarantined"] if q["kind"] == kind and q["source_tab"] == month.source_tab(kind))
        if own + held != in_csv:
            probs.append(f"{month.tab_file(kind)}: {in_csv} rows in the tab, {own} loaded + {held} quarantined")
    for sid, n in Counter(loaded["source_ids"]).items():
        if n > 1:
            probs.append(f"{sid}: ledger key loaded {n} times")
    # Opening: per Open Items type, the raw CSV amounts must add up to what load put in the state.
    raw = defaultdict(int)
    for r in read_table(month.opening_tab, csv_dir=csv_dir):
        if r["As Of"] == month.opening_as_of:
            raw[r["Type"]] += cents(r["Amount"])
    o = loaded["opening"]
    for typ, key in OPEN_ITEM_LISTS.items():
        got = sum(i["amount_c"] for i in o[key].values())
        if got != raw.get(typ, 0):
            probs.append(f"opening {key}: Open Items {money(raw.get(typ, 0))}, loaded {money(got)}")
    for typ, key in OPEN_ITEM_BALANCES.items():
        if o[key] != raw.get(typ, 0):
            probs.append(f"opening {key}: Open Items {money(raw.get(typ, 0))}, loaded {money(o[key])}")
    return probs


def check_sources(month, outs):
    """Dates decide the month (CLAUDE.md): a row dated after the month is deferred to its own month (W-1050's
    ship date, B-515's received date); a row match calls booked earlier is dated before the month."""
    probs = []
    recs, cov = outs["matched"]["rows"], outs["coverage"]
    for sid, row in all_rows(outs["loaded"]).items():
        rec, state = recs.get(sid, {}), (cov.get(sid) or {}).get("state")
        d = document_date(row)
        if rec.get("booked_earlier") and d >= month.start:
            probs.append(f"{sid}: match says booked in {rec['booked_earlier']}, but it is dated {d}")
        if d > month.end:
            want = f"{d.year}-{d.month:02d}"
            if state != "deferred" or cov[sid].get("month") != want:
                probs.append(f"{sid}: dated {d}, must be deferred to {want}; coverage is {state!r}")
    return probs


def check_duplicates(loaded, matched):
    """Every duplicate points at a real original: a loaded row or a bill still open from last month."""
    rows, open_bills = all_rows(loaded), loaded["opening"]["open_bills"]
    return [f"{sid}: duplicate of {rec['duplicate_of']}, which is neither loaded nor an open bill"
            for sid, rec in matched["rows"].items()
            if rec.get("duplicate_of") and rec["duplicate_of"] not in rows and rec["duplicate_of"] not in open_bills]


def check_pnl(lines, pnl):
    """The P&L equals what its own lines add up to (eval.golden_pnl, an independent sum of the same lines)."""
    own = golden_pnl(lines)
    return [f"{label}: the lines add up to {money(e) if e is not None else 'none'}, the P&L says "
            f"{money(g) if g is not None else 'none'}"
            for label, e, g in diff_pnl({int(k): cents(v) for k, v in own["lines"].items()},
                                        {k: cents(v) for k, v in own["totals"].items()}, pnl)]


def check_ledger(outs, rules):
    """The closing state ties to the lines and to the bank and card tabs:
    per Open Items type, closing = opening + the lines' movement on its account; no subledger line without a
    reference and no reference below zero (closing_state's own problems); checking = opening + every bank row;
    card = opening + every charge - card payments. The last two need no entry, so they catch a dropped row."""
    acc = rules["accounts"]
    loaded, lines, closing = outs["loaded"], outs["lines"], outs["closing"]
    o = loaded["opening"]
    probs = list(closing["problems"])
    for item, (name, side) in list(SUBLEDGERS.items()) + list(BALANCES.items()):
        a = acc[name]
        moved = sum((cents(ln["debit"]) - cents(ln["credit"])) * (1 if side == "debit" else -1)
                    for ln in lines if int(ln["account"]) == a)
        start = sum(i["amount_c"] for i in o[item].values()) if item in SUBLEDGERS else o[item]
        end = sum(closing[item].values()) if item in SUBLEDGERS else closing[item]
        if start + moved != end:
            probs.append(f"{item}: opening {money(start)} + lines on {a} {money(moved)} = {money(start + moved)}, "
                         f"closing state says {money(end)}")
    bank_total = o["checking_c"] + sum(k["amount_c"] for k in loaded["rows"]["bank"])
    if bank_total != closing["checking_c"]:
        probs.append(f"checking: opening + bank tab = {money(bank_total)}, books say {money(closing['checking_c'])}")
    card_paid = sum(-k["amount_c"] for k in loaded["rows"]["bank"]
                    if outs["matched"]["rows"].get(k["id"], {}).get("pattern") == "card_payment")
    card_total = o["card_c"] + sum(c["amount_c"] for c in loaded["rows"]["card"]) - card_paid
    if card_total != closing["card_c"]:
        probs.append(f"card: opening + card tab - payments = {money(card_total)}, books say {money(closing['card_c'])}")
    return probs


def check_reached(readings):
    """The model was reached for every row it reads (readings.read_month "unreached"): an outage is re-run
    with --read live, never published as a month of Ask Client lines."""
    return [f"{sid}: the model was never reached for it (no cached answer offline, a rejected key or a failed "
            "call); re-run with --read live" for sid in readings.get("unreached", [])]


def check_booked(outs):
    """No row is missing from the books because the engine failed on it. compute isolates a failing row
    (coverage "error" plus a review item of kind "error") and month end queues a prepaid it could not release
    (kind "error"), so the rest of the close is still built and traced; but the books would be short of that
    row, and the portal cannot book a line, so the month is not published. One problem per row, with the
    engine's own message. A row booked to Ask Client is not one of these: it has lines (see the header).
    A row the model was never reached for is left to check_reached: an outage is reported once, under
    readings, with its own fix (re-run live), not again here for every row it left unbooked."""
    outage = set(outs["readings"].get("unreached", []))
    why = {}
    for sid, cov in outs["coverage"].items():
        if cov.get("state") == ENGINE_ERROR:
            why.setdefault(sid, cov.get("error") or "no reason recorded")
    for r in outs["review"]:
        if r["kind"] == ENGINE_ERROR:
            why.setdefault(r["source_id"], r["message"])
    return [f"{sid}: the engine could not book it ({msg}); a month is never published with a row missing from "
            "its books: fix the cause and re-run" for sid, msg in sorted(why.items()) if sid not in outage]


# ---------- conditions that need a person ----------

def settlement_conditions(loaded, matched):
    """Bank lines whose settlement needs a person: [(bank id, problem)]. A flag from match (a reference that
    did not resolve, a partial payment); documents named on the line that do not add up to it; a document
    settled for less or more than it is (each document is checked on its allocation of the payment)."""
    out = []
    for k in loaded["rows"]["bank"]:
        rec = matched["rows"].get(k["id"], {})
        got = rec.get("settles", [])
        out += [(k["id"], f"flagged: {f}") for f in rec.get("flags", [])]
        total = rec.get("settlement")
        if got and (total is None or total["bank_c"] != k["amount_c"] or not total["matches"]):
            out.append((k["id"], f"bank shows {money(k['amount_c'])}, the documents it names come to "
                                 f"{money(total['documents_c']) if total else 'no total'}"))
        out += [(k["id"], f"{money(s['allocated_c'] or 0)} applied to {s['ref']}, but it is {money(s['expected_c'])}")
                for s in got if not s["matches"]]
    return out


def check_review(outs):
    """Every condition that needs a person is in the accountant's queue (outs["review"], review.json) under its
    source id: flagged or short settlements (by bank line), quarantined rows, and sources booked to Ask Client
    (R-14: an unknown or a reading below high confidence; equipment under C-10's threshold; a month-end
    prepaid release, under its ADJ id). Missing one would publish a month whose problem nobody is asked to
    look at."""
    queued = {r["source_id"] for r in outs["review"]}
    need = {}
    for sid, problem in settlement_conditions(outs["loaded"], outs["matched"]):
        need.setdefault(sid, f"settlement: {problem}")
    for q in outs["loaded"]["quarantined"]:
        need.setdefault(q["id"], f"quarantined: {'; '.join(q['problems'])}")
    for ln in outs["lines"]:
        if ln["decided_by"] == ASK_CLIENT:
            need.setdefault(ln["source_id"], "booked to Ask Client")
    return [f"{sid}: {why}, but it is not in the review queue" for sid, why in sorted(need.items()) if sid not in queued]


def integrity_problems(month, outs, rules, csv_dir=None):
    """Every integrity check on one month's stage outputs: {check: [problem]} in INTEGRITY_CHECKS order."""
    checks = {
        "load": check_load(month, outs["loaded"], csv_dir),
        "sources": check_sources(month, outs),
        "duplicates": check_duplicates(outs["loaded"], outs["matched"]),
        "pnl": check_pnl(outs["lines"], outs["pnl"]),
        "ledger": check_ledger(outs, rules),
        "readings": check_reached(outs["readings"]),
        "booked": check_booked(outs),
        "review": check_review(outs),
    }
    return {c: checks[c] for c in INTEGRITY_CHECKS}
