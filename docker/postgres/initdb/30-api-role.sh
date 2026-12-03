#!/usr/bin/env bash
# The role the public prediction API uses. Least privilege, separate from the reader role
# (which data collection also uses, and which can read workload statistics):
#   - USAGE + SELECT on the benchmark schemas only (here for existing ones; new scales are
#     granted when generated). No pg_read_all_stats, no SELECT on tables in `public`.
#   - Read-only by default; short statement, lock and idle-in-transaction timeouts.
#   - At most 10 connections, so the API can never exhaust the server's connection slots.
# Idempotent, so it can also be applied to an existing database:
#   docker compose exec db bash /docker-entrypoint-initdb.d/30-api-role.sh
set -euo pipefail
: "${QC_API_PASSWORD:?QC_API_PASSWORD must be set}"
API="${QC_API_USER:-querycast_api}"

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
     -v api="$API" -v api_pw="$QC_API_PASSWORD" -v db="$POSTGRES_DB" <<'EOSQL'
SELECT format('CREATE ROLE %I LOGIN', :'api')
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = :'api') \gexec
ALTER ROLE :"api" LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE CONNECTION LIMIT 10 PASSWORD :'api_pw';
GRANT CONNECT ON DATABASE :"db" TO :"api";
ALTER ROLE :"api" SET default_transaction_read_only = on;
ALTER ROLE :"api" SET statement_timeout = '5s';
ALTER ROLE :"api" SET lock_timeout = '1s';
ALTER ROLE :"api" SET idle_in_transaction_session_timeout = '10s';
SELECT format('GRANT USAGE ON SCHEMA %I TO %I', nspname, :'api')
FROM pg_namespace WHERE nspname LIKE 'bench\_%' \gexec
SELECT format('GRANT SELECT ON ALL TABLES IN SCHEMA %I TO %I', nspname, :'api')
FROM pg_namespace WHERE nspname LIKE 'bench\_%' \gexec
EOSQL
