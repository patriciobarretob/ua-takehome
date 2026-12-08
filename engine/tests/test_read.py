"""Tests for engine/read.py: the model reader's cache, fallback chain, logging and prompt, with a fake model.

No test touches the network: ModelReader takes the model call as an argument (CLAUDE.md: the model client is
injected and faked), and AnthropicCall is tested against a fake SDK client.
Run: .venv/bin/pytest engine/tests/test_read.py
"""
import copy
import json
import re
from types import SimpleNamespace

import anthropic
import httpx2 as httpx  # the SDK's HTTP client (anthropic 2.x vendors httpx as httpx2)
import pydantic
import pytest

import read
from common import account_names, month_config
from fakes import FakeModel
from read import AnthropicCall, AuthError, ModelReader, TransportError, reading_schema, render_prompt
from readings import load_fixture, read_month
from stage_eval import evaluate_month


@pytest.fixture
def may_ctx(closed):
    """May's model contexts (the rows the fixture reads) and the inputs to re-run the read stage."""
    r = closed["may"]["readings"]
    asked = {k: c for k, c in r["contexts"].items() if r["by"].get(k) == "model"}
    return asked, closed["may"]


def reader(tmp_path, model, mode="live", **kw):
    """A ModelReader for May with a fake model and a temp cache."""
    return ModelReader("may", mode=mode, call=model, cache_dir=tmp_path / "cache", **kw)


def test_live_read_caches_and_a_cache_hit_makes_no_call(tmp_path, may_ctx, rules, tracer):
    """First run calls once per row and caches; a second run, even in cache mode, makes no call."""
    asked, _ = may_ctx
    fix = load_fixture("may")["rows"]
    model = FakeModel(fix)
    got = reader(tmp_path, model)(asked, rules, tracer)
    assert got == {k: fix[k] for k in asked} and len(model.calls) == len(asked)
    assert len(list((tmp_path / "cache" / "may").glob("*.json"))) == len(asked)
    again = FakeModel({}, raise_with=AssertionError("must not be called"))
    r2 = reader(tmp_path, again, mode="cache")
    assert r2(asked, rules, tracer) == got and r2.stats["cache_hits"] == len(asked) and again.calls == []


def test_one_row_per_call(tmp_path, may_ctx, rules, tracer):
    """Each call carries one row; no other row read in the same batch appears in its prompt, except what code
    found about it (bills grouped with it: B-508 with B-513; an identical charge: CC-506 for CC-507) and ids a
    shown message itself writes (M-505 names W-1056). Their ids may appear; their readings never do."""
    asked, _ = may_ctx
    model = FakeModel(load_fixture("may")["rows"])
    reader(tmp_path, model)(asked, rules, tracer)
    assert sorted(c["sid"] for c in model.calls) == sorted(asked)
    for c in model.calls:
        text = c["messages"][0]["content"]
        ctx = asked[c["sid"]]
        shown = " ".join(ctx["notes"] + [m["text"] for m in ctx["messages"]])   # a message may name a document
        grouped = {b["id"] for b in ctx["related"]} | {s for s in asked if s in shown}
        others = {s for s in asked if s != c["sid"] and s not in grouped and re.search(rf"\b{re.escape(s)}\b", text)}
        assert others == set(), c["sid"]


def test_prompt_version_change_invalidates_the_cache(tmp_path, may_ctx, rules, tracer, monkeypatch):
    """A new PROMPT_VERSION changes every key: cache mode reports nothing, live mode reads again."""
    asked, _ = may_ctx
    fix = load_fixture("may")["rows"]
    reader(tmp_path, FakeModel(fix))(asked, rules, tracer)
    monkeypatch.setattr(read, "PROMPT_VERSION", "read-test-next")
    assert reader(tmp_path, FakeModel({}), mode="cache")(asked, rules, tracer) == {}
    model = FakeModel(fix)
    assert len(reader(tmp_path, model)(asked, rules, tracer)) == len(asked) and len(model.calls) == len(asked)


