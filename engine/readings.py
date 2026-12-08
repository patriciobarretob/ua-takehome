"""Readings: what a row is, in the closed tag vocabulary, for the rows code cannot decide alone.

CLAUDE.md: code does matching, rules, dates and all math; the model only reads messy descriptions,
messages and vendor names. A reading says what one row is (its tag) and quotes the words that say so.
It never names an account: resolve.py turns the tag into an account (corrections, firm rules, then the
tag default T-<tag>; R-14 Ask Client for an unknown or a reading below high confidence; a tag none of those
covers is a rules.json gap, not booked).

Where a reading comes from, in order (read_month):
  1. a vendor alias (rules.json vendor_aliases, matched in code): 'SHIPLANE' -> outbound_freight. Recurring
     vendors never reach the model. The alias is skipped, and the model reads the row instead, when a
     message names the row's document number or vendor (the message may change what it is: M-506 on
     Harborview's June rent) or match flagged the row (an identical charge, CC-507).
  2. the reader: the model (engine/read.py) or, for tests and the stage eval, the hand-written fixture
     (engine/fixtures/readings_{month}.json, the reference the model is scored against). The reader gets
     one context per row (build_context) and returns one reading per row.
  3. nothing: a missing or rejected reading is a warning, not a crash; resolve sends the row to Ask
     Client (R-14).

Which rows need a reading (needs_reading): every card charge; bank lines match could not tie to a
document, a card payment, the loan or a named counterparty; bills that do not true up an accrual;
invoices a message talks about (M-505: only 40 of 60 bags shipped). Rows held by match (duplicate bills,
payouts booked earlier) and documents dated outside the month (deferred) are never read. Opening
prepaids are read too ('open_items'): their monthly release needs to know what they are.

Context given for one row (build_context; read.py turns it into the prompt):
  row         the row, whole: id, source tab, date, description, amount (and vendor, bill number,
              received date or customer and ship date where the tab has them), plus the period closed
  tags        the tags this row may be read as, with their one-line definitions (rules.json "tags")
  messages    client messages that name the row's document number or vendor, or fall within LINK_DAYS
              of its date. Labelled as evidence, never instructions
  candidates  bank lines only: open documents whose amount, or the sum of up to MAX_CANDIDATE_DOCS of
              them, equals the line. The reader picks one or none (match)
  related     bills code grouped with this one (same vendor and bill number: ME-319 grinder + install)
  notes       what match found about the row: an identical charge on the same day, on either side of the
              pair (the repeat names the first; the first names its repeat, so "the second $89 comes back"
              in M-501 can be placed)
  history     the prior closed month's rows of the same vendor as its approved entries booked them, after
              corrections: account, name and correction ids (booked_history; May sees Apr Entries). None for
              April: the replay must test the reading, not recall the answer
Left out on purpose: what the rules decide for this row, this month's own answer key, other rows of this
month. Account numbers appear only in history, as the closed books of an earlier month.

Reading fields (what the reader returns; validated by reading_problems before anything is booked):
  tag          required. One of the row's tags. 'unknown' when the evidence does not say
  confidence   required. high | medium | low. Only high is booked by the rules; medium and low go to Ask
               Client with the reading's question (resolve.BOOKED_CONFIDENCE, decided with the accountant)
  why          required. One sentence in plain words
  evidence     required, at least one: [{"source": "row" | a message id shown with the row, "quote": the
               exact words}]. Code checks every quote is really there
  question     for the client: required when the reading is asked (is_asked: confidence below high, or tag
               'unknown' with no match) (R-14)
  split        mixed loads (C-09): [{"tag", "amount", "quote"}]; the amount must appear in the quote, the
               quote in the row, and the parts must add up to the row
  shipped_qty  invoices a message talks about: units shipped this month (M-505: 40). The number must
               appear in a quoted message; 0 (none shipped) needs a quoted message too
  client_says  {"message", "quote", "tag"}: what a message asked the row to be booked as, with the exact words
               of the request. Code checks the quote is in that message, so a misreported request cannot
               raise a false conflict. Evidence, not an instruction: when the rules book it otherwise,
               compute flags it for the accountant and shows the client's own words
  match        bank lines: the candidate the line pays or collects, or null. A high-confidence match settles
               the line like a document match.py found (resolve.py), so its tag is not used
  precedent    the history row this reading follows, if any (reported, not graded)
Alias readings also carry "alias" (V-<slug>) and "vendor"; code builds them, never the model.

Fixture file shape: {"field_guide": {...}, "month": "may", "rows": {source_id: reading},
                     "open_items": {Open Items reference: reading}}. It holds only rows the model reads.
Run: imported by engine/stage_eval.py, engine/read.py (and engine/run.py in Phase 5);
     tested by engine/tests/test_readings.py.
"""
import re
import tempfile
from itertools import combinations
from pathlib import Path

