#!/usr/bin/env bash
# The role postgres-exporter reads statistics with: built-in pg_monitor (pg_stat_* views and
# settings, no table data), a connection cap and short timeouts.
# Idempotent, so it can also be applied to an existing database:
#   docker compose exec -T db bash -s < docker/postgres/initdb/50-monitor-role.sh
set -euo pipefail
MONITOR="${QC_MONITOR_USER:-querycast_monitor}"
# No `exit` here: the postgres image *sources* init scripts that aren't executable, so an exit
# would end its whole setup.
if [ -z "${QC_MONITOR_PASSWORD:-}" ]; then
  echo "QC_MONITOR_PASSWORD not set: monitor role not created" >&2
else
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
     -v monitor="$MONITOR" -v monitor_pw="$QC_MONITOR_PASSWORD" -v db="$POSTGRES_DB" <<'EOSQL'
SELECT format('CREATE ROLE %I LOGIN', :'monitor')
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = :'monitor') \gexec
SELECT format('ALTER ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE CONNECTION LIMIT 3 PASSWORD %L',
              :'monitor', :'monitor_pw') \gexec
SELECT format('GRANT pg_monitor TO %I', :'monitor') \gexec
SELECT format('GRANT CONNECT ON DATABASE %I TO %I', :'db', :'monitor') \gexec
SELECT format('ALTER ROLE %I SET %s', :'monitor', s)
FROM unnest(ARRAY['default_transaction_read_only = on', 'statement_timeout = ''5s''',
                  'lock_timeout = ''1s''']) AS s \gexec
EOSQL
fi
