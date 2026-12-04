"""`querycast-data indexes`: show and switch a benchmark schema's index config."""

import json
from dataclasses import replace

import pytest

from conftest import BENCH_TEST_SCHEMA
from querycast import cli_data
from querycast.data import spec as S

pytestmark = pytest.mark.integration

SCALE = BENCH_TEST_SCHEMA.removeprefix("bench_")


def _run(capsys, *args: str) -> dict:
    assert cli_data.main(["indexes", "--scales", SCALE, *args]) == 0
    return json.loads(capsys.readouterr().out.strip().splitlines()[-1])


def test_switch_and_show(bench_schema, monkeypatch, capsys):
    monkeypatch.setitem(S.SCALES, SCALE, replace(S.SCALES["xs"], name=SCALE))
    first = _run(capsys, "--config", "tuned")
    assert first["schema"] == bench_schema and first["now"] == "tuned"
    second = _run(capsys, "--config", "fk")
    assert (second["before"], second["now"]) == ("tuned", "fk")
    assert _run(capsys) == {"schema": bench_schema, "before": "fk", "now": "fk"}  # show only
