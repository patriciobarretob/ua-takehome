"""Tests for engine/run.py: the gate decides what reaches the portal, and publishing is all or nothing.

The model is faked (fakes.FakeModel answers each row like the hand-written fixture), so these runs are the
real pipeline end to end without the network. Every run writes to temp folders: runs, cache and the publish
folder are passed in, so nothing here touches engine/runs/, engine/cache/ or portal/public/data/.
Run: .venv/bin/pytest engine/tests/test_run.py
"""
import copy
import os
import shutil
import sys

import pytest

import run
from common import CSV_DIR, load_json, month_config
from eval import evaluate
from fakes import FakeModel
from integrity import INTEGRITY_CHECKS
from load import LoadError
from read import ModelReader
from readings import FixtureReader, load_fixture
from stage_eval import bank_whatif
from run import (EXIT_FAILED, EXIT_INPUTS, EXIT_OK, EXIT_PUBLISH, OUTPUT_FILES, PUBLISHED_FILES, amounts,
                 close_month, flat, publish)
from tracer import SCHEMA_VERSION

# Every file a published month folder holds: the engine's outputs plus the tracer's run.json and decisions.json.
PUBLISHED = sorted(PUBLISHED_FILES)


def close(month_key, tmp, answers=None, mode="live", cache=None, **kw):
    """close_month with a fake model answering `answers` (default: the month's fixture), all folders in tmp.
    Returns (result, tracer, fake model)."""
    model = FakeModel(load_fixture(month_key)["rows"] if answers is None else answers)
    reader = ModelReader(month_key, mode=mode, call=model, cache_dir=cache or tmp / "cache")
    kw.setdefault("publish_dir", tmp / "pub")
    result, t = close_month(month_key, reader=reader, runs_dir=tmp / "runs", quiet=True, **kw)
    return result, t, model


def files(folder):
    """{file name: bytes} of a folder, to prove a folder was left exactly as it was."""
    return {p.name: p.read_bytes() for p in sorted(folder.iterdir())}


def cents_keys(obj, path=""):
    """Every key ending in '_c' anywhere in obj: published files must hold amounts, never raw cents."""
    if isinstance(obj, dict):
        return [f"{path}.{k}" for k in obj if isinstance(k, str) and k.endswith("_c")] + \
               [p for k, v in obj.items() for p in cents_keys(v, f"{path}.{k}")]
    if isinstance(obj, list):
        return [p for i, v in enumerate(obj) for p in cents_keys(v, f"{path}[{i}]")]
    return []


@pytest.fixture(scope="module")
def april(tmp_path_factory):
    """April closed once, live through the fake model, and published to a temp folder."""
    tmp = tmp_path_factory.mktemp("april")
    result, t, model = close("apr", tmp)
    return {"tmp": tmp, "pub": tmp / "pub", "result": result, "tracer": t, "model": model}


def test_april_passes_the_gate_and_publishes_every_file(april, rules):
    """April: hard checks, eval.py against Apr Entries and the Corrected P&L, and the roll-forward to Open
    Items 4/30 all pass; the folder holds all six files and nothing is left staged."""
    res, pub = april["result"], april["pub"]
    assert res["status"] == "passed", {c: p for c, p in res["checks"].items() if p}
    assert set(res["checks"]) == {"hard", *INTEGRITY_CHECKS, "rollforward"} | {f"eval_{k}" for k in res["eval"]}
    assert res["published"] == pub / "apr"
    assert [p.name for p in pub.iterdir()] == ["apr"]                     # no staging or old folder left
    assert sorted(files(pub / "apr")) == PUBLISHED
    # eval.py run again on the published files themselves (what the portal and the reviewer get) agrees.
    got = evaluate(load_json(pub / "apr" / "entries.json"), load_json(pub / "apr" / "pnl.json"), rules)
    assert not any(flat(p) for p in got.values())