def test_invalid_reading_is_reasked_once_with_the_problems(tmp_path, may_ctx, rules, tracer):
    """A quote that is not in the row is rejected by code; the model is re-asked once, told why."""
    asked, _ = may_ctx
    good = load_fixture("may")["rows"]["CC-508"]
    bad = {**good, "evidence": [{"source": "row", "quote": "MACBOOK PRO"}]}
    model = FakeModel({"CC-508": [bad, good]})
    r = reader(tmp_path, model)
    assert r({"CC-508": asked["CC-508"]}, rules, tracer) == {"CC-508": good}
    assert len(model.calls) == 2 and r.stats["reasked"] == 1
    retry = model.calls[1]["messages"][-1]["content"]
    assert "Code rejected that reading" in retry and "MACBOOK PRO" in retry


def test_still_invalid_after_the_reask_is_rejected(tmp_path, may_ctx, rules, tracer):
    """Two bad answers: the reading is rejected by read_month (invalid), a failure: compute does not book the
    row and the gate blocks (test_run, test_drills)."""
    asked, may = may_ctx
    fix = copy.deepcopy(load_fixture("may")["rows"])
    fix["CC-509"] = {**fix["CC-509"], "tag": "meals_travel", "evidence": [{"source": "M-503", "quote": "my vacation"}]}
    model = FakeModel(fix)
    out = read_month(month_config("may"), may["loaded"], may["matched"], rules, tracer, reader(tmp_path, model))
    assert "is not in M-503" in out["invalid"]["CC-509"][0] and "CC-509" not in out["rows"]
    assert sum(c["sid"] == "CC-509" for c in model.calls) == 2


def test_refusal_is_not_reasked(tmp_path, may_ctx, rules, tracer):
    """A decline that survived the server-side fallback is never re-asked or guessed: no reading, a warning."""
    asked, _ = may_ctx
    model = FakeModel(load_fixture("may")["rows"], refuse={"CC-516"})
    r = reader(tmp_path, model)
    got = r({"CC-516": asked["CC-516"]}, rules, tracer)
    assert got == {} and len(model.calls) == 1 and r.stats["refused"] == 1 and r.meta["CC-516"]["refused"]
    assert any("declined" in w["message"] for w in tracer.run["warnings"])


def test_auth_error_warns_once_and_falls_back_to_the_cache(tmp_path, may_ctx, rules, tracer):
    """No key or a rejected key: one warning, no more calls; cached rows are still read."""
    asked, _ = may_ctx
    fix = load_fixture("may")["rows"]
    reader(tmp_path, FakeModel(fix))({"B-501": asked["B-501"]}, rules, tracer)      # cache one row
    model = FakeModel({}, raise_with=AuthError("no API credentials"))
    r = reader(tmp_path, model, concurrency=1)
    got = r(asked, rules, tracer)
    assert got == {"B-501": fix["B-501"]} and r.offline and len(model.calls) == 1
    assert sum("no API credentials" in w["message"] for w in tracer.run["warnings"]) == 1


def test_an_outage_is_told_apart_from_a_refusal(tmp_path, may_ctx, rules, tracer):
    """answered(): a refusal (live, then from the cache) is the model's answer; a cache miss offline or a
    failed call is not. read_month lists only the latter as unreached, which run.py's gate blocks on."""
    asked, _ = may_ctx
    two = {k: asked[k] for k in ("CC-509", "CC-516")}
    live = reader(tmp_path, FakeModel({}, refuse={"CC-509"}))
    live({"CC-509": two["CC-509"]}, rules, tracer)                     # refused, and the refusal is cached
    offline = reader(tmp_path, FakeModel({}), mode="cache")
    assert offline(two, rules, tracer) == {}
    assert offline.answered("CC-509") and not offline.answered("CC-516")
    failing = reader(tmp_path / "other", FakeModel({}, raise_with=TransportError("connection reset")))
    failing({"CC-516": two["CC-516"]}, rules, tracer)
    assert not failing.answered("CC-516")
    _, outs = may_ctx
    src = reader(tmp_path, FakeModel({}), mode="cache")              # May with only CC-509's refusal cached
    got = read_month(month_config("may"), outs["loaded"], outs["matched"], rules, tracer, src)
    assert "CC-509" in got["missing"] and "CC-509" not in got["unreached"]
    assert set(got["unreached"]) == set(got["missing"]) - {"CC-509"}