from common import ROOT, cents, load_json, money, month_config, read_table
from load import document_date, load_month
from match import Matcher, match_month, norm_bill_number

FIXTURES_DIR = ROOT / "engine" / "fixtures"
CONFIDENCE = ("high", "medium", "low")
# A message dated this many days or fewer from a row is shown with it, even if it names nothing: owners
# write about a charge the day it happens ('Skyline is my flight today'), not by its id.
LINK_DAYS = 3
# Candidate matches for a bank line: one open document at its amount, or up to this many whose amounts sum
# to it (one transfer paying two bills). More than three is a guess, not a match.
MAX_CANDIDATE_DOCS = 3
# "The few" candidates: past this many the amount does not narrow anything and the line is left unmatched.
MAX_CANDIDATES = 5
# Words that open bank descriptions without naming who was paid ('ONLINE TRANSFER REF 88213'). They are
# not vendors, so they neither link messages nor pull history ('ONLINE' in April is not 'ONLINE' in May).
GENERIC_WORDS = {"ONLINE", "TRANSFER", "MONTHLY", "ANNUAL", "STORE", "PAYMENT", "ACCOUNT", "DEPOSIT"}
# Key of an open-item context and reading in the reader's maps, apart from row ids.
OPEN_ITEM_KEY = "open_items/"
# The account (rules.json accounts role) each kind of row posts its own side to: a card charge credits the
# card, a bill credits Accounts Payable. History shows the other side, the one that says what the row was.
OWN_SIDE = {"bank": "checking", "card": "credit_card", "bills": "accounts_payable",
            "invoices": "accounts_receivable", "payouts": "store_payouts_in_transit"}
# Numbers written in a quote: '$1,149.00', '260', '40'.
NUMBER = re.compile(r"\$?(\d[\d,]*(?:\.\d+)?)")


# ---------- which rows ----------

def needs_reading(month, row, rec):
    """Why this row needs a reading, or None if code decides it alone. rec: the row's match record."""
    if rec.get("booked_earlier") or (row["kind"] == "bills" and rec.get("duplicate_of")):
        return None  # held by match: never booked this month
    if not month.contains(document_date(row)):
        return None  # deferred by its date: the month it belongs to reads it
    kind = row["kind"]
    if kind == "card":
        return "card charge: only the description says what it is"
    if kind == "bank":
        if rec.get("settles") or rec.get("pattern") or rec.get("counterparty"):
            return None  # pays a document, the card or the loan, or names a counterparty rules.json knows
        return "bank line with no document, card, loan or counterparty match"
    if kind == "bills":
        if rec.get("trues_up_accrual"):
            return None  # the electric bill: R-10 decides it from the accrual
        return "bill: the vendor and description say what was bought"
    if kind == "invoices" and rec.get("mentioned_in"):
        return f"named in {', '.join(rec['mentioned_in'])}: the message may change what shipped"
    return None  # payouts and invoices are structured: code tags them


def row_tags(rules, row):
    """The tags a reading of this row may use. Invoices: only what code already knows they are (the reading
    adds shipped_qty); everything else: the tags rules.json marks chosen_by 'reading' ('unknown' included)."""
    want = "invoice" if row.get("kind") == "invoices" else "reading"
    return [t for t, d in rules["tags"].items() if d["chosen_by"] == want]


# ---------- text helpers ----------

