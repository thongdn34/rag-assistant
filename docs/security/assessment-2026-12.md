# Internal security assessment, December 2026

**This is an internal assessment by AI agents of the project's own code. It is not the external penetration test
Gate E asks for.** No person outside the project tested anything, no tool or report here is an independent opinion,
and Gate E stays open. All data is fictional.

## Scope

- Code attacked: commit `8d9af94` (branch `phase-e-gaps`), exported to separate directories.
- Run on one developer machine, in Compose projects of the agents' own on other ports, with `LLM_PROVIDER=mock` and
  hash embeddings, confirmed inside the containers before the first request. The owner's demo stack was not touched.
- Three agents, one area each:

| Agent | Stacks | Area |
|---|---|---|
| Sign-on | The production files with Caddy as a public demo; the SSO build against the local Keycloak | Tokens, sessions, demo and SSO sign-in, CORS, CSRF, rate limit, MCP authentication, secrets in logs |
| Flows | The production files as a public demo | Approvals, roles, ACL and project scope across the API and the MCP tools, uploads, ERP entries, concurrency |
| Infrastructure | Production, secrets and HA files | TLS, published ports, container privileges, secrets, image and dependency scans, ZAP, the quarterly checklist |

The fixes were then made and checked by a further agent in the same way.

One rule of the run was broken: the infrastructure agent made read-only queries to the project's GitHub repository
with the owner's `gh` login. Nothing was written, and nothing it read is used here.

## What was attacked and held

