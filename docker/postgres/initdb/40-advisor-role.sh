#!/usr/bin/env bash
# The role the index advisor screens candidates with (HypoPG hypothetical indexes).
#   - Same limits as the API role: SELECT on benchmark schemas only, read-only by default,
#     short timeouts, connection cap.
#   - The only non-admin role allowed to call HypoPG's functions. PostgreSQL lets every role
#     (PUBLIC) execute a new function by default, so the internet-facing API role could call
#     hypopg_create_index() if the SQL guard ever let it through. Hypothetical indexes live in
#     one server process and change the plans every later query on that pooled connection gets,
#     so one user could skew another user's prediction. EXECUTE is revoked from PUBLIC here.
# Idempotent, so it can also be applied to an existing database:
#   docker compose exec -T db bash -s < docker/postgres/initdb/40-advisor-role.sh
set -euo pipefail
ADVISOR="${QC_ADVISOR_USER:-querycast_advisor}"

if [ -z "${QC_ADVISOR_PASSWORD:-}" ]; then
  echo "QC_ADVISOR_PASSWORD not set: advisor role not created (index advice stays disabled)" >&2
  # Still close the PUBLIC grant: nobody but the admin may use HypoPG then.
  ADVISOR=""
fi

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
     -v advisor="$ADVISOR" -v advisor_pw="${QC_ADVISOR_PASSWORD:-}" -v db="$POSTGRES_DB" <<'EOSQL'
-- 1. HypoPG: no EXECUTE for PUBLIC on any function the extension owns, no SELECT on its views.
SELECT format('REVOKE EXECUTE ON FUNCTION %s FROM PUBLIC', p.oid::regprocedure)
FROM pg_proc p
JOIN pg_depend d ON d.classid = 'pg_proc'::regclass AND d.objid = p.oid AND d.deptype = 'e'
JOIN pg_extension e ON e.oid = d.refobjid AND e.extname = 'hypopg' \gexec
SELECT format('REVOKE ALL ON %s FROM PUBLIC', c.oid::regclass)
FROM pg_class c
JOIN pg_depend d ON d.classid = 'pg_class'::regclass AND d.objid = c.oid AND d.deptype = 'e'
JOIN pg_extension e ON e.oid = d.refobjid AND e.extname = 'hypopg' \gexec

-- 2. The advisor role (skipped when no password was given).
SELECT format('CREATE ROLE %I LOGIN', :'advisor')
WHERE :'advisor' <> '' AND NOT EXISTS (SELECT FROM pg_roles WHERE rolname = :'advisor') \gexec
SELECT format('ALTER ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE CONNECTION LIMIT 5 PASSWORD %L',
              :'advisor', :'advisor_pw')
WHERE :'advisor' <> '' \gexec
SELECT format('GRANT CONNECT ON DATABASE %I TO %I', :'db', :'advisor') WHERE :'advisor' <> '' \gexec
SELECT format('ALTER ROLE %I SET %s', :'advisor', s)
FROM unnest(ARRAY['default_transaction_read_only = on', 'statement_timeout = ''5s''',
                  'lock_timeout = ''1s''', 'idle_in_transaction_session_timeout = ''10s''']) AS s
WHERE :'advisor' <> '' \gexec
SELECT format('GRANT USAGE ON SCHEMA %I TO %I', nspname, :'advisor')
FROM pg_namespace WHERE :'advisor' <> '' AND nspname LIKE 'bench\_%' \gexec
SELECT format('GRANT SELECT ON ALL TABLES IN SCHEMA %I TO %I', nspname, :'advisor')
FROM pg_namespace WHERE :'advisor' <> '' AND nspname LIKE 'bench\_%' \gexec
SELECT format('GRANT EXECUTE ON FUNCTION %s TO %I', p.oid::regprocedure, :'advisor')
FROM pg_proc p
JOIN pg_depend d ON d.classid = 'pg_proc'::regclass AND d.objid = p.oid AND d.deptype = 'e'
JOIN pg_extension e ON e.oid = d.refobjid AND e.extname = 'hypopg'
WHERE :'advisor' <> '' \gexec
EOSQL
