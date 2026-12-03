"""A fake database and a small real model, so the service and API can be tested without Docker."""

from typing import Any

import numpy as np

from querycast.predictor import risk
from querycast.predictor.features import FEATURE_NAMES, feature_matrix
from querycast.predictor.model import CostBaseline, GbmModel, TrainedPredictor


def scan(table: str, cost: float, rows: int = 100, schema: str = "bench_l") -> dict[str, Any]:
    return {
        "Node Type": "Seq Scan",
        "Relation Name": table,
        "Schema": schema,
        "Total Cost": cost,
        "Startup Cost": 0.0,
        "Plan Rows": rows,
        "Plan Width": 16,
    }


def plan_doc(cost: float, schema: str = "bench_l") -> dict[str, Any]:
    return {"Plan": scan("call_records", cost, schema=schema)}


def limit_doc(child_cost: float = 100_000.0, limit_cost: float = 10.0) -> dict[str, Any]:
    """A plan where the planner expects LIMIT to stop very early (a large LIMIT discount)."""
    return {
        "Plan": {
            "Node Type": "Limit",
            "Total Cost": limit_cost,
            "Startup Cost": 0.0,
            "Plan Rows": 10,
            "Plan Width": 16,
            "Plans": [scan("devices", child_cost, rows=1000)],
        }
    }


REFERENCE_SETTINGS = {
    "default_statistics_target": "100",
    "effective_cache_size": "4GB",
    "effective_io_concurrency": "16",
    "jit": "on",
    "max_parallel_workers_per_gather": "2",
    "random_page_cost": "4",
    "seq_page_cost": "1",
    "work_mem": "4MB",
}
REFERENCE = {
    "version": "18.7 (Debian 18.7-1.pgdg13+5)",
    "settings": {**REFERENCE_SETTINGS, "shared_buffers": "1GB"},
    "cpu_count": 2,
    "mem_total_kb": 8 * 1024**2,
    "label": "test box",
    "description": "test box (2 vCPUs, 8 GB RAM; PostgreSQL 18)",
}


def tiny_predictor() -> TrainedPredictor:
    """A real model trained on synthetic plans where latency grows with cost."""
    rng = np.random.default_rng(0)
    costs = np.exp(rng.uniform(0, 12, 400))
    docs = [plan_doc(c) for c in costs] + [limit_doc(c, c / 100) for c in costs[:100]]
    x = feature_matrix(docs)
    ms = np.exp(0.9 * x[:, FEATURE_NAMES.index("root_log_total_cost")] - 5)
    ms *= np.exp(rng.normal(0, 0.2, len(ms)))
    model = GbmModel(num_rounds=30).fit(x, ms)
    baseline = CostBaseline().fit(np.expm1(x[:, 0]), ms)
    pred = model.predict(x)
    meta = {
        "model_id": "gbm_test",
        "trained_at": "2026-12-03T00:00:00+00:00",
        "train_rows": len(ms),
        "dataset": {"hardware_id": "hw-test"},
        "reference_server": REFERENCE,
        "eval_summary": {"generated_to_handwritten": {"gbm": {"p50": 1.2, "p90": 2.0}}},
        "risk": risk.calibrate(x, pred * 3, ms, x),  # pretend out-of-fold errors were larger
    }
    return TrainedPredictor(model, baseline, 2.0, meta)


class FakeExplainer:
    """Stands in for PostgresExplainer: records what it was asked and returns a canned plan."""

    def __init__(self, doc: dict[str, Any] | None = None, schemas: list[str] | None = None):
        self.doc = doc or plan_doc(5000.0)
        self.schemas = ["bench_xs", "bench_l"] if schemas is None else schemas
        self.calls: list[tuple[str, str]] = []
        self.error: Exception | None = None
        self.schema_calls = 0
        self.settings = dict(REFERENCE_SETTINGS)

    def explain(self, text: str, schema: str) -> dict[str, Any]:
        self.calls.append((text, schema))
        if self.error:
            raise self.error
        return self.doc

    def server_settings(self) -> tuple[str, dict[str, str]]:
        # Same plan settings as the reference, on different hardware (shared_buffers differs).
        return "18.3", {**self.settings}

    def available_schemas(self) -> list[str]:
        self.schema_calls += 1
        if self.error:
            raise self.error
        return self.schemas
