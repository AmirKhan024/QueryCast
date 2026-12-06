# QueryCast commands

| Task | Command |
|---|---|
| Start db + api | `docker compose up -d --build --wait` |
| Stop (keep data) / wipe data | `docker compose down` / `docker compose down -v` |
| Install Python deps | `uv sync` |
| Unit tests only (no Docker) | `uv run pytest -m "not integration"` |
| All tests (needs containers) | `uv run pytest` |
| Lint / format | `uv run ruff check .` / `uv run ruff format .` |
| API check | `curl http://127.0.0.1:8000/health` and `/ready` |
| psql as admin | `docker compose exec db psql -U querycast -d querycast` |
| Generate benchmark data | `uv run querycast-data generate --scales xs,s,m,l` (schemas `bench_<scale>`) |
| Measure workload → dataset | `uv run querycast-data collect --scales xs,s,m,l --generated 200 --per-generated 4` (→ `data/datasets/<run_id>/`, ~1 h 48 min; `--generated 0` = hand-written only) |
| Both in one command | `uv run querycast-data build --scales xs` |
| List query templates | `uv run querycast-data templates` (add `--generated 200` for generated ones) |
| Dataset statistics → summary.json | `uv run querycast-data summarize data/datasets/<run_id>` |
| Evaluate + train the predictor (gate → champion) | `uv run querycast-model train data/datasets/<run_id>` (→ `artifacts/models/<id>/`, ~25 s) |
| Evaluate only | `uv run querycast-model evaluate data/datasets/<run_id>` (→ `artifacts/evals/`) |
| Web UI / predict API | http://127.0.0.1:8000/ · `POST /api/predict {"sql": "...", "scale": "l"}` (needs a champion model) |
| Show / set a schema's index config | `uv run querycast-data indexes --scales s,m [--config fk]` |
| Database server fingerprint (hardware + settings) | `uv run querycast-data fingerprint --full` |
| CLI inside the container (server without Python) | `docker compose --profile tools run --rm tools querycast-data ...` (or `querycast-model ...`); **on the prod server add both `-f` files** or Compose recreates the db without its caps |
| Train with a reference-server label | `uv run querycast-model train latest --reference-label "AWS m7i-flex.large"` |
| Production stack (HTTPS via Caddy) | `QC_DOMAIN=<name> docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build --wait` (local test: `QC_DOMAIN=localhost`, then `curl -k --resolve localhost:443:127.0.0.1 https://localhost/ready`; take down with the same two `-f` flags) |
| Create/refresh the API DB role on an existing volume | `docker compose exec -T db bash -s < docker/postgres/initdb/30-api-role.sh` |
| Create/refresh the advisor DB role + HypoPG revoke (needs `QC_ADVISOR_PASSWORD` in `.env`, then `docker compose up -d db`) | `docker compose exec -T db bash -s < docker/postgres/initdb/40-advisor-role.sh` |
| Advisor evaluation (sandbox only; local DB is flagged) | `uv run querycast-advisor evaluate --scale s --source handwritten --model <holdout id>` (→ `reports/stage-4-results/`, ~15 min at s) |
| Hold-out model (not promoted) | `uv run querycast-model train data/datasets/20261203T063507Z --train-source generated --no-promote` |
| Model-family comparison ("why LightGBM") | `uv run python evals/predictor/compare_models.py data/datasets/20261203T063507Z` (→ `reports/stage-2-results/model-comparison-*.json`, ~1 min) |
| README diagrams (PNG) | `cd assets/diagrams/src && npm install && python render.py .. 1.5` (fonts: see its README; Playwright is in the global Python, not the uv venv) |
| README screenshots (needs the local stack + champion) | `python assets/screenshots/take_screenshots.py` (global Python with Playwright) |
| Live LLM explainer eval (needs `COFFEE`) | `uv run querycast-advisor explain-eval reports/stage-4-results/advisor-eval-*.json` |
| Index advice from the real workload (pg_stat_statements, read-only) | `uv run querycast-advisor collect --scale s` (→ `reports/stage-5-results/collect-*.json`; `--hours N` when the stats weren't reset at the window start, `--explain` for the LLM text) |
| Simulate application traffic (sandbox only) | `uv run querycast-advisor simulate --scale s --reset` (one compressed hour; then `collect --hours 1`) |
| Collector evaluation (sandbox; resets pg_stat_statements) | `uv run querycast-advisor collect-eval --scale s --gen-seed 778` (→ `reports/stage-5-results/`) |
| Index advice API | `POST /api/advise {"queries": [{"sql": "...", "per_hour": 60}], "scale": "s"}` (needs `QC_ADVISOR_PASSWORD`) |
| Deploy to the server | automatic: a push to `main` that passes CI is deployed by the `deploy` job (skipped if the server is stopped). By hand: `cd /opt/querycast && git fetch -q origin main && bash deploy/server-deploy.sh <full sha>` (over SSM) |
| Live dashboard (public, read-only) | https://16-179-62-229.sslip.io/grafana/ (admin login: `QC_GRAFANA_ADMIN_PASSWORD` in the server `.env`) |
| Check alert rules / run their tests | `docker run --rm -v "$(pwd -W)/deploy/monitoring:/m:ro" -w /m/tests --entrypoint promtool prom/prometheus:v3.16.0 test rules alerts_test.yml` (Git Bash; CI runs it too) |
| Send a test alert email (on the server, over SSM) | `docker compose -f docker-compose.yml -f docker-compose.prod.yml exec -T alertmanager amtool alert add QueryCastTest severity=info --annotation=summary=test --alertmanager.url=http://localhost:9093 </dev/null` |
| Create/refresh the monitor DB role (needs `QC_MONITOR_PASSWORD`) | `docker compose exec -T db bash -s < docker/postgres/initdb/50-monitor-role.sh` |
| Update the Groq key on the server | `uv run python deploy/put_groq_key.py` (local `.env` → SSM Parameter Store), then over SSM: `cd /opt/querycast && bash deploy/server-secrets.sh` |
| Run a command on the live server (no SSH) | `MSYS_NO_PATHCONV=1 aws ssm send-command --profile querycast --region ap-southeast-2 --instance-ids i-06532610c18901528 --document-name AWS-RunShellScript --parameters '{"commands":["cd /opt/querycast && ..."]}'`, then `aws ssm get-command-invocation --command-id <id> --instance-id i-06532610c18901528` (see docs/aws-setup-log.md) |
| Server-side latency (run on the server) | `python3 evals/load/server_latency.py 16-179-62-229.sslip.io 25` |
| Load test (k6 in Docker) | `QC_RATE_LIMIT_PER_MIN=1000000 docker compose up -d --wait api`, then `MSYS_NO_PATHCONV=1 docker run --rm --network querycast_default -v "$(pwd -W)/evals/load:/scripts:ro" -v "$(pwd -W)/reports/stage-3-results:/out" -e OUT=/out/<name>.json grafana/k6 run --quiet /scripts/predict.js` (Git Bash; restart the api normally afterwards) |

Notes: use `127.0.0.1`, not `localhost`, on Windows (IPv6 fallback makes connections slow).
CI (`.github/workflows/ci.yml`) also runs gitleaks, pip-audit and Trivy; see LEARNING.md for how
to run them locally.