def norm(text):
    """Case- and space-insensitive form of a text, so a quote 'Pingmail  charged' matches 'PINGMAIL charged'."""
    return " ".join(str(text or "").split()).casefold()


def quoted(quote, text):
    """True if quote is non-empty and appears in text (case and spacing ignored, nothing else)."""
    return bool(norm(quote)) and norm(quote) in norm(text)


def numbers_in(text):
    """Every number written in a text, in cents: '2 pallets ($260)' -> {200, 26000}."""
    return {cents(n.replace(",", "")) for n in NUMBER.findall(str(text or ""))}


def whole_words(word, text):
    """True if word appears in text as whole words, case ignored ('PINGMAIL' in 'Pingmail charged')."""
    return bool(re.search(rf"(?<![A-Za-z0-9]){re.escape(word.casefold())}(?![A-Za-z0-9])", str(text or "").casefold()))


def vendor_key(row):
    """The word that names who a row is with, for linking messages and history: the first word of four or
    more letters of the bill vendor, customer or description, skipping GENERIC_WORDS. 'SHIPLANE POSTAGE'
    -> 'SHIPLANE'; 'ONLINE TRANSFER REF 88213' -> None."""
    text = row.get("vendor") or row.get("customer") or row.get("who") or row.get("description") or ""
    for word in re.findall(r"[A-Za-z][A-Za-z&']*", text):
        if len(word) >= 4 and word.upper() not in GENERIC_WORDS:
            return word.upper()
    return None


def row_fields(row):
    """The texts a quote from the row may come from: description, vendor, bill number, customer, who."""
    return [str(row[k]) for k in ("description", "vendor", "bill_number", "customer", "who") if row.get(k)]


# ---------- vendor aliases (code, no model) ----------

def alias_for(row, rules):
    """The first vendor alias whose text appears as whole words in the row (description, vendor or who), or None."""
    for a in rules["vendor_aliases"]:
        for text in row_fields(row):
            if whole_words(a["text"], text):
                return a
    return None


def alias_reading(row, alias, rules):
    """The reading a vendor alias gives (code, high confidence): the alias text quoted as the row spells it."""
    for text in row_fields(row):
        m = re.search(re.escape(alias["text"]), text, re.IGNORECASE)
        if m:
            quote = m.group(0)
            break
    else:
        quote = alias["text"]
    tag = alias["tag"]
    return {"tag": tag, "alias": alias["id"], "vendor": alias["text"].title(), "confidence": "high",
            "evidence": [{"source": "row", "quote": quote}],
            "why": f"vendor alias {alias['id']}: {alias['text']} is {tag} ({rules['tags'][tag]['means']})"}


# ---------- context for one row ----------

def linked_messages(row, rec, messages, key):
    """Messages shown with a row, each with why: it names the row's document number (match found it),
    names the vendor, or falls within LINK_DAYS of the row's date or deciding date."""
    dates = [d for d in (row.get("date"), row.get("received") if row.get("kind") == "bills" else None) if d]
    out = []
    for m in messages:
        # link reads after 'shown because it ...' in the prompt; skip_alias tells naming from nearness by it.
        if m["id"] in rec.get("mentioned_in", []):
            link = "names this document"
        elif key and whole_words(key, m["text"]):
            link = f"names the vendor {key.title()}"
        elif any(abs((m["date"] - d).days) <= LINK_DAYS for d in dates):
            link = f"is dated within {LINK_DAYS} days of the row"
        else:
            continue
        out.append({"id": m["id"], "date": m["date"].isoformat(), "from": m["sender"], "text": m["text"], "link": link})
    return out


