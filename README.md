# QueryCast

Predict how long a SQL query will take **before it runs**, get index recommendations, and see each
recommendation **proven by measurement** in a sandbox.

> **Live demo:** https://16-179-62-229.sslip.io (paste a SELECT, get a predicted latency).
>
> Status: stages 0–3 done (data, predictor, service + AWS deploy). See [STATUS.md](STATUS.md) and the stage reports in [reports/](reports/).

## Quick start (local)

Requirements: Docker Desktop, [uv](https://docs.astral.sh/uv/), Python 3.12.

```bash
cp .env.example .env        # then fill in the passwords
docker compose up -d --build --wait
uv sync
uv run pytest               # unit + integration + security tests
curl http://127.0.0.1:8000/ready
```

## Build the training dataset

```bash
uv run querycast-data build --scales xs        # small telecom DB + labelled dataset, in seconds
uv run querycast-data templates --generated 200   # 41 hand-written + 200 generated query templates
```

Larger scales (`s`, `m`, `l` up to 20M call records) and what the dataset contains:
[reports/stage-1-data.md](reports/stage-1-data.md) and
[reports/stage-1b-generated-templates.md](reports/stage-1b-generated-templates.md).

## Train and evaluate the latency predictor

```bash
uv run querycast-model train data/datasets/<run_id>   # evaluation splits + model + promotion gate
```

Results (median q-error 1.23× vs 1.42× for the converted optimizer cost on unseen hand-written
queries): [reports/stage-2-predictor.md](reports/stage-2-predictor.md).

## Docs

- [source_of_truth_v1.md](source_of_truth_v1.md): what we're building and why
- [STATUS.md](STATUS.md): current progress
- [reports/](reports/): one report per completed stage
- [LEARNING.md](LEARNING.md): concepts behind the code
