"""Tests for engine/eval.py: the referee's own selftest, run under pytest, plus its provenance logic.

The selftest feeds eval.py a golden copy of the approved April entries and 17 variants (16 broken,
1 harmless renumbering of month-end ids) and asserts exactly which checks fire for each: 19 verdicts
in all. If eval.py is wrong, the engine could pass while wrong, so this test guards every later phase.
Run: .venv/bin/pytest engine/tests/test_eval.py
"""
import eval as referee  # the module is named eval.py; aliased so it does not shadow the builtin

# Total verdicts the selftest prints (one per check() call in eval.selftest).
SELFTEST_VERDICTS = 19


def test_selftest_all_verdicts_right(capsys):
    """Every selftest verdict is 'ok' and the selftest returns 0."""
    assert referee.selftest() == 0
    out = capsys.readouterr().out
    assert out.count("  ok   ") == SELFTEST_VERDICTS
    assert "FAIL" not in out


def test_reasons_check_is_load_bearing(monkeypatch, capsys):
    """With the reasons check switched off, exactly the three provenance verdicts fail.
    Proves the April gate now verifies what decided each line, not only its amounts."""
    monkeypatch.setattr(referee, "check_reasons", lambda lines, rules: {})
    assert referee.selftest() == 1
    failed = [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("  FAIL")]
    assert len(failed) == 3 and all("reasons only" in ln for ln in failed)


def test_reasons_is_a_graded_check():
    """evaluate() reports 'reasons' alongside the other checks, so a wrong citation fails eval."""
    assert "reasons" in referee.CHECKS


def test_golden_provenance(rules):
    """The golden copy reads the Correction column the way the engine must decide:
    overridden ids lose, not-yet-effective ids are ignored, no correction means a firm rule."""
    by_id = {i["id"]: i for i in rules["rules"] + rules["corrections"]}
    lines = {(ln["source_id"], ln["account"]): ln for ln in referee.expected_lines()}
    prov = lambda sid, acct: referee.golden_provenance(lines[(sid, acct)], by_id)  # noqa: E731
    assert prov("K-408", 6150)[0] == "Correction" and prov("K-408", 6150)[1].startswith("C-02:")
    assert prov("B-404", 5000)[1].startswith("C-09:")       # 'C-03, C-09': C-09 overrides C-03
    assert prov("CC-417", 6500) == ("Rule", "R-01: golden copy of Apr Entries")  # C-13 starts 2026-06-01
    assert prov("K-401", 6400)[0] == "Rule"                 # no correction on rent


def test_rules_json_matches_workbook(rules):
    """rules.json has not drifted from the Firm Rules and Apr Corrections tabs."""
    assert referee.lint_rules(rules) == []


def test_answer_key_balances():
    """Apr Entries balances entry by entry (the answer key itself is consistent)."""
    lines = referee.expected_lines()
    assert len(lines) == 155
    assert referee.check_balance(lines) == {}
