"""Tests for engine/resolve.py: precedence, effective dates, scope, overrides, and deferral by date.

Most cases run on the real workbook (the session fixture `closed`); precedence edge cases use synthetic facts.
Run: .venv/bin/pytest engine/tests/test_resolve.py
"""
from datetime import date

from resolve import precedence_key, resolve_facts, resolve_row


def dec(closed, month, sid):
    """The resolve decision of one row."""
    return closed[month]["decisions"][sid]


def verdicts(d):
    """{item id: verdict} of a decision's considered items."""
    return {c["id"]: c["verdict"] for c in d["considered"]}


def facts(**kw):
    """Synthetic match facts with defaults (no tag, no vendor, an April card line)."""
    return {"source_id": "X-1", "tags": [], "vendor": None, "annual": False, "counterparty": None,
            "ships_after_invoice_month": False, **kw}


def test_newest_correction_wins_then_higher_id():
    """R-02: corrections before rules; newest issued first; on the same date the higher id."""
    old = {"id": "C-03", "kind": "correction", "issued": "2026-05-04"}
    new = {"id": "C-09", "kind": "correction", "issued": "2026-05-06"}
    same_day = {"id": "C-10", "kind": "correction", "issued": "2026-05-06"}
    rule = {"id": "R-01", "kind": "rule"}
    assert sorted([rule, old, new, same_day], key=precedence_key) == [same_day, new, old, rule]


def test_c13_is_not_in_force_before_june(closed, rules):
    """C-13 (Pingmail -> Advertising) starts 2026-06-01: April's and May's Pingmail charges fall through to
    the software_subscription tag default (Software); a June charge would go to Advertising."""
    for month, sid in (("apr", "CC-417"), ("may", "CC-506")):
        d = dec(closed, month, sid)
        assert d["winner"] == "T-software_subscription" and verdicts(d)["C-13"] == "not in force"
    june = resolve_facts(facts(tags=["software_subscription"], vendor="Pingmail"), date(2026, 6, 2), rules)
    assert june["winner"] == "C-13"


def test_tag_default_is_the_bottom_layer(rules):
    """Precedence: a live rule beats the tag default; a tag with neither has winner None (a rules.json gap
    compute will not book)."""
    may = date(2026, 5, 10)
    assert resolve_facts(facts(tags=["bank_fee"]), may, rules)["winner"] == "T-bank_fee"
    assert resolve_facts(facts(tags=["rent"]), may, rules)["winner"] == "R-15"
    assert resolve_facts(facts(tags=["software_subscription"], annual=True), may, rules)["winner"] == "R-09"
    assert resolve_facts(facts(tags=["insurance"], annual=True), may, rules)["winner"] == "C-01"
    assert resolve_facts(facts(tags=["customer_deposit"]), may, rules)["winner"] == "R-03"
    assert resolve_facts(facts(tags=["store_payout"], vendor="X"), may, rules)["winner"] == "R-04"


def test_below_high_confidence_is_asked(closed, rules, tracer):
    """Medium or low confidence is never booked by the rules: the row goes to Ask Client (path unsure)."""
    from common import month_config
    rows = {r["id"]: r for rs in closed["may"]["loaded"]["rows"].values() for r in rs}
    reading = {"tag": "meals_travel", "confidence": "medium", "why": "a diner?", "question": "What was it?"}
    d = resolve_row(month_config("may"), rows["CC-516"], {}, reading, None, rules, tracer)
    assert d["path"] == "unsure" and d["reading"] is reading


def test_this_transaction_corrections_stay_put(closed):
    """C-05 decided CC-408 only (May's Toyland raffle prizes are R-12 giveaways); C-11 decided B-408 only
    (May's sample coffee B-510 is R-07 Coffee Beans again)."""
    assert dec(closed, "apr", "CC-408")["winner"] == "C-05"
    assert dec(closed, "may", "CC-514")["winner"] == "R-12"
    b408 = dec(closed, "apr", "B-408")
    assert b408["winner"] == "C-11" and verdicts(b408)["R-07"] == "overridden"
    assert dec(closed, "may", "B-510")["winner"] == "R-07"


