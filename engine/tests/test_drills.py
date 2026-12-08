"""Failure drills: what each way a close can go wrong does to the books and to the portal, end to end.

Each drill runs the real May pipeline (run.close_month) with one fault injected, against a publish folder that
already holds a good May (the "last good data" the portal shows), and checks three things:
  1. the outcome: published or not, and the status the run records in run.json;
  2. what a person is told: the failing check names the row and the fix, or the review queue holds the row;
  3. the portal's data: byte for byte what it was, unless the run passed.

  drill                               fault injected                      outcome
  no API key                          every call: AuthError               not published; every model row reported
                                                                          with "re-run with --read live"; one warning
  rejected key, one answer not cached AuthError; one cached answer gone   not published; only that row reported
  API down                            every call: TransportError          circuit breaker stops calling; not published
  malformed reading                   a quote not in the row, twice       re-asked once; still unusable, a failure:
                                                                          not booked, `booked` blocks; not published
  missing column                      Card tab without its Amount column  load refuses; run.json "error"; not published
  unbalanced entry                    one line off by 0.01                hard balance check fails; not published
  crash                               the month-end stage raises          run.json "error" naming the stage; not published
  one row cannot be booked            B-514's booking raises              isolated (covered "error", in run.json,
                                                                          queued), but the books would lack it:
                                                                          `booked` blocks; not published
  rows booked to Ask Client           none (CC-516, K-518 as May has      lines on 1900 with a question, queued;
                                      them: nothing explains them)        published (checked on the good May)
  prepaid read as unknown             CC-403's alias off; the model       its 100 released to 1900 with the
                                      reads it as unknown, with a question question, queued under its ADJ id; published
  prepaid reading refused             CC-403's alias off; the model       not released; `booked` blocks; not published
                                      refuses it
  prepaid reading unusable            CC-403's alias off; a quote not in  re-asked once; not released; `booked`
                                      the row, twice                      blocks naming the problem; not published

The malformed reading and the last five split the cases where the engine has no account for a row, on the
line decided with the accountant, for source rows and prepaids alike: a person's answer resolves ambiguity
(an unknown: lines on 1900 and a question, published for review); only a fix resolves a failure (a refusal,
an unusable answer, an engine error: no lines, so the books would be short: blocked).
Covered in test_run.py, not repeated here: a refusal of a source row (blocks), a quarantined input row
(published, queued), a condition missing from the queue (blocks), a publish that fails mid-swap (the old
folder is put back), a dirty tree (refused before any work), and main()'s exit codes for each outcome.
Portal side: lib/load.test.ts (a missing, broken or foreign file is an error state, not a broken page).
The model is faked (fakes.FakeModel): nothing touches the network, engine/runs/, engine/cache/ or portal/.
Run: .venv/bin/pytest engine/tests/test_drills.py
"""
import copy
import shutil

import pytest

import compute
import readings
import run
from common import MONTH_END, load_json
from compute import ComputeError
from fakes import FakeModel
from load import LoadError
from read import CIRCUIT_BREAKER, CONCURRENCY, AuthError, ModelReader, TransportError
from readings import load_fixture
from run import close_month
from test_run import edited_csv, files

MONTH = "may"
# The rows the model reads in May (the fixture answers each); every outage drill must report all of them.
MODEL_ROWS = sorted(load_fixture(MONTH)["rows"])
# The ask_client account (rules.json accounts), where a row no reading decides is booked.
ASK_CLIENT = 1900
# The prepaid_expenses account (rules.json accounts), credited by a prepaid's monthly release.
PREPAID_EXPENSES = 1200


@pytest.fixture(scope="module")
def good(tmp_path_factory):
    """A good May, closed once through the fake model and published: the portal's last good data. Returns
    its publish folder, its cache of model answers and the published files' bytes."""
    tmp = tmp_path_factory.mktemp("good")
    res, _ = close(tmp, FakeModel(load_fixture(MONTH)["rows"]), tmp / "cache", tmp / "pub")
    assert res["status"] == "passed", {c: p for c, p in res["checks"].items() if p}
    return {"pub": tmp / "pub", "cache": tmp / "cache", "before": files(tmp / "pub" / MONTH)}


