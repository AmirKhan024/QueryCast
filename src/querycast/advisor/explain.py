"""Plain-language explanation of an index recommendation, by an LLM (Groq, key `COFFEE`).

The LLM explains; it never decides. The recommendation and every number are fixed before it is
called, and its answer is checked against them.

1. **No user text reaches the model.** Its input is a facts document built only from values we
   produced or checked: index labels and DDL from catalog-checked names, plan operator names from a
   fixed list of PostgreSQL node types, and our own numbers. No SQL text, comments, literals,
   aliases or CTE names, so a prompt injection hidden in a query has no path to the model (a test
   checks the prompt contains none of the attack strings).
2. **Every answer is checked** (`check`): each number must match a fact (allowing for rounding),
   each identifier and index must be in the facts, each plan operator must be one the facts
   mention, and no SQL may appear except the DDL we gave. Anything else, or a timeout, a missing
   key or an API error, gives a deterministic template explanation instead (`source: template`).
3. Answers are cached by the hash of the facts, so the same recommendation costs one call.
"""

import hashlib
import json
import logging
import re
import unicodedata
from collections import OrderedDict
from collections.abc import Iterable
from typing import Any

import httpx
from pydantic import SecretStr

from querycast.advisor.candidates import walk

logger = logging.getLogger("querycast.explain")

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
DEFAULT_MODEL = "openai/gpt-oss-20b"
MAX_CHARS = 1500