| Attempt | Result |
|---|---|
| Forged, unsigned, altered, expired or wrong-audience tokens; a token claiming another role | Refused; no 500 |
| Admin functions as engineer or HR; admin sign-in of the public demo without the password, also with other spellings | 403, or refused |
| Any other route without a token; API docs, SSO and Teams routes on the demo stack | 401; docs, SSO and Teams 404 |
| Getting round the login rate limit with forwarding headers and path variants | Not bypassed (IPv6 keys not tried) |
| Foreign, look-alike and `null` origins; CSRF against the SSO session (112 attempts) | No CORS grant; all 403 |
| SSO session fixation, callback replay, an attacker's link or code, open redirect | Refused |
| Another user's run, conversation, approval card or ERP draft | 404, or 409; only the owner acts |
| Parallel approvals, parallel messages, parallel ERP submits, parallel leave requests for the whole balance | One winner, one write |
| An approval token with a changed value, an extra or missing field, another project or another tool | Refused |
| Account disabled or project removed while a card waits | Refused and audited |
| Another project, HR documents, salaries and unreadable ids through chat, tools and REST; uploads into another scope | Refused and audited; no phone number reaches an engineer, no salary reaches anyone outside the policy |
| MCP from inside the network without a token, with a user token or a forged one, a foreign `Host` or `Origin` | Refused (`tools/list` answers without a token: names and schemas) |
| Ports published in production; Caddy's admin API; Next image optimizer as a proxy; middleware bypass header | Only Caddy 80/443; loopback; refused; CSP kept |
| TLS (testssl.sh 3.2 against Caddy's internal certificate authority) | TLS 1.2 and 1.3 with AEAD ciphers only, no listed vulnerability. A public certificate was not tested |
| ZAP baseline of the portal and an API scan with an admin token (run by us) | No failures; warnings below. Many requests were rate limited, so those routes were fuzzed less |
| Secrets in `docker inspect`, environments, command lines, logs, images and their history; JWTs in logs and dumps | None found |

ZAP warnings left as they are: `style-src 'unsafe-inline'`, no `Cross-Origin-Embedder-Policy` or
`Cross-Origin-Resource-Policy` header, cache directives on static content, and informational notes.

## Findings and fixes

No high finding. Two medium, eleven low. All thirteen are changed; what each fix does not do is in
`docs/THREAT_MODEL.md`.

| # | Severity | Finding | Fix | Test |
|---|---|---|---|---|
| 1 | low | With the api unreachable, Caddy's error log recorded the sign-in callback's `code` and `state` | The default logger deletes them | `test_deploy.py` (the configuration; the log was read on a running stack) |
| 2 | low | The sign-in state and nonce reached the access log in the `Location` header | The header is deleted from the access log | the same |
| 3 | low | A tool call with invalid arguments, also an approved write, wrote no audit row and reached the agent as `internal` | The MCP server sends it through authentication, policy and audit and answers `invalid` | `test_mcp_tools_db.py` |
| 4 | low | One approval could run the same write several times | An approval is claimed once, in the write's transaction (`used_approvals`); a failed write does not use it up | `test_mcp_tools_db.py`, also concurrent |
| 5 | low | Two write calls with one tool call id: the second ran without being shown (only reproduced in process) | Repeated ids are refused; a card's approval is bound to its tool and arguments | `test_chat_db.py` |
| 6 | low | An engineer who uploaded a contract template's bytes first kept an admin from making it the official one | An admin upload takes over a non-admin's copy in the same scope, and a template is never answered with a copy from another scope | `test_documents_db.py` |
| 7 | low | The "not the company template" warning reached only the model | The step summary written by code says it | `test_agent_prompts.py` |
| 8 | low | Attempts on another user's run or conversation, and a wrong approval id, left no audit row | `access_denied` rows, at most 10 a minute per user | `test_chat_db.py` |
| 9 | medium | The Caddy and Postgres images of production were never scanned or updated and had fixable HIGH and CRITICAL findings | Both are built from pinned images with the distribution's updates, scanned in CI and watched by Dependabot. Two Caddy binary findings are ignored until 2027-02-01 and the `gosu` binary is skipped | `test_deploy.py`; Trivy |
| 10 | medium | The application connected to Postgres as a superuser (`COPY … FROM PROGRAM` ran from the api) | **Opt-in:** `deploy/db-role.sh` gives api and mcp a role that is not a superuser and takes the superuser's password away. A stack that has not run it, the quick start and the public demo included, is unchanged | `test_db_role.py`, `test_deploy.py` |
| 11 | low | A restricted page image was served from the browser's cache to the next user, or after logout | `Cache-Control: no-store` | `test_documents_db.py` |
| 12 | low | Production containers facing the network kept default privileges on one flat network | `no-new-privileges`, all capabilities dropped where the process is unprivileged (Caddy keeps one), Caddy and web on their own network with the api | `test_deploy.py` |
| 13 | low | `X-Powered-By: Next.js` sent through Caddy | Turned off | `next-config.test.ts` |

Checked on a running production, secrets and HA stack after the fixes (mock model): the callback's values and
`Location` absent from both proxy logs; no `X-Powered-By`; api, mcp, web and erp with no capabilities and Caddy only
`NET_BIND_SERVICE`; from web the api answers while Postgres, mcp, erp and browser do not resolve; after
`db-role.sh`, `COPY … FROM PROGRAM` refused, the superuser without a password and refused over the network; one of
three replays of an approval wrote; others' run attempts audited; page image `no-store`; golden set 37/37; password
rotation, replica, backup and restore with the new role (`age` and `rclone` replaced by stand-ins in that backup
run).

## Not covered

- An external penetration test by a person. Nothing here replaces it.
- A real server, a public certificate, a host firewall, Linux specifics of the host.
- Microsoft Entra ID or any tenant, the Teams endpoint, SSO with `APP_ENV=prod`.
- Any real model: injection resistance of a model was not tested. The mock is scripted, so its injection cases show
  policy, ACL, approval and plumbing only.
- Open event streams after access is revoked (a known gap), IPv6 rate-limit keys.
- The web portal attacked in a browser beyond ZAP's; approval of learned-skill content by an attacker.
- After the fixes: the embedder and transcriber containers without capabilities (they run as an unprivileged user;
  not started), the SSO overlay with
  the new Compose changes, replica promotion, and CI on GitHub.

## Quarterly checklist: first local run

The list is `.github/quarterly-security-check.md`. This run was on a developer machine with fictional data, by
agents, so **no item that needs a person or a server is done and nothing is signed.** "Before" is `8d9af94`; "after"
is the code with the fixes above.

| # | Item | State | Result |
|---|---|---|---|
| 1 | Dependabot and code-scanning alerts, Dependabot pull requests | **Open** | Not recorded here; the owner reads them |
| 2 | Last scheduled CI run passed | **Open** | No scheduled run was seen. Run by hand instead, before: `pip-audit` 2.10.1 (backend, embedder, transcriber, browser) and `pnpm audit` no known vulnerability; Trivy 0.77.0 six built images passed, `caddy` and `pgvector` failed (finding 9); gitleaks 8.30.1 over the branch history clean. Over all local refs it flags one made-up test value in a local, unpushed branch |
| 3 | `make review` on the server | **Open** (no server); run locally | Before, 2026-Q4 and Q3: no flags, write and role checks ok. After, 2026-Q4: no flags, role check ok, and one write violation in a run the assessment itself made by minting an approval token without a card, which is what the check is for. Both reports say INCOMPLETE (the quarter had not ended, the log starts late). Admin accounts: `minh.le` |
| 4 | A second person checks the admin accounts | **Open** | |
| 5 | Read the audit sample and trace reports | **Open** for a person | An agent read them: no password, token or salary in the sample; free-text arguments are stored as written (documented); no violation in the trace report opened before the fixes |
| 6 | Injection cases on the real model | **Open** | Mock only: 7/7 injection cases, golden set 37/37, before and after. This shows nothing about a model |
| 7 | Rotate due secrets, remove leavers | Rotation tried locally; leavers **open** | Before: database, ERP and browser service passwords and the JWT key rotated with the SOPS store, old database password refused. After: database password rotated with the new role |
| 8 | `deploy/restore.sh --check` | Done locally | Passed before and after on a fresh local backup; a local directory stood in for the off-server remote |
| 9 | Retention ran, approved periods in force | **Open** (no server log) | `nightly.sh` run once by hand: exit 0 before; after, exit 1 only because its trace check reported the run of item 3, with backup, retention and reset done. **No retention period is set**, so nothing is deleted by age |
| 10 | Governance drafts approved | **Open** | Not approved |

The external penetration test (Gate E) is not part of this checklist and is **open**.
