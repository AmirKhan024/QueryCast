"""The data generator: deterministic, internally consistent, and realistically skewed."""

import hashlib

import numpy as np
import polars as pl
import pytest

from querycast.data import spec as S
from querycast.data.generator import TelecomGenerator
from querycast.data.load import _columns
from querycast.data.schema import TABLES

XS = S.SCALES["xs"]


def _all(gen: TelecomGenerator, chunk_rows: int = 1_000_000) -> dict[str, pl.DataFrame]:
    return {name: pl.concat(list(chunks)) for name, chunks in gen.tables(chunk_rows)}


@pytest.fixture(scope="module")
def data() -> dict[str, pl.DataFrame]:
    return _all(TelecomGenerator(XS, 42))


def test_same_seed_gives_identical_data(data):
    again = _all(TelecomGenerator(XS, 42))
    for name, df in data.items():
        assert df.equals(again[name]), name


# SHA-256 of the xs / seed 42 tables as CSV. If this changes, the generated data changed: either a
# bug, or an intentional change that must bump spec.GENERATOR_VERSION (and regenerate the data).
# numpy only promises stable random streams within a version, so a numpy upgrade can trigger it too.
XS_SEED42_SHA256 = "b173a5c4737b9b4ac179fc654091a40b21411567e5d26fac6c7033fb9fee8505"


def test_data_matches_pinned_hash(data):
    h = hashlib.sha256()
    for name, df in data.items():
        h.update(name.encode())
        h.update(df.write_csv().encode())
    assert h.hexdigest() == XS_SEED42_SHA256, (
        "generated data changed: bump GENERATOR_VERSION and update XS_SEED42_SHA256 if intended"
    )


def test_different_seed_gives_different_data(data):
    other = _all(TelecomGenerator(XS, 43))
    assert not data["call_records"].equals(other["call_records"])
    assert not data["subscribers"].equals(other["subscribers"])


def test_output_does_not_depend_on_chunk_size(data):
    small_chunks = _all(TelecomGenerator(XS, 42), chunk_rows=7_000)
    for name, df in data.items():
        assert df.equals(small_chunks[name]), name


def test_columns_match_the_ddl(data):
    assert list(data) == list(TABLES)
    for name, df in data.items():
        assert df.columns == _columns(name), name


def test_row_counts_match_the_scale(data):
    assert data["plans"].height == S.N_PLANS
    assert data["cell_towers"].height == XS.cell_towers
    assert data["subscribers"].height == XS.subscribers
    assert data["devices"].height >= XS.subscribers  # at least one device each
    assert data["call_records"].height == XS.call_records
    assert data["data_sessions"].height == XS.data_sessions
    assert data["recharges"].height == XS.recharges


@pytest.mark.parametrize(
    ("table", "key"),
    [
        ("plans", "plan_id"),
        ("cell_towers", "cell_id"),
        ("subscribers", "subscriber_id"),
        ("devices", "device_id"),
        ("call_records", "cdr_id"),
        ("data_sessions", "session_id"),
        ("recharges", "recharge_id"),
    ],
)
def test_ids_are_contiguous_from_one(data, table, key):
    ids = data[table][key].to_numpy()
    assert np.array_equal(ids, np.arange(1, len(ids) + 1))


def test_unique_business_keys(data):
    assert data["subscribers"]["msisdn"].n_unique() == XS.subscribers
    assert data["devices"]["imei"].n_unique() == data["devices"].height
    assert data["plans"]["name"].n_unique() == S.N_PLANS


def test_foreign_keys_point_at_existing_rows(data):
    n_subs, n_cells = XS.subscribers, XS.cell_towers
    for table in ("devices", "call_records", "data_sessions", "recharges"):
        sub = data[table]["subscriber_id"]
        assert sub.min() >= 1 and sub.max() <= n_subs, table
    for table in ("call_records", "data_sessions"):
        cell = data[table]["cell_id"]
        assert cell.min() >= 1 and cell.max() <= n_cells, table
    plan = data["subscribers"]["plan_id"]
    assert plan.min() >= 1 and plan.max() <= S.N_PLANS


