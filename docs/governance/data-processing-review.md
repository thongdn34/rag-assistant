# Data-processing review

Status: DRAFT, not reviewed or approved.
Approved by:
Date:

Written from the code, by no lawyer. It states what is stored and sent; it draws no legal conclusion. The data in this
repository is fictional. A deployment with real people's data needs this reviewed first.

## Data stored

Who reads it: **user** = the person it belongs to, in the portal or Teams; **admin** = the `admin` role in **Quản trị**;
**operator** = anyone with access to the server (database, volumes, the replica, secret files and keys, backups). An operator reads
everything.

| Data | Tables and files | Read by | Removed |
|---|---|---|---|
| Questions and answers, unredacted (answers to HR can hold salaries) | `conversations`, `messages`, `run_events` | user; admin (run screen) | `RETENTION_CHAT_DAYS` |
| Agent steps and their arguments | `run_steps` | admin | `RETENTION_CHAT_DAYS` |
| Agent working state, unredacted tool results included | schema `langgraph` | operator | `RETENTION_CHECKPOINT_DAYS`, `RETENTION_CHAT_DAYS` |
| Run totals: who, when, tokens, cost, status | `runs` | admin | kept |
| Ratings and comments | `feedback` | operator; admin sees counts, and the experiences drafted from comments | `RETENTION_CHAT_DAYS` |
| Audit trail: who did what, redacted arguments (names looked up, RFI texts, approval comments) | `audit_log` | admin | `RETENTION_AUDIT_DAYS` |
| Tokens per day, no person | `llm_usage` | operator | kept |
| Ids of approvals whose write has run, no person | `used_approvals` | none (the MCP server) | kept |
| Accounts, roles, projects, directory ids, last sign-in | `users` | the user (own profile); operator (`manage_users list`, access review) | kept |
| Web sessions of company sign-on (hash of the cookie, user, times) | `auth_sessions` | operator | when expired |
| Staff, departments, contacts | `employees`, `departments` | `hr.directory` (phone numbers for HR and admin) | kept |
| Salaries and allowances | `salaries` | HR and admin | kept |
| Leave | `leave_balances`, `leave_requests` | the employee, admin | kept |
| Projects, progress, RFIs, acceptance records | `projects`, `progress_items`, `rfis`, `acceptance_records` | project members, admin | kept |
| Uploaded documents, their text, page images and search vectors | `documents`, `document_pages`, `chunks`, `DATA_DIR/uploads`, `DATA_DIR/pages` | by ACL group and project | by hand |
| Meeting transcripts and minutes (the recording is not kept) | `meetings` | project members, admin | `RETENTION_MEETING_DAYS` |
| Browser agent runs on the ERP: form values, steps, screenshots | `erp_runs`, `DATA_DIR/erp` | admin | screenshots `RETENTION_ERP_SCREENSHOT_DAYS`, records `RETENTION_AUDIT_DAYS` |
| Learned skills and experiences (can carry text from a chat), and replay results | `skills`, `experiences`, `skill_evals` | admin; approved ones reach other users' prompts | kept |
| Trace reports: ids, counts, tool and role names, no text | `DATA_DIR/evals` | operator | 90 days |
| Container logs (event names, ids, errors, and the username on each run and tool call; Caddy's log holds client addresses) | Docker json-file | operator | by size, not age |
| Encrypted backups of the database and `DATA_DIR` | `./backups` and the remote | holder of the age key | local 14 days; remote by the provider's rule |

## What leaves the server, and to whom

| Recipient | When | What | Control |
|---|---|---|---|
| Anthropic (model provider) | every chat run, extraction, contract comparison, minutes, reflection | the question, the conversation, the text of retrieved documents and tool results (salaries included when an HR user asks), transcripts, contract clauses | `LLM_PROVIDER`; nothing is redacted before it is sent |
| Microsoft (Entra ID) | company sign-on | the sign-in itself; groups and account data come from them | `AUTH_MODE=oidc` |
| Microsoft (Teams) | the Teams adapter is on | answers, citations, approval cards | `TEAMS_ENABLED`, off by default |
| Langfuse | both keys are set | run shape, timings, token counts; with `LANGFUSE_CAPTURE_CONTENT=true` also prompts, HR data and answers | off by default |
| Backup provider | nightly | age-encrypted database dump and files | the key is kept off the server |
| Alert webhook | budget alerts, a failed nightly job | fixed messages with counts, no user text | `ALERT_WEBHOOK_URL` |
| GitHub | quarterly | the reminder issue: a fixed checklist and the CI result | `.github/workflows/quarterly-security.yml` |

The embedder, the speech-to-text service, the OCR, the browser agent and the fictional ERP run on the server.

## Open questions for legal or data-protection review

- Which Vietnamese rules on personal data apply, and what they require for this processing (not checked here).
- Legal basis and notice to employees, including for meeting recordings and for the audit trail.
- Cross-border transfer to the model provider, Microsoft, Langfuse and the backup host; processor agreements.
- The model provider's own retention of prompts, and whether the contract covers this data.
- Whether run totals that still name a user after their chats are deleted are acceptable.
- How requests to see or erase one person's data are answered: there is no tool for it.
