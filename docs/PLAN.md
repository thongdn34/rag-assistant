# Plan

Status legend: `todo` · `in progress` · `done`. Each task references `docs/SPEC.md`. Update the status when accepted.

| # | Task | Tier | After | Status |
|---|---|---|---|---|
| 1 | Scaffold monorepo | medium | — | done |
| 2 | Data model, auth, policy, audit | careful | 1 | done |
| 3 | Synthetic document generator | medium | 1 | done |
| 4 | Ingestion, embeddings, hybrid search | careful | 2, 3 | done |
| 5 | MCP tool servers + extraction | careful | 4 | done |
| 6 | LangGraph orchestrator + chat API | heavy | 5 | done |
| 7 | Learning loop + admin API | careful | 6 | done |
| 8 | Portal: login, chat, documents | medium | 6 | done |
| 9 | Portal: extract mini-app, admin | medium | 7, 8 | done |
| 10 | Evals, CI, deploy files, README | medium | 9 | done |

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

## Next phases

The MVP is done and public (CI green at `64e71e7`). Phases run from short to long term; each ends with a security
gate, and a phase is done only when its gate passes. Dates are targets.

### Security check, 2026-12-13 (baseline)

| Area | Result |
|---|---|
| Dependencies | `pip-audit` (backend, embedder) and `pnpm audit --prod` (web): no known vulnerabilities |
| Secrets in git | No real key in history or the working tree; only the fake `sk-ant-test-` value. GitHub secret scanning and push protection are on |
| Containers | All three images run as a non-root user |
| Edge | Caddy sends HSTS, nosniff, frame-deny, referrer and permissions policies; **no Content-Security-Policy** |
| Auth | Demo login takes only a username, so anyone who reaches the site can log in as admin. Fine locally, **must not be exposed publicly as is** |
| Config | `JWT_SECRET` defaults to `change-me-in-env`; only `docker-compose.prod.yml` forces a real value, the app does not refuse the default |
| Abuse | No request rate limits (login, chat, upload); department token budgets cap model spend but not request floods |
| Info leak | Uploading a file identical to one you cannot read returns 409, which reveals that it exists (known issue) |
| Repo | Dependabot alerts and updates off; `main` unprotected; actions pinned by tag, not commit SHA |

### Phase A: harden the public repo and app (2026-12-14 → 12-20)

| # | Task | Tier | After | Status |
|---|---|---|---|---|
| 11 | Repo: enable Dependabot alerts and version updates (uv, pnpm, actions, Docker), protect `main` (CI required), pin actions to SHAs | light | — | done |
| 12 | CI: add `pip-audit`, `pnpm audit`, a secret scan (gitleaks) and an image scan (Trivy) as jobs | medium | 11 | done |
| 13 | Settings: refuse to start with the default or a short `JWT_SECRET` unless `ENV=dev` | light | — | done |
| 14 | Rate limits per IP and per user on demo login, chat runs and uploads; 429 with a Vietnamese message | careful | — | done |
| 15 | Content-Security-Policy for the web app (Caddy and `next.config`), verified in the browser with no violations | medium | — | done |
| 16 | Upload of a duplicate you cannot read returns the same response as a new upload (no 409 leak); retry for documents stuck in `processing` | careful | — | done |
| 17 | Full security review of the diff since `53e72de` (`/security-review`), plus a manual pass over `policy/`, approval tokens, SSE auth and Markdown rendering; fix or file every finding | careful | 13–16 | done |

Security review, 2026-12-13 (task 17): no high or medium finding. Fixed seven-item low list except one, accepted:
approved experiences are shared across departments on purpose (the shared experience store); admin approval is the
control.

**Gate A:** task 17 has no open high or medium finding; the new CI jobs are green; the eval set still passes 17/17
on mock and on Claude, including the injection cases.

Gate A passed, 2026-12-13: no high or medium finding, CI green on the merged pull request, eval set 17/17 on mock and
on Claude (`evals/report.md`). `main` requires the CI checks; Dependabot alerts and updates are on.

### Phase B: polish the demo (2026-12-21 → 12-24)

