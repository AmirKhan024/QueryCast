"""LLM eval harness: golden bundles from saved results, judge parsing, a full run on a fake API."""

import json

import httpx
import pytest
from pydantic import SecretStr

from querycast.advisor import explain as X
from querycast.advisor import explain_eval as E
from querycast.advisor.candidates import Candidate

T = Candidate("call_records", ("started_at",))
P = Candidate("subscribers", ("msisdn",), "text_pattern_ops")


def _q(used, helped, before, after):
    return {
        "with_ms": [after] * 3,
        "without_ms": [before] * 3,
        "saved_ms": before - after,
        "helped": helped,
        "used": used,
        "with_shape": f"Aggregate > Index Only Scan[{T.name}]",
        "without_shape": "Aggregate > Seq Scan",
    }


def result():
    key = "|".join(sorted([T.label, P.label]))
    return {
        "config": {"scale": "s", "schema": None, "source": "handwritten"},
        "workload": {"queries": 3},
        "write_profiles": {"data_rate": {"call_records": 2400.0}},
        "writes": {T.label: {"per_row_us_median": 3.95}, P.label: {"per_row_us_median": 1.5}},
        "index_sizes_mb": {T.label: 5.5},
        "methods": {
            "expert": {"indexes": [T.label]},
            "advisor_verified:read_only": {
                "indexes": [T.label, P.label],
                "precision": {"indexes": {T.label: {"read_gain_ms_per_hour": 1820.4}}},
                "break_even_inserts_per_hour": {T.label: 460000},
            },
            "advisor_verified:heavy_100x": {"indexes": []},
        },
        "queries": {
            key: {
                "q1": _q([T.name], True, 11.0, 0.5),
                "q2": _q([T.name], False, 2.0, 2.0),  # used but not helped: left out
                "q3": _q([P.name], True, 4.0, 1.0),
            }
        },
    }


def test_label_round_trip():
    for c in (T, P, Candidate("a", ("x", "y"))):
        assert E.candidate_from_label(c.label) == c


def test_golden_bundles_use_measured_numbers_only():
    bundles = E.dedupe(E.golden_bundles(result(), "hw-s"))
    ids = [b["id"] for b in bundles]
    assert ids == [
        f"hw-s:advisor_verified:read_only:{T.label}",
        f"hw-s:advisor_verified:read_only:{P.label}",
        "hw-s:advisor_verified:read_only:set",
        "hw-s:advisor_verified:heavy_100x:none",
    ]
    t = bundles[0]["facts"]["recommended"][0]
    assert t["statement"].startswith('CREATE INDEX "qca_call_records__started_at" ON "bench_s"')
    assert [q["ms_before"] for q in t["queries"]] == [11.0]
    assert t["queries"][0]["operators_after"] == ["Aggregate", "Index Only Scan"]
    assert t["size_mb"] == 5.5 and t["break_even_inserts_per_hour"] == 460000
    assert t["extra_write_ms_per_hour"] == pytest.approx(9.48)
    for b in bundles:  # the template must always be acceptable to the checker
        assert X.check(X.template(b["facts"]), b["facts"]) == []


def test_parse_judgement():
    j = E.parse_judgement(
        'Sure: {"unsupported_claims": ["10x"], "faithfulness": "4", "relevance": 5, '
        '"clarity": 5, "covers_plan_change": true, "covers_time_change": true, '
        '"covers_trade_off": false, "says_measured_or_predicted": true}'
    )
    assert j["faithfulness"] == 4 and j["unsupported_claims"] == ["10x"]
    assert j["covers_trade_off"] is False


def test_judge_must_differ():
    with pytest.raises(ValueError):
        E.run([], SecretStr("k"), None, model="m", judge_model="m")


def test_full_run_on_a_fake_api(tmp_path):
    src = tmp_path / "advisor-eval.json"
    src.write_text(json.dumps(result()))
    judgement = json.dumps(
        {
            "unsupported_claims": [],
            "faithfulness": 5,
            "relevance": 4,
            "clarity": 5,
            "covers_plan_change": True,
            "covers_time_change": True,
            "covers_trade_off": True,
            "says_measured_or_predicted": True,
        }
    )
    calls = {"n": 0}

    def handler(request):
        body = json.loads(request.content)
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"retry-after": "0"})
        if body["model"] == "judge":
            assert body["response_format"] == {"type": "json_object"}
            text = judgement
        else:
            text = "Q1 is now 99x faster."  # an invented number: rejected by the checker
        return httpx.Response(200, json={"choices": [{"message": {"content": text}}]})

    groq = E.Groq(SecretStr("k"), httpx.Client(transport=httpx.MockTransport(handler)), 0)
    path = E.run([src], SecretStr("k"), tmp_path, model="explainer", judge_model="judge", groq=groq)
    report = json.loads(path.read_text(encoding="utf-8"))
    s = report["summary"]
    assert s["bundles"] == 4 and s["llm_errors"] == 0
    assert s["acceptance_rate"] == 0.0
    assert s["checker_problem_kinds"] == {"number not in the facts": 4}
    assert s["judge_on_template"]["n"] == 4 and s["judge_on_template"]["faithfulness"] == 5