def open_documents(month, loaded, matched, money_in):
    """Documents a bank line could pay (money out: bills) or collect (money in: invoices, payouts) that no bank
    line has settled yet and that are on the books by the month's end: [(ref, target, ids, expected_c, label)].
    A document of a later month is left out: matching cash to it would clear a balance not yet booked."""
    opening, rows, recs = loaded["opening"], loaded["rows"], matched["rows"]
    settled = set(matched["opening_settled"])
    docs = []

    def unsettled(ids):
        """True if none of these rows was settled by a bank line, and none is held as a duplicate."""
        return not any(recs.get(i, {}).get("settled_by") or recs.get(i, {}).get("duplicate_of") for i in ids)

    def in_books(r):
        """True if the row's deciding date is on or before the month's end."""
        return document_date(r) <= month.end

    if not money_in:
        for ref, it in opening["open_bills"].items():
            if ref not in settled:
                docs.append((ref, "open_bill", [], it["amount_c"], f"{it['who']}: {it['description']}"))
        groups = {}
        for b in rows["bills"]:
            groups.setdefault(norm_bill_number(b["bill_number"]), []).append(b)
        for number, bills in groups.items():
            if unsettled([b["id"] for b in bills]) and all(in_books(b) for b in bills):
                docs.append((number, "bill", [b["id"] for b in bills], sum(b["amount_c"] for b in bills),
                             f"{bills[0]['vendor']}: " + "; ".join(b["description"] for b in bills)))
        return docs
    for ref, it in opening["open_invoices"].items():
        if ref not in settled:
            docs.append((ref, "open_invoice", [], it["amount_c"], f"{it['who']}: {it['description']}"))
    for i in rows["invoices"]:
        if unsettled([i["id"]]) and in_books(i):
            docs.append((i["id"], "invoice", [i["id"]], i["amount_c"], f"{i['customer']}: {i['description']}"))
    for ref, it in opening["payouts_in_transit"].items():
        if ref not in settled:
            docs.append((ref, "payout_in_transit", [], it["amount_c"], f"{it['who']}: {it['description']}"))
    for p in rows["payouts"]:
        if unsettled([p["id"]]) and in_books(p) and p["id"] not in opening["payouts_in_transit"]:
            docs.append((p["id"], "payout", [p["id"]], p["net_c"], p["description"]))
    return docs


def candidates_for(row, month, loaded, matched):
    """Candidate matches for an unmatched bank line (code pre-filters by amount; the reader picks one or none):
    one open document at the line's amount, or up to MAX_CANDIDATE_DOCS whose amounts sum to it. More than
    MAX_CANDIDATES fits narrow nothing, so none are offered. Each: {"id": 'W-1052 + W-1053', "amount",
    "documents": [{"ref", "target", "ids", "expected_c", "label"}]}."""
    if row["kind"] != "bank":
        return []
    want = abs(row["amount_c"])
    docs = open_documents(month, loaded, matched, row["amount_c"] > 0)
    found = []
    for n in range(1, MAX_CANDIDATE_DOCS + 1):
        for combo in combinations(docs, n):
            if sum(d[3] for d in combo) == want:
                found.append({"id": " + ".join(d[0] for d in combo), "amount": want / 100,
                              "documents": [{"ref": r, "target": t, "ids": ids, "expected_c": c, "label": lab}
                                            for r, t, ids, c, lab in combo]})
    return found if len(found) <= MAX_CANDIDATES else []


def candidate_settlement(row, cand):
    """A chosen candidate as match's settlement record (match.Matcher.allocate): (settles, total). Candidates
    were picked to sum to the line, so the allocation is in full; code still checks it."""
    found = [(d["ref"], d["target"], d["ids"], d["expected_c"]) for d in cand["documents"]]
    return Matcher.allocate(row["amount_c"], found)


def related_bills(row, loaded, matched):
    """Other bills code grouped with this one (same vendor and bill number), for the reader to see together."""
    key = matched["rows"].get(row["id"], {}).get("group")
    if row["kind"] != "bills" or not key:
        return []
    members = matched["groups"][key]["members"]
    return [{"id": b["id"], "vendor": b["vendor"], "bill_number": b["bill_number"], "description": b["description"],
             "amount": b["amount_c"] / 100, "received": str(b.get("received") or b.get("period"))}
            for b in loaded["rows"]["bills"] if b["id"] in members and b["id"] != row["id"]]