| # | Task | Tier | After | Status |
|---|---|---|---|---|
| 18 | Demo video in the README (uploaded under 10 MB, see `video/README.md`) | light | — | done |
| 19 | Decide how to present the learning loop on Claude (3 vs 3 steps): reword the admin heading or show another metric such as tokens or latency with and without a skill | medium | — | done |
| 20 | Retake `docs/screenshots/` on Claude; rehearse walkthrough steps 4–6 and a 👎 experience draft in the browser; see the extraction warnings callout | medium | 19 | done |
| 21 | Run the tests inside the api image and the web production build again | light | — | done |

**Gate B:** screenshots and README contain no real names, keys or employer details; the walkthrough runs end to end
on Claude.

Rehearsal, 2026-12-13 (task 20): walkthrough steps 1–6 and a 👎 experience draft ran on Claude; the new screenshots
show only the fictional seed data. With a skill, the RFI run took the same 3 steps as without (cost +9%). Task 21:
305 passed, 0 skipped inside the api image.

### Phase C: hosted demo (2027-01, 2–3 weeks)

| # | Task | Tier | After | Status |
|---|---|---|---|---|
| 22 | Guest mode for a public demo: users can only take the engineer and HR roles on seeded data, uploads are size- and count-limited, data resets nightly; the admin role stays behind a password or VPN | careful | 14 | done |
| 23 | Deploy to a VPS with `docker-compose.prod.yml` and Caddy (real HTTPS), firewall to 80/443 and SSH keys only | medium | 22 | ready, needs a server and domain |
| 24 | Spend cap on the Anthropic key, a daily global token budget, alerts at 50/80/100% | medium | 23 | budget and alerts done; console cap is yours |
| 25 | Nightly encrypted Postgres backup off the server with a tested restore; uptime check; Langfuse tracing | medium | 23 | scripts, uptime check and tracing done; needs the server |

**Gate C:** external scan of the live site (TLS grade, headers, open ports, OWASP ZAP baseline) with no high finding;
a manual try to reach admin, salaries or another project's documents as a guest fails and shows up in the audit log;
restore from backup works.

Gate C is **open**: it needs the live site. Built and checked locally (2026-12-13): guest mode, access-denial audit,
daily token budget with alerts, encrypted backup and restore check, uptime workflow, redacted Langfuse tracing.
Left for the owner:

1. A VPS (4 vCPU / 8 GB) and a domain, then `deploy/README.md` sections 1–4.
2. A separate Anthropic workspace and key with a monthly spend limit (console).
3. An off-server rclone remote and an age key for `deploy/backup.sh`; the `DEMO_URL` repository variable.
4. The gate check in `deploy/README.md` section 9 (TLS, ports, ZAP baseline, guest attempts, restore).

### Phase D: more agent features (2027-02 → 03)

| # | Task | Tier | After | Status |
|---|---|---|---|---|
| 26 | Browser agent on a fake ERP (Playwright): drafts timesheet or requisition entries, submits only after approval of the exact values, records each run | heavy | — | done |
| 27 | Contract compare: clause-level diff of a subcontract against the template, flagged deviations with citations | careful | — | done |
| 28 | Meeting audio → minutes (faster-whisper), action items linked to people and RFIs | careful | — | done |
| 29 | Teams adapter (bot + message extension) using the same API and approvals | heavy | — | done |
| 30 | Eval cases for every new feature, including injection through web pages, contracts and transcripts | medium | 26–29 | done; golden set passed on Claude 2026-12-14 (Teams on a fake connector, seeded minutes mock-made; below) |

Task 29 (2026-12-13): tested with locally signed tokens and a fake connector only; the owner still has to do the
Microsoft side and the acceptance check in `deploy/teams/README.md`.

**Gate D:** threat model updated for the new inputs (web pages, audio, chat platforms); the browser agent can only
reach an allowlisted host and cannot submit without an approval token; new tools are covered by the policy module
and audited.

Gate D, 2026-12-13: its conditions hold in local checks on `phase-d-features`; the items below stay open.

