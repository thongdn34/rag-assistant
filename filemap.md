# File map

- `CLAUDE.md` — agent instructions (short)
- `docs/SPEC.md` — specification: goals, architecture, data model, policy, API/SSE contract, UI, demo scenarios
- `docs/PLAN.md` — task list with status
- `backend/` — Python package `app` (api + mcp processes), Alembic, scripts, tests (created by task 1)
- `embedder/` — bge-m3 embedding service (task 1)
- `web/` — Next.js portal (task 1)
- `data/seed/` — synthetic documents + manifest (task 3)
- `evals/` — golden set + report (task 10)