def close(tmp, model, cache, pub, csv_dir=None):
    """close_month for May, live through `model`, with every folder under tmp. Returns (result, tracer)."""
    reader = ModelReader(MONTH, mode="live", call=model, cache_dir=cache)
    return close_month(MONTH, reader=reader, runs_dir=tmp / "runs", publish_dir=pub, csv_dir=csv_dir, quiet=True)


def last_good(tmp, good):
    """A fresh copy of the last good publish folder for one drill."""
    pub = tmp / "pub"
    shutil.copytree(good["pub"], pub)
    return pub


def assert_untouched(pub, good):
    """The portal's data is exactly the last good May, and nothing was staged or left beside it."""
    assert files(pub / MONTH) == good["before"]
    assert [p.name for p in pub.iterdir()] == [MONTH]


def recorded(tmp):
    """run.json of the one run a drill made (runs_dir holds exactly one run folder)."""
    (folder,) = [p for p in (tmp / "runs").iterdir() if p.is_dir()]
    return load_json(folder / "run.json")


def test_no_api_key_publishes_nothing_and_says_to_rerun_live(tmp_path, good):
    """No credentials: the first call fails, the reader stops calling and warns once; every model row is an
    outage, never a month of Ask Client lines, so the gate refuses and names each row with the fix."""
    pub = last_good(tmp_path, good)
    model = FakeModel({}, raise_with=AuthError("no API credentials: ANTHROPIC_API_KEY is not set"))
    res, t = close(tmp_path, model, tmp_path / "cache", pub)
    assert res["status"] == "failed" and res["published"] is None
    assert sorted(p.split(":")[0] for p in res["checks"]["readings"]) == MODEL_ROWS
    assert all("re-run with --read live" in p for p in res["checks"]["readings"])
    # Rows already in flight when the first call failed may also have called; none after that.
    assert 1 <= len(model.calls) <= CONCURRENCY
    assert sum("no API credentials" in w["message"] for w in t.run["warnings"]) == 1
    assert recorded(tmp_path)["status"] == "failed"
    assert_untouched(pub, good)


def test_a_rejected_key_is_harmless_while_answers_are_cached_but_one_missing_answer_blocks(tmp_path, good):
    """A rejected key falls back to the committed answers. With one answer missing from the cache only that row
    is an outage: the gate names it alone, the model was called once, and nothing is published."""
    pub = last_good(tmp_path, good)
    cache = tmp_path / "cache"
    shutil.copytree(good["cache"], cache)
    (cache / MONTH / "CC-509.json").unlink()
    model = FakeModel({}, raise_with=AuthError("API key rejected: 401 invalid x-api-key"))
    res, _ = close(tmp_path, model, cache, pub)
    assert res["status"] == "failed" and res["published"] is None
    assert [p.split(":")[0] for p in res["checks"]["readings"]] == ["CC-509"]
    assert [c["sid"] for c in model.calls] == ["CC-509"]
    assert_untouched(pub, good)


def test_api_down_trips_the_circuit_breaker_and_publishes_nothing(tmp_path, good):
    """Every call fails in transport (the SDK's own retries already spent): after CIRCUIT_BREAKER failures in a
    row the reader stops calling for the rest of the run, says so, and the month is not published."""
    pub = last_good(tmp_path, good)
    model = FakeModel({}, raise_with=TransportError("APIConnectionError: connection refused"))
    res, t = close(tmp_path, model, tmp_path / "cache", pub)
    assert res["status"] == "failed" and res["published"] is None
    assert sorted(p.split(":")[0] for p in res["checks"]["readings"]) == MODEL_ROWS
    assert len(model.calls) < len(MODEL_ROWS)   # it stopped calling: no hammering a down API
    assert len(model.calls) <= CIRCUIT_BREAKER + CONCURRENCY - 1
    assert any("no more calls this run" in w["message"] for w in t.run["warnings"])
    assert_untouched(pub, good)


