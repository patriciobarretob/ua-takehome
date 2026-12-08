"""Tests for engine/explain.py: one row's decision trail, told in plain words from a run's decisions.json.

Uses the decisions.json files the session's `closed` runs wrote (conftest.py), read back from disk, exactly
what explain.py reads from a run folder or the portal's published folder.
Run: .venv/bin/pytest engine/tests/test_explain.py
"""
from common import PUBLISH_DIR, RUNS_DIR, load_json
from explain import decisions_path, explain


def trail(closed, month_key, sid):
    """explain() output for one row of a closed month, from the decisions.json its run wrote."""
    return explain(sid, load_json(closed[month_key]["tracer"].dir / "decisions.json"))


def test_loan_payment_shows_the_interest_math(closed):
    """K-408 (C-02): the 9% / 12 interest on the 24,000 balance, the principal, and the three lines."""
    out = trail(closed, "apr", "K-408")
    assert out.startswith("K-408: booked")
    # On the math step itself (the Decided By reason repeats the formula, so a plain `in` would not tell).
    math = [ln for ln in out.splitlines() if ". math " in ln]
    assert len(math) == 1 and "9.00% / 12 on balance 24,000.00 = interest 180.00; principal 760.00" in math[0]
    assert "C-02 applies" in out and "Decided By Computation" in out
    assert "Dr 6150 Interest" in out and "180.00" in out and "Cr 1000 Checking" in out


def test_message_conflict_shows_the_clients_words_and_the_rule(closed):
    """CC-508: what the model read and quoted, the client's own request (M-502), and the flag saying the
    rule was followed instead, then the Owner Draws line."""
    out = trail(closed, "may", "CC-508")
    assert "read by the model as personal_spend, high confidence" in out
    assert '"It is for my daughter, she starts college in the fall." (M-502)' in out
    assert 'client asked for office_supplies: "Please book the CircuitBay laptop to office supplies." (M-502)' in out
    assert "for the accountant (message_conflict)" in out and "the rule was followed" in out
    assert "Dr 3000 Owner Draws and Contributions" in out


def test_alias_split_and_ask_client_rows(closed):
    """An alias row says code tagged it, a split shows each part with its quote, and an Ask Client row
    carries the question for the client."""
    assert "vendor alias V-harborview (code, no model)" in trail(closed, "apr", "K-401")
    b512 = trail(closed, "may", "B-512")
    assert 'inbound_coffee_freight 260.00 ("2 pallets green coffee in ($260)")' in b512
    assert "[outbound_freight] C-03 applies" in b512
    cc516 = trail(closed, "may", "CC-516")
    assert "question for the client: $212.40 was charged" in cc516 and "Decided By Ask Client" in cc516


def test_rows_with_no_lines_say_why(closed):
    """A held duplicate (B-505) is explained, not silently missing; an unknown id says it was not loaded."""
    out = trail(closed, "may", "B-505")
    assert out.startswith("B-505: duplicate (of B-501)")
    assert "for the accountant: duplicate of B-501: not booked; confirm with the vendor" in out
    assert " lines " not in out                                          # nothing booked, and it says why
    assert trail(closed, "may", "X-999") == "X-999: not in this run (no row with that id was loaded)"


def test_where_explain_reads_from(tmp_path):
    """Default: the published month; --run takes a run id under engine/runs/ or a folder path."""
    assert decisions_path("may") == PUBLISH_DIR / "may" / "decisions.json"
    assert decisions_path("may", "may-20260101T000000Z-abcd") == RUNS_DIR / "may-20260101T000000Z-abcd" / "decisions.json"
    assert decisions_path("may", str(tmp_path)) == tmp_path / "decisions.json"
