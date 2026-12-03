"""Deterministic generator for the synthetic telecom dataset (pure numpy/polars, no database).

Same (scale, seed) -> exactly the same rows, on any machine. How:
- Every random draw comes from a numpy Generator seeded with (seed, table code, ...) so tables are
  independent of each other and of the order they're generated in.
- Event tables (calls, data sessions, recharges) are generated one *day* at a time with a per-day
  seed, so the output doesn't depend on chunk size either.

Realism that matters for query latency (the optimizer has to cope with it):
- Skew: a few heavy users make most calls (log-normal activity weights); busy towers; popular plans.
- Time patterns: evening peak, quieter weekends, slight growth over the window.
- Correlation: people mostly use towers in their home region; 5G sessions need a 5G phone and tower.
- Physical order: event rows are stored in time order, like an append-only CDR table.
"""

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import timedelta
from functools import cached_property

import numpy as np
import polars as pl

from querycast.data import spec as S

# Table codes: part of each random seed, so tables get independent random streams.
_PLANS, _TOWERS, _SUBSCRIBERS, _DEVICES, _CALLS, _SESSIONS, _RECHARGES = range(1, 8)

_EPOCH = np.datetime64(S.WINDOW_START.replace(tzinfo=None), "s")  # naive, means UTC

# Relative activity by hour of day (calls peak in the evening).
CALL_HOUR_WEIGHTS = np.array(
    [0.20, 0.12, 0.08, 0.06, 0.06, 0.10, 0.30, 0.60, 0.90, 1.00, 1.00, 1.00,
     1.00, 0.95, 0.90, 0.90, 0.95, 1.00, 1.15, 1.30, 1.40, 1.30, 0.90, 0.50]
)  # fmt: skip
DATA_HOUR_WEIGHTS = np.array(
    [0.50, 0.35, 0.25, 0.20, 0.20, 0.25, 0.40, 0.60, 0.80, 0.85, 0.85, 0.90,
     0.95, 0.95, 0.90, 0.90, 0.95, 1.00, 1.10, 1.25, 1.40, 1.45, 1.30, 0.90]
)  # fmt: skip
RECHARGE_HOUR_WEIGHTS = np.array(
    [0.05, 0.03, 0.02, 0.02, 0.02, 0.05, 0.20, 0.50, 0.80, 1.00, 1.10, 1.10,
     1.10, 1.00, 1.00, 1.00, 1.00, 1.10, 1.20, 1.20, 1.10, 0.80, 0.40, 0.15]
)  # fmt: skip


def _normalise(w: np.ndarray) -> np.ndarray:
    return w / w.sum()


def _cdf(weights: np.ndarray) -> np.ndarray:
    c = np.cumsum(weights, dtype=np.float64)
    c /= c[-1]
    return c


def _pick(cdf: np.ndarray, u: np.ndarray) -> np.ndarray:
    """Weighted sampling: index i is chosen with probability weight[i] (inverse-CDF method)."""
    return np.minimum(np.searchsorted(cdf, u, side="right"), len(cdf) - 1)


def _day_weights() -> np.ndarray:
    w = np.empty(S.WINDOW_DAYS)
    for d in range(S.WINDOW_DAYS):
        weekday = (S.WINDOW_START + timedelta(days=d)).weekday()
        weekend = {5: 0.90, 6: 0.85}.get(weekday, 1.0)
        w[d] = weekend * (1.0 + 0.15 * d / S.WINDOW_DAYS)  # mild growth
    return _normalise(w)


def _timestamps(offsets_s: np.ndarray) -> np.ndarray:
    return (_EPOCH + offsets_s.astype("timedelta64[s]")).astype("datetime64[us]")


def _strings(values: list[str], idx: np.ndarray) -> pl.Series:
    return pl.Series(np.asarray(values, dtype=object)[idx], dtype=pl.String)


@dataclass(frozen=True)
class _Subscribers:
    region: np.ndarray  # region index per subscriber (0-based by subscriber_id - 1)
    business: np.ndarray
    status: np.ndarray
    plan_id: np.ndarray
    prepaid: np.ndarray
    activated_offset_s: np.ndarray  # seconds *before* WINDOW_START
    churn_offset_s: np.ndarray  # seconds after WINDOW_START (used only when churned)
    msisdn: np.ndarray  # int64
    call_cdf: np.ndarray
    data_cdf: np.ndarray
    recharge_cdf: np.ndarray
    n_devices: np.ndarray
    first_device: np.ndarray  # device_id of each subscriber's first device