def test_a_malformed_reading_is_reasked_once_then_blocks(tmp_path, good):
    """CC-509's answer quotes words that are not in the row or its message, twice. Code rejects it and re-asks
    once with the problems. Still unusable, it is a failure, not a question a client could answer: CC-509 is
    not booked, and the booked check blocks May naming the problem (the ledger check also sees the books 318.20
    short of the card tab). The portal keeps the last good May."""
    pub = last_good(tmp_path, good)
    rows = copy.deepcopy(load_fixture(MONTH)["rows"])
    bad = {**rows["CC-509"], "evidence": [{"source": "M-503", "quote": "a quote the model made up"}]}
    rows["CC-509"] = [bad, bad]
    model = FakeModel(rows)
    res, _ = close(tmp_path, model, tmp_path / "cache", pub)
    assert [c["sid"] for c in model.calls].count("CC-509") == 2
    assert res["status"] == "failed" and res["published"] is None
    assert {c for c, p in res["checks"].items() if p} == {"booked", "ledger"}
    (problem,) = res["checks"]["booked"]
    assert problem.startswith("CC-509: the engine could not book it (no usable reading: the model's reading was "
                              "unusable (") and "made up" in problem
    assert not [ln for ln in res["outs"]["lines"] if ln["source_id"] == "CC-509"]
    assert_untouched(pub, good)


def test_a_missing_column_stops_the_load_and_publishes_nothing(tmp_path, good):
    """The Card tab arrives without its Amount column: load refuses the month (nothing can be booked from it),
    the run is recorded as an error naming the problem, and the portal keeps the last good May."""
    pub = last_good(tmp_path, good)
    csv = edited_csv(tmp_path, MONTH, "card", "ID,Date,Description,Amount", "ID,Date,Description,Total")
    with pytest.raises(LoadError, match="Amount"):
        close(tmp_path, FakeModel(load_fixture(MONTH)["rows"]), tmp_path / "cache", pub, csv_dir=csv)
    rec = recorded(tmp_path)
    assert rec["status"] == "error" and any("Amount" in e["message"] for e in rec["errors"])
    assert_untouched(pub, good)


def test_an_unbalanced_entry_fails_the_hard_check(tmp_path, good, monkeypatch):
    """A bug that leaves one entry a cent out of balance: the hard balance check on the files the portal would
    get catches it, names the entry, and nothing is published."""
    pub = last_good(tmp_path, good)
    real = run.flatten

    def off_by_a_cent(*a, **k):
        """flatten, then add 0.01 to the first line's amount (as a rounding bug would)."""
        lines = real(*a, **k)
        side = "debit" if lines[0]["debit"] else "credit"
        lines[0][side] = round(lines[0][side] + 0.01, 2)
        return lines
    monkeypatch.setattr(run, "flatten", off_by_a_cent)
    res, _ = close(tmp_path, FakeModel(load_fixture(MONTH)["rows"]), tmp_path / "cache", pub)
    assert res["status"] == "failed" and res["published"] is None
    assert any("E-001" in p for p in res["checks"]["hard"]), res["checks"]["hard"]
    assert_untouched(pub, good)


def test_a_crash_mid_run_is_recorded_and_publishes_nothing(tmp_path, good, monkeypatch):
    """An unexpected exception in a stage: it is not swallowed, run.json records the run as an error with the
    stage that failed, and the portal keeps the last good May."""
    pub = last_good(tmp_path, good)

    def crash(*a, **k):
        """The month-end stage, broken."""
        raise RuntimeError("drill: month end crashed")
    monkeypatch.setattr(run, "month_end", crash)
    with pytest.raises(RuntimeError, match="drill"):
        close(tmp_path, FakeModel(load_fixture(MONTH)["rows"]), tmp_path / "cache", pub)
    rec = recorded(tmp_path)
    assert rec["status"] == "error"
    assert [(s["name"], s["status"]) for s in rec["stages"]][-1] == ("month_end", "failed")
    assert "drill: month end crashed" in rec["stages"][-1]["error"]
    assert_untouched(pub, good)