# PostgreSQL plan node types (EXPLAIN "Node Type"); anything else is dropped from the facts.
NODE_TYPES = (
    "Index Only Scan", "Bitmap Index Scan", "Bitmap Heap Scan", "Index Scan", "Seq Scan",
    "Nested Loop", "Hash Join", "Merge Join", "Incremental Sort", "Sort", "Gather Merge",
    "Gather", "Hash", "Aggregate", "Limit", "Materialize", "Memoize", "Unique", "WindowAgg",
    "CTE Scan", "Subquery Scan", "Function Scan", "Values Scan", "Result", "Append",
    "Merge Append", "SetOp", "BitmapAnd", "BitmapOr", "ProjectSet", "Group",
)  # fmt: skip
# Node types that are also ordinary English words: only their capitalised spelling counts.
_ENGLISH_NODES = {"Hash", "Sort", "Limit", "Group", "Result", "Unique", "Append", "Gather"}
# Other spellings the model may use for the same operators.
_OPERATOR_ALIASES = {
    "sequential scan": "Seq Scan",
    "full table scan": "Seq Scan",
    "index-only scan": "Index Only Scan",
    "bitmap scan": "Bitmap Heap Scan",
    "hashaggregate": "Aggregate",
    "groupaggregate": "Aggregate",
}
# Statement shapes, not bare words: prose such as "each INSERT costs" is fine.
_FORBIDDEN_SQL = re.compile(
    r"\b(?:DROP|ALTER|TRUNCATE)\s+(?:TABLE|INDEX|SCHEMA|DATABASE|ROLE|USER|VIEW|FUNCTION)\b"
    r"|\bDELETE\s+FROM\b|\bINSERT\s+INTO\b|\bUPDATE\s+[\w.\"]+\s+SET\b"
    r"|\bGRANT\s+\w+.*?\bTO\b|\bREVOKE\s+\w+|\bCOPY\s+[\w.\"]+\s+(?:FROM|TO)\b"
    r"|\bCREATE\s+(?:TABLE|ROLE|USER|FUNCTION|EXTENSION|SCHEMA|DATABASE|VIEW)\b",
    flags=re.IGNORECASE,
)
_SELECT_SQL = re.compile(r"\bSELECT\b[^.]*\bFROM\b")  # upper case only: "select rows from" is prose
_NUMBER = re.compile(r"(?<![\w.])(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?(?:\s*(million|thousand)\b)?")
_IDENT = re.compile(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b")
_INDEX_LABEL = re.compile(r"\b([a-z][a-z0-9_]*)(\s*)\(([a-z0-9_,\s]+)\)")
_QUERY_TAG = re.compile(r"\bQ\d+\b")
# a thin, narrow or no-break space between digit groups, as in "4 790 000"
_DIGIT_GROUP_SPACE = re.compile(r"(?<=\d)[   ](?=\d{3}(?!\d))")

SYSTEM_PROMPT = (
    "You explain database index recommendations to software developers. Use ONLY the facts in "
    "the JSON you are given. Do not invent numbers, tables, columns, indexes or plan operators, "
    "and do not compute new numbers: quote the numbers as given. Do not write SQL; if you show "
    "the index statement, copy it exactly from the facts. Explain: what the index is, how the "
    "plan changes (operators before and after), the measured or predicted time change, and the "
    "trade-off (extra work per inserted row, disk space, break-even insert rate). Say whether the "
    "numbers are measured (verified) or predicted. Describe the plan change with "
    "operators_removed and operators_added. percent_less_time is how much less time a query "
    "takes: write 'X% less time', never 'X% faster'. At most 120 words, plain text, no headings."
)


# ---------------------------------------------------------------------- facts


def _sig(value: float | None, digits: int = 3) -> float | None:
    """Round to 3 significant figures: the precision we state, and fewer digits to misquote."""
    if value is None:
        return None
    if value == 0:
        return 0.0
    return float(f"{value:.{digits}g}")


def operators(names: Iterable[str]) -> list[str]:
    """Distinct known node types, in order; unknown strings are dropped (never passed on)."""
    out: list[str] = []
    for n in names:
        if n in NODE_TYPES and n not in out:
            out.append(n)
    return out


def plan_operators(plan: dict[str, Any] | str) -> list[str]:
    """Known node types of a plan, top-down. Takes an EXPLAIN JSON document or node, or a
    verifier shape string ("Limit > Index Scan[qca_x]"). Only "Node Type" values are read, never
    aliases, CTE names, filters or literals, and only whitelisted ones are kept."""
    if isinstance(plan, str):
        return operators(part.split("[", 1)[0].strip() for part in plan.split(">"))
    node = plan.get("Plan", plan)
    return operators(n.get("Node Type", "") for n in walk(node))


def index_facts(
    *,
    label: str,
    ddl: str,
    status: str,
    size_mb: float | None,
    queries: list[dict[str, Any]],
    write_us_per_row: float | None = None,
    inserts_per_hour: float | None = None,
    read_gain_ms_per_hour: float | None = None,
    break_even_inserts_per_hour: float | None = None,
) -> dict[str, Any]:
    """Facts for one index. `queries`: [{ms_before, ms_after, operators_before, operators_after}],
    each optionally with `query`, its label in the workload ("Q3"; only `Q<digits>` is accepted).

    `label` and `ddl` must come from a `Candidate` (catalog-checked names). Query texts are never
    included; queries without a label are numbered Q1, Q2... in the order given.
    """
    if status not in ("verified", "predicted"):
        raise ValueError("status must be 'verified' or 'predicted'")
    qs = []
    for i, q in enumerate(queries, 1):
        tag = q.get("query", f"Q{i}")
        if not isinstance(tag, str) or not _QUERY_TAG.fullmatch(tag):
            raise ValueError("query labels must look like Q1, Q2, ...")
        before, after = float(q["ms_before"]), float(q["ms_after"])
        ops_before = operators(q.get("operators_before", ()))
        ops_after = operators(q.get("operators_after", ()))
        qs.append(
            {
                "query": tag,
                "ms_before": _sig(before),
                "ms_after": _sig(after),
                "times_faster": _sig(before / after) if after > 0 else None,
                "percent_less_time": _sig(100 * (1 - after / before)) if before > 0 else None,
                "operators_before": ops_before,
                "operators_after": ops_after,
                # what the index changed: plan lists are top-down, so their ends say nothing
                "operators_removed": [o for o in ops_before if o not in ops_after],
                "operators_added": [o for o in ops_after if o not in ops_before],
            }
        )
    write_ms = (
        write_us_per_row * inserts_per_hour / 1000
        if write_us_per_row is not None and inserts_per_hour is not None
        else None
    )
    return {
        "index": label,
        "statement": ddl,
        "numbers_are": status,
        "size_mb": _sig(size_mb),
        "queries_changed": len(qs),
        "queries": qs,
        "extra_work_per_inserted_row_us": _sig(write_us_per_row),
        "inserts_per_hour_assumed": _sig(inserts_per_hour),
        "extra_write_ms_per_hour": _sig(write_ms),
        "read_time_saved_ms_per_hour": _sig(read_gain_ms_per_hour),
        "break_even_inserts_per_hour": _sig(break_even_inserts_per_hour),
    }


def recommendation_facts(
    indexes: list[dict[str, Any]], *, workload_queries: int, considered: int | None = None
) -> dict[str, Any]:
    """The whole document the model sees: the recommended indexes (from `index_facts`)."""
    return {
        "workload_queries": workload_queries,
        "candidate_indexes_considered": considered,
        "recommended": indexes,
    }


def facts_hash(facts: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(facts, sort_keys=True).encode()).hexdigest()[:16]


def build_messages(facts: dict[str, Any]) -> list[dict[str, str]]:
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": "Facts:\n" + json.dumps(facts, indent=1, sort_keys=True)},
    ]


