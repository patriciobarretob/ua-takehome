"""Tests for engine/tracer.py: the run record every later phase writes into.

Checks the three files a run leaves (trace.jsonl, decisions.json, run.json), stage timing,
error capture, and that a crashed run still finishes readable.
Run: .venv/bin/pytest engine/tests/test_tracer.py
"""
import json

import pytest

from tracer import LOCKED_COVERAGE, RUN_STATUSES, SCHEMA_VERSION, TRAIL_STEPS, Tracer


def read_events(t):
    """All events of a run's trace.jsonl, parsed."""
    return [json.loads(x) for x in (t.dir / "trace.jsonl").read_text().splitlines()]


def read_json(t, name):
    """One of the run's JSON files (run.json or decisions.json), parsed."""
    return json.loads((t.dir / name).read_text())


def test_run_json_fields(tmp_path):
    """A finished run writes run.json with every field the portal's run strip reads."""
    t = Tracer("apr", read_mode="month", runs_dir=tmp_path)
    t.finish("passed")
    run = read_json(t, "run.json")
    for k in ("schema", "run_id", "month", "read_mode", "status", "started_at", "finished_at", "duration_ms",
              "git", "inputs", "stages", "coverage", "model", "warnings", "errors", "checks"):
        assert k in run, k
    assert run["schema"] == SCHEMA_VERSION
    assert (run["month"], run["read_mode"], run["status"]) == ("apr", "month", "passed")
    assert run["run_id"].startswith("apr-") and t.dir.name == run["run_id"]


def test_stage_timing_and_counts(tmp_path):
    """A stage records its status, duration and counts, and stamps its name on events inside it."""
    t = Tracer("may", runs_dir=tmp_path)
    with t.stage("load") as s:
        s.count("rows", 26)
        s.count("rows", 20)
        t.warn("no key")
    t.finish("passed")
    stage = read_json(t, "run.json")["stages"][0]
    assert stage["name"] == "load" and stage["status"] == "ok"
    assert stage["counts"] == {"rows": 46}
    assert stage["ms"] >= 0
    warning = next(e for e in read_events(t) if e["kind"] == "warning")
    assert warning["stage"] == "load"


def test_failed_stage_records_error_and_reraises(tmp_path):
    """An exception inside a stage marks it failed with the message, then propagates."""
    t = Tracer("may", runs_dir=tmp_path)
    with pytest.raises(KeyError):
        with t.stage("match"):
            raise KeyError("HB-9999")
    t.finish("failed")
    stage = read_json(t, "run.json")["stages"][0]
    assert stage["status"] == "failed" and "HB-9999" in stage["error"]


def test_events_land_in_jsonl_in_order(tmp_path):
    """Every event is one JSON line with increasing seq; the log starts with run_start and ends with run_end."""
    t = Tracer("may", runs_dir=tmp_path)
    with t.stage("read"):
        t.trail("CC-508", "read", tag="owner_personal")
    t.finish("passed")
    events = read_events(t)
    assert [e["seq"] for e in events] == list(range(1, len(events) + 1))
    assert events[0]["kind"] == "run_start" and events[-1]["kind"] == "run_end"
    assert [e["kind"] for e in events[1:-1]] == ["stage_start", "trail", "stage_end"]
    assert all(e["run_id"] == t.run_id for e in events)


def test_trail_appends_in_order(tmp_path):
    """A row's trail keeps its steps in the order they happened, with their data, in decisions.json."""
    t = Tracer("may", runs_dir=tmp_path)
    t.trail("K-508", "match", what="loan payment")
    t.trail("K-508", "consider", id="C-02", verdict="applies")
    t.trail("K-508", "math", formula="23,420 x 9% / 12", interest=175.65, principal=584.35)
    t.cover("K-508", "booked")
    t.finish("passed")
    row = read_json(t, "decisions.json")["K-508"]
    assert [s["step"] for s in row["trail"]] == ["match", "consider", "math"]
    assert row["trail"][2]["interest"] == 175.65
    assert row["coverage"] == {"state": "booked"}


def test_unknown_trail_step_raises(tmp_path):
    """A typo in a step name fails loudly instead of creating a step the portal cannot show."""
    t = Tracer("may", runs_dir=tmp_path)
    with pytest.raises(ValueError, match="unknown trail step"):
        t.trail("K-508", "maths")
    assert "maths" not in TRAIL_STEPS


def test_cover_replaces_and_counts(tmp_path):
    """Setting coverage twice keeps the last state; run.json counts rows per state."""
    t = Tracer("may", runs_dir=tmp_path)
    t.cover("B-505", "booked")
    t.cover("B-505", "duplicate", of="B-501")
    t.cover("W-1057", "deferred", month="2026-06")
    t.finish("passed")
    assert read_json(t, "decisions.json")["B-505"]["coverage"] == {"state": "duplicate", "of": "B-501"}
    assert read_json(t, "run.json")["coverage"] == {"duplicate": 1, "deferred": 1}


