# PostgreSQL with the extensions QueryCast relies on:
#   pg_stat_statements: workload statistics (ships with Postgres, preloaded via compose command)
#   hypopg:             hypothetical indexes, to screen index candidates without building them
ARG PG_MAJOR=18
FROM postgres:${PG_MAJOR}
ARG PG_MAJOR
RUN apt-get update \
    && apt-get install -y --no-install-recommends "postgresql-${PG_MAJOR}-hypopg" \
    && rm -rf /var/lib/apt/lists/*
COPY initdb/ /docker-entrypoint-initdb.d/