def test_april_run_record_is_published_with_the_books(april):
    """run.json says which run made the books, that it passed, how the rows were read and what it cost."""
    run_json = load_json(april["pub"] / "apr" / "run.json")
    assert run_json["run_id"] == april["tracer"].run_id and run_json["status"] == "passed"
    assert run_json["read_mode"] == "live" and run_json["checks"]
    assert run_json["model"]["calls"] == len(april["model"].calls) == len(load_fixture("apr")["rows"])
    assert run_json["model"]["cost_usd"] > 0
    # The run folder keeps its own copy of what was published.
    assert files(april["tracer"].dir / "outputs") == {k: v for k, v in files(april["pub"] / "apr").items()
                                                      if k in OUTPUT_FILES}


def test_close_json_says_where_every_row_went(april):
    """close.json: every loaded row has exactly one coverage state, the model rows say the model read them,
    aliased vendors name their alias, and every amount is in currency units, not cents."""
    close_json = load_json(april["pub"] / "apr" / "close.json")
    assert close_json["schema"] == SCHEMA_VERSION and close_json["month"] == "apr"
    placed = [sid for ids in close_json["coverage"].values() for sid in ids]
    assert sorted(placed) == sorted(april["result"]["outs"]["loaded"]["source_ids"])
    by = {sid: r["by"] for sid, r in close_json["readings"].items()}
    assert sorted(s for s, b in by.items() if b == "model") == sorted(load_fixture("apr")["rows"])
    assert close_json["readings"]["K-401"] == {**close_json["readings"]["K-401"], "by": "alias",
                                               "alias": "V-harborview"}
    for name in OUTPUT_FILES:
        assert cents_keys(load_json(april["pub"] / "apr" / name)) == [], name
    # The per-reference subledgers carry no '_c' in their keys, so check their values: Open Items 4/30 says
    # AF-0426 650.00, CP-0426 410.00, K-403 5,500.00 (11 months left, a count, not money).
    closing = close_json["closing"]
    assert closing["open_bills"]["AF-0426"] == 650.0 and closing["accrued_electric"]["CP-0426"] == 410.0
    assert closing["prepaids"]["K-403"] == 5500.0 and closing["prepaid_months_left"]["K-403"] == 11
    assert closing["checking"] == 13189.82
    # What the portal needs to let the accountant change a line: the chart, the account roles, the human label.
    assert {"account": 1900, "name": "Ask Client", "type": "Asset"} in close_json["chart"]
    assert close_json["accounts"]["checking"] == 1000 and close_json["human_decided_by"] == "Accountant"


def test_a_second_run_from_the_cache_needs_no_model(april, tmp_path):
    """The cached answers reproduce April with no call (how a reviewer without a key re-runs it)."""
    res, _, model = close("apr", tmp_path, answers={}, mode="cache", cache=april["tmp"] / "cache")
    assert res["status"] == "passed" and model.calls == []
    assert load_json(tmp_path / "pub" / "apr" / "entries.json") == load_json(april["pub"] / "apr" / "entries.json")


def test_a_misread_april_row_fails_the_gate_and_publishes_nothing(april, tmp_path):
    """The model unsure about B-401 sends it to Ask Client: the books still balance (hard checks pass) but
    eval.py's answer key catches the line, so the gate fails and the portal keeps its last good folder."""
    pub = tmp_path / "pub"
    shutil.copytree(april["pub"], pub)
    before = files(pub / "apr")
    rows = copy.deepcopy(load_fixture("apr")["rows"])
    rows["B-401"] = {**rows["B-401"], "confidence": "medium", "question": "Was this green coffee for roasting?"}
    res, t, _ = close("apr", tmp_path, answers=rows, publish_dir=pub)
    assert res["status"] == "failed" and res["published"] is None
    assert res["checks"]["hard"] == []
    assert any("B-401" in p for p in res["checks"]["eval_entries"])
    assert files(pub / "apr") == before and [p.name for p in pub.iterdir()] == ["apr"]
    assert load_json(t.dir / "run.json")["status"] == "failed"   # the failed run is still recorded


