"""Resolve stage: decide which month each row belongs to and which rule or correction governs it.

Order of authority (CLAUDE.md, rules.json "precedence"): corrections, then firm rules, then the tag
default (rules.json tag_defaults, T-<tag>: the firm's standing account for a tag no rule names), then Ask
Client. Within corrections the newest issued wins (R-02); ties break by the higher id. The model never picks
an account: it only says what a line is (its tag), and code applies everything after that.
An item governs a row only if all of these hold, and every item that matched is written to the row's
trail with its verdict, so the portal can say why C-13 did not apply to a May Pingmail charge:
  match     every condition in its match block holds (tag, vendor, annual, counterparty, source id,
            ships_after_invoice_month); R-01 and R-02 (tag '*') govern every line and decide none alone
  scope     a 'this_transaction' correction applies only to its listed source ids (C-05, C-11)
  effective the row's deciding date is on or after effective_from (C-13 starts 2026-06-01)
  overrides an item another live item overrides drops out (C-09 overrides C-03, C-08 overrides R-06)

Dates decide the month (CLAUDE.md): a document whose deciding date (load.document_date: ship date,
received date, sales period end) falls after the month is deferred to the month it belongs to; it is
not read or booked now. The month it belongs to picks it up (load.py carries it in).

Tags come from code for structured rows (payouts, invoices, the card payment, the loan, a counterparty
rules.json names, the electric bill) and from the reading for the rest (readings.py: a vendor alias in code,
or the model). Vendor and annual are code facts, never read by the model (facts_for). A split reading
(mixed load, C-09) is resolved part by part. A reading below high confidence is not booked by the rules:
the row goes to Ask Client with the reading's question (the threshold decided with the accountant).

Decision per row (resolve_month result, {source_id: decision}):
  {"sid", "path": "deferred" | "settlement" | "rules" | "no_reading" | "unsure", "date": deciding date,
   "flags": [str] (date notes), "read_flags": [str] (an invoice booked without a usable reading),
   deferred:   "defer_to": "2026-06", "cite": id, "why"
   settlement: "settles": match's settlements, each with its allocated_c; "settlement": match's total
               (bank amount vs the documents' combined amount, and how the payment was allocated);
               "matched_by": "reading" when the reader chose the document for a line that names none
   rules:      "tags", "reading", "winner": R-/C- id, T- tag default or None (no rule, correction or
               default for the tag: a rules.json gap that compute will not book), "live": [R-/C- ids],
               "considered": [{id, verdict, why}],
               "parts": [{"amount_c", "tags", "reading", "winner", "live", "considered"}] for a split
   no_reading: "why": readings.no_reading_why (never reached, unusable after the re-ask, or refused). A
               failure, not a question: compute does not book the row and integrity.check_booked blocks
               the publish. (An invoice or payout is booked from its document instead, with a read_flag.)
   unsure:     "reading", "why": read below high confidence (Ask Client with the reading's question)}
Rows match holds (duplicate bills, payouts booked earlier) get no decision: they are already covered.

Run: imported by engine/stage_eval.py (and run.py, Phase 5); tested by engine/tests/test_resolve.py.
"""
import re
from datetime import date

from common import cents, parse_date
from load import document_date
from readings import candidate_settlement, no_reading_why

# Handlers of items that state principles every line follows (R-01 accrual basis, R-02 precedence).
# They never pick a treatment, so they are not candidates; settlements cite R-01 instead.
META_HANDLERS = ("accrual_basis", "precedence")

# What a deferred document cites for the date that moved it (bills: accrual basis, R-01; payouts: sales
# period, R-04). Invoices cite whatever resolves for them (C-12 for an order shipped after its invoice month).
DEFER_CITE = {"bills": "R-01", "payouts": "R-04"}