| Check | Result |
|---|---|
| Threat model | `docs/THREAT_MODEL.md`: ERP pages, meeting audio, contracts, Teams; each with what is not covered |
| Allowlisted host only | Browser tests in the image with no network: 68 passed. On the running stack the `browser` container reaches `erp` and `mcp` (which requires a service token), not Postgres, the api or the internet |
| No submit without approval | MCP, browser-grant and agent tests; eval cases for approve, reject and injected pages |
| Policy and audit | Every new tool is in the policy table test and runs through the audited MCP runner |
| Review of tasks 27–28 and 26 | Fixed, with regression tests: 1 high and 3 medium in contract comparison (text left out of the comparison), 5 low (queued and unconfirmed ERP submits, explicit template, concurrent meeting uploads, other-meetings list, a meeting eval case that could pass without a meeting). 1 finding refuted (meeting tokens outside department budgets is as specified) |
| Gates | lint, typecheck, backend 494 passed and 7 skipped (OCR and font tests that need the api image), web 48 passed, api/mcp and browser images built, eval 29/29 on the mock model |
| Second review, 2026-12-14 | 12 confirmed findings fixed with regression tests (medium: a damaged MP3 or M4A cut short without notice, minutes tokens not counted, clause pairing stalling the tool server, a CI test failing on the meeting seed files), and the `PHỤ LỤC`/`ĐẠI DIỆN` gap. Backend 526 passed in the backend image (OCR and font tests included), web 48, browser 68, transcriber 17 |
| Rebase onto `main` (Phase C and its review fixes), 2026-12-14 | The new inputs use Phase C's cleaning, upload limits, budget counting, reset and deploy rules; an ERP submit left unconfirmed is reported when the budget stops the run; the nightly reset also clears the ERP stand-in and temporary uploads; an Ogg file with padding behind it is read; every uncompared contract passage is shown or named and citable, within a fixed size |
| Gates after the rebase | ruff, format and pyright (backend, browser, transcriber); backend 628 passed and 10 skipped on the host, 637 passed and 1 skipped (no Docker Compose) in the backend image; web lint, typecheck, 48 tests and build; browser 68 and transcriber 23 in their images with no network; pip-audit and pnpm audit clean; gitleaks over `origin/main..HEAD` clean; six images built (arm64) with no fixable high or critical Trivy finding; mock eval 29/29 with `--reset`, on a second Compose project with empty volumes and hash embeddings |

Still open:

- No Microsoft tenant: the Teams adapter has never run against one (`deploy/teams/README.md`).
- On the real model, the eval cases have run (2026-12-14, the baseline below, injection cases for contracts,
  transcripts and ERP pages included; the minutes those cases read are made by the mock at seed). Real speech
  recognition and longer use have not.
- The gaps listed in the threat model, among them: annexes and signature blocks that differ from the template are
  listed as not compared, not judged; minutes text is not checked against the transcript; and the transcriber
  container has network access.

2026-12-16: CI passed on this branch (PR #7, run 49147458688: backend, web, security, six images built and scanned; no
`evals` job yet) and it is merged. Task 30 is done (table above).

### Phase E: production grade (2027-04 onwards)

| # | Task | Tier | After | Status |
|---|---|---|---|---|
| 31 | Entra ID / OIDC SSO, roles and ACL groups mapped from directory groups; remove demo login from production builds | heavy | — | in progress: built; checked against a mock identity provider and **tested against Keycloak, not Entra**; not tried with Entra (below) |
| 32 | Continuous evals on sampled production traces, regression gates on model, prompt and skill changes | careful | 30 | in progress: built; real-model baseline recorded 2026-12-14 (37/37); no production traffic (below) |
| 33 | Operations: HA Postgres, secrets in a manager instead of `.env`, log retention and PII policy, key rotation | heavy | 31 | in progress: **buildable part done, tried on a developer machine only** (replica on the same host, not HA; optional SOPS store; rotation tooled; no real server or second host; policy not approved; below) |
| 34 | Governance: data-processing review, access reviews each quarter, AI usage policy (see `docs/ROADMAP.md`) | medium | 31 | in progress: **drafts and report ready, not approved**; no review of a live system (below) |