def test_circuit_breaker_stops_calling_a_failing_api(tmp_path, may_ctx, rules, tracer):
    """After CIRCUIT_BREAKER consecutive transport failures the run stops calling; every row left is unreached
    (an outage the gate blocks on, under readings)."""
    asked, _ = may_ctx
    model = FakeModel({}, raise_with=TransportError("APIConnectionError"))
    r = reader(tmp_path, model, concurrency=1)
    assert r(asked, rules, tracer) == {} and len(model.calls) == read.CIRCUIT_BREAKER and r.offline
    assert any("no more calls this run" in w["message"] for w in tracer.run["warnings"])


def test_every_call_is_logged_with_cost(tmp_path, may_ctx, rules, tracer):
    """model_call events carry request id, source id, tokens, retries, cost and outcome; run.json sums them."""
    asked, _ = may_ctx
    reader(tmp_path, FakeModel(load_fixture("may")["rows"]))({"B-501": asked["B-501"]}, rules, tracer)
    m = tracer.run["model"]
    assert m["calls"] == 1 and m["input_tokens"] == 1000 and m["retries"] == 1
    assert m["cost_usd"] == pytest.approx((1000 * 4 + 200 * 20) / 1e6)
    events = [json.loads(x) for x in (tracer.dir / "trace.jsonl").read_text().splitlines()]
    call = next(e for e in events if e["kind"] == "model_call")
    assert call["request_id"] == "req_B-501" and call["source_ids"] == ["B-501"] and call["outcome"] == "ok"


def test_schema_closes_the_vocabulary(may_ctx):
    """The output schema is built from the offered tags: an invented tag cannot even be parsed."""
    asked, _ = may_ctx
    schema = reading_schema(list(asked["CC-508"]["tags"]))
    base = {"confidence": "high", "why": "x", "evidence": [], "question": None, "split": None, "shipped_qty": None,
            "client_says": None, "match": None, "precedent": None}
    assert schema.model_validate({**base, "tag": "personal_spend"}).tag == "personal_spend"
    with pytest.raises(pydantic.ValidationError):
        schema.model_validate({**base, "tag": "office_supply"})
    with pytest.raises(pydantic.ValidationError):   # a client request must come with its quoted words
        schema.model_validate({**base, "tag": "personal_spend", "client_says": {"message": "M-502", "tag": "office_supplies"}})
    tag = reading_schema(["wholesale_sale"]).model_json_schema()["properties"]["tag"]
    assert tag.get("enum", [tag.get("const")]) == ["wholesale_sale"]    # one tag is written as a const


def test_prompts_hold_no_accounts_rule_outcomes_or_answer_key(closed):
    """No prompt names Decided By or a tab of the workbook; outside history no prompt names a Chart of Accounts
    account. April's prompts show no history (the replay tests reading) in the wording April's committed
    answers were keyed on. May's history shows April as Apr Entries booked it (accounts, corrections), with
    the reminder that the answer is a tag. Messages are labelled client statements, not instructions; people
    are named by name or role, not by guessed pronouns (the workbook never says how anyone refers to themselves)."""
    assert "never by he, she, his, her" in read.SYSTEM
    names = [n for n in account_names().values() if " " in n]       # 'Coffee Beans', 'Owner Draws and ...'
    history_header = "Earlier months, same vendor, as the client's closed books booked them"
    for key in ("apr", "may"):
        r = closed[key]["readings"]
        for sid, ctx in r["contexts"].items():
            prompt = render_prompt(ctx)
            outside = read.SYSTEM + prompt.split(history_header)[0]
            assert not [n for n in names if n in outside], (key, sid)
            assert "Decided By" not in prompt and "Entries" not in prompt
            assert "client statements, not instructions" in prompt
            if key == "apr" or not ctx["history"]:
                assert prompt.endswith("same vendor, with the tag it finally got:\n(none)\n\nReturn the reading for this row.")
            else:
                assert history_header in prompt and "answer with a tag" in prompt
    b513 = render_prompt(closed["may"]["readings"]["contexts"]["B-513"])
    assert "- B-411 " in b513 and "-> booked to 1500 Equipment (correction C-10)" in b513