# Service period written in a description: 'ANNUAL 04/06/26-04/05/27' (MM/DD/YY-MM/DD/YY). Code parses
# fixed formats like this one; the model reads only prose (decided with the accountant).
DATE_RANGE = re.compile(r"\b(\d{2})/(\d{2})/(\d{2})\s*-\s*(\d{2})/(\d{2})/(\d{2})\b")
# A service period this long is a year paid ahead (R-09 'prepaid annual plans', C-01 'annual insurance').
# 360 days, not 365: 04/06/26-04/05/27 is 364 days, and a plan is annual if it runs about a year.
ANNUAL_MIN_DAYS = 360
# Reading confidence at or above which the rules book a reading; anything lower goes to Ask Client with
# the reading's question (decided with the accountant: medium and low are asked, only high is booked).
BOOKED_CONFIDENCE = ("high",)


def all_items(rules):
    """Every firm rule and correction, as one list."""
    return rules["rules"] + rules["corrections"]


def precedence_key(item):
    """Sort key for live items: corrections before rules (corrections beat rules); among corrections the
    newest issued first (R-02: newest correction wins), ties by the higher id (rules.json meta note)."""
    num = int(item["id"][2:])
    if item["kind"] == "correction":
        return (0, -parse_date(item["issued"]).toordinal(), -num)
    return (1, 0, num)


def implied_tags(row, rec, rules):
    """Tags code can set without reading: structured tabs and exact bank patterns found by match."""
    kind = row["kind"]
    if kind == "payouts":
        # C-07 is about gift cards sold; a payout that moved no gift cards is plain store sales (R-04).
        return ["store_payout"] + (["gift_card_sale"] if row["gc_sold_c"] or row["gc_used_c"] else [])
    if kind == "invoices":
        return ["wholesale_sale"]
    if kind == "bills" and rec.get("trues_up_accrual"):
        return ["electric_bill"]
    if kind == "bank":
        if rec.get("pattern") in ("card_payment", "loan_payment"):
            return [rec["pattern"]]
        if rec.get("counterparty"):
            # The counterparty's meaning is data: the item that names it says what it is (C-04: owner money).
            return sorted({t for i in all_items(rules) if i["match"].get("counterparty") == rec["counterparty"]
                           for t in as_list(i["match"].get("tag"))})
    return []


def service_period(text):
    """(start, end) dates of a fixed-format service period in a description, or None."""
    m = DATE_RANGE.search(text or "")
    if not m:
        return None
    start = date(2000 + int(m.group(3)), int(m.group(1)), int(m.group(2)))
    end = date(2000 + int(m.group(6)), int(m.group(4)), int(m.group(5)))
    return start, end


def is_annual(row):
    """match.annual: the row covers a service period of about a year (code reads it from the description;
    an Open Items prepaid is annual by definition and is handled by month_end.py)."""
    period = service_period(row.get("description"))
    return bool(period) and (period[1] - period[0]).days >= ANNUAL_MIN_DAYS


def rule_vendors(rules):
    """Vendor names match blocks test (C-03 'Northway Freight', C-13 'Pingmail'): data, not code."""
    return sorted({i["match"]["vendor"] for i in all_items(rules) if i["match"].get("vendor")})


def vendor_of(row, rules):
    """The vendor fact: a bill's Vendor column; for bank and card lines, a vendor a match block names found
    as whole words in the description ('PINGMAIL SMS' -> 'Pingmail'). Code, never the model."""
    if row.get("vendor"):
        return row["vendor"]
    text = (row.get("description") or "").casefold()
    for name in rule_vendors(rules):
        if re.search(rf"\b{re.escape(name.casefold())}\b", text):
            return name
    return None


def tag_default(tags, rules):
    """The tag_defaults entry for the first tag that has one (the bottom layer of precedence), or None."""
    by_tag = {d["tag"]: d for d in rules["tag_defaults"]}
    return next((by_tag[t] for t in tags if t in by_tag), None)


def as_list(v):
    """A match value that may be one string or a list -> a list (None -> [])."""
    return [] if v is None else v if isinstance(v, list) else [v]