def test_may_publishes_on_the_hard_and_integrity_checks(tmp_path):
    """May has no answer key: the gate is the hard checks and the integrity checks, and a clean May is
    published with its conditions (Ask Client, the conflict, the partial shipment) in the review queue."""
    res, _, _ = close("may", tmp_path)
    assert res["status"] == "passed", {c: p for c, p in res["checks"].items() if p}
    assert list(res["checks"]) == ["hard", *INTEGRITY_CHECKS] and res["eval"] is None
    assert sorted(files(tmp_path / "pub" / "may")) == PUBLISHED


def test_may_offline_with_no_cached_answers_is_not_published(tmp_path):
    """The review's case: --read cache with no May answers. Every model row would go to Ask Client; that is an
    outage, not the model's answer, so the gate fails on readings and says to re-run live."""
    res, _, model = close("may", tmp_path, answers={}, mode="cache")
    assert model.calls == [] and res["status"] == "failed" and res["published"] is None
    assert len(res["checks"]["readings"]) == len(load_fixture("may")["rows"])
    assert all("re-run with --read live" in p for p in res["checks"]["readings"])
    assert not (tmp_path / "pub").exists()


def test_a_refusal_blocks_the_publish(tmp_path):
    """A refusal is the model's answer, not an outage (readings stays clean), but nothing a client could
    answer: CC-509 is not booked and the booked check blocks May, saying the model refused. The ledger check
    fires too, and rightly: without the 318.20 charge the books no longer tie to the card tab."""
    model = FakeModel(load_fixture("may")["rows"], refuse={"CC-509"})
    reader = ModelReader("may", mode="live", call=model, cache_dir=tmp_path / "cache")
    res, _ = close_month("may", reader=reader, runs_dir=tmp_path / "runs", publish_dir=tmp_path / "pub", quiet=True)
    assert res["status"] == "failed" and res["published"] is None and not (tmp_path / "pub").exists()
    assert {c for c, p in res["checks"].items() if p} == {"booked", "ledger"}
    assert res["checks"]["ledger"] == ["card: opening + card tab - payments = 7,317.50, books say 6,999.30"]
    (problem,) = res["checks"]["booked"]
    assert problem.startswith("CC-509: the engine could not book it (no usable reading: no reading came back "
                              "(the model refused")
    assert not [ln for ln in res["outs"]["lines"] if ln["source_id"] == "CC-509"]


def edited_csv(tmp_path, month_key, tab, old, new):
    """A copy of the CSV export with one line of a tab replaced (an input the workbook does not have)."""
    d = tmp_path / "csv"
    shutil.copytree(CSV_DIR, d)
    path = d / month_config(month_key).tab_file(tab)
    text = path.read_text(encoding="utf-8")
    assert text.count(old) == 1, old
    path.write_text(text.replace(old, new), encoding="utf-8")
    return d


def test_a_short_payment_publishes_with_its_flag_in_the_queue(tmp_path):
    """One 800.00 transfer for BX-7815 and BX-7816 (972.00): a real-world condition, not an engine bug.
    Match books what was paid and flags the bank line; it is in the queue, so May publishes."""
    d = bank_whatif(tmp_path / "csv", "may", {"K-519": ("BOXLINE PACKAGING BX-7815 BX-7816", "-800"), "K-520": None})
    res, _, _ = close("may", tmp_path, csv_dir=d)
    assert res["status"] == "passed", {c: p for c, p in res["checks"].items() if p}
    assert any(r["source_id"] == "K-519" and r["kind"] == "match" for r in res["outs"]["review"])


