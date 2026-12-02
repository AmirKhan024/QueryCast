# Evaluation suites

| Folder | What it checks | Lands in |
|---|---|---|
| `security/` | Read-only role, SQL input guard, auth/rate limits, prompt injection | Stage 0 onward |
| `predictor/` | q-error, MAPE, slow-query precision/recall vs the optimizer baseline | Stage 2 |
| `advisor/` | Measured speedups, net workload benefit | Stage 4 |
| `llm/` | DeepEval faithfulness / hallucination / rubric on the explainer | Stage 4 |
| `load/` | API latency and throughput | Stage 3 / 5 |

Run everything: `uv run pytest` (the DB container must be running for integration cases).
