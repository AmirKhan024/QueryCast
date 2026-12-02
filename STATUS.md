# QueryCast — Status

_Last updated: 2026-12-02_

## Current stage

**Stage 0: Foundation** (in progress)

## Done

- [x] Project name chosen: QueryCast
- [x] `source_of_truth_v1.md`, `CLAUDE.md`, `STATUS.md` written
- [x] Git repo initialised, remote set to https://github.com/AmirKhan024/QueryCast
- [x] `.env` (Groq key as `COFFEE`), `.env.example`, `.gitignore`

## Next up (Stage 0)

- [ ] First commit + push to GitHub
- [ ] Project layout (`uv` project, package folders, tests)
- [ ] Docker Compose: PostgreSQL with `pg_stat_statements` + HypoPG
- [ ] GitHub Actions CI skeleton (lint + tests)
- [ ] README stub

## Blockers / needs the human

- Docker Desktop must be started before container work.
- Pushing to GitHub needs a one-time login (Git Credential Manager opens a browser); optionally install `gh`.
- AWS: set a Budget alert (e.g. $10 / $50 / $90) before creating any resources. Needed by Stage 3.
- The Groq key was shared in chat; consider rotating it at console.groq.com and updating `.env`.

## Decision log

| Date | Decision | Why |
|---|---|---|
| 2026-12-02 | PostgreSQL first; MySQL adapter later | Better tooling (HypoPG, pg_stat_statements, JSON plans) |
| 2026-12-02 | Groq for the LLM explainer, key env var `COFFEE` | User's choice |
| 2026-12-02 | Host on AWS (free tier + $100 credit) | User already has the account and credit |
| 2026-12-02 | Synthetic telecom-style demo schema | Realistic workload; relevant to target employer |

## Open questions

- Web UI approach (HTMX vs small React app): decide in Stage 3.
- Job queue library: decide in Stage 4.
