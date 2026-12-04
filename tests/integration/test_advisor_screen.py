"""HypoPG screening against real Postgres (the xs test schema, `fk` index config)."""

import psycopg
import pytest

from querycast.advisor.candidates import PREFIX_OPCLASS, Candidate
from querycast.advisor.screen import Screener, ScreenError
from querycast.data.schema import apply_index_config

pytestmark = pytest.mark.integration

WINDOW = (
    "SELECT count(*) FROM call_records "
    "WHERE started_at >= '2026-07-01' AND started_at < '2026-07-01 02:00'"
)
PREFIX = "SELECT subscriber_id FROM subscribers WHERE msisdn LIKE '91000%'"
LOOKUP = "SELECT * FROM plans WHERE plan_id = 3"


@pytest.fixture(scope="module")
def fk_schema(settings, bench_schema):
    with psycopg.connect(**settings.admin_conninfo(), autocommit=True) as admin:
        apply_index_config(admin, bench_schema, "fk")
    return bench_schema


@pytest.fixture
def screener(settings, fk_schema):
    with (
        psycopg.connect(**settings.advisor_conninfo()) as conn,
        Screener(conn, fk_schema) as s,
    ):
        yield s


def test_baseline_has_no_hypothetical_indexes(screener):
    ev = screener.evaluate({"w": WINDOW})
    assert ev.plans["w"].used == frozenset() and ev.sizes == {}


def test_useful_index_is_used_and_lowers_cost(screener):
    cand = Candidate("call_records", ("started_at",))
    before = screener.evaluate({"w": WINDOW}).plans["w"]
    after = screener.evaluate({"w": WINDOW}, [cand])
    assert after.plans["w"].used == {cand}
    assert after.plans["w"].cost < before.cost / 2
    assert after.sizes[cand] > 0


def test_prefix_like_needs_the_pattern_opclass(screener):
    plain = Candidate("subscribers", ("msisdn",))
    pattern = Candidate("subscribers", ("msisdn",), PREFIX_OPCLASS)
    ev = screener.evaluate({"p": PREFIX}, [plain, pattern])
    # msisdn already has a UNIQUE (plain) index, so only the pattern one can serve LIKE
    assert ev.plans["p"].used == {pattern}


def test_indexes_are_removed_after_each_evaluation(screener):
    screener.evaluate({"w": WINDOW}, [Candidate("call_records", ("started_at",))])
    left = screener.conn.execute("SELECT count(*) FROM public.hypopg()").fetchone()[0]
    assert left == 0
    assert screener.evaluate({"w": WINDOW}).plans["w"].used == frozenset()


def test_bad_candidate_is_reported_and_session_survives(screener):
    bad = Candidate("plans", ("no_such_column",))
    good = Candidate("call_records", ("started_at",))
    ev = screener.evaluate({"w": WINDOW, "l": LOOKUP}, [bad, good])
    assert "no_such_column" in ev.failed[bad]
    assert ev.plans["w"].used == {good}


def test_explain_refuses_plans_outside_the_benchmark(screener):
    with pytest.raises(ScreenError):
        screener.explain("SELECT * FROM pg_catalog.pg_class")


def test_one_statement_only(screener):
    with pytest.raises(ScreenError):
        screener.explain("SELECT 1; SELECT 2")


def test_predicted_ms_from_the_champion(settings, fk_schema):
    from pathlib import Path

    from querycast.predictor.model import load_champion

    root = Path(settings.models_dir)
    if not (root / "champion.json").exists():
        pytest.skip("no champion model on this machine")
    predictor = load_champion(root)
    with (
        psycopg.connect(**settings.advisor_conninfo()) as conn,
        Screener(conn, fk_schema, predictor) as s,
    ):
        before = s.evaluate({"w": WINDOW}).plans["w"]
        after = s.evaluate({"w": WINDOW}, [Candidate("call_records", ("started_at",))]).plans["w"]
    assert before.predicted_ms and after.predicted_ms
    assert after.predicted_ms < before.predicted_ms
