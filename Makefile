.PHONY: up down logs migrate seed reset-demo test test-backend test-web test-browser test-transcriber lint typecheck fmt eval dev-api dev-mcp dev-web dev-idp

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
	$(COMPOSE) exec api python -m scripts.seed

# Delete all demo activity (conversations, runs, learning, audit, uploads) and re-seed. Refused on SSO data.
reset-demo:
	$(COMPOSE) exec api python -m scripts.reset_demo --yes

# Golden-set evals against the running stack; writes evals/report.{md,json}. The host runner drives the api that
# `docker compose port api 8000` names, the stack it also resets and reads. EVAL_ARGS="--base-url URL" (or
# EVAL_BASE_URL) names another one, e.g. `make dev-api`; with --reset, or without --provider while this project
# publishes an api, it must be that port, unless --allow-other-stack says the difference is intended.
# The Teams cases run the agent in this host process, so it reads .env like the containers do; its DATABASE_URL
# and MCP_BASE_URL must be this project's published ports.
# Extra flags: make eval EVAL_ARGS="--reset --only s1-concrete-spec-and-open-rfis"
EVAL_ENV = $(if $(wildcard .env),--env-file ../.env)

eval:
	$(BACKEND) APP_ENV=$${APP_ENV:-dev} uv run $(EVAL_ENV) python -m scripts.run_evals $(EVAL_ARGS)

# The whole set on the real model, recorded in evals/baseline.json (commit it). Spends API money, about $3.5 by
# estimate: the running stack needs LLM_PROVIDER=anthropic, EMBEDDINGS_PROVIDER=bge and DAILY_TOKEN_BUDGET=0.
# Deletes the stack's demo activity first. Never point it at a public demo.
.PHONY: eval-baseline check-baseline
eval-baseline:
	$(BACKEND) APP_ENV=$${APP_ENV:-dev} uv run $(EVAL_ENV) python -m scripts.run_evals --reset --write-baseline $(EVAL_ARGS)

# Offline: does evals/baseline.json still describe the code? (the CI step)
check-baseline:
	$(BACKEND) uv run python -m scripts.check_baseline

# Replay the critical cases with one draft skill and record the result (SPEC §12). A new api container, so it
# has the stack's model and database; on the real model it spends API money. ADMIN is the reviewing admin.
ADMIN ?= minh.le
.PHONY: eval-skill
eval-skill:
	@test -n "$(SKILL)" || { echo "usage: make eval-skill SKILL=<skill id> [ADMIN=<username>]"; exit 2; }
	$(COMPOSE) run --rm --no-deps -v "$(CURDIR)/evals:/evals:ro" api \
		python -m scripts.eval_skill "$(SKILL)" --as "$(ADMIN)" $(EVAL_SKILL_ARGS)

# Check the runs stored in the running stack (no model call); the report goes to DATA_DIR/evals.
.PHONY: trace-eval
trace-eval:
	$(COMPOSE) exec api python -m scripts.trace_eval report $(TRACE_ARGS)

# What the RETENTION_* periods would delete (a dry run; `deploy/nightly.sh` deletes on a server). A new api
# container, as the nightly job uses: `exec` would read the periods the running one started with.
.PHONY: retention review
retention:
	$(COMPOSE) run --rm --no-deps api python -m scripts.retention

# The quarterly access review and audit check → reviews/<quarter>.md (not in git: it holds names). It never
# replaces a report that is there, and leaves none behind when the script gives none. On a server set
# COMPOSE to the deployment's -f files: make review QUARTER=2027-Q1 COMPOSE="docker compose -f … -f …"
review:
	@test -n "$(QUARTER)" || { echo "usage: make review QUARTER=YYYY-Qn"; exit 2; }
	@test ! -e "reviews/$(QUARTER).md" || \
		{ echo "reviews/$(QUARTER).md exists and may be signed: move it away to make a new one"; exit 2; }
	mkdir -p reviews
	umask 077 && out=$$(mktemp reviews/.review.XXXXXX) && { rc=0; \
		$(COMPOSE) exec -T api python -m scripts.quarterly_review --quarter "$(QUARTER)" $(REVIEW_ARGS) \
			>"$$out" || rc=$$?; \
		if [ "$$rc" -le 1 ] && [ -s "$$out" ]; then mv "$$out" "reviews/$(QUARTER).md"; \
		else rm -f "$$out"; echo "no report was written"; [ "$$rc" -ne 0 ] || rc=2; fi; exit "$$rc"; }

# Regenerate the synthetic seed documents in data/seed (scripts and app are mounted, so no image rebuild needed).
.PHONY: gen-docs
gen-docs:
	mkdir -p data/seed
	$(COMPOSE) run --rm --no-deps -T --user "$$(id -u):$$(id -g)" \
		-v "$(CURDIR)/data/seed:/out" -v "$(CURDIR)/backend/scripts:/app/scripts:ro" \
		-v "$(CURDIR)/backend/app:/app/app:ro" \
		api python -m scripts.generate_docs --out /out

## Local quality gates (backend via uv on the host, offline providers)
test: test-backend test-web

test-backend:
	$(BACKEND) LLM_PROVIDER=mock EMBEDDINGS_PROVIDER=hash uv run pytest

test-web:
	$(WEB) pnpm test

# The browser agent's guard, proxy and driver against hostile pages, in its image, with no network at all.
test-browser:
	docker build --target test -t construction-agent-demo-browser-test ./browser
	docker run --rm --network none -e REQUIRE_CHROMIUM=1 -v "$(CURDIR)/erp:/erp:ro" construction-agent-demo-browser-test

# The transcriber's decoder against damaged and hostile files, in its image, with no network at all.
test-transcriber:
	docker build --target test -t construction-agent-demo-transcriber-test ./transcriber
	docker run --rm --network none -e SEED_DIR=/seed -v "$(CURDIR)/data/seed:/seed:ro" construction-agent-demo-transcriber-test

lint:
	$(BACKEND) uv run ruff check . ../embedder ../transcriber ../browser ../erp
	$(BACKEND) uv run ruff format --check . ../embedder ../transcriber ../browser ../erp
	$(WEB) pnpm lint

typecheck:
	$(BACKEND) uv run pyright
	cd browser && uv run pyright
	cd transcriber && uv run pyright
	$(WEB) pnpm typecheck

fmt:
	$(BACKEND) uv run ruff check --fix . ../embedder ../transcriber ../browser ../erp
	$(BACKEND) uv run ruff format . ../embedder ../transcriber ../browser ../erp

## Local dev servers (postgres/embedder from `make up` or `docker compose up -d postgres embedder`)
dev-api:
	$(BACKEND) APP_ENV=$${APP_ENV:-dev} uv run --env-file ../.env uvicorn app.main:app --reload --port 8000

dev-mcp:
	$(BACKEND) APP_ENV=$${APP_ENV:-dev} uv run --env-file ../.env uvicorn app.mcp_main:app --reload --port 8100

dev-web:
	$(WEB) pnpm dev

# The mock identity provider for a local trial of company sign-on (loopback only, no password; .env.example).
dev-idp:
	$(BACKEND) uv run python -m devtools.mock_idp
