"""Tests for engine/stage_eval.py: the partial eval run of every stage built so far.

April must pass every check against the workbook (entries, P&L, Open Items 4/30); May must pass its
invariants; the stage eval's own selftest must catch each deliberate break; and the run it makes is
traced like any engine run.
Run: .venv/bin/pytest engine/tests/test_stage_eval.py
"""
import json
import shutil

import pytest

import stage_eval
from common import CSV_DIR, load_json, write_json
from fakes import FakeModel
from read import ModelReader
from readings import load_fixture
from run import close_month


def without_published(order):
    """A check order minus the CLI-only checks: these runs give no publish folder and no May reading, so
    `published` and `may_expected` are not checked."""
    return tuple(c for c in order if c not in ("published", "may_expected"))


@pytest.fixture(scope="module")
def results(tmp_path_factory):
    """{month: (result, tracer)} from one stage eval run per month, in a temp runs folder."""
    runs = tmp_path_factory.mktemp("runs")
    return {m: stage_eval.evaluate_month(m, runs_dir=runs, quiet=True) for m in ("apr", "may")}


def test_april_passes_every_check(results):
    """The full pipeline on the real April inputs reproduces Apr Entries, the Corrected P&L and Open Items 4/30."""
    res, _ = results["apr"]
    assert tuple(res["checks"]) == without_published(stage_eval.APRIL_CHECKS)
    assert {k: v for k, v in res["checks"].items() if v} == {}


def test_april_closes_at_open_items(results):
    """Every Open Items type ties, including the three Phase 2 could not build (loan, accrual, prepaids)."""
    c = results["apr"][0]["closing"]
    assert (c["checking_c"], c["loan_c"], c["gift_cards_c"]) == (1318982, 2342000, 90000)
    assert c["open_bills"] == {"AF-0426": 65000, "BX-7790": 48600, "HB-2211": 413000, "ME-302": 262000}
    assert c["accrued_electric"] == {"CP-0426": 41000}
    assert c["prepaids"] == {"CC-403": 110000, "K-403": 550000}


def test_april_pnl_is_the_corrected_column(results):
    """Net Income 3,601.44, as the Corrected column says (First Close said -1,470.06)."""
    assert results["apr"][0]["pnl"]["totals"]["Net Income"] == 3601.44


def test_pending_is_what_later_phases_owe(results):
    """April owes nothing; May owes the accountant's own reading (Phase 6). The notes say what this run
    did not check: the published folder, and the model (the fixture read the rows)."""
    assert results["apr"][0]["pending"] == []
    assert [p["phase"] for p in results["may"][0]["pending"]] == [6]
    notes = " ".join(results["apr"][0]["notes"])
    assert "published folder not checked" in notes and "hand-written fixture" in notes


def test_the_published_folder_is_checked(tmp_path):
    """April published by run.py (fake model) passes the `published` check from the cache; a hand edit to
    the published books fails it (eval.py on the files, and stale); May, not published yet, is not checked."""
    cache, pub = tmp_path / "cache", tmp_path / "pub"
    res, _ = close_month("apr", reader=ModelReader("apr", mode="live", call=FakeModel(load_fixture("apr")["rows"]),
                                                   cache_dir=cache),
                         runs_dir=tmp_path / "runs", publish_dir=pub, quiet=True)
    assert res["published"] == pub / "apr"

    def check(month_key):
        """Stage eval of month_key from the temp cache, checking the temp publish folder."""
        reader = ModelReader(month_key, mode="cache", call=FakeModel({}), cache_dir=cache)
        return stage_eval.evaluate_month(month_key, runs_dir=tmp_path / "runs", quiet=True, read="cache",
                                         reader=reader, publish_dir=pub)[0]
    got = check("apr")
    assert tuple(got["checks"]) == stage_eval.APRIL_CHECKS and got["checks"]["published"] == []
    lines = load_json(pub / "apr" / "entries.json")
    next(ln for ln in lines if ln["source_id"] == "K-401" and ln["account"] == 6400)["debit"] = 3100.0
    write_json(pub / "apr" / "entries.json", lines)
    probs = check("apr")["checks"]["published"]
    assert any(p.startswith("eval.py on the published files: entries") for p in probs)
    assert any(p.startswith("stale: published entries.json") for p in probs)
    may = check("may")
    assert "published" not in may["checks"] and any("nothing published for may" in n for n in may["notes"])


