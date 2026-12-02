# LEARNING.md — concepts behind QueryCast

One section per stage, in plain language. Goal: be able to explain every part in an interview.

---

## Stage 0: Foundation

### Docker and Docker Compose
- A **Docker image** is a packaged filesystem plus a start command. A **container** is a running image.
- `docker-compose.yml` describes several containers that work together: here `db` (Postgres) and
  `api` (FastAPI). `docker compose up -d --build --wait` builds the images, starts them in the
  background, and waits until their **healthchecks** pass.
- **Healthchecks:** `db` uses `pg_isready`; `api` calls its own `/health`. `api` has
  `depends_on: condition: service_healthy`, so it only starts once Postgres is ready.
- **Volumes:** `pgdata` keeps the database files when the container is recreated.
  `docker compose down -v` deletes them (fresh start).
- **Ports bound to `127.0.0.1`:** the database and API are reachable from this machine only, not
  from the network. Safer by default.

### PostgreSQL extensions we rely on
- **pg_stat_statements:** records statistics for every query the database runs (calls, total time,
  mean time, rows). This is how QueryCast later learns a database's *real* workload. It must be
  loaded at server start (`shared_preload_libraries`), which is why it is in the compose `command`.
- **HypoPG:** creates *hypothetical* indexes that exist only in your session's memory. The planner
  considers them in `EXPLAIN`, so we can ask "would Postgres use this index?" without the time and
  disk cost of building it. Building and measuring for real happens later in a sandbox.
- **EXPLAIN vs EXPLAIN ANALYZE:** `EXPLAIN` shows the plan and *estimated* cost without running the
  query (safe). `EXPLAIN ANALYZE` actually runs it to measure real time (unsafe on production;
  a `DELETE` would really delete).

### The read-only role: defense in depth
QueryCast will accept SQL typed by users, so we assume it may be hostile. Several independent layers
protect the database, so one mistake doesn't break everything:
1. **Privileges:** `querycast_reader` only has `SELECT`. Even if every other layer fails, it cannot
   write. (Test: `test_writes_blocked_even_if_read_only_mode_is_switched_off`.)
2. **Read-only transactions** by default (`default_transaction_read_only = on`). A user *can* switch
   this off in their session, which is exactly why layer 1 matters.
3. **Statement timeout:** anything running longer than the limit is cancelled.
4. **Not a superuser**, and no dangerous extensions installed (e.g. `COPY ... TO PROGRAM` fails).
5. Later stages add **SQL parsing** before anything reaches the database.

**Least privilege:** the API container only gets the reader's password, never the admin's.

### Configuration and secrets
- `pydantic-settings` reads settings from environment variables (and `.env` locally).
- Passwords and the API key are `SecretStr`, so they print as `**********` in logs and errors.
- `.env` is in `.gitignore` and `.dockerignore`: never committed, never baked into an image.
- Connection details are kept as separate parts (host, port, user, password) instead of a URL, so
  special characters in passwords need no escaping.
- The Groq key's variable is named `COFFEE` (project convention).

### FastAPI: liveness vs readiness
- `/health` (**liveness**): "is the process alive?" It checks nothing else, so it's always cheap.
  If it fails, restart the container.
- `/ready` (**readiness**): "can I serve requests?" It checks the database. If it fails, don't send
  traffic here, but don't restart either: the database might just be starting.
- On failure `/ready` returns HTTP 503 and logs only the error *type*, because connection error
  messages can contain hostnames or credentials.

### The API image
- **Multi-stage build:** stage 1 installs dependencies with `uv`; stage 2 copies only the finished
  virtual environment into a clean image. Smaller image, fewer tools for an attacker.
- Runs as a **non-root user** (`uid 10001`).
- `apt-get upgrade` picks up OS security fixes newer than the base image. Trivy found a HIGH
  vulnerability in `libzstd1` before this was added.

### Testing layers
| Layer | Folder | Needs Docker? | Example |
|---|---|---|---|
| Unit | `tests/unit/` | No | Secrets don't leak into `repr`; `/ready` returns 503 when the DB is down |
| Integration | `tests/integration/` | Yes | Extensions installed; HypoPG changes the plan from Seq Scan to an index scan |
| Security | `evals/security/` | Yes | Reader can't INSERT/DROP/CREATE/COPY TO PROGRAM; timeout cancels `pg_sleep` |

- `pytest -m "not integration"` runs only the fast unit tests.
- Locally, integration tests **skip** if the database is down. In CI, `QC_REQUIRE_DB=1` turns that
  into a **failure**, so CI can never pass by accidentally skipping everything.

### CI pipeline (GitHub Actions)
Runs on every push and pull request. Three jobs:
1. **Lint + unit tests:** `ruff` (style, bugs, and `S` security rules from bandit) and fast tests.
2. **Integration + security tests:** starts the real containers, smoke-tests the API with `curl`,
   runs the full suite, prints container logs if anything fails.
3. **Security scans:**
   - **gitleaks:** searches the whole git history for committed secrets.
   - **pip-audit:** checks Python dependencies against known-vulnerability databases.
   - **Trivy:** scans the built Docker image (OS packages + Python packages); fails on HIGH/CRITICAL
     issues that have a fix available.
- CI passwords are random per run and masked in logs.
- Scanners run as Docker images instead of third-party GitHub Actions: fewer outside actions with
  access to the repo (supply-chain safety).

### Small but real lessons
- **`localhost` vs `127.0.0.1` on Windows:** `localhost` tried IPv6 first, but the port was only
  bound on IPv4, so every connection waited for a fallback. The test suite took 152 s; with
  `127.0.0.1` it took 2.6 s.
- **Line endings:** `.gitattributes` forces LF. A shell script with Windows CRLF endings fails
  inside a Linux container with confusing errors.
- **Lockfile (`uv.lock`):** pins exact versions of every dependency, so CI, Docker and your laptop
  install the same thing (`--frozen` refuses to change it).
