"""Telecom schema DDL, constraints, and the index configurations the workload is measured under.

Tables are created bare, bulk-loaded, and only then get keys and foreign keys: building an index
once over loaded data is much faster than updating it row by row. Adding the foreign keys last also
makes Postgres check every reference, so a generator bug can't produce orphan rows silently.
"""

from psycopg import sql

TABLES: dict[str, str] = {
    "plans": """
        plan_id        integer      NOT NULL,
        name           text         NOT NULL,
        plan_type      text         NOT NULL CHECK (plan_type IN ('prepaid', 'postpaid')),
        monthly_fee    numeric(8,2) NOT NULL,
        data_quota_mb  integer      NOT NULL,
        voice_minutes  integer,     -- NULL = unlimited
        sms_quota      integer      NOT NULL,
        launched_on    date         NOT NULL,
        is_active      boolean      NOT NULL""",
    "cell_towers": """
        cell_id          integer      NOT NULL,
        region           text         NOT NULL,
        city             text         NOT NULL,
        technology       text         NOT NULL CHECK (technology IN ('4G', '5G')),
        latitude         numeric(9,6) NOT NULL,
        longitude        numeric(9,6) NOT NULL,
        commissioned_on  date         NOT NULL""",
    "subscribers": """
        subscriber_id  bigint      NOT NULL,
        msisdn         text        NOT NULL,
        plan_id        integer     NOT NULL,
        home_region    text        NOT NULL,
        segment        text        NOT NULL CHECK (segment IN ('consumer', 'business')),
        status         text        NOT NULL CHECK (status IN ('active', 'suspended', 'churned')),
        activated_at   timestamptz NOT NULL,
        churned_at     timestamptz""",
    "devices": """
        device_id      bigint      NOT NULL,
        subscriber_id  bigint      NOT NULL,
        imei           text        NOT NULL,
        brand          text        NOT NULL,
        model          text        NOT NULL,
        os             text        NOT NULL,
        supports_5g    boolean     NOT NULL,
        first_seen_at  timestamptz NOT NULL""",
    "call_records": """
        cdr_id         bigint        NOT NULL,
        subscriber_id  bigint        NOT NULL,
        other_party    text          NOT NULL,
        call_type      text          NOT NULL CHECK (call_type IN ('voice', 'sms', 'video')),
        direction      text          NOT NULL CHECK (direction IN ('MO', 'MT')),
        started_at     timestamptz   NOT NULL,
        duration_s     integer       NOT NULL CHECK (duration_s >= 0),
        cell_id        integer       NOT NULL,
        result         text          NOT NULL,
        charge         numeric(10,2) NOT NULL""",
    "data_sessions": """
        session_id         bigint      NOT NULL,
        subscriber_id      bigint      NOT NULL,
        device_id          bigint      NOT NULL,
        cell_id            integer     NOT NULL,
        started_at         timestamptz NOT NULL,
        duration_s         integer     NOT NULL CHECK (duration_s > 0),
        bytes_up           bigint      NOT NULL,
        bytes_down         bigint      NOT NULL,
        apn                text        NOT NULL,
        rat                text        NOT NULL CHECK (rat IN ('4G', '5G')),
        termination_cause  text        NOT NULL""",
    "recharges": """
        recharge_id    bigint       NOT NULL,
        subscriber_id  bigint       NOT NULL,
        amount         numeric(8,2) NOT NULL CHECK (amount > 0),
        channel        text         NOT NULL,
        status         text         NOT NULL,
        recharged_at   timestamptz  NOT NULL""",
}