def test_may_invariants_pass(results):
    """May has no answer key: its invariants pass and the closing state is a projection, not graded."""
    res, _ = results["may"]
    assert tuple(res["checks"]) == without_published(stage_eval.MAY_CHECKS)
    assert {k: v for k, v in res["checks"].items() if v} == {}
    assert res["expected"] is None
    assert res["closing"]["open_invoices"]["W-1056"] == 120000   # 40 of 60 bags shipped (M-505)


def test_may_reading_is_graded_only_when_it_has_content(tmp_path):
    """An empty May reading (the skeleton) leaves it pending and adds no check; one with a record adds the
    may_expected check and a note with the agreement count."""
    empty = {"month": "may", "sources": {}, "non_entries": {}, "flags": [], "month_end": [], "totals": {}}
    res, _ = stage_eval.evaluate_month("may", runs_dir=tmp_path, quiet=True, may_expected=empty)
    assert "may_expected" not in res["checks"] and [p["what"] for p in res["pending"]] == ["your reading of May"]
    k508 = {"entries": [{"account": 6150, "debit": 175.65}, {"account": 2500, "debit": 584.35},
                        {"account": 1000, "credit": 760.0}], "decided_by": "C-02", "confidence": "sure"}
    res, _ = stage_eval.evaluate_month("may", runs_dir=tmp_path, quiet=True,
                                       may_expected=dict(empty, sources={"K-508": k508}))
    assert res["checks"]["may_expected"] == [] and res["pending"] == []
    assert any(n.startswith("may_expected.json: agreed 2/2") for n in res["notes"])


def test_run_is_traced(results):
    """The stage eval is itself an observable run: stages timed, checks recorded, status passed."""
    _, t = results["apr"]
    run = json.loads((t.dir / "run.json").read_text())
    assert [s["name"] for s in run["stages"]] == list(stage_eval.STAGES_BUILT)
    assert run["status"] == "passed" and run["read_mode"] == "fixture"
    assert set(run["checks"]) == set(without_published(stage_eval.APRIL_CHECKS))
    assert all(c["ok"] for c in run["checks"].values())


def test_a_wrong_input_fails_the_run(tmp_path):
    """A bank fee of 19 instead of 18: the entry, the P&L and the closing checking balance all disagree with
    the workbook; the run is marked failed."""
    d = tmp_path / "csv"
    shutil.copytree(CSV_DIR, d)
    path = d / "Apr_Bank.csv"
    path.write_text(path.read_text().replace("MONTHLY ACCOUNT FEE,-18", "MONTHLY ACCOUNT FEE,-19"))
    res, t = stage_eval.evaluate_month("apr", runs_dir=tmp_path / "runs", csv_dir=d, quiet=True)
    assert {k for k, v in res["checks"].items() if v} == {"entries", "pnl", "rollforward"}
    assert json.loads((t.dir / "run.json").read_text())["status"] == "failed"


def test_selftest_catches_every_break(capsys):
    """Each deliberate break fires exactly its checks (33 verdicts: 8 on a published folder, 2 on a May
    reading, 1 a prepaid month end could not release), so no check can pass vacuously. The last two re-run
    every stage on changed bank CSVs: one payment for two bills passes, a short one fails."""
    assert stage_eval.selftest() == 0
    out = capsys.readouterr().out
    assert out.count("  ok   ") == 33 and "FAIL" not in out


def test_bank_whatif_changes_only_the_named_lines(tmp_path):
    """The what-if copy edits and drops the named bank lines and keeps every other row and the title rows."""
    d = stage_eval.bank_whatif(tmp_path / "csv", "may", {"K-519": ("X BX-7815 BX-7816", "-972"), "K-520": None})
    before = (CSV_DIR / "May_Bank.csv").read_text().splitlines()
    after = (d / "May_Bank.csv").read_text().splitlines()
    assert len(after) == len(before) - 1 and after[:3] == before[:3]
    assert "K-519,2026-05-22,X BX-7815 BX-7816,-972" in after
    assert not any(ln.startswith("K-520,") for ln in after)
