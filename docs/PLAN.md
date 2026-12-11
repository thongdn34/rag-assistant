# Plan

Status legend: `todo` · `in progress` · `done`. Each task references `docs/SPEC.md`. Update the status when accepted.

| # | Task | Tier | After | Status |
|---|---|---|---|---|
| 1 | Scaffold monorepo | medium | — | done |
| 2 | Data model, auth, policy, audit | careful | 1 | todo |
| 3 | Synthetic document generator | medium | 1 | todo |
| 4 | Ingestion, embeddings, hybrid search | careful | 2, 3 | todo |
| 5 | MCP tool servers + extraction | careful | 4 | todo |
| 6 | LangGraph orchestrator + chat API | heavy | 5 | todo |
| 7 | Learning loop + admin API | careful | 6 | todo |
| 8 | Portal: login, chat, documents | medium | 6 | todo |
| 9 | Portal: extract mini-app, admin | medium | 7, 8 | todo |
| 10 | Evals, CI, deploy files, README | medium | 9 | todo |

## 1. Scaffold monorepo (medium)
Layout from SPEC §4: `backend/` (uv project, Python 3.12, package `app`, Alembic, pytest, ruff, pyright), `embedder/`
(FastAPI + sentence-transformers bge-m3, `/embed {texts, kind: query|passage}` → 1024-dim normalized vectors, `/healthz`;
model downloaded into a named volume at first start), `web/` (Next.js 16, TS strict, Tailwind v4, shadcn/ui, ESLint,
Vitest), `docker-compose.yml` (postgres pgvector pg17, embedder, api, mcp, web; healthchecks; backend image includes
tesseract + `tesseract-ocr-vie` + fonts-dejavu), `.env.example`, root `Makefile` (`up`, `down`, `logs`, `migrate`,
`seed`, `test`, `lint`, `typecheck`, `fmt`, `eval`, `dev-api`, `dev-web`). `app/core/settings.py` with all env vars
from SPEC (providers, models, JWT secret, URLs). Empty FastAPI app with `/healthz` on api and mcp processes. Verify:
`make up` → all healthy; `make lint typecheck test` pass (one smoke test each side).

## 2. Data model, auth, policy, audit (careful)
All SQLAlchemy models and the first Alembic migration for SPEC §5 (pgvector + unaccent extensions, HNSW + GIN indexes).
`app/policy/` exactly as SPEC §6 (pure, unit-tested). JWT demo login + `/me`, FastAPI dependencies `current_user`,
`require_role`. `app/audit/` writer + redaction + cost from a price table. `scripts/seed.py`: departments (with budgets),
3 demo users, ~20 employees, leave balances, salaries, projects `MHC-A` (chung cư) and `MHC-B` (nhà xưởng), progress
items, 6 RFIs (some open). Idempotent. Verify: migration up/down on a fresh DB, seed twice, unit tests for policy,
redaction, JWT, cost.

## 3. Synthetic document generator (medium)
`scripts/generate_docs.py` (reportlab, DejaVu font, Vietnamese) → `data/seed/`: concrete foundation acceptance spec for
MHC-A (text PDF **and** a scanned image-only version: rasterize, slight rotation/noise), method statement for rebar,
HR leave policy (all-staff), salary policy (hr-confidential), MHC-B safety plan (project-MHC-B), an all-staff notice
containing a prompt-injection line (SPEC §10.5), 3 scanned acceptance records with ground-truth JSON in
`data/seed/acceptance/*.json`, and `data/seed/manifest.yaml` (file, title, project_code, doc_type, acl_group).
Content is fictional; standards may be referenced by number only. Deterministic (fixed seed). Verify: script runs in the
backend container; scanned PDFs have no text layer; manifest validates.

## 4. Ingestion, embeddings, hybrid search (careful)
`app/embeddings/` (http client + `hash` provider), `app/ingestion/` (detect text layer per page with pypdfium2; OCR pages
lacking text with tesseract `vie+eng`, store `ocr_confidence`; images supported; page PNGs stored under a volume;
chunking ~800 tokens / 100 overlap respecting paragraphs; embeddings as `passage`), `app/search/` (hybrid: pgvector
cosine top-20 + full-text top-20 with `unaccent` + `simple`, RRF k=60, ACL filter in SQL, returns chunk text,
document title, page, score). `POST/GET /documents`, page text + image endpoints (SPEC §7). `make seed` ingests
`data/seed/manifest.yaml`. Verify: tests with hash embeddings (ACL filter excludes `hr-confidential` for engineer; OCR
path used for scanned PDF; RRF ordering), manual query against real bge-m3 returns the scanned spec page.