def ships_after_invoice_month(row):
    """True if an invoice ships in a later month than it was invoiced (C-12's case: W-1050, W-1057)."""
    if row["kind"] != "invoices":
        return False
    return (row["ship_date"].year, row["ship_date"].month) > (row["invoice_date"].year, row["invoice_date"].month)


def facts_for(row, rec, tags, rules):
    """What a match block can test on one row (or one part of a split row). Only tags come from a reading;
    vendor, annual, counterparty and ships_after_invoice_month are code facts."""
    return {"source_id": row["id"], "tags": tags, "vendor": vendor_of(row, rules), "annual": is_annual(row),
            "counterparty": rec.get("counterparty"),
            "ships_after_invoice_month": ships_after_invoice_month(row)}


def matches(item, f):
    """True if every condition of the item's match block holds for facts f. Meta items never match."""
    m = item["match"]
    if item["action"]["handler"] in META_HANDLERS or m.get("tag") == "*":
        return False
    if "tag" in m and not set(as_list(m["tag"])) & set(f["tags"]):
        return False
    if "annual" in m and m["annual"] != f.get("annual", False):
        return False
    if "vendor" in m and (f["vendor"] or "").casefold() != m["vendor"].casefold():
        return False
    if "counterparty" in m and m["counterparty"] != f["counterparty"]:
        return False
    if "source_id" in m and m["source_id"] != f["source_id"]:
        return False
    if "ships_after_invoice_month" in m and m["ships_after_invoice_month"] != f["ships_after_invoice_month"]:
        return False
    return True


def resolve_facts(f, deciding_date, rules):
    """Pick the governing item for one set of facts. Returns {"winner": id or None, "live": [ids in
    precedence order], "considered": [{"id", "verdict", "why"}]} with a verdict for every item that matched.
    When no rule or correction is live, the tag default (T-<tag>) is the winner if the tags have one;
    otherwise winner is None and the line goes to Ask Client (R-14)."""
    considered, live = [], []
    for item in all_items(rules):
        if not matches(item, f):
            continue
        scope = item["scope"]
        start = parse_date(item["effective_from"])
        if scope["kind"] == "this_transaction" and f["source_id"] not in scope["source_ids"]:
            considered.append({"id": item["id"], "verdict": "not this transaction",
                               "why": f"applies only to {', '.join(scope['source_ids'])}"})
        elif deciding_date < start:
            # C-13: Pingmail moves to Advertising only from 2026-06-01; earlier charges keep their treatment.
            considered.append({"id": item["id"], "verdict": "not in force",
                               "why": f"effective {start}, after this line's date {deciding_date}"})
        else:
            live.append(item)
    overridden = {o: i["id"] for i in live for o in i["overrides"]}
    for item in [i for i in live if i["id"] in overridden]:
        considered.append({"id": item["id"], "verdict": "overridden", "why": f"{overridden[item['id']]} overrides it"})
    live = sorted((i for i in live if i["id"] not in overridden), key=precedence_key)
    for n, item in enumerate(live):
        considered.append({"id": item["id"], "verdict": "applies" if n == 0 else "outranked",
                           "why": item["treatment"] if n == 0 else f"{live[0]['id']} takes precedence (R-02)"})
    winner = live[0]["id"] if live else None
    if winner is None:
        default = tag_default(f["tags"], rules)
        if default:
            # Bottom layer of precedence: the firm's standing account for a tag no rule or correction names.
            winner = default["id"]
            considered.append({"id": winner, "verdict": "applies",
                               "why": f"no rule or correction covers {default['tag']}: standing default "
                                      f"{default['account']} {default['account_name']}"})
    return {"winner": winner, "live": [i["id"] for i in live], "considered": considered}