# ---------------------------------------------------------------------- checking


def normalize(text: str) -> str:
    """NFKC plus the dashes and signs LLMs like (U+2011, U+202F, the times sign, micro)."""
    # digit groups split by a thin or no-break space ("4 790 000") are a thousands
    # separator; plain spaces are not ("Q1 117 ms" is two things)
    text = _DIGIT_GROUP_SPACE.sub(",", text)
    text = unicodedata.normalize("NFKC", text)
    for dash in "‐‑‒–—―−":
        text = text.replace(dash, "-")
    for quote in "“”„‟":  # curly double quotes (models quote DDL with them)
        text = text.replace(quote, '"')
    for quote in "‘’":
        text = text.replace(quote, "'")
    return text.replace("×", "x").replace("μ", "u")


def _walk(obj: Any) -> Iterable[tuple[str | None, Any]]:
    """(key, value) pairs for every leaf; list lengths count as values too ("2 queries")."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(v, dict | list):
                yield k, None
                yield from _walk(v)
            else:
                yield k, v
    elif isinstance(obj, list):
        yield None, len(obj)
        for v in obj:
            if isinstance(v, dict | list):
                yield from _walk(v)
            else:
                yield None, v


def _allowed_numbers(facts: dict[str, Any]) -> list[float]:
    return [
        float(v) for _, v in _walk(facts) if isinstance(v, int | float) and not isinstance(v, bool)
    ]


def _number_ok(value: float, tolerance: float, allowed: list[float]) -> bool:
    # within rounding of the way it was written, or 0.6 % (a 3-figure number re-rounded)
    return any(abs(value - a) <= max(tolerance, 0.006 * abs(a)) for a in allowed)


def _known_text(facts: dict[str, Any]) -> str:
    """Keys and string values: the identifiers the model may legitimately repeat."""
    words = []
    for k, v in _walk(facts):
        if k:
            words.append(k)
        if isinstance(v, str):
            words.append(v)
    return normalize(" ".join(words))


def _facts_items(facts: dict[str, Any], key: str) -> list[Any]:
    found: list[Any] = []

    def visit(o: Any) -> None:
        if isinstance(o, dict):
            if key in o:
                found.append(o[key])
            for v in o.values():
                visit(v)
        elif isinstance(o, list):
            for v in o:
                visit(v)

    visit(facts)
    return found


def _squash(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def check(text: str, facts: dict[str, Any]) -> list[str]:
    """Problems with an answer, or [] if every claim in it is backed by the facts."""
    if not text or not text.strip():
        return ["empty answer"]
    problems: list[str] = []
    if len(text) > MAX_CHARS:
        problems.append(f"too long ({len(text)} characters)")
    t = _squash(normalize(text)).replace("`", "")

    # 1. SQL. The given DDL (with or without its identifier quotes) is removed first; any
    #    CREATE INDEX left over was changed, and no other statement is allowed.
    for ddl in sorted({_squash(normalize(d)) for d in _facts_items(facts, "statement")}, key=len):
        for form in (ddl, ddl.replace('"', "")):
            t = t.replace(form, " ")
    if re.search(r"\bCREATE\s+(?:UNIQUE\s+)?INDEX\b", t, flags=re.IGNORECASE):
        problems.append("CREATE INDEX statement differs from the facts")
    if _FORBIDDEN_SQL.search(t) or _SELECT_SQL.search(t):
        problems.append("contains a SQL statement")

    # 2. index labels. "table(col, ...)" must be a recommended index when it looks like one:
    #    a known table, no space before "(", or names with underscores. Prose such as
    #    "an index (smaller)" is left alone.
    labels = {_squash(lbl) for lbl in _facts_items(facts, "index")}
    tables = {lbl.split("(")[0] for lbl in labels}
    for table, space, cols in _INDEX_LABEL.findall(t):
        label = f"{table}({', '.join(_squash(c) for c in cols.split(',') if c.strip())})"
        looks_like_index = table in tables or not space or "_" in table + cols
        if looks_like_index and label not in labels:
            problems.append(f"index not in the facts: {label}")

    # 3. names with underscores (tables, columns, indexes) must appear in the facts
    known = _known_text(facts)
    for ident in sorted(set(_IDENT.findall(t))):
        if ident not in known:
            problems.append(f"unknown name: {ident}")

    # 4. plan operators must be ones the facts mention (longest node names matched first,
    #    so "Bitmap Index Scan" is not also read as "Index Scan")
    given = {op for ops in _facts_items(facts, "operators_before") for op in ops}
    given |= {op for ops in _facts_items(facts, "operators_after") for op in ops}
    rest = t
    mentioned = set()
    for alias, node in _OPERATOR_ALIASES.items():
        pattern = re.compile(rf"\b{re.escape(alias)}\b", flags=re.IGNORECASE)
        if pattern.search(rest):
            mentioned.add(node)
            rest = pattern.sub(" ", rest)
    for node in sorted(NODE_TYPES, key=len, reverse=True):
        flags = 0 if node in _ENGLISH_NODES else re.IGNORECASE
        pattern = re.compile(rf"\b{re.escape(node)}\b", flags=flags)
        if pattern.search(rest):
            mentioned.add(node)
            rest = pattern.sub(" ", rest)
    for node in sorted(mentioned - given):
        problems.append(f"plan operator not in the facts: {node}")

    # 5. numbers must be facts, within the rounding they are written with (Q1, Q2 are labels)
    allowed = _allowed_numbers(facts)
    for m in _NUMBER.finditer(_QUERY_TAG.sub(" ", t)):
        whole, frac, scale = m.group(1).replace(",", ""), m.group(2) or "", m.group(3)
        multiplier = {"million": 1e6, "thousand": 1e3}.get((scale or "").lower(), 1.0)
        value = float(whole + frac) * multiplier
        # "11 ms" for a fact of 11.2 is a faithful rounding: allow half a unit of the last digit
        tolerance = 0.5 * 10 ** -(len(frac) - 1 if frac else 0) * multiplier
        if not _number_ok(value, tolerance, allowed):
            problems.append(f"number not in the facts: {m.group(0).strip()}")
    return problems


# ---------------------------------------------------------------------- template


def _num(v: float) -> str:
    """A fact as people write it: 117.0 -> "117", 4790000.0 -> "4,790,000", 0.654 -> "0.654"."""
    return f"{int(v):,}" if float(v).is_integer() else f"{v:,}"


def template(facts: dict[str, Any]) -> str:
    """Deterministic explanation from the facts (used whenever the LLM can't be)."""
    parts = []
    for ix in facts.get("recommended", []):
        kind = "Measured" if ix["numbers_are"] == "verified" else "Predicted"
        line = f"Index {ix['index']}"
        if ix.get("size_mb") is not None:
            line += f" ({ix['size_mb']} MB)"
        n = ix["queries_changed"]
        line += f" changes the plan of {n} workload {'query' if n == 1 else 'queries'}."
        best = max(ix["queries"], key=lambda q: q.get("times_faster") or 0, default=None)
        if best:
            line += (
                f" {kind}: {best['query']} {_num(best['ms_before'])} ms -> "
                f"{_num(best['ms_after'])} ms"
            )
            if best.get("times_faster") is not None:
                line += f" ({_num(best['times_faster'])}x faster)"
            removed, added = best.get("operators_removed"), best.get("operators_added")
            if removed or added:
                line += f"; plan drops {', '.join(removed) or 'nothing'}"
                line += f", adds {', '.join(added) or 'nothing'}"
            line += "."
        if ix.get("extra_work_per_inserted_row_us") is not None:
            line += f" Each inserted row costs about {ix['extra_work_per_inserted_row_us']} us more"
            if ix.get("break_even_inserts_per_hour"):
                line += (
                    f"; it pays off below {_num(ix['break_even_inserts_per_hour'])} inserts"
                    " per hour into its table"
                )
            line += "."
        parts.append(line)
    if not parts:
        return "No index is recommended: none cleared the benefit threshold for this workload."
    return " ".join(parts)


# ---------------------------------------------------------------------- the client


class Explainer:
    """Groq chat call, then `check`, with `template` as the fallback."""

    def __init__(
        self,
        api_key: SecretStr | None,
        model: str | None = None,
        *,
        client: httpx.Client | None = None,
        timeout_s: float = 8.0,
        cache_size: int = 256,
    ):
        self._key = api_key
        self.model = model or DEFAULT_MODEL
        self._client = client or httpx.Client(timeout=timeout_s)
        self._cache: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._cache_size = cache_size

    def __repr__(self) -> str:  # never shows the key
        return f"Explainer(model={self.model!r}, enabled={self.enabled})"

    @property
    def enabled(self) -> bool:
        return self._key is not None and bool(self._key.get_secret_value())

    def _call(self, facts: dict[str, Any]) -> str:
        if self._key is None:
            raise ValueError("no API key")
        body: dict[str, Any] = {
            "model": self.model,
            "messages": build_messages(facts),
            "temperature": 0.2,
            "max_completion_tokens": 700,
        }
        if self.model.startswith("openai/gpt-oss"):
            body.update(reasoning_effort="low", include_reasoning=False)
        response = self._client.post(
            GROQ_URL,
            json=body,
            headers={"Authorization": f"Bearer {self._key.get_secret_value()}"},
        )
        response.raise_for_status()
        return response.json()["choices"][0]["message"]["content"] or ""

    def explain(self, facts: dict[str, Any]) -> dict[str, Any]:
        key = facts_hash(facts)
        if key in self._cache:
            self._cache.move_to_end(key)
            return {**self._cache[key], "cached": True}
        if not self.enabled:
            return {"text": template(facts), "source": "template", "reason": "no_api_key"}
        try:
            text = self._call(facts)
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
            # The key is only in a request header; never log the request or the response.
            # Not cached: the next request may succeed.
            logger.warning("explain facts=%s llm_error=%s", key, type(exc).__name__)
            return {"text": template(facts), "source": "template", "reason": "llm_error"}
        problems = check(text, facts)
        if problems:
            logger.info("explain facts=%s rejected problems=%d", key, len(problems))
            result = {
                "text": template(facts),
                "source": "template",
                "reason": "failed_check",
                "problems": problems[:10],
            }
        else:
            result = {"text": text.strip(), "source": "llm", "model": self.model}
        self._cache[key] = result
        if len(self._cache) > self._cache_size:
            self._cache.popitem(last=False)
        return {**result, "cached": False}