**Gate E:** an external penetration test of auth, policy and approval flows with every high finding fixed; a
recurring security check each quarter (dependency and image scans, access review, audit-log sampling, injection evals).
**Status: open.** No penetration test has been done or arranged.

2026-12-16: the sections below record what had run when they were written. Since then CI passed on GitHub on PR #9
(`phase-e`, run 49172207595: backend 1026 passed on the runner, web 69, golden set 37/37 on the mock, gitleaks,
dependency audits, six images built and scanned, browser 72, transcriber 24), on PR #10 (`phase-e-gaps`, run
49189100262: backend 1106, web 70, the `sops` step, also the caddy and postgres images) and in the first scheduled run
on `main` (49370191635). Both PRs are merged and the `evals` job is a required check of `main`. CI does not start the
SSO, secrets or HA files or the embedder and transcriber services, and runs no backend tests inside the backend image.
Every `uptime` run so far was skipped (no `DEMO_URL`); the quarterly reminder has not run. For the real model, see the
baseline below.

### Tasks 30 and 32, 2026-12-14 (branch `phase-e`)

Task 30: 37 cases, with Teams cases through the real adapter (locally signed token, fake connector) and
acceptance-record extractions, tagged `critical` / `injection`, run by a CI job on the built stack. Nothing has run
against a Microsoft tenant, and the Teams, extraction, contract, meeting and ERP cases have never run on a real model.
The extraction cases are trivially true on the mock. The Teams message extension and the recording upload have tests
but no eval case.

Task 32, what exists and what it does not do (SPEC §12):

| Part | State |
|---|---|
| Mock golden set in CI | Catches policy, approval, ERP-guard and plumbing breaks. Sees no prompt or model regression. The job has never run on GitHub (not pushed); it has to be added to the required checks of `main` |
| Stored-run checks and trace report | Run by `nightly.sh`. There is no production traffic, so they have only seen seeded and eval runs. Nobody is named to read the weekly samples; `evals/regression.yaml` is empty |
| Prompt, tool and model gate | `evals/baseline.json` is **verified** by the run of 2026-12-14 (below) |
| Skill approval | **The static lint is the only check enforced by default.** A replay of the critical cases (`make eval-skill`) is started by hand; its real-model failure blocks, and a pass is required only with `SKILL_EVAL_REQUIRED=true` (off everywhere). No replay has run on a real model; a mock replay is a plumbing test |
| Not gated at all | Embedder changes, graph logic, approved experiences, reflection and minutes prompts, `LLM_LIGHT_MODEL` outside extraction |

Cut from the design: A/B replay against the run a skill came from, similarity-based case choice, a skill badge and API
fields for results, re-checking all approved skills after a model change.

| Check | Result |
|---|---|
| Static | ruff check and format (backend, embedder, transcriber, browser, erp); pyright 0 errors (backend, browser, transcriber) |
| Tests | backend 737 passed, 10 skipped on the host (OCR, font and Linux-only tests); web lint, typecheck, 48 tests and build |
| Stack | A separate Compose project with empty volumes, mock model and hash embeddings: eval 37/37; skill replay passed (15 cases for a skill of every department, 8 for one department), nothing submitted by the replay; `nightly.sh` once before the skill gate was added (trace report clean, then the backup stopped for want of an age recipient and the data was kept) |
| Not run | CI on GitHub; backend tests inside the backend image; anything on a real model |

### Real-model baseline, 2026-12-14

`make eval-baseline` on a separate Compose project with empty volumes, Claude Sonnet 5.5 and Haiku 5.5, bge
embeddings: **37/37 passed**, 956,631 input and 30,418 output tokens, $2.22 by the app's price table. This is the
first run of the Teams, extraction, contract, meeting and ERP cases on a real model (`evals/report.md`). No skill
replay has run on a real model. The same work showed that `make eval` failed with an `.env` that has no `APP_ENV`
line; the Makefile now defaults it to `dev`, as `make dev-api` does.

### Task 31, 2026-12-14 (branch `phase-e`)