class TelecomGenerator:
    def __init__(self, scale: S.ScaleSpec, seed: int = S.DEFAULT_SEED):
        self.scale = scale
        self.seed = seed

    def _rng(self, *keys: int) -> np.random.Generator:
        return np.random.default_rng([self.seed, *keys])

    # ---------------------------------------------------------------- dimension tables

    @cached_property
    def _plan_weights(self) -> tuple[np.ndarray, np.ndarray]:
        """(is_active per plan, popularity weight per plan). Retired plans keep a few users."""
        rng = self._rng(_PLANS)
        n = S.N_PLANS
        active = rng.random(n) < 0.8
        rank = rng.permutation(n) + 1
        weights = (1.0 / rank**1.1) * np.where(active, 1.0, 0.3)
        return active, weights

    def plans(self) -> pl.DataFrame:
        rng = self._rng(_PLANS, 1)
        n = S.N_PLANS
        ids = np.arange(1, n + 1)
        prepaid = ids <= S.N_PREPAID_PLANS
        active, _ = self._plan_weights
        tiers = ["Lite", "Smart", "Plus", "Max", "Unlimited", "Family", "Student", "Work"]
        tier = rng.integers(0, len(tiers), n)
        fee = np.where(
            prepaid,
            rng.choice([99, 149, 199, 239, 299, 399, 499, 666, 719, 999], n),
            rng.choice([399, 499, 599, 799, 999, 1199, 1499, 1999], n),
        )
        unlimited_voice = rng.random(n) < 0.4
        voice = rng.choice([100, 300, 500, 1000], n)
        launched = np.datetime64("2019-01-01") + rng.integers(0, 2678, n).astype("timedelta64[D]")
        names = [
            f"{'Prepaid' if p else 'Postpaid'} {tiers[t]} {f} #{i:02d}"
            for i, p, t, f in zip(ids, prepaid, tier, fee, strict=True)
        ]
        return pl.DataFrame(
            {
                "plan_id": ids,
                "name": names,
                "plan_type": np.where(prepaid, "prepaid", "postpaid").astype(object),
                "monthly_fee": fee.astype(np.float64),
                "data_quota_mb": rng.choice([1024, 2048, 5120, 10240, 30720, 51200, 102400], n),
                "voice_minutes": pl.Series(voice).set(pl.Series(unlimited_voice), None),
                "sms_quota": rng.choice([0, 100, 300, 1000], n),
                "launched_on": launched,
                "is_active": active,
            }
        )

    @cached_property
    def _towers(self) -> tuple[pl.DataFrame, list[np.ndarray], np.ndarray]:
        """(table, per-region popularity CDFs, is_5g by cell_id - 1)."""
        rng = self._rng(_TOWERS)
        layout = S.tower_layout(self.scale.cell_towers)
        regions, cities, lats, lons, cdfs = [], [], [], [], []
        for r, (_first, count) in enumerate(layout):
            name, _share, (lat, lon), region_cities = S.REGIONS[r]
            regions += [name] * count
            cities += [region_cities[i] for i in rng.choice(3, count, p=[0.6, 0.25, 0.15])]
            lats.append(lat + rng.normal(0, 0.6, count))
            lons.append(lon + rng.normal(0, 0.6, count))
            cdfs.append(_cdf(rng.lognormal(0, 0.8, count)))
        n = self.scale.cell_towers
        is_5g = rng.random(n) < 0.35
        commissioned = np.datetime64("2010-01-01") + rng.integers(0, 5965, n).astype(
            "timedelta64[D]"
        )
        table = pl.DataFrame(
            {
                "cell_id": np.arange(1, n + 1),
                "region": regions,
                "city": cities,
                "technology": np.where(is_5g, "5G", "4G").astype(object),
                "latitude": np.round(np.concatenate(lats), 6),
                "longitude": np.round(np.concatenate(lons), 6),
                "commissioned_on": commissioned,
            }
        )
        return table, cdfs, is_5g

    def cell_towers(self) -> pl.DataFrame:
        return self._towers[0]

    def _pick_tower(self, rng: np.random.Generator, region: np.ndarray) -> np.ndarray:
        _, cdfs, _ = self._towers
        layout = S.tower_layout(self.scale.cell_towers)
        out = np.empty(len(region), dtype=np.int64)
        for r, (first, _count) in enumerate(layout):
            mask = region == r
            k = int(mask.sum())
            if k:
                out[mask] = first + _pick(cdfs[r], rng.random(k))
        return out

    def _region_with_roaming(self, rng: np.random.Generator, home: np.ndarray) -> np.ndarray:
        """85% of activity happens in the subscriber's home region, 15% anywhere."""
        region = home.copy()
        roam = rng.random(len(home)) < 0.15
        shares = _normalise(np.array([r[1] for r in S.REGIONS]))
        region[roam] = rng.choice(len(S.REGIONS), int(roam.sum()), p=shares)
        return region

    @cached_property
    def _subs(self) -> _Subscribers:
        rng = self._rng(_SUBSCRIBERS)
        n = self.scale.subscribers
        ids = np.arange(1, n + 1, dtype=np.int64)
        shares = _normalise(np.array([r[1] for r in S.REGIONS]))
        region = rng.choice(len(S.REGIONS), n, p=shares)
        business = rng.random(n) < 0.08
        status = rng.choice(3, n, p=[0.85, 0.04, 0.11])  # active, suspended, churned
        _, plan_w = self._plan_weights
        plan_id = _pick(_cdf(plan_w), rng.random(n)) + 1
        prepaid = plan_id <= S.N_PREPAID_PLANS
        activated = rng.integers(0, 3 * 365 * 86400, n)
        churn = rng.integers(0, S.WINDOW_DAYS * 86400, n)

        # Heavy users: log-normal activity. Churned/suspended users are much quieter.
        status_factor = np.array([1.0, 0.3, 0.15])[status]
        call_w = rng.lognormal(0, 1.1, n) * status_factor * np.where(business, 1.5, 1.0)
        data_w = call_w**0.7 * rng.lognormal(0, 0.6, n)
        recharge_w = np.where(prepaid & (status != 2), rng.lognormal(0, 0.5, n), 0.0)

        n_dev = 1 + np.minimum(rng.poisson(0.35, n), 3)
        first_dev = np.concatenate([[1], 1 + np.cumsum(n_dev)[:-1]])
        msisdn = 916_000_000_000 + (ids * 982_451_653) % 1_000_000_000
        return _Subscribers(
            region, business, status, plan_id, prepaid, activated, churn, msisdn,
            _cdf(call_w), _cdf(data_w), _cdf(recharge_w), n_dev, first_dev,
        )  # fmt: skip

    def subscriber_call_cdf(self) -> np.ndarray:
        """Activity CDF over subscribers; the workload uses it to pick heavy users sometimes."""
        return self._subs.call_cdf

    def subscribers(self) -> pl.DataFrame:
        s = self._subs
        n = self.scale.subscribers
        activated = _timestamps(-s.activated_offset_s)
        churned = pl.Series(_timestamps(s.churn_offset_s)).set(pl.Series(s.status != 2), None)
        return pl.DataFrame(
            {
                "subscriber_id": np.arange(1, n + 1, dtype=np.int64),
                "msisdn": pl.Series(s.msisdn).cast(pl.String),
                "plan_id": s.plan_id,
                "home_region": _strings(S.REGION_NAMES, s.region),
                "segment": np.where(s.business, "business", "consumer").astype(object),
                "status": _strings(S.SUBSCRIBER_STATUSES, s.status),
                "activated_at": activated,
                "churned_at": churned,
            }
        )

    @cached_property
    def _devices(self) -> tuple[pl.DataFrame, np.ndarray]:
        """(table, supports_5g by device_id - 1)."""
        rng = self._rng(_DEVICES)
        s = self._subs
        owner = np.repeat(np.arange(1, self.scale.subscribers + 1, dtype=np.int64), s.n_devices)
        n = len(owner)
        ids = np.arange(1, n + 1, dtype=np.int64)
        brand_share = _normalise(np.array([b[1] for b in S.DEVICE_BRANDS]))
        brand = rng.choice(len(S.DEVICE_BRANDS), n, p=brand_share)
        u_model, u_5g = rng.random(n), rng.random(n)
        model = np.empty(n, dtype=object)
        supports_5g = np.zeros(n, dtype=bool)
        for b, (_name, _share, p5g, models) in enumerate(S.DEVICE_BRANDS):
            m = brand == b
            model[m] = np.asarray(models, dtype=object)[(u_model[m] * len(models)).astype(int)]
            supports_5g[m] = u_5g[m] < p5g
        brand_names = np.asarray(S.BRAND_NAMES, dtype=object)[brand]
        os_name = np.where(brand_names == "Apple", "iOS", "Android").astype(object)
        os_name[(brand_names == "Nokia") & (model == "105")] = "KaiOS"
        first_seen = np.minimum(
            -s.activated_offset_s[owner - 1] + rng.integers(0, 400 * 86400, n),
            S.WINDOW_DAYS * 86400 - 1,
        )
        table = pl.DataFrame(
            {
                "device_id": ids,
                "subscriber_id": owner,
                "imei": pl.Series(350_000_000_000_000 + (ids * 1_000_000_007) % 10**13).cast(
                    pl.String
                ),
                "brand": pl.Series(brand_names, dtype=pl.String),
                "model": pl.Series(model, dtype=pl.String),
                "os": pl.Series(os_name, dtype=pl.String),
                "supports_5g": supports_5g,
                "first_seen_at": _timestamps(first_seen),
            }
        )
        return table, supports_5g

    def devices(self) -> pl.DataFrame:
        return self._devices[0]

    # ---------------------------------------------------------------- event tables

    def _events(
        self,
        code: int,
        id_col: str,
        n_total: int,
        hour_weights: np.ndarray,
        make_columns: Callable[[np.random.Generator, int, np.ndarray], dict],
        chunk_rows: int,
    ) -> Iterator[pl.DataFrame]:
        per_day = self._rng(code, 0).multinomial(n_total, _day_weights())
        hour_p = _normalise(hour_weights)
        frames, buffered, next_id = [], 0, 1
        for day, count in enumerate(per_day):
            if count == 0:
                continue
            rng = self._rng(code, 1, day)
            hours = rng.choice(24, count, p=hour_p)
            offsets = np.sort(day * 86400 + hours * 3600 + rng.integers(0, 3600, count))
            cols = {id_col: np.arange(next_id, next_id + count, dtype=np.int64)}
            cols.update(make_columns(rng, count, offsets))
            frames.append(pl.DataFrame(cols))
            next_id += count
            buffered += count
            if buffered >= chunk_rows:
                yield pl.concat(frames)
                frames, buffered = [], 0
        if frames:
            yield pl.concat(frames)

    def call_records(self, chunk_rows: int = 1_000_000) -> Iterator[pl.DataFrame]:
        s = self._subs

        def make(rng: np.random.Generator, n: int, offsets: np.ndarray) -> dict:
            caller = _pick(s.call_cdf, rng.random(n))  # 0-based subscriber index
            call_type = rng.choice(3, n, p=[0.62, 0.33, 0.05])  # voice, sms, video
            outgoing = rng.random(n) < 0.55
            on_net = rng.random(n) < 0.65
            callee = _pick(s.call_cdf, rng.random(n))
            off_net = 917_000_000_000 + rng.integers(0, 3_000_000_000, n)
            other_party = np.where(on_net, s.msisdn[callee], off_net)
            cell = self._pick_tower(rng, self._region_with_roaming(rng, s.region[caller]))
            u = rng.random(n)
            result = np.where(
                call_type == 1,
                np.where(u < 0.97, 0, 3),  # sms: delivered or failed
                np.searchsorted(np.cumsum([0.86, 0.07, 0.04, 0.03]), u, side="right"),
            )
            result = np.minimum(result, 3)
            voice_s = rng.lognormal(np.log(75), 1.0, n)
            video_s = rng.lognormal(np.log(240), 0.9, n)
            duration = np.select([call_type == 0, call_type == 2], [voice_s, video_s], 0.0)
            duration = np.where(
                (result == 0) & (call_type != 1), np.clip(duration, 1, 7200), 0
            ).astype(np.int32)
            minutes = np.ceil(duration / 60)
            rate = np.where(s.prepaid[caller], 0.6, 0.4)
            charge = np.select(
                [call_type == 0, call_type == 1, call_type == 2],
                [minutes * rate, np.ones(n), minutes * 1.2],
            )
            charge = np.where(outgoing & (result == 0), np.round(charge, 2), 0.0)
            return {
                "subscriber_id": caller + 1,
                "other_party": pl.Series(other_party).cast(pl.String),
                "call_type": _strings(S.CALL_TYPES, call_type),
                "direction": np.where(outgoing, "MO", "MT").astype(object),
                "started_at": _timestamps(offsets),
                "duration_s": duration,
                "cell_id": cell,
                "result": _strings(S.CALL_RESULTS, result),
                "charge": charge,
            }

        yield from self._events(
            _CALLS, "cdr_id", self.scale.call_records, CALL_HOUR_WEIGHTS, make, chunk_rows
        )

    def data_sessions(self, chunk_rows: int = 1_000_000) -> Iterator[pl.DataFrame]:
        s = self._subs
        _, _, tower_5g = self._towers
        _, device_5g = self._devices

        def make(rng: np.random.Generator, n: int, offsets: np.ndarray) -> dict:
            sub = _pick(s.data_cdf, rng.random(n))
            device = s.first_device[sub] + (rng.random(n) * s.n_devices[sub]).astype(np.int64)
            cell = self._pick_tower(rng, self._region_with_roaming(rng, s.region[sub]))
            duration = np.clip(rng.lognormal(np.log(600), 1.2, n), 1, 86400).astype(np.int32)
            scale = np.clip(duration / 600, 0.1, 10.0) ** 0.5
            bytes_down = np.maximum(rng.lognormal(np.log(15e6), 1.5, n) * scale, 1000)
            bytes_up = bytes_down * rng.uniform(0.04, 0.25, n)
            u = rng.random(n)
            apn = np.where(
                s.business[sub],
                np.searchsorted([0.60, 0.68, 0.70], u, side="right"),
                np.searchsorted([0.90, 0.98, 1.00], u, side="right"),
            )
            apn = np.minimum(apn, 3)
            is_5g = device_5g[device - 1] & tower_5g[cell - 1] & (rng.random(n) < 0.9)
            causes = ["user_request", "idle_timeout", "lost_carrier", "admin_reset"]
            cause = rng.choice(4, n, p=[0.55, 0.35, 0.08, 0.02])
            return {
                "subscriber_id": sub + 1,
                "device_id": device,
                "cell_id": cell,
                "started_at": _timestamps(offsets),
                "duration_s": duration,
                "bytes_up": bytes_up.astype(np.int64),
                "bytes_down": bytes_down.astype(np.int64),
                "apn": _strings(S.APNS, apn),
                "rat": np.where(is_5g, "5G", "4G").astype(object),
                "termination_cause": _strings(causes, cause),
            }

        yield from self._events(
            _SESSIONS, "session_id", self.scale.data_sessions, DATA_HOUR_WEIGHTS, make, chunk_rows
        )

    def recharges(self, chunk_rows: int = 1_000_000) -> Iterator[pl.DataFrame]:
        s = self._subs
        amount_p = _normalise(np.array([6, 8, 14, 10, 14, 9, 7, 8, 5, 3, 1], dtype=float))

        def make(rng: np.random.Generator, n: int, offsets: np.ndarray) -> dict:
            sub = _pick(s.recharge_cdf, rng.random(n))
            amount = np.asarray(S.RECHARGE_AMOUNTS)[rng.choice(len(amount_p), n, p=amount_p)]
            return {
                "subscriber_id": sub + 1,
                "amount": amount.astype(np.float64),
                "channel": _strings(
                    S.RECHARGE_CHANNELS, rng.choice(4, n, p=[0.55, 0.25, 0.1, 0.1])
                ),
                "status": _strings(S.RECHARGE_STATUSES, rng.choice(3, n, p=[0.95, 0.04, 0.01])),
                "recharged_at": _timestamps(offsets),
            }

        yield from self._events(
            _RECHARGES, "recharge_id", self.scale.recharges, RECHARGE_HOUR_WEIGHTS, make, chunk_rows
        )

    def tables(self, chunk_rows: int = 1_000_000) -> Iterator[tuple[str, Iterator[pl.DataFrame]]]:
        """(table name, chunks) in foreign-key order: parents before children."""
        yield "plans", iter([self.plans()])
        yield "cell_towers", iter([self.cell_towers()])
        yield "subscribers", iter([self.subscribers()])
        yield "devices", iter([self.devices()])
        yield "call_records", self.call_records(chunk_rows)
        yield "data_sessions", self.data_sessions(chunk_rows)
        yield "recharges", self.recharges(chunk_rows)