@pytest.mark.parametrize("held", LOCKED_COVERAGE)
def test_held_rows_keep_their_state(tmp_path, held):
    """A row held out of booking is never re-covered: the attempt is kept on the row and logged as an error,
    so a later stage cannot hide a quarantined row or book a duplicate twice."""
    t = Tracer("may", runs_dir=tmp_path)
    t.cover("X-1", held, of="X-0", month="2026-04")
    with t.stage("compute"):
        t.cover("X-1", "booked")
    cov = t.decisions["X-1"]["coverage"]
    assert cov["state"] == held
    assert cov["overwrite_refused"] == [{"state": "booked", "stage": "compute"}]
    assert t.run["errors"][0]["source_id"] == "X-1" and "refused" in t.run["errors"][0]["message"]


def test_model_calls_are_summed(tmp_path):
    """Each model call is logged; run.json sums tokens, retries, fallbacks, cost and latency."""
    t = Tracer("may", runs_dir=tmp_path)
    t.model_call(request_id="req_1", input_tokens=1000, output_tokens=200, cost_usd=0.01, latency_ms=900.0)
    t.model_call(request_id="req_2", input_tokens=500, output_tokens=100, retries=2, fallbacks=1, cost_usd=0.005)
    t.finish("passed")
    m = read_json(t, "run.json")["model"]
    assert (m["calls"], m["input_tokens"], m["output_tokens"], m["retries"], m["fallbacks"]) == (2, 1500, 300, 2, 1)
    assert m["cost_usd"] == pytest.approx(0.015)
    assert sum(e["kind"] == "model_call" for e in read_events(t)) == 2


def test_checks_and_inputs_recorded(tmp_path):
    """Hard-check results and input hashes land in run.json."""
    f = tmp_path / "input.csv"
    f.write_text("a,b\n")
    t = Tracer("may", runs_dir=tmp_path / "runs")
    t.hash_inputs([f])
    t.record_checks({"balance": {}, "coverage": ["X-1: no coverage state"]})
    t.finish("failed")
    run = read_json(t, "run.json")
    assert len(run["inputs"]["input.csv"]) == 64
    assert run["checks"]["balance"] == {"ok": True, "problems": {}}
    assert run["checks"]["coverage"]["ok"] is False


def test_crash_inside_with_finishes_as_error(tmp_path):
    """An exception escaping `with Tracer` is recorded and the run still writes run.json as 'error'."""
    with pytest.raises(ZeroDivisionError):
        with Tracer("may", runs_dir=tmp_path) as t:
            1 / 0
    run = read_json(t, "run.json")
    assert run["status"] == "error"
    assert "ZeroDivisionError" in run["errors"][0]["message"]
    assert "traceback" in run["errors"][0]


def test_with_block_without_finish_is_an_error(tmp_path):
    """Forgetting finish() must not leave a run 'running' forever."""
    with Tracer("may", runs_dir=tmp_path) as t:
        pass
    assert read_json(t, "run.json")["status"] == "error"


def test_finish_guards(tmp_path):
    """finish() takes only known statuses, runs once, and no event can follow it."""
    t = Tracer("may", runs_dir=tmp_path)
    with pytest.raises(ValueError):
        t.finish("ok")
    t.finish("passed")
    assert "passed" in RUN_STATUSES
    with pytest.raises(RuntimeError):
        t.finish("failed")
    with pytest.raises(RuntimeError):
        t.warn("too late")


def test_run_folders_never_collide(tmp_path):
    """Two runs never share a folder; reusing a run_id is refused."""
    a, b = Tracer("may", runs_dir=tmp_path), Tracer("may", runs_dir=tmp_path)
    assert a.dir != b.dir
    with pytest.raises(FileExistsError):
        Tracer("may", runs_dir=tmp_path, run_id=a.run_id)


def test_dirty_paths_counts_only_what_decides_the_books(tmp_path, monkeypatch):
    """In a scratch repo: a changed engine module, an untracked fixture and a changed CSV are dirty; tests,
    may_expected.json and the published portal data are not (they do not change the books)."""
    import subprocess
    import tracer

    def git(*args):
        """Run git in the scratch repo (no global config needed)."""
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=tmp_path,
                       check=True, capture_output=True)
    for rel in ("engine/compute.py", "data/csv/Apr_Bank.csv", "engine/tests/test_x.py", "portal/public/data/apr/entries.json"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("v1\n")
    git("init", "-q")
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    monkeypatch.setattr(tracer, "ROOT", tmp_path)
    assert tracer.dirty_paths() == [] and tracer.git_state()["dirty"] is False
    for rel in ("engine/compute.py", "data/csv/Apr_Bank.csv", "engine/tests/test_x.py", "portal/public/data/apr/entries.json"):
        (tmp_path / rel).write_text("v2\n")
    (tmp_path / "engine/fixtures").mkdir()
    (tmp_path / "engine/fixtures/readings_may.json").write_text("{}")
    (tmp_path / "engine/may_expected.json").write_text("{}")
    assert tracer.dirty_paths() == ["data/csv/Apr_Bank.csv", "engine/compute.py", "engine/fixtures/readings_may.json"]
    state = tracer.git_state()
    assert state["dirty"] is True and state["dirty_paths"] == tracer.dirty_paths() and state["commit"]
