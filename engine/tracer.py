"""Run tracing: one record per engine run, so every step and decision can be followed afterwards.

Every engine run gets a Tracer. It writes one folder, engine/runs/{run_id}/ (gitignored), with:

  trace.jsonl     Append-only event log, one JSON object per line, flushed as it happens, so a run
                  that crashes still leaves its trail. Every event has:
                    {"seq": 1, "ts": "2026-12-07T21:40:01.123+00:00", "run_id": "...",
                     "stage": "match" | null, "kind": "...", ...data}
                  kinds: run_start, stage_start, stage_end, trail, cover, model_call, warning, error, run_end.

  decisions.json  Per source row, what happened to it and why, in order (the portal's decision trail):
                    {"K-408": {"coverage": {"state": "booked"},
                               "trail": [{"seq": 12, "stage": "match", "step": "match", ...}, ...]}}
                  step is one of TRAIL_STEPS (below), so the portal can render each kind the same way.

  run.json        The run summary (the portal's run strip). Written at finish():
                    {"schema": 1, "run_id", "month", "read_mode", "status": "running|passed|failed|error",
                     "started_at", "finished_at", "duration_ms", "git": {"commit", "dirty", "dirty_paths"},
                     "inputs": {file name: sha256}, "stages": [{"name", "status", "started_at", "ms",
                     "counts": {...}, "error"}], "coverage": {state: count}, "model": {"calls", "input_tokens",
                     "output_tokens", "cache_read_tokens", "cache_write_tokens", "retries", "fallbacks",
                     "cost_usd", "latency_ms"}, "warnings": [...], "errors": [...], "checks": {...}}

Usage:
    with Tracer("may", read_mode="cache") as t:
        with t.stage("match") as s:
            t.trail("K-504", "match", settles="HB-2211", how="reference in description")
            t.cover("K-504", "booked")
            s.count("settled", 1)
        t.finish("passed")
An exception that escapes the `with Tracer` block is recorded and the run finishes as "error".

Run: imported by the engine stages; tested by engine/tests/test_tracer.py.
"""
import hashlib
import json
import secrets
import subprocess
import time
import traceback
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from common import ROOT, RUNS_DIR, write_json

# Bump when run.json / decisions.json change shape; the portal refuses data with another schema.
SCHEMA_VERSION = 1

# What a decision-trail step can be. A closed list, so a typo fails loudly instead of creating
# a step the portal cannot show. In pipeline order:
#   input     the source row as loaded (and any validation note)
#   match     settlement, duplicate, group or counterparty found by code
#   read      the model's reading (tag, evidence, confidence, question, cache hit, call details)
#   consider  one rule or correction checked against the line, with verdict and reason
#   decide    the winner and why (correction, rule, tag default T-<tag> or Ask Client)
#   date      which date decided the month, and whether the line is deferred
#   math      a computation with its inputs and result (loan split, proration, true-up)
#   lines     the journal lines produced, or why none
#   flag      something the accountant must look at (message conflict, low confidence, duplicate)
#   error     an exception isolated to this row
TRAIL_STEPS = ("input", "match", "read", "consider", "decide", "date", "math", "lines", "flag", "error")

# Coverage states that hold a row out of this month's booking. Once set, cover() will not replace
# them (see Tracer.cover): a later 'booked' would hide the held row or book it twice.
LOCKED_COVERAGE = ("quarantined", "duplicate", "booked_earlier")

# Run end states. "passed"/"failed" are decided by the hard checks; "error" means the run crashed.
RUN_STATUSES = ("passed", "failed", "error")

# Numeric fields of a model call that are summed into run.json "model".
MODEL_SUM_FIELDS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens",
                    "retries", "fallbacks", "cost_usd", "latency_ms")


def utc_now():
    """Current time as an ISO 8601 string in UTC with milliseconds (sortable, unambiguous)."""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def sha256_file(path):
    """Hex sha256 of a file's bytes. Recorded per input so two runs can be compared: same hashes,
    same inputs (a changed rules.json or CSV explains a changed result)."""
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


# What decides a run's output: the inputs (data/) and the engine (code, rules.json, fixtures, the model's cached
# answers). Uncommitted changes there mean the recorded commit does not reproduce the run. Not counted: the
# tests, the gitignored run folders, and the accountant's hand-written expectation files (*_expected.json:
# graded against by eval.py, never read by the engine, which is why they are matched by suffix and not named
# here); the published outputs live in portal/, outside these paths.
DECIDES_OUTPUT = ("data", "engine")
NOT_DECISIVE = ("engine/tests/", "engine/runs/")
EXPECTATION_SUFFIX = "_expected.json"


def dirty_paths():
    """Repo-relative paths under DECIDES_OUTPUT with uncommitted changes (modified, staged or untracked), or
    None if git cannot be read. Never raises: tracing must not be the reason a run fails."""
    try:
        out = subprocess.run(["git", "status", "--porcelain", "--untracked-files=all", "--", *DECIDES_OUTPUT],
                             cwd=ROOT, capture_output=True, text=True, timeout=5)
        if out.returncode != 0:
            return None
    except (OSError, subprocess.SubprocessError):
        return None
    paths = []
    for line in out.stdout.splitlines():
        path = line[3:].split(" -> ")[-1].strip('"')   # 'XY path', or 'R  old -> new' for a rename
        if not path.startswith(NOT_DECISIVE) and not path.endswith(EXPECTATION_SUFFIX):
            paths.append(path)
    return sorted(paths)