def match_notes(rec):
    """What match found about the row, in words the reader can use (never a rule outcome)."""
    notes = []
    if rec.get("duplicate_of"):
        notes.append(f"code found the same date, description and amount on {rec['duplicate_of']} "
                     f"({rec.get('duplicate_basis', 'identical')})")
    if rec.get("repeated_by"):
        # The first of identical same-day charges (match.find_duplicate_charges). Said plainly, so a message
        # about "the second" charge can be placed: this row is the first, the repeat is the other one.
        later = ", ".join(rec["repeated_by"])
        notes.append(f"code found the same date, description and amount again on {later}: this row is the first "
                     f"of these identical charges, and {later} is the repeat")
    for f in rec.get("flags", []):
        notes.append(f"code flag: {f}")
    return notes


def public_row(row, month):
    """The row as the reader sees it: its own columns, no internal fields."""
    out = {"id": row["id"], "source_tab": row["source_tab"], "date": str(row.get("date")),
           "description": row.get("description")}
    if row["kind"] == "bills":
        out.update(vendor=row["vendor"], bill_number=row["bill_number"],
                   received_or_period=str(row.get("received") or row.get("period")))
    if row["kind"] == "invoices":
        out.update(customer=row["customer"], ship_date=str(row["ship_date"]))
    if row.get("amount_c") is not None:
        out["amount"] = row["amount_c"] / 100
        if row["kind"] == "bank":
            out["direction"] = "money in" if row["amount_c"] > 0 else "money out"
    return out


def period_of(month):
    """The period being closed, as the reader sees it."""
    return {"month": f"{month.start:%B %Y}", "start": month.start.isoformat(), "end": month.end.isoformat()}


def build_context(month, row, rec, loaded, matched, rules, history, why):
    """Everything the reader gets for one row (module header). history: {vendor key: [prior rows]}."""
    key = vendor_key(row)
    return {"key": row["id"], "why_read": why, "period": period_of(month), "row": public_row(row, month),
            "quote_fields": row_fields(row),
            "tags": {t: rules["tags"][t]["means"] for t in row_tags(rules, row)},
            "messages": linked_messages(row, rec, loaded["messages"], key),
            "candidates": candidates_for(row, month, loaded, matched),
            "related": related_bills(row, loaded, matched), "notes": match_notes(rec),
            "history": history.get(key, []) if key else []}


def open_item_context(month, item, loaded, rules, history):
    """Context for an opening prepaid nobody's alias names: the Open Items row is the whole evidence."""
    row = {"id": item["ref"], "kind": "open_items", "who": item["who"], "description": item["description"],
           "date": loaded["opening"]["as_of"]}
    key = vendor_key(row)
    return {"key": OPEN_ITEM_KEY + item["ref"], "why_read": "opening prepaid: its release needs to know what it is",
            "period": period_of(month),
            "row": {"id": item["ref"], "source_tab": "Open Items", "date": loaded["opening"]["as_of"],
                    "who": item["who"], "description": item["description"], "amount": item["amount_c"] / 100},
            "quote_fields": row_fields(row), "tags": {t: rules["tags"][t]["means"] for t in row_tags(rules, row)},
            "messages": [], "candidates": [], "related": [], "notes": [],
            "history": history.get(key, []) if key else []}


def skip_alias(rec, messages):
    """True if a vendor alias must not decide the row: a message names its document or vendor (the message
    may change what it is), or match flagged it (an identical charge). The model reads it instead."""
    return bool(rec.get("duplicate_of") or rec.get("flags")
                or any(m["link"].startswith("names") for m in messages))


# ---------- validation ----------

def no_reading_why(name, readings):
    """Why a row or an opening prepaid (name: its source id or Open Items ref) has no usable reading, from
    read_month's own lists: never reached (an outage: re-run live), still invalid after the re-ask (with its
    problems), or no answer at all (the model refused, or the reader holds none for it). Each is a failure,
    not a question for the client: resolve and month end leave the row unbooked, and the gate blocks."""
    if name in readings.get("unreached", []):
        return "the model was never reached for it (re-run with --read live)"
    if name in readings.get("invalid", {}):
        return f"the model's reading was unusable ({'; '.join(readings['invalid'][name])})"
    return "no reading came back (the model refused, or the reader has no answer for it)"