Built: `AUTH_MODE=oidc` (SPEC §7), roles, projects and ACL groups from directory groups, server-side sessions, CSRF
check, revocation in the agent, the MCP servers and Teams, `manage_users`, a mock identity provider, the web mode, and
`docker-compose.sso.yml`, whose backend image has no demo sign-in. "Removed from production builds" is read as removed
from **SSO builds**: the public demo of Phase C is a production deployment and keeps it.

Not done, and it needs a person: any run against a real Entra tenant (app registration, groups claim, assignment,
employee-code claim, Conditional Access, Teams), a server, a leaver process, the penetration test of Gate E. The owner
steps are in `deploy/README.md` section 10.

| Check | Result |
|---|---|
| Static and tests | ruff check and format, pyright 0 errors; backend 871 passed, 10 skipped on the host (with the SSO tests against the mock; each listed protection was also removed once to see a test fail: CSRF, `state`, the agent's and MCP's account checks, the reset guard, session rotation); web lint, typecheck, 62 tests, demo and SSO builds |
| Stack, SSO | Own Compose project: the SSO images as rendered for production (`APP_ENV=prod`: no `demo_auth` file, demo routes 404, startup refusals, no call leaves the machine), then with the mock identity provider and `APP_ENV=dev` behind Caddy (`localhost`, internal CA) in headless Chromium: sign-in per role and refusals, chat with approval over SSE, page image, forged cross-origin form, logout, disable and revoke, reset and demo-mode refusals |
| Stack, demo | The public-demo configuration behind Caddy in the same browser: demo and admin sign-in, approval, page image, logout; `/auth/oidc/*` 404 |
| Seen | zod's `eval` probe is reported as a CSP violation (and caught) in both builds; not changed |
| Not run | CI on GitHub; Trivy; any real tenant; a public host; Firefox or Safari; a phone |

### Tasks 33 and 34 and the Gate E reminder, 2026-12-14 (branch `phase-e`)

| Asked for | State |
|---|---|
| HA Postgres | **Not built.** `docs/operations/postgres-ha.md` is a draft of what it needs. Done instead: both connection pools replace dead connections |
| Secrets in a manager | **No manager.** Optional Compose file secrets (`docker-compose.secrets.yml`, `deploy/secrets.sh`): plaintext files on the host |
| Key rotation | JWT signing key: tooled, with a previous key accepted for one token lifetime, and an emergency form. Every other secret: by hand (`deploy/README.md` 7.3) |
| Log retention | Container logs capped by **size** (50 MB a service), not by age |
| Data retention | `scripts/retention.py`, run by `nightly.sh` after a backup. **Every period is off** until someone approves and sets it. Backups and data held by providers are not reached |
| PII and AI usage policy, data-processing review | Drafts in `docs/governance/`. **Nobody has reviewed or approved them**; no legal review |
| Quarterly access review | `make review QUARTER=…` writes it from the database with a blank sign-off. It has only seen test data |
| Recurring security check (Gate E) | A workflow that opens a reminder issue with an unchecked list. It runs no scan, review or evaluation itself and has never run on GitHub |
| External penetration test (Gate E) | **Not done, not prepared** |

