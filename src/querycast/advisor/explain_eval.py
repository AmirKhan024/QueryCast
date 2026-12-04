"""Live evaluation of the LLM explainer on a golden set built from measured advisor results.

    querycast-advisor explain-eval reports/stage-4-results/advisor-eval-*.json

Golden set: facts bundles built from saved evaluation results (`advisor-eval-*.json`): one per
index of every measured method (its measured queries that it helped, write cost; break-even for
the advisor's), one per advisor set, plus the "nothing recommended" case. Real, measured
numbers only; deduplicated by facts hash.

For each bundle:
1. the explainer model writes an explanation (raw, no fallback);
2. our checker (`explain.check`) accepts or rejects it;
3. a different model judges both the LLM answer and our template against the facts with a fixed
   rubric (no self-grading). The judge's verdicts on rejected answers measure whether the checker
   rejects real problems or just strict wording.
"""

import json
import logging
import statistics
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from pydantic import SecretStr

from querycast.advisor import explain as X
from querycast.advisor.candidates import Candidate

logger = logging.getLogger("querycast.explain_eval")

DEFAULT_JUDGE = "qwen/qwen3.8-27b"
MAX_QUERIES_PER_INDEX = 4

JUDGE_PROMPT = (
    "You grade an explanation of a database index recommendation against the FACTS it was "
    "written from. A claim is supported only if the facts state it (rounding is fine; general "
    "database knowledge that adds no specific number, table, column, index or plan operator is "
    "fine). Reply with JSON only:\n"
    '{"unsupported_claims": [short quotes of claims the facts do not support], '
    '"faithfulness": 1-5 (5 = every specific claim supported), '
    '"relevance": 1-5 (explains this recommendation, not generic advice), '
    '"clarity": 1-5 (a developer understands it on first read), '
    '"covers_plan_change": true/false, "covers_time_change": true/false, '
    '"covers_trade_off": true/false, "says_measured_or_predicted": true/false}'
)


def candidate_from_label(label: str) -> Candidate:
    """Inverse of `Candidate.label`: "t(a, b text_pattern_ops)"."""
    table, rest = label.split("(", 1)
    cols, opclass = [], None
    for part in rest.rstrip(")").split(","):
        words = part.split()
        cols.append(words[0])
        if len(words) > 1:
            opclass = words[1]
    return Candidate(table.strip(), tuple(cols), opclass)


def _median(values: list[float]) -> float:
    return statistics.median(values)


def index_bundle(
    result: dict[str, Any], label: str, set_key: str, method: str
) -> dict[str, Any] | None:
    """Facts for one index, from the measurement of the set it was recommended in."""
    cand = candidate_from_label(label)
    schema = result["config"].get("schema") or f"bench_{result['config']['scale']}"
    reads = result["queries"].get(set_key, {})
    helped = [r for r in reads.values() if r["helped"] and cand.name in r["used"]]
    helped.sort(key=lambda r: r["saved_ms"], reverse=True)
    if not helped:
        return None
    m = result["methods"][method]
    write = result["writes"].get(label, {})
    rate = result["write_profiles"]["data_rate"].get(cand.table)
    return X.index_facts(
        label=label,
        ddl=cand.ddl(schema, cand.name).as_string(None),
        status="verified",
        size_mb=result.get("index_sizes_mb", {}).get(label),
        queries=[
            {
                "ms_before": _median(r["without_ms"]),
                "ms_after": _median(r["with_ms"]),
                "operators_before": X.plan_operators(r["without_shape"]),
                "operators_after": X.plan_operators(r["with_shape"]),
            }
            for r in helped[:MAX_QUERIES_PER_INDEX]
        ],
        write_us_per_row=write.get("per_row_us_median"),
        inserts_per_hour=rate,
        read_gain_ms_per_hour=m.get("precision", {})
        .get("indexes", {})
        .get(label, {})
        .get("read_gain_ms_per_hour"),
        break_even_inserts_per_hour=m.get("break_even_inserts_per_hour", {}).get(label),
    )


def golden_bundles(result: dict[str, Any], source: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    n_queries = result["workload"]["queries"]
    for method, m in result["methods"].items():
        advisor = method.startswith("advisor")
        labels = m.get("indexes", [])
        if not labels and advisor:
            out.append(
                {
                    "id": f"{source}:{method}:none",
                    "facts": X.recommendation_facts([], workload_queries=n_queries),
                }
            )
            continue
        set_key = "|".join(sorted(labels))
        per_index = [index_bundle(result, lbl, set_key, method) for lbl in labels]
        per_index = [b for b in per_index if b]
        for b in per_index:
            out.append(
                {
                    "id": f"{source}:{method}:{b['index']}",
                    "facts": X.recommendation_facts([b], workload_queries=n_queries),
                }
            )
        if advisor and len(per_index) > 1:  # baselines: per-index bundles only
            out.append(
                {
                    "id": f"{source}:{method}:set",
                    "facts": X.recommendation_facts(per_index, workload_queries=n_queries),
                }
            )
    return out


def dedupe(bundles: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen, out = set(), []
    for b in bundles:
        h = X.facts_hash(b["facts"])
        if h not in seen:
            seen.add(h)
            out.append({**b, "facts_hash": h})
    return out


class Groq:
    """Minimal chat client with 429 back-off (free-tier rate limits)."""

    def __init__(self, key: SecretStr, client: httpx.Client | None = None, pause_s: float = 2.0):
        self._key = key
        self._client = client or httpx.Client(timeout=60)
        self.pause_s = pause_s

    def chat(self, body: dict[str, Any]) -> str:
        for attempt in range(6):
            time.sleep(self.pause_s)
            r = self._client.post(
                X.GROQ_URL,
                json=body,
                headers={"Authorization": f"Bearer {self._key.get_secret_value()}"},
            )
            if r.status_code == 429:
                wait = float(r.headers.get("retry-after", 10 * (attempt + 1)))
                logger.info("rate limited, waiting %.0fs", wait)
                time.sleep(min(wait, 120))
                continue
            r.raise_for_status()
            return r.json()["choices"][0]["message"]["content"] or ""
        raise RuntimeError("rate limited six times in a row")


def explanation_body(model: str, facts: dict[str, Any]) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": model,
        "messages": X.build_messages(facts),
        "temperature": 0.2,
        "max_completion_tokens": 700,
    }
    if model.startswith("openai/gpt-oss"):
        body.update(reasoning_effort="low", include_reasoning=False)
    return body


def judge_body(model: str, facts: dict[str, Any], text: str) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": JUDGE_PROMPT},
            {
                "role": "user",
                "content": "FACTS:\n"
                + json.dumps(facts, indent=1, sort_keys=True)
                + "\n\nEXPLANATION:\n"
                + text,
            },
        ],
        "temperature": 0,
        "max_completion_tokens": 600,
        "response_format": {"type": "json_object"},
    }
    if model.startswith("qwen/"):
        body["reasoning_effort"] = "none"
    return body


