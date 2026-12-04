"""Verification statistics and verdicts (no database)."""

import pytest

from querycast.advisor.verify import (
    ABResult,
    SandboxError,
    WriteResult,
    _check_managed,
    bootstrap_ci,
)


def ab(with_ms, without_ms):
    return ABResult(list(with_ms), list(without_ms), [], "", "")


def test_bootstrap_ci_is_deterministic_and_brackets_the_median():
    values = [1.1, 1.3, 1.25, 1.4, 1.2]
    lo, hi = bootstrap_ci(values, seed=1)
    assert (lo, hi) == bootstrap_ci(values, seed=1)
    assert lo <= 1.25 <= hi
    assert min(values) <= lo and hi <= max(values)
    assert bootstrap_ci([2.0]) == (2.0, 2.0)


def test_clear_speedup_is_helped():
    r = ab([1.0, 1.1, 0.9, 1.0, 1.05], [10.0, 11.0, 9.5, 10.2, 10.4])
    assert r.speedup == pytest.approx(10.0, rel=0.1)
    assert r.helped and not r.regressed


def test_noise_around_one_is_neither():
    r = ab([1.0, 1.0, 1.0, 1.0, 1.0], [0.9, 1.1, 1.05, 0.95, 1.0])
    assert not r.helped and not r.regressed


def test_small_but_consistent_gain_below_threshold_is_not_helped():
    r = ab([1.0] * 5, [1.1, 1.12, 1.09, 1.11, 1.1])  # 10% faster: real, but under 1.2x
    assert r.ci()[0] > 1.0 and not r.helped


def test_tiny_query_noise_is_not_a_speedup():
    """Seen in a test: a 20 us query, unrelated to the index, measured "1.4x faster"."""
    r = ab([0.017, 0.023, 0.02], [0.029, 0.033, 0.024])
    assert r.speedup > 1.2 and r.ci()[0] > 1.0  # the ratio rules alone would say "helped"
    assert not r.helped  # the absolute floor (0.05 ms saved) says no


def test_small_query_with_a_real_gain_is_helped():
    r = ab([0.05, 0.06, 0.05, 0.055, 0.05], [0.5, 0.52, 0.49, 0.51, 0.5])
    assert r.helped and r.saved_ms == pytest.approx(0.45, abs=0.01)


def test_slowdown_is_a_regression():
    r = ab([10.0, 10.5, 9.8, 10.2, 10.1], [5.0, 5.1, 4.9, 5.0, 5.2])
    assert r.regressed and not r.helped


def test_write_overhead_per_row():
    w = WriteResult("t", "qca_x", 1000, [12.0, 12.5, 11.8], [10.0, 10.1, 9.9])
    assert w.per_row_us == pytest.approx([2.0, 2.4, 1.9])
    assert w.median_us == pytest.approx(2.0)
    assert w.detectable
    noisy = WriteResult("t", "qca_x", 1000, [10.0, 11.0, 9.0], [10.5, 9.5, 10.0])
    assert not noisy.detectable


def test_only_advisor_indexes_can_be_dropped():
    assert _check_managed("qca_call_records__started_at")
    for name in ("qcx_call_records__subscriber_id", "call_records_pkey", "pg_class_oid_index"):
        with pytest.raises(SandboxError):
            _check_managed(name)
