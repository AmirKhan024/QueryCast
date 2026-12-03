import pytest

from querycast.data import spec as S


def test_msisdns_are_unique_at_the_largest_scale():
    n = S.SCALES["l"].subscribers
    numbers = {S.msisdn_for(i) for i in range(1, n + 1)}
    assert len(numbers) == n
    assert all(len(m) == 12 and m.startswith("916") for m in list(numbers)[:1000])


def test_imeis_are_15_digits():
    assert all(len(S.imei_for(i)) == 15 for i in (1, 10, 999_999))


@pytest.mark.parametrize("n", [10, 120, 800, 1500, 3000])
def test_tower_layout_covers_every_tower_once(n):
    layout = S.tower_layout(n)
    assert len(layout) == len(S.REGIONS)
    expected_first = 1
    for first, count in layout:
        assert first == expected_first and count >= 1
        expected_first += count
    assert expected_first - 1 == n


def test_tower_layout_needs_one_tower_per_region():
    with pytest.raises(ValueError, match="at least"):
        S.tower_layout(len(S.REGIONS) - 1)


def test_get_scale_rejects_unknown_names():
    with pytest.raises(ValueError, match="unknown scale"):
        S.get_scale("xxl")


def test_scales_grow():
    sizes = [s.call_records for s in S.SCALES.values()]
    assert sizes == sorted(sizes)