# Added after loading, in this order (primary keys before the foreign keys that need them).
CONSTRAINTS: list[str] = [
    "ALTER TABLE plans ADD PRIMARY KEY (plan_id), ADD UNIQUE (name)",
    "ALTER TABLE cell_towers ADD PRIMARY KEY (cell_id)",
    "ALTER TABLE subscribers ADD PRIMARY KEY (subscriber_id), ADD UNIQUE (msisdn)",
    "ALTER TABLE devices ADD PRIMARY KEY (device_id), ADD UNIQUE (imei)",
    "ALTER TABLE call_records ADD PRIMARY KEY (cdr_id)",
    "ALTER TABLE data_sessions ADD PRIMARY KEY (session_id)",
    "ALTER TABLE recharges ADD PRIMARY KEY (recharge_id)",
    "ALTER TABLE subscribers ADD FOREIGN KEY (plan_id) REFERENCES plans",
    "ALTER TABLE devices ADD FOREIGN KEY (subscriber_id) REFERENCES subscribers",
    "ALTER TABLE call_records ADD FOREIGN KEY (subscriber_id) REFERENCES subscribers, "
    "ADD FOREIGN KEY (cell_id) REFERENCES cell_towers",
    "ALTER TABLE data_sessions ADD FOREIGN KEY (subscriber_id) REFERENCES subscribers, "
    "ADD FOREIGN KEY (device_id) REFERENCES devices, "
    "ADD FOREIGN KEY (cell_id) REFERENCES cell_towers",
    "ALTER TABLE recharges ADD FOREIGN KEY (subscriber_id) REFERENCES subscribers",
]

# Secondary indexes. Primary keys and unique constraints exist in every configuration.
# The same queries are measured under each configuration, so the dataset shows how plans and
# latency change with indexing (also useful for the index advisor in Stage 4).
_FK = [
    ("subscribers", ("plan_id",)),
    ("devices", ("subscriber_id",)),
    ("call_records", ("subscriber_id",)),
    ("call_records", ("cell_id",)),
    ("data_sessions", ("subscriber_id",)),
    ("data_sessions", ("device_id",)),
    ("data_sessions", ("cell_id",)),
    ("recharges", ("subscriber_id",)),
]
INDEX_CONFIGS: dict[str, list[tuple[str, tuple[str, ...]]]] = {
    # What a fresh schema often looks like: keys only.
    "pk_only": [],
    # Every foreign key column indexed (a common rule of thumb).
    "fk": _FK,
    # Tuned for the workload: composite (who, when) indexes, time indexes, filters.
    "tuned": [
        ("subscribers", ("plan_id",)),
        ("subscribers", ("home_region", "status")),
        ("devices", ("subscriber_id",)),
        ("call_records", ("subscriber_id", "started_at")),
        ("call_records", ("cell_id", "started_at")),
        ("call_records", ("started_at",)),
        ("data_sessions", ("subscriber_id", "started_at")),
        ("data_sessions", ("device_id", "started_at")),
        ("data_sessions", ("cell_id", "started_at")),
        ("data_sessions", ("started_at",)),
        ("recharges", ("subscriber_id", "recharged_at")),
        ("recharges", ("recharged_at",)),
    ],
}

# Indexes we create are named with this prefix, so switching configs never drops anything else.
MANAGED_PREFIX = "qcx_"


def index_name(table: str, columns: tuple[str, ...]) -> str:
    return f"{MANAGED_PREFIX}{table}__{'_'.join(columns)}"


def create_table_statements(schema: str) -> list[sql.Composed]:
    return [
        sql.SQL("CREATE TABLE {}.{} ({})").format(
            sql.Identifier(schema), sql.Identifier(table), sql.SQL(body)
        )
        for table, body in TABLES.items()
    ]


def apply_index_config(conn, schema: str, config: str) -> list[str]:
    """Make the schema's managed indexes exactly match `config`. Returns the index names."""
    if config not in INDEX_CONFIGS:
        raise ValueError(f"unknown index config {config!r}; choose from {', '.join(INDEX_CONFIGS)}")
    wanted = {index_name(t, cols): (t, cols) for t, cols in INDEX_CONFIGS[config]}
    existing = {
        row[0]
        for row in conn.execute(
            "SELECT indexname FROM pg_indexes WHERE schemaname = %s AND indexname LIKE %s",
            (schema, MANAGED_PREFIX.replace("_", r"\_") + "%"),
        )
    }
    for name in sorted(existing - wanted.keys()):
        conn.execute(
            sql.SQL("DROP INDEX {}.{}").format(sql.Identifier(schema), sql.Identifier(name))
        )
    for name in sorted(wanted.keys() - existing):
        table, cols = wanted[name]
        conn.execute(
            sql.SQL("CREATE INDEX {} ON {}.{} ({})").format(
                sql.Identifier(name),
                sql.Identifier(schema),
                sql.Identifier(table),
                sql.SQL(", ").join(map(sql.Identifier, cols)),
            )
        )
    return sorted(wanted)
