"""Workload-aware scoring and greedy index selection.

The question is never "does this index make *a* query faster?" but "is the whole workload better
off?". An index saves read time on the queries that use it, and costs time on every insert into
its table (each new row must be added to the index), plus disk space.

    net benefit (ms/hour) = Σ_q  per_hour_q · (ms_q without − ms_q with)        read time saved
                          − Σ_ix inserts_per_hour(table) · write_ms_per_row(ix)  extra write work

Frequencies and insert rates are *inputs* (a scenario, later read from pg_stat_statements).
Latencies come from a function, so the same code scores HypoPG plans with predicted ms
(screening) or real indexes with measured ms (verification). Storage is a budget, not a price:
there is no honest exchange rate between megabytes and milliseconds.

Greedy selection (the usual approach; exact selection is NP-hard):
  1. evaluate the workload with the indexes chosen so far;
  2. for each remaining candidate, evaluate again with it added; marginal net benefit;
  3. take the best one if its net benefit clears the threshold; repeat (≤ max_indexes);
  4. prune: drop any chosen index whose removal no longer costs anything (indexes interact:
     a later composite index can make an earlier single-column one unnecessary).
Step 2 only re-plans queries that read the candidate's table: an index on table T can't change
the plan of a query that doesn't touch T.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

from querycast.advisor.candidates import Candidate
from querycast.advisor.screen import Evaluation, PlanEval, relations


@dataclass(frozen=True)
class WorkloadQuery:
    qid: str
    sql: str
    per_hour: float = 1.0


@dataclass(frozen=True)
class Workload:
    queries: tuple[WorkloadQuery, ...]
    inserts_per_hour: Mapping[str, float] = field(default_factory=dict)  # table -> rows/hour

    @property
    def sql(self) -> dict[str, str]:
        return {q.qid: q.sql for q in self.queries}

    @property
    def per_hour(self) -> dict[str, float]:
        return {q.qid: q.per_hour for q in self.queries}


# (queries to plan, hypothetical indexes) -> plans; Screener.evaluate fits this shape.
Evaluate = Callable[[Mapping[str, str], Sequence[Candidate]], Evaluation]
# Extra write work per inserted row (ms) for one index.
WriteCost = Callable[[Candidate], float]


def predicted(plan: PlanEval) -> float:
    if plan.predicted_ms is None:
        raise ValueError("screening needs a latency model (no predicted_ms)")
    return plan.predicted_ms


def read_ms_per_hour(
    plans: Mapping[str, PlanEval], workload: Workload, latency: Callable[[PlanEval], float]
) -> float:
    freq = workload.per_hour
    return sum(freq[qid] * latency(p) for qid, p in plans.items())


def write_ms_per_hour(cands: Sequence[Candidate], workload: Workload, write: WriteCost) -> float:
    return sum(workload.inserts_per_hour.get(c.table, 0.0) * write(c) for c in cands)


@dataclass(frozen=True)
class Step:
    candidate: Candidate
    read_gain_ms_per_hour: float
    write_ms_per_hour: float
    size_bytes: int
    queries_using: tuple[str, ...]
    per_query_ms: dict[str, tuple[float, float]]  # qid -> (before, after) where it changed

    @property
    def net_ms_per_hour(self) -> float:
        return self.read_gain_ms_per_hour - self.write_ms_per_hour


@dataclass
class Selection:
    chosen: list[Candidate]
    steps: list[Step]  # in the order chosen (before pruning)
    pruned: list[Candidate]
    rejected: dict[Candidate, str]  # candidate -> why it wasn't chosen (last look)
    before_ms_per_hour: float
    after_read_ms_per_hour: float
    after_write_ms_per_hour: float
    storage_bytes: int
    plans_after: dict[str, PlanEval]

    @property
    def net_ms_per_hour(self) -> float:
        return self.before_ms_per_hour - self.after_read_ms_per_hour - self.after_write_ms_per_hour


def _touching(plans: Mapping[str, PlanEval], table: str) -> list[str]:
    return [qid for qid, p in plans.items() if table in relations(p.plan)]


def greedy(
    evaluate: Evaluate,
    workload: Workload,
    candidates: Sequence[Candidate],
    write_cost: WriteCost,
    *,
    latency: Callable[[PlanEval], float] = predicted,
    max_indexes: int = 5,
    storage_budget_bytes: int | None = None,
    min_net_ms_per_hour: float = 0.0,
    min_net_share: float = 0.01,
) -> Selection:
    """Pick indexes one at a time by marginal net benefit (see the module docstring).

    A candidate must clear both thresholds: `min_net_ms_per_hour` (absolute) and
    `min_net_share` × the workload's current read time, so we don't add an index (with its
    write cost, disk and maintenance) for a gain nobody would notice.
    """
    queries = workload.sql
    base = evaluate(queries, [])
    before = read_ms_per_hour(base.plans, workload, latency)
    current = dict(base.plans)
    chosen: list[Candidate] = []
    steps: list[Step] = []
    sizes: dict[Candidate, int] = {}
    rejected: dict[Candidate, str] = {}
    remaining = list(dict.fromkeys(candidates))

    while remaining and len(chosen) < max_indexes:
        best: Step | None = None
        for cand in list(remaining):
            touched = _touching(current, cand.table)
            if not touched:
                rejected[cand] = "no workload query reads its table"
                remaining.remove(cand)  # permanent: can't change in a later round
                continue
            ev = evaluate({q: queries[q] for q in touched}, [*chosen, cand])
            if cand in ev.failed:
                rejected[cand] = f"HypoPG refused it: {ev.failed[cand]}"
                remaining.remove(cand)
                continue
            size = ev.sizes.get(cand, 0)
            used = tuple(q for q in touched if cand in ev.plans[q].used)
            if not used:
                rejected[cand] = "no plan uses it"
                continue
            used_bytes = sum(sizes[c] for c in chosen)
            if storage_budget_bytes is not None and used_bytes + size > storage_budget_bytes:
                rejected[cand] = "over the storage budget"
                continue
            changes = {
                q: (latency(current[q]), latency(ev.plans[q]))
                for q in touched
                if latency(ev.plans[q]) != latency(current[q])
            }
            gain = sum(workload.per_hour[q] * (b - a) for q, (b, a) in changes.items())
            step = Step(
                cand, gain, write_ms_per_hour([cand], workload, write_cost), size, used, changes
            )
            threshold = max(min_net_ms_per_hour, min_net_share * before)
            if step.net_ms_per_hour <= threshold:
                rejected[cand] = (
                    f"net benefit {step.net_ms_per_hour:.3g} ms/h ≤ threshold {threshold:.3g}"
                )
                continue
            if best is None or (step.net_ms_per_hour, -size) > (
                best.net_ms_per_hour,
                -best.size_bytes,
            ):
                best = step
        if best is None:
            break
        chosen.append(best.candidate)
        steps.append(best)
        sizes[best.candidate] = best.size_bytes
        remaining.remove(best.candidate)
        rejected.pop(best.candidate, None)
        current = dict(evaluate(queries, chosen).plans)

    pruned = _prune(evaluate, workload, chosen, write_cost, latency, current)
    if pruned:
        chosen = [c for c in chosen if c not in pruned]
        current = dict(evaluate(queries, chosen).plans)
        for c in pruned:
            rejected[c] = "made redundant by a later choice"
    return Selection(
        chosen=chosen,
        steps=steps,
        pruned=pruned,
        rejected=rejected,
        before_ms_per_hour=before,
        after_read_ms_per_hour=read_ms_per_hour(current, workload, latency),
        after_write_ms_per_hour=write_ms_per_hour(chosen, workload, write_cost),
        storage_bytes=sum(sizes[c] for c in chosen),
        plans_after=current,
    )


def _prune(
    evaluate: Evaluate,
    workload: Workload,
    chosen: list[Candidate],
    write_cost: WriteCost,
    latency: Callable[[PlanEval], float],
    current: Mapping[str, PlanEval],
) -> list[Candidate]:
    """Indexes whose removal doesn't increase the workload's total time (read + write)."""
    pruned: list[Candidate] = []
    keep = list(chosen)
    total = read_ms_per_hour(current, workload, latency) + write_ms_per_hour(
        keep, workload, write_cost
    )
    for cand in list(chosen):
        trial = [c for c in keep if c != cand]
        plans = evaluate(workload.sql, trial).plans
        trial_total = read_ms_per_hour(plans, workload, latency) + write_ms_per_hour(
            trial, workload, write_cost
        )
        if trial_total <= total:
            pruned.append(cand)
            keep = trial
            total = trial_total
    return pruned