def test_a_row_the_engine_cannot_book_blocks_the_publish(tmp_path, good, monkeypatch):
    """B-514's booking raises (an engine bug on one row). compute isolates it, so the rest of May is still
    built and the trace shows the failure: B-514 covered "error", in run.json's errors and queued. But it has
    no lines, so the books would be short of the bill, and the portal cannot book a line: the `booked` check
    blocks, alone, naming B-514, the engine's message and the fix. The portal keeps the last good May."""
    pub = last_good(tmp_path, good)
    real = compute.Computer.book

    def failing(self, row, d):
        """Book every row as usual, except B-514."""
        if row["id"] == "B-514":
            raise ComputeError("drill: handler failed")
        return real(self, row, d)
    monkeypatch.setattr(compute.Computer, "book", failing)
    res, _ = close(tmp_path, FakeModel(load_fixture(MONTH)["rows"]), tmp_path / "cache", pub)
    assert res["status"] == "failed" and res["published"] is None
    assert {c for c, p in res["checks"].items() if p} == {"booked"}
    assert res["checks"]["booked"] == ["B-514: the engine could not book it (drill: handler failed); a month is "
                                       "never published with a row missing from its books: fix the cause and re-run"]
    assert res["outs"]["coverage"]["B-514"]["state"] == "error"
    assert [r["kind"] for r in res["outs"]["review"] if r["source_id"] == "B-514"] == ["error"]
    assert not [ln for ln in res["outs"]["lines"] if ln["source_id"] == "B-514"]
    rec = recorded(tmp_path)
    assert rec["status"] == "failed" and any("B-514" in e["message"] for e in rec["errors"])
    assert_untouched(pub, good)


def test_rows_booked_to_ask_client_publish_in_the_review_queue(good):
    """The other case, beside the one above: no reading explains CC-516 or K-518 (R-14), so the engine books
    them to Ask Client: lines on 1900 with a question for the client, and an ask_client review item each.
    The books are whole and the accountant answers them at review, so the good May published with them:
    checked on the files the portal got (run.json passed, `booked` clean, entries.json, review.json)."""
    folder = good["pub"] / MONTH
    run_rec, lines, review = (load_json(folder / f) for f in ("run.json", "entries.json", "review.json"))
    assert run_rec["status"] == "passed" and run_rec["checks"]["booked"] == {"ok": True, "problems": []}
    asked = sorted({ln["source_id"] for ln in lines if ln["decided_by"] == "Ask Client"})
    assert asked == ["CC-516", "K-518"]
    for sid in asked:
        assert any(ln["account"] == ASK_CLIENT and ln["question"] for ln in lines if ln["source_id"] == sid), sid
        assert "ask_client" in [r["kind"] for r in review if r["source_id"] == sid], sid


# ----- an opening prepaid read by the model: ambiguity publishes, a failure blocks -----
# May's two opening prepaids take their tag from a vendor alias, so the model never reads them. These drills
# turn the alias off for Rooted Email's (CC-403: 1,100 over 11 months left, 100 a month) so the model reads it.
PREPAID = "CC-403"
PREPAID_WHO = "Rooted Email"
# A valid reading that does not say what it is (R-14): tag unknown, a quote from the row, the question.
UNKNOWN_PREPAID = {"tag": "unknown", "confidence": "low", "evidence": [{"source": "row", "quote": "Annual plan"}],
                   "question": "What is the Rooted Email annual plan for?", "why": "an annual plan, nothing says of what"}