def git_state():
    """{"commit": short hash, "dirty": bool, "dirty_paths": [path]} of the repo, or None values if git is
    unavailable. dirty: uncommitted changes to what decides the output (dirty_paths), so the commit alone
    does not reproduce this run. Never raises."""
    try:
        commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True,
                                text=True, timeout=5).stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        commit = None
    paths = dirty_paths()
    return {"commit": commit, "dirty": None if paths is None else bool(paths), "dirty_paths": paths}


class StageHandle:
    """What `with tracer.stage(name) as s` yields: lets the stage record its counts
    (rows loaded, lines settled, calls made) into its run.json entry."""

    def __init__(self, record):
        """record: the stage's dict inside run.json "stages" (mutated in place)."""
        self.record = record

    def count(self, key, n=1):
        """Add n to a named counter of this stage (e.g. count("rows", 26))."""
        self.record["counts"][key] = self.record["counts"].get(key, 0) + n


class Tracer:
    """Collects everything one engine run does and writes it to engine/runs/{run_id}/."""

    def __init__(self, month, read_mode=None, runs_dir=None, run_id=None):
        """month: 'apr' or 'may'. read_mode: who read the rows no vendor alias decides ('fixture', 'cache'
        or 'live'; read.py reads one row per call), recorded for
        comparison between runs. runs_dir: where run folders go (tests pass a temp dir).
        run_id: default '{month}-{UTC timestamp}-{4 hex}', unique and sortable by time."""
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        self.run_id = run_id or f"{month}-{stamp}-{secrets.token_hex(2)}"
        self.dir = Path(runs_dir or RUNS_DIR) / self.run_id
        self.dir.mkdir(parents=True, exist_ok=False)  # never write into another run's folder
        self._log = (self.dir / "trace.jsonl").open("a", encoding="utf-8")
        self._seq = 0
        self._stage = None          # name of the stage currently running, stamped on every event
        self._t0 = time.perf_counter()
        self.decisions = {}         # source_id -> {"coverage": {...} | None, "trail": [...]}
        self.finished = False
        self.run = {
            "schema": SCHEMA_VERSION, "run_id": self.run_id, "month": month, "read_mode": read_mode,
            "status": "running", "started_at": utc_now(), "finished_at": None, "duration_ms": None,
            "git": git_state(), "inputs": {}, "stages": [], "coverage": {},
            "model": {"calls": 0, **{k: 0 for k in MODEL_SUM_FIELDS}},
            "warnings": [], "errors": [], "checks": {},
        }
        self.event("run_start", month=month, read_mode=read_mode)

    # ----- context manager: a crash still leaves a finished, readable run -----

    def __enter__(self):
        """Use as `with Tracer(...) as t:`."""
        return self

    def __exit__(self, exc_type, exc, tb):
        """On an escaping exception, record it and finish as 'error'. If the block ended without
        calling finish(), finish as 'error' too: a run must never be left 'running'.
        Returns False so the exception still propagates to the caller."""
        if self.finished:
            return False  # already closed with a real status; the log is closed, record nothing more
        if exc is not None:
            # Keep the tail of the traceback only: enough to locate the bug, bounded in size.
            self.error(f"run crashed: {exc_type.__name__}: {exc}",
                       traceback="".join(traceback.format_exception(exc_type, exc, tb))[-4000:])
        else:
            self.error("run ended without finish()")
        self.finish("error")
        return False

    # ----- the event log -----

    def event(self, kind, **data):
        """Append one event to trace.jsonl and flush it. Returns the event (with its seq).
        Flushing per event costs little at this size and means a crash loses nothing.
        Raises RuntimeError after finish(): a late event would be missing from run.json."""
        if self.finished:
            raise RuntimeError(f"run {self.run_id} is finished; no more events can be recorded")
        self._seq += 1
        ev = {"seq": self._seq, "ts": utc_now(), "run_id": self.run_id, "stage": self._stage, "kind": kind, **data}
        self._log.write(json.dumps(ev, default=str) + "\n")
        self._log.flush()
        return ev

    @contextmanager
    def stage(self, name):
        """Time one pipeline stage and record it in run.json "stages".
        Yields a StageHandle for counts. If the stage raises, it is marked failed with the error,
        and the exception propagates (the caller decides whether the run can continue)."""
        rec = {"name": name, "status": "running", "started_at": utc_now(), "ms": None, "counts": {}, "error": None}
        self.run["stages"].append(rec)
        outer, self._stage = self._stage, name
        self.event("stage_start")
        t = time.perf_counter()
        try:
            yield StageHandle(rec)
            rec["status"] = "ok"
        except Exception as e:
            rec["status"] = "failed"
            rec["error"] = f"{type(e).__name__}: {e}"
            raise
        finally:
            rec["ms"] = round((time.perf_counter() - t) * 1000, 1)
            self.event("stage_end", status=rec["status"], ms=rec["ms"], counts=rec["counts"], error=rec["error"])
            self._stage = outer

    # ----- per source row -----

    def _row(self, source_id):
        """The decisions.json record of one source row, created on first use."""
        return self.decisions.setdefault(source_id, {"coverage": None, "trail": []})

    def trail(self, source_id, step, **data):
        """Append one step to a source row's decision trail (and to the event log).
        step must be one of TRAIL_STEPS. data is free-form but should name its numbers,
        e.g. trail("K-408", "math", formula="23,420 x 9% / 12", interest=175.65)."""
        if step not in TRAIL_STEPS:
            raise ValueError(f"unknown trail step {step!r}; expected one of {TRAIL_STEPS}")
        ev = self.event("trail", source_id=source_id, step=step, **data)
        self._row(source_id)["trail"].append({k: v for k, v in ev.items() if k not in ("run_id", "kind", "source_id")})
        return ev

    def cover(self, source_id, state, **detail):
        """Set a source row's coverage state (see engine/checks.py COVERAGE_STATES), e.g.
        cover("W-1057", "deferred", month="2026-06"). Setting it again replaces the first and logs
        both, so a later stage can refine an earlier one (deferred -> booked).

        Except for LOCKED_COVERAGE: a row held out of booking (quarantined, duplicate, booked earlier)
        keeps that state. Overwriting it would either hide a held row (the ledger shows 'booked', so the
        row looks covered) or book it twice. The refused attempt is kept on the row as
        'overwrite_refused' and logged as an error; the coverage hard check fails the run on it.
        Validation of state names is the hard check's job, so a bad name is reported, not raised."""
        current = self._row(source_id)["coverage"]
        if current and current["state"] in LOCKED_COVERAGE and state != current["state"]:
            current.setdefault("overwrite_refused", []).append({"state": state, "stage": self._stage, **detail})
            self.error(f"{source_id} is {current['state']}; refused to change it to {state}",
                       source_id=source_id, attempted=state)
            return
        self._row(source_id)["coverage"] = {"state": state, **detail}
        self.event("cover", source_id=source_id, state=state, **detail)

    # ----- model calls, warnings, errors -----

    def model_call(self, **data):
        """Log one model API call and add its numbers to run.json "model".
        Expected keys (all optional): request_id, model, mode, source_ids, input_tokens, output_tokens,
        cache_read_tokens, cache_write_tokens, retries, fallbacks, cost_usd, latency_ms, outcome."""
        m = self.run["model"]
        m["calls"] += 1
        for k in MODEL_SUM_FIELDS:
            m[k] += data.get(k) or 0
        m["cost_usd"] = round(m["cost_usd"], 6)  # avoid float noise in the summary
        m["latency_ms"] = round(m["latency_ms"], 1)
        return self.event("model_call", **data)

    def warn(self, message, source_id=None, **data):
        """Something degraded but the run can go on (no API key, a fallback used). Kept in run.json."""
        w = {"message": message, "source_id": source_id, "stage": self._stage, **data}
        self.run["warnings"].append(w)
        self.event("warning", **w)

    def error(self, message, source_id=None, **data):
        """Something failed (a row's handler raised, a crash). Kept in run.json; a row-level error
        should also cover() the row as 'error' so it becomes a review item instead of disappearing."""
        e = {"message": message, "source_id": source_id, "stage": self._stage, **data}
        self.run["errors"].append(e)
        self.event("error", **e)

    # ----- inputs and checks -----

    def hash_inputs(self, paths):
        """Record sha256 of each input file (CSVs, rules.json) in run.json "inputs"."""
        for p in paths:
            self.run["inputs"][Path(p).name] = sha256_file(p)

    def record_checks(self, results):
        """Store hard-check results ({check: problems}) in run.json as {check: {"ok", "problems"}}."""
        self.run["checks"] = {name: {"ok": not probs, "problems": probs} for name, probs in results.items()}

    # ----- finishing -----

    def finish(self, status):
        """Close the run: write run.json and decisions.json, close the log. status: one of RUN_STATUSES.
        Idempotent guard: finishing twice raises, since it would hide which status was real."""
        if status not in RUN_STATUSES:
            raise ValueError(f"unknown run status {status!r}; expected one of {RUN_STATUSES}")
        if self.finished:
            raise RuntimeError(f"run {self.run_id} already finished as {self.run['status']}")
        self.run["status"] = status
        self.run["finished_at"] = utc_now()
        self.run["duration_ms"] = round((time.perf_counter() - self._t0) * 1000, 1)
        self.run["coverage"] = dict(Counter(r["coverage"]["state"] for r in self.decisions.values() if r["coverage"]))
        self.event("run_end", status=status, duration_ms=self.run["duration_ms"])
        self._log.close()
        write_json(self.dir / "decisions.json", self.decisions)
        write_json(self.dir / "run.json", self.run)
        self.finished = True
        return self.run
