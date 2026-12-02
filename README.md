# QueryCast

Predict how long a SQL query will take **before it runs**, get index recommendations, and see each
recommendation **proven by measurement** in a sandbox.

> Status: early development. See [STATUS.md](STATUS.md) and the stage reports in [reports/](reports/).

## Quick start (local)

Requirements: Docker Desktop, [uv](https://docs.astral.sh/uv/), Python 3.12.

```bash
cp .env.example .env        # then fill in the passwords
docker compose up -d --build --wait
uv sync
uv run pytest               # unit + integration + security tests
curl http://127.0.0.1:8000/ready
```

## Docs

- [source_of_truth_v1.md](source_of_truth_v1.md): what we're building and why
- [STATUS.md](STATUS.md): current progress
- [reports/](reports/): one report per completed stage
- [LEARNING.md](LEARNING.md): concepts behind the code
