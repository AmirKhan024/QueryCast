"""The collector evaluation on the xs test schema, minimal rounds (structure, not results)."""

import json
from dataclasses import replace
from pathlib import Path

import psycopg
import pytest
from psycopg import sql

from conftest import BENCH_TEST_SCHEMA
from querycast.advisor.collect_eval import run
from querycast.advisor.evaluate import EvalConfig
from querycast.advisor.verify import SANDBOX_SETTING, VerifyConfig
from querycast.data import spec as S
from querycast.predictor.model import load_champion

pytestmark = pytest.mark.integration

SCALE = BENCH_TEST_SCHEMA.removeprefix("bench_")


@pytest.fixture(scope="module")
def predictor(settings):
    root = Path(settings.models_dir)
    if not (root / "champion.json").exists():
        pytest.skip("no champion model on this machine")
    return load_champion(root)


def test_collect_eval_produces_a_complete_report(
    settings, bench_schema, predictor, tmp_path, monkeypatch
):
    monkeypatch.setitem(S.SCALES, SCALE, replace(S.SCALES["xs"], name=SCALE))
    with psycopg.connect(**settings.admin_conninfo(), autocommit=True) as admin:
        db = admin.execute("SELECT current_database()").fetchone()[0]
        admin.execute(
            sql.SQL("ALTER DATABASE {} SET {} = 'on'").format(
                sql.Identifier(db), sql.Identifier(*SANDBOX_SETTING.split("."))
            )
        )
    cfg = EvalConfig(
        scale=SCALE,
        schema=bench_schema,
        source="generated",
        generated=6,
        params=2,
        verify=VerifyConfig(rounds=2, runs_per_arm=2, write_rounds=2, batch_rows=200),
    )
    path = run(settings, cfg, predictor, tmp_path, top=10, hours=0.05)
    d = json.loads(path.read_text(encoding="utf-8"))
    assert d["simulation"]["executions"] > 0
    f = d["fidelity"]
    assert f["templates"] == 6
    # every template's traffic is found again, with exactly the calls that were run
    assert f["templates_calls_exact"] == f["templates"]
    assert d["collected"]["statements"]["advised_on"] >= 1
    assert d["prediction"]["generic_plans"]["n"] >= 1
    assert d["prediction"]["unmatched_queries"] == 0
    assert set(d["measured"]) == {"collector", "full"}
    for m in d["measured"].values():
        assert m["read_ms_per_hour_before"] > 0
    assert "share_of_full_saving_kept" in d["headline"]
    with psycopg.connect(**settings.admin_conninfo()) as conn:
        left = conn.execute(
            "SELECT count(*) FROM pg_indexes WHERE schemaname = %s AND indexname LIKE 'qca%%'",
            (bench_schema,),
        ).fetchone()[0]
    assert left == 0