def test_a_quarantined_row_publishes_with_a_review_item(tmp_path):
    """A malformed card amount is held out of the books (load.py) and queued for the accountant; nothing is
    silently dropped (the load check counts it), so May publishes."""
    d = edited_csv(tmp_path, "may", "card", "CC-501,2026-05-02,SHIPLANE POSTAGE,226.4",
                   "CC-501,2026-05-02,SHIPLANE POSTAGE,22x6.4")
    res, _, _ = close("may", tmp_path, csv_dir=d)
    assert res["status"] == "passed", {c: p for c, p in res["checks"].items() if p}
    assert res["outs"]["coverage"]["CC-501"]["state"] == "quarantined"
    assert [r["kind"] for r in res["outs"]["review"] if r["source_id"] == "CC-501"] == ["quarantined"]


def test_a_condition_missing_from_the_queue_blocks_the_publish(tmp_path, monkeypatch):
    """If K-518's Ask Client item never reached the queue, nobody would be asked about 1,840.00: the gate's
    review check fails and nothing is published."""
    real = run.run_stages

    def without_k518(*a, **k):
        """run_stages, then drop K-518's review item (as if compute forgot it)."""
        outs = real(*a, **k)
        outs["review"] = [r for r in outs["review"] if r["source_id"] != "K-518"]
        return outs
    monkeypatch.setattr(run, "run_stages", without_k518)
    res, _, _ = close("may", tmp_path)
    assert res["status"] == "failed" and res["published"] is None
    assert res["checks"]["review"] == ["K-518: booked to Ask Client, but it is not in the review queue"]


def test_a_failing_hard_check_publishes_nothing(tmp_path, monkeypatch):
    """A hard-check failure (forced here) stops the publish: no folder is created, the run says failed."""
    monkeypatch.setattr(run, "hard_problems", lambda *a: ["forced: debits do not equal credits"])
    res, t, _ = close("may", tmp_path)
    assert res["status"] == "failed" and res["checks"]["hard"] == ["forced: debits do not equal credits"]
    assert not (tmp_path / "pub").exists()
    recorded = load_json(t.dir / "run.json")
    assert recorded["status"] == "failed"
    assert recorded["checks"]["hard"]["problems"] == ["forced: debits do not equal credits"]


def test_publish_swaps_the_folder_whole(tmp_path, monkeypatch):
    """A publish replaces the month folder in one rename; if the swap fails the old folder is put back and
    the staging copy removed, so the portal never sees a mix or a missing folder."""
    pub, run_dir = tmp_path / "pub", tmp_path / "run"
    (pub / "may").mkdir(parents=True)
    (pub / "may" / "entries.json").write_text("old")
    (run_dir / "outputs").mkdir(parents=True)
    (run_dir / "outputs" / "entries.json").write_text("new")
    for name in ("run.json", "decisions.json"):
        (run_dir / name).write_text("{}")
    real = os.replace

    def failing_swap(src, dst):
        """os.replace that fails only when the staged folder is moved in."""
        if ".staging-" in str(src):
            raise OSError("disk full")
        return real(src, dst)
    monkeypatch.setattr(run.os, "replace", failing_swap)
    with pytest.raises(OSError):
        publish("may", run_dir / "outputs", run_dir, "r1", pub)
    assert files(pub / "may") == {"entries.json": b"old"} and [p.name for p in pub.iterdir()] == ["may"]
    monkeypatch.setattr(run.os, "replace", real)
    assert publish("may", run_dir / "outputs", run_dir, "r2", pub) == pub / "may"
    assert sorted(files(pub / "may")) == ["decisions.json", "entries.json", "run.json"]
    assert (pub / "may" / "entries.json").read_text() == "new" and [p.name for p in pub.iterdir()] == ["may"]


def test_the_hand_written_fixture_is_never_published(tmp_path):
    """The portal must show what the model read: run.py refuses the fixture reader before a run starts."""
    with pytest.raises(ValueError, match="model readings only"):
        close_month("apr", read="fixture", runs_dir=tmp_path / "runs", publish_dir=tmp_path / "pub", quiet=True)
    with pytest.raises(ValueError, match="model readings only"):
        close_month("apr", reader=FixtureReader(load_fixture("apr")), runs_dir=tmp_path / "runs",
                    publish_dir=tmp_path / "pub", quiet=True)
    assert not (tmp_path / "runs").exists() and not (tmp_path / "pub").exists()