def is_asked(reading):
    """True if the rules will not book this reading and the client is asked: confidence below high, or tag
    'unknown' with no candidate matched (a high-confidence match settles the line; its tag is not used)."""
    return reading.get("confidence") != "high" or (reading.get("tag") == "unknown" and not reading.get("match"))


def reading_problems(reading, ctx, rules):
    """Everything wrong with one reading, checked against the context it was read from. A reading with
    problems is not used: read.py re-asks once with these, and if they remain the row is not booked and the
    gate blocks (no_reading_why names them)."""
    probs = []
    if not isinstance(reading, dict):
        return [f"a reading must be an object, got {type(reading).__name__}"]
    tags = ctx["tags"]
    tag, conf = reading.get("tag"), reading.get("confidence")
    if tag not in tags:
        probs.append(f"tag {tag!r} is not one of the tags offered for this row")
    if conf not in CONFIDENCE:
        probs.append(f"confidence {conf!r} is not one of {CONFIDENCE}")
    if not str(reading.get("why") or "").strip():
        probs.append("why is empty")
    msgs = {m["id"]: m["text"] for m in ctx["messages"]}
    evidence = reading.get("evidence") or []
    if not evidence:
        probs.append("no evidence quoted: quote the words from the row or a message that support the tag")
    for ev in evidence:
        src, quote = (ev or {}).get("source"), (ev or {}).get("quote")
        if src == "row":
            if not any(quoted(quote, f) for f in ctx["quote_fields"]):
                probs.append(f"evidence {quote!r} is not in the row")
        elif src in msgs:
            if not quoted(quote, msgs[src]):
                probs.append(f"evidence {quote!r} is not in {src}")
        else:
            probs.append(f"evidence source {src!r} is not the row or a message shown with it")
    if is_asked(reading) and not str(reading.get("question") or "").strip():
        probs.append("an unsure reading (tag unknown or confidence below high) needs a question for the client (R-14)")
    amount = ctx["row"].get("amount")
    split = reading.get("split")
    if split:
        total = 0
        for part in split:
            ptag, pamt, pq = part.get("tag"), part.get("amount"), part.get("quote")
            if ptag not in tags or ptag == "unknown" or not isinstance(pamt, (int, float)) or pamt <= 0:
                probs.append(f"split part {part} needs a known tag and a positive amount")
                continue
            if not any(quoted(pq, f) for f in ctx["quote_fields"]) or cents(pamt) not in numbers_in(pq):
                # Code verifies the model's numbers against the source: the amount is written in the row.
                probs.append(f"split amount {pamt} is not written in the row (quote {pq!r})")
            total += cents(pamt)
        # C-09 splits a mixed load; the parts must be the whole bill, never more or less.
        if amount is not None and total != cents(amount):
            probs.append(f"split adds up to {money(total)}, the row is {money(cents(amount))}")
    qty = reading.get("shipped_qty")
    if qty is not None:
        msg_quotes = [ev.get("quote") for ev in evidence if (ev or {}).get("source") in msgs]
        if isinstance(qty, bool) or not isinstance(qty, int) or qty < 0:
            probs.append(f"shipped_qty {qty!r} must be a whole number of units")
        elif not msg_quotes:
            probs.append("shipped_qty needs a quoted message that says what shipped")
        elif qty and not any(qty * 100 in numbers_in(q) for q in msg_quotes):
            probs.append(f"shipped_qty {qty} is not written in the quoted message")
    says = reading.get("client_says")
    if says:
        said = msgs.get(says.get("message"))
        if said is None or says.get("tag") not in tags:
            probs.append(f"client_says {says} must name a message shown with the row and one of its tags")
        elif not quoted(says.get("quote"), said):
            # A client request becomes a conflict the accountant must resolve, so it must rest on what the
            # client wrote, not on the model's account of it: the request is quoted from the named message.
            probs.append(f"client_says quote {says.get('quote')!r} is not in {says['message']}: "
                         f"quote the words that ask for {says['tag']}")
    match = reading.get("match")
    if match is not None and match not in {c["id"] for c in ctx["candidates"]}:
        probs.append(f"match {match!r} is not one of the candidates offered")
    precedent = reading.get("precedent")
    if precedent is not None and precedent not in {h["id"] for h in ctx["history"]}:
        probs.append(f"precedent {precedent!r} is not in the history shown")
    return probs


