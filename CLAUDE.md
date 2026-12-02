# CLAUDE.md — working guide for QueryCast

QueryCast predicts SQL query latency before execution and recommends indexes verified by
measurement. Full picture: `source_of_truth_v1.md`. Current progress: `STATUS.md`.

## Start of every session

1. Read `STATUS.md` (where we are, what's next, recent decisions).
2. Skim `source_of_truth_v1.md` (or the newest `source_of_truth_vN.md`) if the task touches design.
3. Confirm which stage/task we're on before writing code.

## End of every session (or after finishing a task)

1. Update `STATUS.md`: what got done, what's next, blockers, and any decisions (with a one-line reason).
2. Update Claude's memory with anything durable about the user or project direction that the repo
   files don't already record.
3. If a stage was completed:
   - Write `reports/stage-N-<name>.md` (short): goal, what was built, how to run it, evaluation
     and test results (real numbers, with the command that produced them), decisions and deviations,
     known issues, what's next. `reports/TEMPLATE.md` has the layout.
   - Add a section to `LEARNING.md` explaining the concepts and code in plain language. The
     developer must be able to explain everything in a technical interview.

## How we work

- **Stagewise.** Build one stage at a time (stages are in the source of truth). Each stage ends
  working, tested, and recorded in `STATUS.md`.
- **Flexible.** The source of truth sets direction, not rules. Changing a tool, config or feature
  is fine; record it in the STATUS Decision Log. Write a new `source_of_truth_vN.md` when the
  overall design has changed meaningfully.
- **Plan before big changes.** For anything spanning multiple files, outline the plan first.
- **Small, working steps.** Commit after each working checkpoint with a clear message. Ask before
  pushing to GitHub.
- **Explain as you go.** The developer is learning from this project; explain non-obvious choices briefly.

## Non-negotiables

- **Secrets:** the Groq API key lives only in `.env` as `COFFEE`. Never print it, log it, commit it,
  or hard-code it. `.env` is git-ignored; `.env.example` documents the variable names.
- **Measured numbers only:** never invent or estimate metrics for the README, reports or resume.
  Results come from a reproducible script, and the output file is saved.
- **Product safety:** QueryCast itself only runs `EXPLAIN` (no `ANALYZE`) and read-only statistics
  queries against a target database. Executing queries or creating indexes happens only on databases
  we own (benchmark DB, sandbox).
- **Honest evaluation:** split train/test by query template (and data scale) to avoid leakage. If
  results look too good, investigate before celebrating.
- **Tests and evals:** new logic gets tests; run them before declaring something done. Each stage
  adds to the evaluation and security suites described in the source of truth (§12), and CI runs them.
- **Untrusted SQL:** any SQL a user submits is hostile until validated: single statement, read-only
  kind, parsed (not regex-matched), run under a read-only role with a timeout. Every new attack we
  think of becomes a test case in `evals/security/`.

## Environment notes

- Windows 11 dev machine; Git Bash and PowerShell are both available. Docker Desktop must be
  running for anything container-related.
- Python 3.12 managed with `uv`.
- Hosting target is AWS (free tier + $100 credit). Prefer cheap, self-hosted options; mention
  cost impact when proposing cloud resources.

## Commands

_Fill this in as they appear (e.g. `make up`, `make test`, `make benchmark`)._
