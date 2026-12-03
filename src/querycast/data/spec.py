"""Shared facts about the synthetic telecom database: data scales, the time window, value lists.

Both the data generator and the query workload use this module, so query parameters always point
at values that exist in the data (a real subscriber's phone number, a real region, ...).
"""

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

# Bump when the generated data would change for the same seed (new column, new distribution...).
GENERATOR_VERSION = "1"

DEFAULT_SEED = 42

# All activity (calls, data sessions, recharges) falls inside this 90-day window.
WINDOW_START = datetime(2026, 6, 1, tzinfo=UTC)
WINDOW_DAYS = 90
WINDOW_END = WINDOW_START + timedelta(days=WINDOW_DAYS)

# Benchmark data lives in its own schema per scale. Only names matching this pattern may ever be
# dropped and recreated by the generator, so it can never touch `public` or anything else.
SCHEMA_PATTERN = re.compile(r"^bench_[a-z0-9_]{1,40}$")


@dataclass(frozen=True)
class ScaleSpec:
    name: str
    subscribers: int
    cell_towers: int
    call_records: int
    data_sessions: int
    recharges: int

    @property
    def schema(self) -> str:
        return f"bench_{self.name}"


# xs is for CI and tests (seconds). l is the largest that fits a 16 GB laptop comfortably.
SCALES: dict[str, ScaleSpec] = {
    s.name: s
    for s in [
        ScaleSpec("xs", 2_000, 120, 100_000, 50_000, 8_000),
        ScaleSpec("s", 50_000, 800, 2_000_000, 1_000_000, 150_000),
        ScaleSpec("m", 200_000, 1_500, 8_000_000, 4_000_000, 600_000),
        ScaleSpec("l", 500_000, 3_000, 20_000_000, 10_000_000, 1_500_000),
    ]
}

N_PLANS = 40
N_PREPAID_PLANS = 28  # plan ids 1..28 are prepaid, 29..40 postpaid

# (region, share of subscribers, (lat, lon) centre, cities). Shares are deliberately uneven.
REGIONS: list[tuple[str, float, tuple[float, float], tuple[str, str, str]]] = [
    ("Maharashtra", 0.18, (19.0, 73.5), ("Mumbai", "Pune", "Nagpur")),
    ("Delhi", 0.14, (28.6, 77.2), ("New Delhi", "Dwarka", "Rohini")),
    ("Karnataka", 0.12, (13.5, 76.0), ("Bengaluru", "Mysuru", "Hubballi")),
    ("Tamil Nadu", 0.11, (11.5, 78.5), ("Chennai", "Coimbatore", "Madurai")),
    ("Uttar Pradesh", 0.10, (26.8, 80.9), ("Lucknow", "Kanpur", "Varanasi")),
    ("Gujarat", 0.09, (22.5, 72.5), ("Ahmedabad", "Surat", "Vadodara")),
    ("West Bengal", 0.08, (22.8, 88.0), ("Kolkata", "Howrah", "Siliguri")),
    ("Kerala", 0.07, (10.0, 76.3), ("Kochi", "Thiruvananthapuram", "Kozhikode")),
    ("Rajasthan", 0.06, (26.9, 75.8), ("Jaipur", "Jodhpur", "Udaipur")),
    ("Punjab", 0.05, (30.9, 75.8), ("Ludhiana", "Amritsar", "Mohali")),
]
REGION_NAMES = [r[0] for r in REGIONS]

DEVICE_BRANDS: list[tuple[str, float, float, tuple[str, ...]]] = [
    # (brand, market share, share of models supporting 5G, models)
    ("Samsung", 0.22, 0.6, ("Galaxy A15", "Galaxy A35", "Galaxy S24", "Galaxy M14")),
    ("Xiaomi", 0.18, 0.5, ("Redmi 13C", "Redmi Note 13", "Poco X6")),
    ("Vivo", 0.15, 0.5, ("Y28", "V30", "T3")),
    ("Apple", 0.10, 0.9, ("iPhone 13", "iPhone 15", "iPhone 16")),
    ("Oppo", 0.10, 0.5, ("A79", "Reno 11", "F25")),
    ("Realme", 0.09, 0.5, ("Narzo 70", "Realme 12", "C67")),
    ("OnePlus", 0.07, 0.9, ("Nord CE4", "OnePlus 12")),
    ("Motorola", 0.05, 0.6, ("G64", "Edge 50")),
    ("Nokia", 0.04, 0.1, ("105", "G42")),
]
BRAND_NAMES = [b[0] for b in DEVICE_BRANDS]

CALL_TYPES = ["voice", "sms", "video"]
CALL_RESULTS = ["answered", "no_answer", "busy", "failed"]
APNS = ["internet", "ims", "mms", "enterprise.corp"]
RECHARGE_CHANNELS = ["app", "retail", "ussd", "web"]
RECHARGE_STATUSES = ["success", "failed", "reversed"]
SUBSCRIBER_STATUSES = ["active", "suspended", "churned"]
RECHARGE_AMOUNTS = [99, 149, 199, 239, 299, 399, 499, 666, 719, 999, 2999]


def msisdn_for(subscriber_id: int) -> str:
    """Phone number of a subscriber: '91' + 10 digits starting with 6.

    Multiplying by a prime that shares no factor with 10^9 shuffles the numbers (no two
    subscribers collide) so consecutive ids don't get consecutive numbers.
    """
    return str(916_000_000_000 + (subscriber_id * 982_451_653) % 1_000_000_000)


def imei_for(device_id: int) -> str:
    """15-digit device identifier, unique per device (same trick as msisdn_for)."""
    return str(350_000_000_000_000 + (device_id * 1_000_000_007) % 10_000_000_000_000)


def tower_layout(n_towers: int) -> list[tuple[int, int]]:
    """(first cell_id, count) per region, in REGIONS order. Towers of a region are contiguous.

    Deterministic from the tower count alone, so the workload can pick a tower in a region
    without generating the data.
    """
    if n_towers < len(REGIONS):
        raise ValueError(f"need at least {len(REGIONS)} towers (one per region), got {n_towers}")
    shares = [r[1] for r in REGIONS]
    counts = [max(1, int(n_towers * s)) for s in shares]
    counts[0] += n_towers - sum(counts)  # rounding remainder goes to the largest region
    layout, first = [], 1
    for c in counts:
        layout.append((first, c))
        first += c
    return layout


def get_scale(name: str) -> ScaleSpec:
    try:
        return SCALES[name]
    except KeyError:
        raise ValueError(f"unknown scale {name!r}; choose from {', '.join(SCALES)}") from None


def check_schema_name(schema: str) -> str:
    if not SCHEMA_PATTERN.fullmatch(schema):
        raise ValueError(f"refusing to use schema {schema!r}: must match {SCHEMA_PATTERN.pattern}")
    return schema