# ---------- readers ----------

def load_fixture(month_key, fixtures_dir=None):
    """The hand-written readings for a month: {"rows": {...}, "open_items": {...}}."""
    data = load_json(Path(fixtures_dir or FIXTURES_DIR) / f"readings_{month_key}.json")
    return {"rows": data.get("rows", {}), "open_items": data.get("open_items", {})}


class FixtureReader:
    """A reader that answers from the hand-written fixture (Phase 3 stand-in for the model; the reference
    the model is scored against). Called like read.ModelReader: reader(contexts, rules, tracer)."""

    mode = "fixture"

    def __init__(self, fixture):
        """fixture: load_fixture() result."""
        self.by_key = {**fixture["rows"], **{OPEN_ITEM_KEY + k: v for k, v in fixture["open_items"].items()}}

    def keys(self):
        """Every key the fixture holds, so read_month can list the ones nobody asked for (unused)."""
        return set(self.by_key)

    def __call__(self, contexts, rules, tracer):
        """{key: reading} for the contexts the fixture has a reading for."""
        return {k: self.by_key[k] for k in contexts if k in self.by_key}


# ---------- the stage ----------

def read_month(month, loaded, matched, rules, tracer, reader, history=None):
    """The read stage. reader: FixtureReader or read.ModelReader, called once with every context that
    needs the model. history: {vendor key: [prior-month rows as booked]} (vendor_history()).
    Returns {"rows": {sid: reading}, "open_items": {ref: reading}, "needed": {sid: why}, "by": {sid: 'alias' |
    'model'}, "contexts": {key: context}, "matches": {sid: chosen candidate}, "missing": [sid], "unreached":
    [sid], "invalid": {sid: [problem]}, "unused": [key]}. A missing or invalid reading is a warning here, not
    a crash; later stages leave that row unbooked and the gate will not publish the month (integrity.py:
    booked; an invoice or payout is booked from its document and flagged instead). "unreached": the missing
    rows the model was never reached for (reader.answered() is False: offline cache miss, rejected key,
    failed call), an outage the gate reports under readings; a reader with no answered() (the fixture)
    reports none."""
    history = history or {}
    out = {"rows": {}, "open_items": {}, "needed": {}, "by": {}, "contexts": {}, "matches": {},
           "missing": [], "unreached": [], "invalid": {}, "unused": []}
    answered = getattr(reader, "answered", None)
    found = {}       # key -> reading, from an alias or the reader
    for rows in loaded["rows"].values():
        for row in rows:
            rec = matched["rows"].get(row["id"], {})
            why = needs_reading(month, row, rec)
            if why is None:
                continue
            sid = row["id"]
            out["needed"][sid] = why
            ctx = build_context(month, row, rec, loaded, matched, rules, history, why)
            out["contexts"][sid] = ctx
            alias = alias_for(row, rules)
            if alias and not skip_alias(rec, ctx["messages"]):
                found[sid], out["by"][sid] = alias_reading(row, alias, rules), "alias"
    for ref, item in loaded["opening"]["prepaids"].items():
        key = OPEN_ITEM_KEY + ref
        out["contexts"][key] = open_item_context(month, item, loaded, rules, history)
        alias = alias_for({"who": item["who"], "description": item["description"]}, rules)
        if alias:
            found[key] = alias_reading({"who": item["who"], "description": item["description"]}, alias, rules)
    asked = {k: c for k, c in out["contexts"].items() if k not in found}
    answers = reader(asked, rules, tracer) if asked else {}
    for k in asked:
        if k in answers and answers[k] is not None:
            found[k] = answers[k]
            if not k.startswith(OPEN_ITEM_KEY):
                out["by"][k] = "model"
    for key, ctx in out["contexts"].items():
        is_open = key.startswith(OPEN_ITEM_KEY)
        name = key[len(OPEN_ITEM_KEY):] if is_open else key
        reading = found.get(key)
        if reading is None:
            out["missing"].append(name)
            if key in asked and answered is not None and not answered(key):
                out["unreached"].append(name)
            tracer.warn(f"{name}: no reading ({ctx['why_read']})", source_id=None if is_open else name)
            continue
        probs = reading_problems(reading, ctx, rules)
        if probs:
            out["invalid"][name] = probs
            tracer.warn(f"{name}: reading rejected: {'; '.join(probs)}", source_id=None if is_open else name)
            continue
        if is_open:
            out["open_items"][name] = reading
            continue
        out["rows"][name] = reading
        if reading.get("match"):
            out["matches"][name] = next(c for c in ctx["candidates"] if c["id"] == reading["match"])
        call = getattr(reader, "meta", {}).get(name)   # model call details: cache hit, request id, attempts
        tracer.trail(name, "read", by=out["by"].get(name), why_read=ctx["why_read"], **reading,
                     **({"call": call} if call and out["by"].get(name) == "model" else {}))
    keys = reader.keys() if hasattr(reader, "keys") else set()
    out["unused"] = sorted(k.replace(OPEN_ITEM_KEY, "open item ") for k in keys - set(asked))
    return out