def parse_judgement(text: str) -> dict[str, Any]:
    start, end = text.find("{"), text.rfind("}")
    d = json.loads(text[start : end + 1])
    return {
        "unsupported_claims": [str(c) for c in d.get("unsupported_claims", [])][:10],
        **{k: int(d[k]) for k in ("faithfulness", "relevance", "clarity")},
        **{
            k: bool(d.get(k))
            for k in (
                "covers_plan_change",
                "covers_time_change",
                "covers_trade_off",
                "says_measured_or_predicted",
            )
        },
    }


def _judge(groq: Groq, model: str, facts: dict[str, Any], text: str) -> dict[str, Any]:
    try:
        return parse_judgement(groq.chat(judge_body(model, facts, text)))
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        return {"error": type(exc).__name__}


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    def mean(xs: list[float]) -> float | None:
        return round(statistics.mean(xs), 3) if xs else None

    def scores(kind: str, pred) -> dict[str, Any]:
        js = [r[kind] for r in rows if pred(r) and "faithfulness" in r.get(kind, {})]
        return {
            "n": len(js),
            "faithfulness": mean([j["faithfulness"] for j in js]),
            "relevance": mean([j["relevance"] for j in js]),
            "clarity": mean([j["clarity"] for j in js]),
            "with_unsupported_claims": sum(bool(j["unsupported_claims"]) for j in js),
            "covers_trade_off": sum(j["covers_trade_off"] for j in js),
            "says_measured_or_predicted": sum(j["says_measured_or_predicted"] for j in js),
        }

    produced = [r for r in rows if "llm_error" not in r]
    accepted = [r for r in produced if not r["problems"]]
    return {
        "bundles": len(rows),
        "llm_errors": len(rows) - len(produced),
        "llm_accepted_by_checker": len(accepted),
        "acceptance_rate": round(len(accepted) / len(produced), 3) if produced else None,
        "judge_on_accepted_llm": scores("judge_llm", lambda r: r in accepted),
        "judge_on_rejected_llm": scores("judge_llm", lambda r: r in produced and r not in accepted),
        "judge_on_template": scores("judge_template", lambda r: True),
        "checker_problem_kinds": _problem_kinds(produced),
    }


def _problem_kinds(rows: list[dict[str, Any]]) -> dict[str, int]:
    kinds: dict[str, int] = {}
    for r in rows:
        for p in r["problems"]:
            k = p.split(":")[0].split("(")[0].strip()
            kinds[k] = kinds.get(k, 0) + 1
    return kinds


def run(
    result_paths: list[Path],
    key: SecretStr,
    out_dir: Path,
    *,
    model: str,
    judge_model: str = DEFAULT_JUDGE,
    limit: int | None = None,
    groq: Groq | None = None,
) -> Path:
    if judge_model == model:
        raise ValueError("the judge must be a different model from the explainer")
    bundles: list[dict[str, Any]] = []
    for p in result_paths:
        result = json.loads(Path(p).read_text(encoding="utf-8"))
        source = f"{result['config']['source']}-{result['config']['scale']}"
        bundles += golden_bundles(result, source)
    bundles = dedupe(bundles)[:limit]
    groq = groq or Groq(key)
    rows = []
    for i, b in enumerate(bundles, 1):
        facts = b["facts"]
        row: dict[str, Any] = {"id": b["id"], "facts_hash": b["facts_hash"], "facts": facts}
        try:
            text = groq.chat(explanation_body(model, facts))
        except (httpx.HTTPError, KeyError, RuntimeError, ValueError) as exc:
            row["llm_error"] = type(exc).__name__
        else:
            row["llm_text"] = text
            row["problems"] = X.check(text, facts)
            row["judge_llm"] = _judge(groq, judge_model, facts, text)
        row["template_text"] = X.template(facts)
        row["judge_template"] = _judge(groq, judge_model, facts, row["template_text"])
        logger.info(
            "%d/%d %s: %s",
            i,
            len(bundles),
            b["id"],
            "error" if "llm_error" in row else ("accepted" if not row["problems"] else "rejected"),
        )
        rows.append(row)
    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    report = {
        "run_id": run_id,
        "explainer_model": model,
        "judge_model": judge_model,
        "sources": [str(p) for p in result_paths],
        "summary": summarize(rows),
        "rows": rows,
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"llm-eval-{run_id}.json"
    path.write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
    return path