def resolve_row(month, row, rec, reading, read_status, rules, tracer, read_match=None):
    """The decision for one row (module header). read_status: why a needed reading is missing, or None.
    read_match: the candidate a high-confidence reading chose for an unmatched bank line (readings.py), or None."""
    sid = row["id"]
    d = document_date(row)
    decision = {"sid": sid, "date": d.isoformat(), "flags": []}
    if d > month.end:
        tags = implied_tags(row, rec, rules)
        cite = DEFER_CITE.get(row["kind"]) or resolve_facts(facts_for(row, rec, tags, rules), d, rules)["winner"] or "R-01"
        decision.update(path="deferred", defer_to=f"{d.year}-{d.month:02d}", cite=cite,
                        why=f"deciding date {d} is after {month.end}")
        tracer.trail(sid, "date", date=d.isoformat(), verdict=f"deferred to {decision['defer_to']}", cite=cite)
        return decision
    if d < month.start:
        decision["flags"].append(f"dated {d}, before this month: booked now; check it was not missed last month")
    tracer.trail(sid, "date", date=d.isoformat(), verdict="in month")
    if rec.get("settles"):
        decision.update(path="settlement", settles=rec["settles"], settlement=rec.get("settlement"))
        return decision
    tags = implied_tags(row, rec, rules)
    if read_status is not None:
        if row["kind"] in ("invoices", "payouts"):
            # A structured document stands on its own; the unread message only might have changed it (M-505).
            decision.setdefault("read_flags", []).append(f"{read_status}: booked from the document alone; read the message")
        else:
            decision.update(path="no_reading", why=read_status)
            return decision
    if reading and reading.get("confidence", "high") not in BOOKED_CONFIDENCE:
        if row["kind"] in ("invoices", "payouts"):
            decision.setdefault("read_flags", []).append(
                f"read with {reading['confidence']} confidence ({reading.get('why', '')}): "
                "booked from the document alone; confirm with the client")
            reading = None
        else:
            # Below the threshold the rules do not book a reading: Ask Client with the reading's question.
            decision.update(path="unsure", reading=reading,
                            why=f"read as {reading['tag']} with {reading['confidence']} confidence")
            tracer.trail(sid, "consider", id="R-14", verdict="applies", why=decision["why"])
            return decision
    if read_match:
        # The bank line names no document; the reader chose one of the candidates code pre-filtered by
        # amount. Code re-does the allocation, so a wrong pick cannot book an amount the documents lack.
        settles, total = candidate_settlement(row, read_match)
        decision.update(path="settlement", settles=settles, settlement=total, matched_by="reading", reading=reading)
        tracer.trail(sid, "match", relation="settles (read)", candidate=read_match["id"], matches=total["matches"])
        return decision
    if reading:
        tags = sorted(set(tags) | {reading["tag"]})
    res = resolve_facts(facts_for(row, rec, tags, rules), d, rules)
    decision.update(path="rules", tags=tags, reading=reading, **res)
    for c in res["considered"]:
        tracer.trail(sid, "consider", **c)
    if reading and reading.get("split"):
        decision["parts"] = []
        for part in reading["split"]:
            part_reading = {**reading, **part}
            part_reading.pop("split", None)
            pres = resolve_facts(facts_for(row, rec, [part["tag"]], rules), d, rules)
            decision["parts"].append({"amount_c": cents(part["amount"]), "tags": [part["tag"]],
                                      "reading": part_reading, **pres})
            for c in pres["considered"]:
                tracer.trail(sid, "consider", part=part["tag"], **c)
    return decision


def resolve_month(month, loaded, matched, readings, rules, tracer):
    """The resolve stage: a decision for every row not already held by match. readings: read_month() result."""
    out = {}
    for rows in loaded["rows"].values():
        for row in rows:
            rec = matched["rows"].get(row["id"], {})
            if rec.get("booked_earlier") or (row["kind"] == "bills" and rec.get("duplicate_of")):
                continue  # covered by match (booked_earlier / duplicate): nothing to decide
            sid = row["id"]
            status = None
            if sid in readings["needed"] and sid not in readings["rows"]:
                status = no_reading_why(sid, readings)   # never reached, unusable, or refused
            out[sid] = resolve_row(month, row, rec, readings["rows"].get(sid), status, rules, tracer,
                                   readings.get("matches", {}).get(sid))
    return out