def test_amounts_turns_cents_into_amounts():
    """'_c' integer fields become amounts at any depth; other fields, booleans and text are left alone."""
    got = amounts({"amount_c": 412000, "lines": [{"debit_c": 1}], "count": 3, "flag_c": True, "name_c": "x"})
    assert got == {"amount": 4120.0, "lines": [{"debit": 0.01}], "count": 3, "flag_c": True, "name_c": "x"}


@pytest.mark.parametrize("outcome, code", [("passed", EXIT_OK), ("failed", EXIT_FAILED),
                                           (LoadError("missing tab"), EXIT_INPUTS),
                                           (OSError("disk full"), EXIT_PUBLISH)])
def test_exit_codes(monkeypatch, outcome, code):
    """main() exits 0 when published, 1 when the gate failed, 2 when inputs cannot load, 3 when publishing
    itself failed (close_month is stubbed: the pipeline is covered above)."""
    def stub(*a, **k):
        """close_month stand-in: raise the error, or return a result with the status."""
        if isinstance(outcome, Exception):
            raise outcome
        return {"status": outcome}, None
    monkeypatch.setattr(run, "close_month", stub)
    monkeypatch.setattr(run, "dirty_paths", lambda: [])   # a clean tree: the refusal has its own tests
    monkeypatch.setattr(sys, "argv", ["run.py", "--month", "may"])
    with pytest.raises(SystemExit) as e:
        run.main()
    assert e.value.code == code


@pytest.mark.parametrize("read, publish_it, paths, refuse, says", [
    ("cache", True, [], False, None),                                   # clean: nothing to say
    ("live", False, ["engine/read.py"], True, "calls the model"),       # costs money
    ("cache", True, ["engine/rules.json"], True, "publishes"),          # the portal would show it
    ("live", True, ["data/csv/May_Bank.csv"], True, "calls the model and publishes"),
    ("cache", False, ["engine/compute.py"], False, "warning"),          # cheap and local: warn only
    ("fixture", False, ["engine/compute.py"], False, "warning"),
    ("cache", True, None, True, "git could not be read"),               # cannot tie it to a commit
])
def test_dirty_refusal_depends_on_the_kind_of_run(read, publish_it, paths, refuse, says):
    """Uncommitted changes refuse a run that costs money or is published, and only warn on the rest."""
    got_refuse, message = run.dirty_refusal(read, publish_it, paths)
    assert got_refuse == refuse
    assert message is None if says is None else says in message


def test_allow_dirty_runs_a_refused_run_with_a_warning():
    """--allow-dirty: a live, published run on a dirty tree goes ahead, but still says it is dirty."""
    refuse, message = run.dirty_refusal("live", True, ["engine/match.py"], allow_dirty=True)
    assert not refuse and "--allow-dirty" in message and "engine/match.py" in message


def test_a_dirty_tree_stops_main_before_any_work(monkeypatch, capsys):
    """run.py --month apr (a publish) exits 4 without running a stage; --no-publish runs with a warning."""
    calls = []
    monkeypatch.setattr(run, "close_month", lambda *a, **k: calls.append(k) or ({"status": "passed"}, None))
    monkeypatch.setattr(run, "dirty_paths", lambda: ["engine/rules.json"])
    monkeypatch.setattr(sys, "argv", ["run.py", "--month", "apr"])
    with pytest.raises(SystemExit) as e:
        run.main()
    assert e.value.code == run.EXIT_DIRTY and calls == []
    assert "refused: this run publishes; uncommitted changes to what decides the books: engine/rules.json" in capsys.readouterr().out
    monkeypatch.setattr(sys, "argv", ["run.py", "--month", "apr", "--no-publish"])
    with pytest.raises(SystemExit) as e:
        run.main()
    assert e.value.code == EXIT_OK and len(calls) == 1 and "warning" in capsys.readouterr().out
