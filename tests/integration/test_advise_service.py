"""Index advice end to end on the xs test schema (advisor role, HypoPG, the real latency model)."""

from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import psycopg
import pytest

from conftest import BENCH_TEST_SCHEMA
from querycast.advisor.screen import reset
from querycast.data import spec as S
from querycast.data.schema import apply_index_config
from querycast.predictor.model import load_champion
from querycast.service.advise import AdviceService
from querycast.service.predict import ServiceError

pytestmark = pytest.mark.integration

WINDOW = (
    "SELECT count(*) FROM call_records "
    "WHERE started_at >= '2026-07-01' AND started_at < '2026-07-01 02:00'"
)
LOOKUP = "SELECT * FROM plans WHERE plan_id = 3"
SCALE = BENCH_TEST_SCHEMA.removeprefix("bench_")


@pytest.fixture(scope="module")
def predictor(settings):
    root = Path(settings.models_dir)
    if not (root / "champion.json").exists():
        pytest.skip("no champion model on this machine")
    return load_champion(root)


@pytest.fixture
def advisor(settings, bench_schema, predictor, monkeypatch):
    with psycopg.connect(**settings.admin_conninfo(), autocommit=True) as admin:
        apply_index_config(admin, bench_schema, "fk")
    # the service addresses schemas by scale name (schema = "bench_" + name): register one
    # for the test schema
    assert bench_schema.startswith("bench_")
    monkeypatch.setitem(S.SCALES, SCALE, replace(S.SCALES["xs"], name=SCALE))
    conns = []

    @contextmanager
    def connect():
        with psycopg.connect(**settings.advisor_conninfo()) as conn:
            conns.append(conn)
            yield conn
            reset(conn)  # what the pool's reset hook does

    service = AdviceService(connect, predictor, explainer=None)
    service.conns = conns
    return service


def test_advice_finds_the_index_and_leaves_nothing_behind(advisor, bench_schema):
    r = advisor.advise([(WINDOW, 60.0), (LOOKUP, 600.0)], SCALE, [bench_schema])
    assert r["status"] == "predicted"
    labels = [ix["index"] for ix in r["recommended"]]
    assert labels and labels[0].startswith("call_records(started_at")
    top = r["recommended"][0]
    assert top["statement"].startswith('CREATE INDEX "qca_call_records__started_at')
    assert f'"{bench_schema}"."call_records"' in top["statement"]
    q1 = r["queries"][0]
    assert q1["predicted_ms_after"] < q1["predicted_ms_before"]
    assert "Seq Scan" in q1["operators_before"] and labels[0] in q1["uses"]
    assert r["queries"][1]["uses"] == []  # the primary-key lookup needs nothing new
    assert r["explanation"]["source"] == "template" and labels[0] in r["explanation"]["text"]
    assert r["screening"]["explains"] > 2


def test_write_heavy_workload_gets_fewer_or_no_indexes(advisor, bench_schema):
    light = advisor.advise([(WINDOW, 1.0)], SCALE, [bench_schema])
    heavy = advisor.advise(
        [(WINDOW, 1.0)], SCALE, [bench_schema], inserts_per_hour={"call_records": 1e7}
    )
    assert len(heavy["recommended"]) <= len(light["recommended"])
    assert heavy["workload"]["net_ms_per_hour_saved"] is None or (
        heavy["workload"]["net_ms_per_hour_saved"] >= 0
    )


@pytest.mark.parametrize(
    "bad, code",
    [
        ("DROP TABLE call_records", "not_select"),
        ("SELECT 1; SELECT 2", "multiple_statements"),
        ("SELECT * FROM hypopg_create_index('CREATE INDEX ON plans (plan_id)')", None),
        ("SELECT * FROM pg_catalog.pg_authid", None),
    ],
)
def test_hostile_sql_is_refused_before_the_database(advisor, bench_schema, bad, code):
    with pytest.raises(ServiceError) as exc:
        advisor.advise([(WINDOW, 1.0), (bad, 1.0)], SCALE, [bench_schema])
    assert exc.value.status == 422 and exc.value.message.startswith("Q2:")
    if code:
        assert exc.value.code == code
    assert advisor.conns == []  # refused before any connection was made


def test_budget_is_enforced(advisor, bench_schema):
    advisor.budget_s = 0.0
    with pytest.raises(ServiceError) as exc:
        advisor.advise([(WINDOW, 1.0)], SCALE, [bench_schema])
    assert exc.value.code == "too_complex"