@pytest.fixture
def prepaid_read_by_model(monkeypatch):
    """Turn off the vendor alias for CC-403's Open Items row only (prepaids are looked up with who and
    description and no id); every other row and prepaid keeps its alias."""
    real = readings.alias_for

    def alias_for(row, rules):
        """readings.alias_for, except None for Rooted Email's opening prepaid."""
        return None if "id" not in row and row.get("who") == PREPAID_WHO else real(row, rules)
    monkeypatch.setattr(readings, "alias_for", alias_for)


def test_a_prepaid_read_as_unknown_is_released_to_ask_client_and_publishes(tmp_path, good, prepaid_read_by_model):
    """The model reads CC-403 as unknown, with a question. That is ambiguity a person resolves: month end
    releases the month's 100 into Ask Client (Dr 1900, Cr Prepaid Expenses) with the question, queued under
    its ADJ id, and May publishes with `booked` clean."""
    pub = last_good(tmp_path, good)
    model = FakeModel({**load_fixture(MONTH)["rows"], PREPAID: UNKNOWN_PREPAID})
    res, _ = close(tmp_path, model, tmp_path / "cache", pub)
    assert res["status"] == "passed", {c: p for c, p in res["checks"].items() if p}
    assert PREPAID in [c["sid"] for c in model.calls]
    released = [ln for ln in res["outs"]["lines"] if ln["source_tab"] == MONTH_END and "CC-403" in ln["description"]]
    assert {(ln["account"], ln["debit"], ln["credit"], ln["decided_by"]) for ln in released} == {
        (ASK_CLIENT, 100.0, None, "Ask Client"), (PREPAID_EXPENSES, None, 100.0, "Ask Client")}
    assert {ln["question"] for ln in released} == {UNKNOWN_PREPAID["question"]}
    adj_id = released[0]["source_id"]
    assert [r["kind"] for r in res["outs"]["review"] if r["source_id"] == adj_id] == ["ask_client"]
    assert res["outs"]["closing"]["prepaid_months_left"][PREPAID] == 10
    assert res["published"] == pub / MONTH


def test_a_refused_prepaid_reading_blocks_the_publish(tmp_path, good, prepaid_read_by_model):
    """The model refuses CC-403. Nothing says what the prepaid is and no person's answer was asked for: it is a
    failure, so its release is not booked and `booked` blocks, alone, saying the model refused."""
    pub = last_good(tmp_path, good)
    model = FakeModel(load_fixture(MONTH)["rows"], refuse=[PREPAID])
    res, _ = close(tmp_path, model, tmp_path / "cache", pub)
    assert res["status"] == "failed" and res["published"] is None
    assert {c for c, p in res["checks"].items() if p} == {"booked"}
    (problem,) = res["checks"]["booked"]
    assert problem.startswith(f"{PREPAID}: the engine could not book it (prepaid {PREPAID}: no reading came back "
                              "(the model refused")
    assert_untouched(pub, good)


def test_an_unusable_prepaid_reading_blocks_the_publish(tmp_path, good, prepaid_read_by_model):
    """CC-403's answer quotes words that are not in its row, twice (re-asked once). An unusable answer is a
    failure too: not released, and `booked` blocks naming the problem."""
    pub = last_good(tmp_path, good)
    bad = {**UNKNOWN_PREPAID, "evidence": [{"source": "row", "quote": "a quote the model made up"}]}
    model = FakeModel({**load_fixture(MONTH)["rows"], PREPAID: [bad, bad]})
    res, _ = close(tmp_path, model, tmp_path / "cache", pub)
    assert [c["sid"] for c in model.calls].count(PREPAID) == 2
    assert res["status"] == "failed" and res["published"] is None
    assert {c for c, p in res["checks"].items() if p} == {"booked"}
    (problem,) = res["checks"]["booked"]
    assert f"prepaid {PREPAID}: the model's reading was unusable (" in problem and "made up" in problem
    assert_untouched(pub, good)