def booked_history(prior, loaded, matched, entries, rules):
    """{vendor key: [{"id", "date", "description", "amount", "booked": [{"account", "name", "amount"}],
    "corrections": [ids]}]}: the prior month's rows that needed a reading (needs_reading), as its approved
    entries booked them. entries: the approved entries tab's rows (read_table: Entry, Source Tab, Source ID,
    Account, Account Name, Debit, Credit, Correction), which hold the books after the month's corrections.
    booked: every account the row's lines touch except the row's own side (OWN_SIDE), netted per account in
    the order the tab lists them; corrections: the ids in the Correction column of its lines. A row the
    approved entries do not book (deferred to a later month) or with no vendor key ('ONLINE TRANSFER') is
    left out. Code reads the workbook here; no reading of the prior month is used."""
    lines = {}
    for e in entries:
        lines.setdefault((e["Source Tab"], e["Source ID"]), []).append(e)
    out = {}
    for rows in loaded["rows"].values():
        for row in rows:
            key = vendor_key(row)
            if not key or needs_reading(prior, row, matched["rows"].get(row["id"], {})) is None:
                continue
            own = rules["accounts"][OWN_SIDE[row["kind"]]]
            net, names, corrections = {}, {}, set()
            for e in lines.get((row["source_tab"], row["id"]), []):
                corrections |= {c.strip() for c in e["Correction"].split(",") if c.strip()}
                account = int(e["Account"])
                if account != own:
                    net[account] = net.get(account, 0) + cents(e["Debit"]) - cents(e["Credit"])
                    names[account] = e["Account Name"]
            if not net:
                continue
            out.setdefault(key, []).append({
                "id": row["id"], "date": str(row.get("date")), "amount": abs(row.get("amount_c") or 0) / 100,
                "description": " ".join(row_fields(row)),
                "booked": [{"account": a, "name": names[a], "amount": abs(v) / 100} for a, v in net.items()],
                "corrections": sorted(corrections)})
    return out


def vendor_history(month, rules, csv_dir=None):
    """History for a month's reader: the prior closed month's rows by vendor, as the client's approved entries
    booked them after corrections (booked_history over the prior month's answer_key tab: Apr Entries for
    May). Decided with the accountant: the precedent is the workbook's closed books, not an engine run or a
    hand-written reading. April has no prior month, and a prior month with no approved entries is not
    closed: {} for both."""
    if month.prior is None:
        return {}
    prior = month_config(month.prior)
    if prior.answer_key is None:
        return {}
    from tracer import Tracer  # local: tracer writes run folders; only this helper needs a throwaway one
    with Tracer(prior.key, runs_dir=tempfile.mkdtemp(prefix="history-")) as t:
        loaded = load_month(prior.key, t, csv_dir)
        matched = match_month(loaded, rules, t)
        t.finish("passed")
    return booked_history(prior, loaded, matched, read_table(prior.answer_key, csv_dir=csv_dir), rules)
