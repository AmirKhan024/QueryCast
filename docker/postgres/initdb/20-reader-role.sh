#!/usr/bin/env bash
# Creates the read-only role that QueryCast uses against a target database.
# Layers of protection (any one alone is not enough):
#   1. Only SELECT privileges: it cannot write, whatever it tries.
#   2. Read-only transactions by default.
#   3. Statement timeout, so nothing runs long.
set -euo pipefail
: "${QC_READER_PASSWORD:?QC_READER_PASSWORD must be set}"
READER="${QC_READER_USER:-querycast_reader}"

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
     -v reader="$READER" -v reader_pw="$QC_READER_PASSWORD" -v db="$POSTGRES_DB" <<'EOSQL'
CREATE ROLE :"reader" LOGIN PASSWORD :'reader_pw';
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO PUBLIC;
GRANT CONNECT ON DATABASE :"db" TO :"reader";
GRANT SELECT ON ALL TABLES IN SCHEMA public TO :"reader";
-- Tables the admin creates later are readable too.
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO :"reader";
-- Lets it read pg_stat_statements for all users (workload collection).
GRANT pg_read_all_stats TO :"reader";
ALTER ROLE :"reader" SET default_transaction_read_only = on;
ALTER ROLE :"reader" SET statement_timeout = '5s';
EOSQL