def test_overrides(closed):
    """C-09 beats C-03 on inbound coffee freight; C-08 replaces R-06; C-10 and C-06 override R-08."""
    b404 = dec(closed, "apr", "B-404")
    assert b404["winner"] == "C-09" and verdicts(b404)["C-03"] == "overridden"
    assert dec(closed, "apr", "B-405")["winner"] == "C-03"          # Northway, outbound
    assert dec(closed, "may", "B-506")["winner"] == "C-09"          # Palletwise: any carrier, inbound coffee
    for month, sid in (("apr", "B-409"), ("may", "B-511")):
        d = dec(closed, month, sid)
        assert d["winner"] == "C-08" and verdicts(d)["R-06"] == "overridden"
    assert verdicts(dec(closed, "apr", "B-411"))["R-08"] == "overridden"
    assert dec(closed, "may", "B-509")["winner"] == "C-06"          # 2,760: a repair at any amount


def test_structured_rows_resolve_without_reading(closed):
    """Payouts: C-07 over R-04. N Reyes: C-04 (owner money, from the counterparty). Invoices: R-03."""
    assert dec(closed, "apr", "S-0401")["live"] == ["C-07", "R-04"]
    k413 = dec(closed, "apr", "K-413")
    assert k413["tags"] == ["owner_money"] and k413["winner"] == "C-04"
    w1044 = dec(closed, "apr", "W-1044")
    assert w1044["winner"] == "R-03" and "C-12" not in verdicts(w1044)


def test_c12_decides_orders_shipped_after_their_invoice_month(closed):
    """W-1050 (invoiced Apr 30, shipped May 2) is deferred out of April and booked in May under C-12;
    W-1057 ships June 1, so May defers it to June the same way."""
    w = dec(closed, "apr", "W-1050")
    assert (w["path"], w["defer_to"], w["cite"]) == ("deferred", "2026-05", "C-12")
    assert dec(closed, "may", "W-1050")["winner"] == "C-12"
    w = dec(closed, "may", "W-1057")
    assert (w["path"], w["defer_to"], w["cite"]) == ("deferred", "2026-06", "C-12")


def test_bill_received_next_month_is_deferred(closed):
    """B-515 is dated May 29 but received June 2: June cost (R-05 by received date; cites R-01)."""
    b = dec(closed, "may", "B-515")
    assert (b["path"], b["defer_to"], b["cite"]) == ("deferred", "2026-06", "R-01")


def test_split_is_resolved_part_by_part(closed):
    """B-512's mixed load: the coffee part under C-09, the outbound part under C-03 (vendor Northway)."""
    parts = dec(closed, "may", "B-512")["parts"]
    assert [(p["amount_c"], p["winner"]) for p in parts] == [(26000, "C-09"), (13000, "C-03")]


def test_settlement_path(closed):
    """A bank line match tied to a document is a settlement, decided without rules.json candidates."""
    assert dec(closed, "may", "K-504")["path"] == "settlement"


def test_missing_reading(closed, rules, tracer):
    """A card line with no reading goes to no_reading (not booked: a failure); an invoice is booked from the document
    and flagged, since the unread message only might have changed it."""
    from common import month_config
    may = closed["may"]
    rows = {r["id"]: r for rs in may["loaded"]["rows"].values() for r in rs}
    card = resolve_row(month_config("may"), rows["CC-516"], {}, None, "no reading", rules, tracer)
    assert card["path"] == "no_reading"
    inv = resolve_row(month_config("may"), rows["W-1056"], may["matched"]["rows"]["W-1056"], None, "no reading", rules, tracer)
    assert inv["path"] == "rules" and inv["winner"] == "R-03" and "read the message" in inv["read_flags"][0]


def test_trail_records_every_verdict(closed):
    """The decision trail of CC-506 says C-13 was considered and why it did not apply."""
    trail = closed["may"]["tracer"].decisions["CC-506"]["trail"]
    c13 = next(s for s in trail if s["step"] == "consider" and s["id"] == "C-13")
    assert c13["verdict"] == "not in force" and "2026-06-01" in c13["why"]