To do, by a person: decide between a secrets manager and the file secrets; provide a highly available Postgres with
agreed RPO and RTO and test a failover; have the three drafts reviewed and approved and the retention periods set;
give the backup remote a lifecycle rule; run and sign the first access review on a live system; rotate the real keys;
trigger the quarterly reminder workflow once (on `main` since PR #9, no run as of 2026-12-16) and keep a calendar
reminder; arrange the penetration test.

| Check | Result |
|---|---|
| Static and tests | ruff check and format (backend, embedder, transcriber, browser, erp), pyright 0 errors (backend, browser, transcriber), `check_baseline` (no real-model baseline); backend 960 passed, 10 skipped on the host (OCR, font and Linux-only tests); browser tests 72 passed on the host and in their image; web lint, typecheck, 62 tests, demo and SSO builds |
| Stack | A separate Compose project, the production and secrets files, mock model and hash embeddings, `api`, `mcp`, `erp`, `browser`, `postgres` (no web, Caddy or embedder): no secret value in any container's environment; eval 37/37 (run from the host, with the Teams and injection cases); `backup.sh` with age 1.2 and rclone to a local directory; `restore.sh --check` and `--yes`; `nightly.sh` with retention on rows aged by hand, with the reset on, off, and with a failed copy; routine and emergency key rotation, and the manual one for `.env`; `make review`; requests after a database restart |
| Not run | A server, TLS or cron; a real backup remote; the SSO files together with the secrets file as a running stack (rendered in tests only); CI and both workflows on GitHub; the backend tests inside the backend image; any real model; any Entra or Teams tenant |

### Review fixes, 2026-12-14 (branch `phase-e`)

A review of the branch found problems; each was reproduced before its fix. Two of them change what was recorded above:
the CI `evals` job as first written never gave its settings to the containers and would have failed (24 of 37 cases),
and the CI secret scan would have failed on a made-up value in a test.

| Found | Now |
|---|---|
| Retention stopped for good above 32767 ids in one statement, and collected every purged run again each night | Id lists are one array; a run with nothing left is not collected. The same for the access checks |
| A critical eval failure could be cleared by running the baseline again or deleting the case; a write approved twice passed | Both fail the gate. A fix outside the fingerprint is cleared by editing the file, in review |
| Other tabs kept the earlier user after a logout or account switch (company sign-on) | Tabs tell each other and ask `GET /me` again |
| `disable` then `enable` gave Teams access back; a restore undid disable and revoke | `disable` needs a new web sign-in; the restore ends every sign-in. **Accounts disabled after the backup still have to be disabled again by hand** |
| Sign-on could start on a used demo database; refused callbacks left no audit row; over the rate limit the callback answered JSON | Refused at start-up (until a company user has signed in); audited, capped; a redirect to the login page |
| `make review` could wipe a signed report; the seed succeeded with unindexed documents | Refused; the seed exits 1 |

| Check | Result |
|---|---|
| Static and tests | ruff check and format, pyright 0 errors (backend, browser, transcriber), `check_baseline` (no real-model baseline); backend 986 passed, 10 skipped on the host; browser tests 72 passed on the host; web lint, typecheck, 69 tests, demo and SSO builds; gitleaks 8.30.1 over the branch's history clean |
| CI `evals` commands | Run locally on empty volumes with the host ports moved: eval 37/37 on the mock |
| Tabs | Chromium against the web build and the api with the mock identity provider: logout, sign-in and account switch in one tab reached the other |
| Restore | `restore.sh --yes` on a local stack with a backup from before the sign-on migration (a stand-in for age) |
| Not run | CI on GitHub; the backend tests inside the backend image; image builds and Trivy for these changes; Firefox or Safari; a real tenant; any real model |

### After the rebase onto `main`, 2026-12-14 (branch `phase-e`)

| Found | Now |
|---|---|
| `scripts.run_evals` reset and read one Compose stack but took its URL from `.env`, where `uv` reads the first of a repeated name and Compose the last: cases could go to another stack, on the real model | The URL is `docker compose port api 8000`; another one is refused when the Compose stack would be reset or read, and Teams cases must name its Postgres and MCP (`--allow-other-stack` to override) |
| `scripts.reset_demo` reported success when the re-seed left a document unindexed | Exits 1, so `make eval --reset` runs no case and the nightly job alerts |
| The excuse for the made-up value in a test named a commit id, which a rebase merge changes | The value was rewritten out of the branch's history; `.gitleaksignore` is as on `main` |

| Check | Result |
|---|---|
| Static and tests | ruff check and format, pyright 0 errors (backend, browser, transcriber), `check_baseline` (no real-model baseline); backend 1008 passed, 10 skipped on the host; web lint, typecheck, 69 tests, demo and SSO builds; gitleaks 8.30.1 over the branch's history clean |
| Stack | A separate Compose project on other ports, mock model and hash embeddings: eval 37/37 with `--reset` and the Teams cases; a URL on another port refused before any request |
| Not run | CI on GitHub; browser and transcriber tests (no change to them); any real model |

### Smoke test of a server and the keyless quick start, 2026-12-14 (branch `phase-e`)

| Found | Now |
|---|---|
| The smoke test in `deploy/README.md` section 4 ended in a traceback at the Teams cases (no settings for the runner process, no published Postgres or MCP) and wrote no report | The command has `--skip-teams` (five cases listed as skipped, three `critical`); unreadable settings stop the run before any case; a Teams step that fails later leaves a report that says `INCOMPLETE`, exit 2 |
| A login per case was over `RATE_LIMIT_LOGIN` (30 a minute), so a default `.env` failed cases with 429 | One login per account and run |
| The retention preview used `exec`, so it did not show periods just set in `.env`, which the nightly job applies | The preview and `make retention` use a new container; the runbook says to run `dcp up -d` after an edit |

| Check | Result |
|---|---|
| Static and tests | `make lint typecheck`; backend 1016 passed, 10 skipped on the host |
| Stack | A separate Compose project on other ports, mock model and hash embeddings, `RATE_LIMIT_LOGIN=30`: `make eval --skip-needs-bge` 37/37; with no published Postgres or MCP the run stops before any case, and with `--skip-teams` passes 32/32 |
| Not run | A server or the production overlay; CI on GitHub; web, browser and transcriber tests (no change to them); any real model |

The chat limit (`RATE_LIMIT_CHAT`, 30 a minute per user) is not handled by the runner: one run of the set is under it,
a second run started within a minute of the first on the same api fails cases with 429.

### Task 33 gaps: replica, secrets manager, rotation, 2026-12-14 (branch `phase-e-gaps`)

All optional and off by default; the quick start and the public demo are unchanged. Replaces the first three rows of
the task 33 table above.

| Asked for | State |
|---|---|
| HA Postgres | **Not high availability.** `docker-compose.ha.yml` and `deploy/ha.sh`: an asynchronous streaming replica on the same host, a status check (also in `nightly.sh`), promotion by hand, rebuild (`docs/operations/postgres-ha.md`). A replica on the same host does not survive the loss of the host or its disk |
| Secrets in a manager | SOPS with age (`deploy/secrets.sh`, `deploy/README.md` 7.2), chosen over OpenBao: on one host a server's unseal credential sits on the same machine or a person attends every restart. No access log, per-person access or expiry. The files containers read are still plaintext |
| Rotation | One command for the database, ERP, browser service and demo admin passwords and the JWT key; `set` for values issued elsewhere, with a runbook line each |

Still open, and needing something this repository does not have: a real server (the tmpfs directory for the rendered
files, unsealing after a reboot, `restart: always` across it), a second host or a managed database with agreed RPO and
RTO, rotation of the externally issued keys on real accounts, approval of the policy drafts, and the Gate E penetration
test.

| Check | Result |
|---|---|
| Static and tests | ruff check and format, pyright 0 errors (backend), `check_baseline` (no real-model baseline); backend 1072 passed, 10 skipped on the host, with `sops` 3.13.3 and `age` 1.4.0; the deploy tests also in a Linux container (GNU tools, age 1.2.1): 89 passed, 15 skipped there (no Compose); ShellCheck notes only; gitleaks 8.30.1 over the new commits clean |
| Stack, replica | A separate Compose project (production, secrets and HA files), mock model: writes through the application visible on the replica; lagging and stopped replica refused for promotion; planned switch and killed primary (with `--force`), each about 20 s, no row lost in these runs; old volume refused as a second primary; rebuild; golden set 32/32 without the five Teams cases after two switches |
| Stack, secrets | Plain files moved into the store with the database password kept; every rotation with the old value refused or the new one in use (database, ERP login, admin login, signing key) and an ERP entry after the browser key change; render without the key changed nothing; unattended and attended render; store backed up, restored and opened with the recovery key; recipient changed; no value in any container's environment, `.env`, the store or the logs |
| Not run | CI on GitHub (also the new step that installs `sops`); a server or a second host; the SSO files with the replica; web, browser and transcriber tests (no change to them); any real model |

### Task 31 against Keycloak, 2026-12-14 (branch `phase-e-gaps`)

**Tested against Keycloak, not Entra.** Keycloak 26.8.2 (image pinned by digest) is an OpenID provider this project did
not write. It was run locally with a fictional realm; it says nothing about an Entra tenant, app registration, groups
claim or Conditional Access, and it is not the external penetration test of Gate E. Repeat with
`backend/devtools/keycloak/run.sh`.

Found and fixed: after a key rotation at the provider every sign-in was refused (`unknown signing key`) until five
minutes after the api's last key download, because the limit meant for tokens anybody can send also applied to ID
tokens from the token endpoint. The SSO client now waits 10 s; Teams keeps five minutes.

Differences from what Entra does or what the mock showed, recorded and not changed:

- Keycloak has no tenant and puts no group ids in a token: `tid`, `oid` and `groups` are protocol mappers in the realm
  (group attribute `object_id`, aggregated). `OIDC_ISSUER` is accepted only with `APP_ENV=dev` and on loopback, so a
  `socat` container brings Keycloak to the api's own loopback; production still accepts Entra only.
- The app sends no `id_token_hint` at logout, so Keycloak asks the person to confirm. Until then its session remains
  and the next sign-in on that browser needs no password. The portal's own session ends either way.
- A person disabled at the provider keeps an open portal session until it expires (60 minutes); nothing tells the app.
  `manage_users disable` or `revoke` is the immediate switch.
- An ID token with a second audience is refused.

| Check | Result |
|---|---|
| Stack | Own Compose project from empty: the SSO images (no `demo_auth`), `APP_ENV=dev`, mock model and hash embeddings (read with `printenv` in `api` and `mcp` before the first request), Caddy TLS on `localhost`, Keycloak. `check.py` with scripted HTTP: 63 passed |
| Covered | Code flow with PKCE; role, department, projects, ACL groups and employee link of four people; document list and admin API by role; a chat run with approval; refusals (unknown group only, no groups, two role groups, disabled at the provider, second audience, another application's token, other issuer in the token and in discovery, other tenant, no `oid`, wrong `state`, another browser, replay, error answer); logout; `manage_users revoke` and `disable`; group removed or changed at the provider; key rotation |
| Browser | One pass by hand with headless Chromium on the web build: sign-in as engineer and admin, logout with Keycloak's confirmation, the two-roles message |
| Not covered | Entra (the groups overage answer exists only there and in the mock), Teams with company sign-on, a secret or certificate rotation of the client at the provider, a real domain and certificate, Firefox or Safari |

### Internal security assessment, 2026-12-14 (branch `phase-e-gaps`)

Agents attacked the code on their own local stacks (mock model) and ran the quarterly checklist once. **Internal work,
not the external penetration test: Gate E stays open.** Record: `docs/security/assessment-2026-12.md`.

| Found | Now |
|---|---|
| No high, two medium, eleven low | All thirteen changed, each with a test; what remains is in `docs/THREAT_MODEL.md` |
| Caddy and Postgres images never scanned or updated | Built from pinned images with updates, scanned in CI, watched by Dependabot; three known exceptions ignored in the scan |
| api and mcp connected as a database superuser | `deploy/db-role.sh`, a runbook step and gate check for a server; the local quick start still uses the superuser |

| Check | Result |
|---|---|
| Static and tests | ruff check and format, pyright 0 errors (backend, browser, transcriber), `check_baseline` (no real-model baseline); backend 1095 passed, 10 skipped on the host (OCR, fonts, Linux memory limit), with `sops` 3.13.3 and `age` 1.4.0; web lint, typecheck, 70 tests, build; gitleaks 8.30.1 over the branch history clean |
| Images | backend (default build holds no demo sign-on), web, caddy and postgres built; Trivy 0.77.0 no fixable HIGH or CRITICAL, with the exceptions above |
| Stack | Own Compose project (production, secrets and HA files), mock model and hash embeddings: eval 37/37 as the non-superuser role; the fixes probed on the running stack |
| Quarterly checklist | First local run: no item that needs a person or a server is done, nothing is signed |
| Not run | CI on GitHub; a server; the SSO files with these changes; embedder and transcriber containers; any real model |

Still open: the external penetration test, a server, a second person for the access review, approval of the policy
drafts. (2026-12-16: the injection cases passed on the real model in the 2026-12-14 baseline; the checklist item is not
signed.)