def test_session_device_belongs_to_session_subscriber(data):
    joined = data["data_sessions"].join(
        data["devices"].select("device_id", pl.col("subscriber_id").alias("owner")), on="device_id"
    )
    assert joined.height == data["data_sessions"].height
    assert (joined["owner"] == joined["subscriber_id"]).all()


def test_only_active_or_suspended_prepaid_subscribers_recharge(data):
    subs = data["subscribers"].join(data["plans"].select("plan_id", "plan_type"), on="plan_id")
    who = data["recharges"].join(subs, on="subscriber_id")
    assert (who["plan_type"] == "prepaid").all()
    assert (who["status"] != "churned").all()


@pytest.mark.parametrize(
    ("table", "col"),
    [
        ("call_records", "started_at"),
        ("data_sessions", "started_at"),
        ("recharges", "recharged_at"),
    ],
)
def test_events_are_in_time_order_inside_the_window(data, table, col):
    ts = data[table][col]
    assert ts.is_sorted()
    start, end = S.WINDOW_START.replace(tzinfo=None), S.WINDOW_END.replace(tzinfo=None)
    assert ts.min() >= start and ts.max() < end


def test_heavy_users_make_a_large_share_of_calls(data):
    per_sub = data["call_records"].group_by("subscriber_id").len().sort("len", descending=True)
    top_decile = per_sub.head(XS.subscribers // 10)["len"].sum()
    assert top_decile / XS.call_records > 0.30  # uniform would be 0.10


def test_evening_is_busier_than_night(data):
    hours = data["call_records"]["started_at"].dt.hour().to_numpy()
    evening = np.isin(hours, [19, 20, 21]).sum() / 3
    night = np.isin(hours, [2, 3, 4]).sum() / 3
    assert evening > 5 * night


def test_calls_mostly_use_towers_in_home_region(data):
    layout = S.tower_layout(XS.cell_towers)
    tower_region = np.empty(XS.cell_towers + 1, dtype=object)
    for r, (first, count) in enumerate(layout):
        tower_region[first : first + count] = S.REGION_NAMES[r]
    calls = data["call_records"].join(
        data["subscribers"].select("subscriber_id", "home_region"), on="subscriber_id"
    )
    at_home = tower_region[calls["cell_id"].to_numpy()] == calls["home_region"].to_numpy()
    assert at_home.mean() > 0.8


def test_5g_sessions_need_5g_device_and_5g_tower(data):
    s = (
        data["data_sessions"]
        .filter(pl.col("rat") == "5G")
        .join(data["devices"].select("device_id", "supports_5g"), on="device_id")
        .join(data["cell_towers"].select("cell_id", "technology"), on="cell_id")
    )
    assert s.height > 0
    assert s["supports_5g"].all()
    assert (s["technology"] == "5G").all()


def test_tower_regions_follow_the_shared_layout(data):
    towers = data["cell_towers"]
    for r, (first, count) in enumerate(S.tower_layout(XS.cell_towers)):
        block = towers.filter(pl.col("cell_id").is_between(first, first + count - 1))
        assert (block["region"] == S.REGION_NAMES[r]).all()


def test_generated_ids_match_the_workload_helpers(data):
    # The workload builds phone numbers / IMEIs with spec helpers; they must match the data.
    subs = data["subscribers"]
    for sid in (1, 2, 777, XS.subscribers):
        assert subs.filter(pl.col("subscriber_id") == sid)["msisdn"].item() == S.msisdn_for(sid)
    devs = data["devices"]
    for did in (1, 5, devs.height):
        assert devs.filter(pl.col("device_id") == did)["imei"].item() == S.imei_for(did)


def test_unanswered_calls_have_no_duration_or_charge(data):
    bad = data["call_records"].filter(pl.col("result") != "answered")
    assert (bad["duration_s"] == 0).all()
    assert (bad["charge"] == 0).all()