## 5. MCP tool servers + extraction (careful)
`app/mcp_servers/` FastMCP servers `docs` (`search`, `get_page`), `hr` (`directory`, `my_leave_balance`,
`submit_leave_request`, `get_salary`), `project` (`get_project`, `list_rfis`, `create_rfi`, `get_progress`,
`save_acceptance_record`), `extract` (`acceptance_record(document_id)`), mounted at `/docs`, `/hr`, `/project`,
`/extract` on the `mcp` process. Service-JWT verification + policy re-check + audit in every tool (SPEC §4 identity
propagation). Tool descriptions written for an LLM (Vietnamese domain terms). `app/extraction/` (OCR → light-model
structured output → `AcceptanceRecord` + confidences + warnings; mock provider returns ground truth by filename) and
`/extract` REST endpoints. Verify: tests call each tool through an MCP client with engineer/hr tokens (denials,
filtering, salary redaction in audit), extraction accuracy on the 3 seeded scans with the real model documented.

## 6. LangGraph orchestrator + chat API (heavy)
`app/llm/` (anthropic + mock scripted model with tool calls), `app/agent/` graph per SPEC §8 (guard, load_context,
agent⇄tools, interrupt approvals with Postgres checkpointer, verify, respond), MCP client via langchain-mcp-adapters
with per-run service JWT, role-filtered tool binding, SSE event bus persisted per run with replay, runs/run_steps/
messages persistence, token + cost accounting, budget block, max 10 steps. Chat + conversation + approval + feedback
endpoints (SPEC §7). Verify: integration tests with mock LLM for scenarios 1, 4, 5 and an approval round trip
(approve and reject); manual run of scenario 1 and 3 with the real model; SSE replay after reconnect.

## 7. Learning loop + admin API (careful)
`app/learning/` reflection (rules in SPEC §8), dedupe/versioning, feedback → experiences, retrieval used by
`load_context`, usage/success counters, `learning.proposed` SSE event. Admin endpoints (SPEC §7) incl. costs and the
"avg steps with vs without skill" metric. Verify: test that a 5-step mock run drafts a skill, approval makes the next
identical mock run receive it in context and finish in fewer steps; versioning when similarity ≥ 0.90; admin-only access.

## 8. Portal: login, chat, documents (medium)
SPEC §9 screens 1–3 and the app shell: typed API client + SSE hook (reconnect with `Last-Event-ID`), auth (token in
memory + httpOnly cookie via Next route handler or localStorage — pick the simplest that keeps admin routes guarded),
chat with Markdown, citation chips and side sheet, trace timeline, approval card, feedback, documents upload/table.
Verify: Vitest for the SSE reducer and citation parsing; manual run of scenarios 1, 3 (until approval), 4 in the browser.

## 9. Portal: extract mini-app, admin (medium)
SPEC §9 screens 4–5. Cost chart per SPEC (horizontal bars, budget marker). Verify: scenario 2 and 6 in the browser;
admin routes hidden/blocked for non-admin.

## 10. Evals, CI, deploy files, README (medium)
`evals/golden.yaml` (~15 cases: role, question, expected tools, must-cite document, must-not-contain) and
`scripts/run_evals.py` → `evals/report.md` (works with mock and real). `.github/workflows/ci.yml` (lint, typecheck,
tests with mock providers, build images). `deploy/Caddyfile`, `docker-compose.prod.yml`. README (architecture
diagram, setup, demo walkthrough, JD → feature mapping table, limitations). Verify: CI workflow runs green via `act` or
by inspection + local equivalent commands; `make eval` with mock produces the report.

## Later (not in MVP)
Playwright browser agent on a fake ERP (approval before submit) · contract compare · meeting audio → minutes
(faster-whisper) · Teams / WhatsApp adapter · Langfuse · VPS deploy · Entra ID SSO.
