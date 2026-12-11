.PHONY: up down logs migrate seed test test-backend test-web lint typecheck fmt eval dev-api dev-mcp dev-web

COMPOSE := docker compose
BACKEND := cd backend &&
WEB := cd web &&

## Docker stack
up:
	$(COMPOSE) up -d --build

down:
	$(COMPOSE) down

logs:
	$(COMPOSE) logs -f --tail=200

migrate:
	$(COMPOSE) exec api alembic upgrade head

seed:
	$(COMPOSE) exec api python scripts/seed.py

eval:
	$(COMPOSE) exec api python scripts/run_evals.py

## Local quality gates (backend via uv on the host, offline providers)
test: test-backend test-web

test-backend:
	$(BACKEND) LLM_PROVIDER=mock EMBEDDINGS_PROVIDER=hash uv run pytest

test-web:
	$(WEB) pnpm test

lint:
	$(BACKEND) uv run ruff check . ../embedder
	$(BACKEND) uv run ruff format --check . ../embedder
	$(WEB) pnpm lint

typecheck:
	$(BACKEND) uv run pyright
	$(WEB) pnpm typecheck

fmt:
	$(BACKEND) uv run ruff check --fix . ../embedder
	$(BACKEND) uv run ruff format . ../embedder

## Local dev servers (postgres/embedder from `make up` or `docker compose up -d postgres embedder`)
dev-api:
	$(BACKEND) uv run --env-file ../.env uvicorn app.main:app --reload --port 8000

dev-mcp:
	$(BACKEND) uv run --env-file ../.env uvicorn app.mcp_main:app --reload --port 8100

dev-web:
	$(WEB) pnpm dev
