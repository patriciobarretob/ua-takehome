"""pytest setup shared by every engine test.

Puts engine/ on sys.path so tests import modules the same way the scripts do (`from common import ...`),
and offers small fixtures. Tests never call the Anthropic API: the model client is injected and faked.

Run: .venv/bin/pytest engine/tests
"""
import sys
from pathlib import Path

import pytest

ENGINE = Path(__file__).resolve().parent.parent
if str(ENGINE) not in sys.path:
    sys.path.insert(0, str(ENGINE))


@pytest.fixture
def rules():
    """A fresh copy of engine/rules.json per test, so a test may mutate it safely."""
    from common import load_rules
    return load_rules()


def make_line(source_id="K-401", account=6400, debit="", credit="", decided_by="Rule",
              reason="R-01: test line", question="", entry=None):
    """One entry line in the engine's output shape, with sensible defaults for tests."""
    return {"entry": entry or source_id, "source_tab": "Apr Bank", "source_id": source_id, "account": account,
            "debit": debit, "credit": credit, "decided_by": decided_by, "reason": reason, "question": question}


@pytest.fixture
def line():
    """The make_line factory as a fixture: line(account=1000, credit=3200)."""
    return make_line


@pytest.fixture
def tracer(tmp_path):
    """A real Tracer writing into a temp folder, so tests can also assert on trails and coverage."""
    from tracer import Tracer
    return Tracer("test", runs_dir=tmp_path / "runs")


@pytest.fixture(scope="session")
def closed(tmp_path_factory):
    """Every built stage run once per month on the real workbook with the fixture readings:
    {"apr": outputs, "may": outputs}, each stage_eval.run_stages() plus its "tracer" (finished).
    Session-scoped because the pipeline is deterministic; tests that mutate inputs copy them first."""
    from common import load_rules
    from stage_eval import run_stages
    from tracer import Tracer
    rules = load_rules()
    out = {}
    for key in ("apr", "may"):
        t = Tracer(key, runs_dir=tmp_path_factory.mktemp("runs"))
        out[key] = run_stages(key, t, rules)
        out[key]["tracer"] = t
        t.finish("passed")
    return out


def entry_of(outs, sid):
    """{account: (debit, credit)} of one source's output lines (None on the empty side), for assertions."""
    return {ln["account"]: (ln["debit"], ln["credit"]) for ln in outs["lines"] if ln["source_id"] == sid}


@pytest.fixture
def entry():
    """The entry_of helper as a fixture: entry(closed['may'], 'K-508')."""
    return entry_of
