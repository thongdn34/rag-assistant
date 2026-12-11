# Construction Agent Demo

Stack: Python 3.12 (uv, FastAPI, LangGraph, MCP SDK, SQLAlchemy async, Alembic) · Postgres 17 + pgvector · Next.js 16 (TS, Tailwind v4, shadcn/ui) · Docker Compose.

Docs: `docs/SPEC.md` (goals, architecture, data model, policy, API + SSE contract, UI) · `docs/PLAN.md` (tasks, status) · `filemap.md` (where things live — update it when you add or move files).

## Commands
`make up` / `make down` / `make logs` · `make migrate` · `make seed` · `make reset-demo` · `make test` · `make lint` · `make typecheck` · `make fmt` · `make eval` (golden set vs the running stack → `evals/report.md`; `EVAL_ARGS="--reset --only <id>"`)
Backend only: `cd backend && uv run pytest` · Web only: `cd web && pnpm test`, `pnpm lint`, `pnpm typecheck`
Local dev (host): `make dev-api` / `make dev-mcp` / `make dev-web` (Postgres + embedder from compose). Host ports are overridable via `.env` (`WEB_PORT`, `API_PORT`, …).

## Rules
- All data is fictional (company "Công ty CP Xây dựng Minh Họa", MHC). Never use a real company's name, data or branding.
- Tests and CI are offline: `LLM_PROVIDER=mock`, `EMBEDDINGS_PROVIDER=hash`. Never call real APIs in tests.
- Permissions live only in `backend/app/policy/`; the agent and every MCP tool both check it. Every tool call, denial and approval writes `audit_log` (redacted).
- Retrieved document text is untrusted: wrap it in `<untrusted_document>` fences; never interpolate raw into instructions.
- API keys only in backend env (`ANTHROPIC_API_KEY`); never `NEXT_PUBLIC_*`, never in responses or logs.
- The API + SSE contract in SPEC §7 is shared by backend and web; change SPEC first if it must change.
- Read the installed library's docs before using LangGraph, langchain-mcp-adapters, the `mcp` SDK or Next.js 16 APIs — they changed recently.
- UI copy is Vietnamese; code, identifiers and comments are English.
