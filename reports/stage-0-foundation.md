# Stage 0: Foundation — Report

**Dates:** 2026-12-02 → 2026-12-02
**Status:** complete

## Goal
Set up a secure, reproducible base: repo and docs, a Postgres container with the extensions
QueryCast needs, a minimal API, tests, and CI that enforces quality and security from day one.

## What was built
- **Docs:** `source_of_truth_v1.md`, `CLAUDE.md`, `STATUS.md`, `LEARNING.md`, report template.
- **Database container** (`docker/postgres/`): PostgreSQL 18.7 with `pg_stat_statements` and HypoPG 1.4.5.
- **Read-only role** `querycast_reader`: SELECT-only, read-only transactions, 5 s statement timeout, not superuser.
- **API** (`src/querycast/api/main.py`): FastAPI `/health` (liveness) and `/ready` (DB readiness).
  Multi-stage image, non-root user, OS security updates applied.
- **Config** (`src/querycast/config.py`): env-based settings, secrets as `SecretStr`, Groq key as `COFFEE`.
- **Tests:** unit (`tests/unit`), integration (`tests/integration`), security (`evals/security`).
- **CI** (`.github/workflows/ci.yml`): lint + unit → integration/security against real containers;
  plus gitleaks, pip-audit and Trivy scans.

## How to run it
```
docker compose up -d --build --wait
uv sync
uv run pytest
curl http://127.0.0.1:8000/ready
```

## Evaluation and test results
| Check | Result | Command / source |
|---|---|---|
| Unit tests | 7 passed | `uv run pytest -m "not integration"` |
| Full suite (unit + integration + security) | 24 passed in 2.64 s | `QC_REQUIRE_DB=1 uv run pytest` (local) |
| Security cases | 10 write/DDL attempts blocked; read-only bypass blocked by privileges; timeout cancels `pg_sleep`; reader not superuser | `evals/security/test_reader_role.py` |
| API smoke test | `/health` → ok, `/ready` → ready; container runs as uid 10001 | `curl`, `docker compose exec api id` |
| Lint | All checks passed | `uv run ruff check .` |
| Secret scan | No leaks found (git history) | gitleaks |
| Dependency vulnerabilities | No known vulnerabilities | pip-audit |
| Image vulnerabilities | 1 HIGH (`libzstd1`) found → fixed with OS upgrade → 0 HIGH/CRITICAL | Trivy |
| CI on GitHub | All 3 jobs green on commit `e4515f0` (first run failed, see below) | GitHub Actions |

**CI bug found and fixed:** the first CI run failed in integration tests. CI sets DB passwords as
real environment variables, so the unit test "missing password raises an error" found a password.
Unit tests now clear QueryCast's env vars automatically (`tests/unit/conftest.py`). Lesson: unit
tests must not depend on the machine's environment.

## Decisions and deviations from the source of truth
- **PostgreSQL 18** (latest stable; HypoPG packaged for it).
- **Scanners run as Docker images** rather than third-party GitHub Actions, to limit supply-chain exposure.
- **Kept `httpx`** for the test client. Starlette's deprecation warning suggests a different package;
  not adopted until it's verified, so the warning is filtered for now.
- **Default DB host `127.0.0.1`**, not `localhost`: on Windows the IPv6 fallback made the suite
  58× slower (152 s → 2.6 s).

## Known issues / limitations
- No real data or queries yet; the API only reports health.
- CI depends on `:latest` scanner images; pin versions if they ever cause flaky runs.

## Next
Stage 1 (Data): telecom-style schema, data generator at several scales, query workload templates,
and a runner that records plan + measured runtime.
