"""The whole evaluation harness on the xs test schema, minimal rounds (structure, not results)."""

import json
from pathlib import Path

import psycopg
import pytest
from psycopg import sql

from querycast.advisor.evaluate import EvalConfig, run
from querycast.advisor.verify import SANDBOX_SETTING, VerifyConfig
from querycast.predictor.model import load_champion

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def predictor(settings):
    root = Path(settings.models_dir)
    if not (root / "champion.json").exists():
        pytest.skip("no champion model on this machine")
    return load_champion(root)


def test_evaluation_run_produces_a_complete_report(settings, bench_schema, predictor, tmp_path):
    with psycopg.connect(**settings.admin_conninfo(), autocommit=True) as admin:
        db = admin.execute("SELECT current_database()").fetchone()[0]
        admin.execute(
            sql.SQL("ALTER DATABASE {} SET {} = 'on'").format(
                sql.Identifier(db), sql.Identifier(*SANDBOX_SETTING.split("."))
            )
        )
    cfg = EvalConfig(
        scale="xs",
        schema=bench_schema,
        source="generated",
        generated=8,
        params=1,
        verify=VerifyConfig(rounds=2, runs_per_arm=2, write_rounds=2, batch_rows=200),
    )
    path = run(settings, cfg, predictor, tmp_path)
    d = json.loads(path.read_text(encoding="utf-8"))
    assert d["workload"]["queries"] == 8
    assert {"naive", "expert"} <= set(d["methods"])
    for profile in ("read_only", "data_rate", "heavy_100x"):
        assert f"advisor_screened:{profile}" in d["methods"]
        assert f"advisor_verified:{profile}" in d["methods"]
        assert f"advisor_guarded:{profile}" in d["methods"]
        g = d["guard"]["profiles"][profile]
        assert g["rounds"] or not d["methods"][f"advisor_screened:{profile}"]["n_indexes"]
        assert not set(g["final"]) & set(g["banned"])  # a banned index never comes back
    expert = d["methods"]["expert"]
    assert expert["n_indexes"] > 0 and expert["read_ms_per_hour_before"] > 0
    assert set(expert["profiles"]) == {"read_only", "data_rate", "heavy_100x"}
    assert d["arrival_rates_per_hour"]["call_records"] > 0
    assert d["before_consistency"]["spread"] >= 1.0
    # the sandbox is left as found: no advisor index remains
    with psycopg.connect(**settings.admin_conninfo()) as conn:
        left = conn.execute(
            "SELECT count(*) FROM pg_indexes WHERE schemaname = %s AND indexname LIKE 'qca%%'",
            (bench_schema,),
        ).fetchone()[0]
    assert left == 0