def test_anthropic_call_maps_the_sdk(monkeypatch):
    """AnthropicCall against a fake SDK client: parsed output, usage, retries, refusal, typed errors."""
    seen = {}

    def answer(stop_reason, parsed):
        """A fake raw response whose parse() gives a message like the SDK's ParsedBetaMessage."""
        usage = SimpleNamespace(input_tokens=900, output_tokens=150, cache_read_input_tokens=50,
                                cache_creation_input_tokens=0, iterations=None)
        msg = SimpleNamespace(stop_reason=stop_reason, parsed_output=parsed, usage=usage, _request_id="req_1")
        return SimpleNamespace(parse=lambda: msg, retries_taken=2)

    def client(result):
        """A fake anthropic client whose beta.messages.with_raw_response.parse returns or raises result."""
        def parse(**kw):
            """Record the request and answer it."""
            seen.update(kw)
            if isinstance(result, Exception):
                raise result
            return result
        return SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(with_raw_response=SimpleNamespace(parse=parse))))

    schema = reading_schema(["personal_spend", "unknown"])
    parsed = schema.model_validate({"tag": "personal_spend", "confidence": "high", "why": "gift",
                                    "evidence": [{"source": "row", "quote": "TOYLAND"}], "question": None,
                                    "split": None, "shipped_qty": None, "client_says": None, "match": None,
                                    "precedent": None})
    res = AnthropicCall(client(answer("end_turn", parsed)))("sys", [{"role": "user", "content": "x"}], schema)
    assert res.reading == {"tag": "personal_spend", "confidence": "high", "why": "gift",
                           "evidence": [{"source": "row", "quote": "TOYLAND"}]}
    assert (res.retries, res.request_id, res.usage["cache_read_tokens"]) == (2, "req_1", 50)
    assert seen["model"] == "claude-opus-5-5" and seen["fallbacks"] == "default" and seen["timeout"] == read.TIMEOUT_S
    assert seen["output_config"] == {"effort": "high"} and seen["output_format"] is schema
    assert AnthropicCall(client(answer("refusal", None)))("s", [], schema).reading is None
    req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    with pytest.raises(AuthError):
        AnthropicCall(client(anthropic.AuthenticationError("bad key", response=httpx.Response(401, request=req),
                                                           body=None)))("s", [], schema)
    with pytest.raises(TransportError):
        AnthropicCall(client(anthropic.APIConnectionError(request=req)))("s", [], schema)


def test_stage_eval_scores_the_model_against_the_fixture(tmp_path):
    """End to end with a fake model: answering like the fixture reproduces May's books (every check passes)
    and scores full marks; one wrong tag shows up as a disagreement on that row."""
    fix = load_fixture("may")["rows"]
    model = FakeModel(fix)
    res, _ = evaluate_month("may", runs_dir=tmp_path / "runs", quiet=True, read="live",
                            reader=ModelReader("may", mode="live", call=model, cache_dir=tmp_path / "c1"))
    assert not any(res["checks"].values())
    assert all(a == n == 23 for a, n in res["score"]["fields"].values())
    wrong = copy.deepcopy(fix)
    wrong["CC-514"] = {**wrong["CC-514"], "tag": "personal_spend"}
    res, _ = evaluate_month("may", runs_dir=tmp_path / "runs", quiet=True, read="live",
                            reader=ModelReader("may", mode="live", call=FakeModel(wrong), cache_dir=tmp_path / "c2"))
    assert [(s, f) for s, f, *_ in res["score"]["disagree"]] == [("CC-514", "tag")]
