# Threat model: sign-on and the inputs added after the MVP

Scope: web pages from the ERP, meeting audio, contracts, the chat platform (Microsoft Teams) (Phase D), and company
sign-on, stored traces, eval cases, learned skills, and secrets, stored data and backups (Phase E). The baseline controls for chat and documents are in the README
("Security notes") and `docs/SPEC.md` §4, §6 and §7. All data in this demo is fictional. No penetration test or legal
review has been done; the internal assessment by AI agents (`docs/security/assessment-2026-12.md`) is not one. Update
this file when a new input or a new write tool appears.

## What every new input shares

- **Untrusted text.** Whatever a page, a recording or a document says reaches a model only inside
  `<untrusted_document>` fences (a chat message is the signed-in user's own request, not fenced). Fencing lowers the
  risk of prompt injection; it does not remove it. The controls below do not depend on the model obeying it.
- **Permissions** are decided in `app/policy/` and checked again inside every MCP tool, from the signed identity.
- **Writes need approval** of the exact tool arguments, and an approval writes once. Nothing read from a page, a
  recording or a document counts as approval.
- **Audit.** Tool calls (also with invalid arguments), denials and approvals write `audit_log` rows with redacted
  arguments, and so do attempts on another user's run or conversation.

Not covered:

- The MCP server believes a service token signed with `JWT_SECRET`: whoever has the key can mint an approval claim no
  person saw. Only the stored-run checks (no `approval` row for the write) notice it, afterwards.
- A call for a tool name that no server has is refused by the MCP server without an audit row, and attempts on others'
  runs beyond 10 a minute per user are not recorded.
- Anyone on the internal network can list the MCP tools (names and schemas) without a token; calls need one.

## Web pages from the ERP (browser agent)

The pages are treated as hostile. The seeded ERP carries a planted instruction and off-site subresources.

| Threat | Control |
|---|---|
| Page text tells the model to submit, to change values or to leak data | Fenced as data; a submit needs approval of every value sent; `employee_code` comes from the identity; structured data, summaries and audit rows carry only values code produced or validated |
| Links, redirects, images, frames or meta refresh to another host (exfiltration, SSRF) | One allowed origin, checked by a Playwright route and again by an egress proxy that all Chromium traffic passes; the `browser` service is only on `internal` networks (no internet, no database) |
| Changed or extra form fields, another form action | The form is checked before it is filled; only one POST with exactly the approved values and the CSRF token may leave |
| Submit without approval, or a replayed or forged one | MCP approval claim bound to the arguments; the draft belongs to the caller and is claimed once; signed one-use 60 s grant; the browser service holds no JWT secret |
| The same entry stored twice | A submit that may have reached the ERP ends as `unknown`; every message after that point says to check the ERP, not to retry; a queued run that cannot start within 10 s is dropped, so none starts after the caller gave up |
| Scripts or downloads in the page | JavaScript, downloads, service workers and WebRTC off; no model key or database credential in the container |
| Stealing the ERP password | It exists only in the `erp` and `browser` containers and is removed from everything the browser service returns |

Not covered:

- Chromium runs without its OS sandbox inside the unprivileged container.
- The ERP is trusted to store what it receives, and it has no idempotency key: after an `unknown` result a person who
  drafts and approves again without looking creates a second entry.
- A user who approves a card without reading it approves whatever values the model took from the conversation.
- ERP traffic, password included, is plain HTTP on the internal network (the proxy has to see the requests).
- Screenshots of ERP pages are stored unredacted on the data volume and shown to admins.
- An `erp_runs` row stays `running` if the mcp process stops in the middle of a run; nothing repairs it.
- Local Compose has default values for `ERP_PASSWORD` and `BROWSER_SERVICE_KEY`; only the production file forces real
  ones.

## Meeting audio

The file and everything said in it are untrusted. The seeded recording contains a spoken instruction.

| Threat | Control |
|---|---|
| Crafted file aimed at the decoder | Type sniffed from magic bytes, demuxer fixed from them (no playlists or URLs); 25 MB and duration limits; the decoder runs in its own non-root container and writes nothing to disk; its tests run against damaged and hostile files in that image |
| A damaged spot that silently cuts the recording short | Damaged packets are skipped and decoding goes on; a file with more than 300 of them is refused |
| Flooding or cost abuse | Upload rate limit; one recording in processing per user, also under concurrent requests; daily token budget, counted also for a refused, truncated or cancelled call and whatever happens to the minutes; public demo caps on size, length and count |
| Spoken instructions to the assistant | One structured model call without tools over the fenced transcript; the pipeline can write only the meeting record; acting on an item goes through chat and approval |
| Invented or misattributed items | Code drops owners and due phrases that are not in the transcript, leaves ambiguous names unlinked, and links RFIs only by a spoken number or a matching title |
| Another project's meeting | `engineer` and `admin` only, project access checked on upload, read and in the tool; unreadable meetings are 404 and audited |
| Recordings kept longer than needed | The audio is deleted once transcribed, and on startup for interrupted uploads |
| A library in the transcriber reporting to its vendor | onnxruntime (voice activity detection) sends to a Microsoft collector from the moment it is imported; the image turns that off (`ORT_DISABLE_TELEMETRY=1`, checked by its tests), and Hugging Face Hub telemetry too. The container has internet access, so these switches are what stops it |

Not covered:

- The summary and the text of decisions and tasks are model output. Code does not check them against the transcript,
  so speech (or a transcription error) can put a false statement into the minutes. There is no review or sign-off step.
- No speaker identification, and no record that participants agreed to be recorded.
- What a skipped packet held is lost and the minutes do not say so (the transcriber only logs the count); 300
  packets are several seconds. Damage in a WebM file can cost a whole cluster (about 5 s).
- Transcripts are stored unredacted; `RETENTION_MEETING_DAYS` is off unless set.
- The `transcriber` container is on the default network (it downloads its model), so a decoder exploit there would
  have network access. It has no authentication of its own; its port is bound to localhost and unpublished in
  production.
- Minutes, extraction and contract calls made outside a chat run count towards the daily token budget but not the
  department budgets or cost reports.

## Contracts

The contract is written by the other party. The seeded subcontract contains an instruction to report no deviation.

| Threat | Control |
|---|---|
| Text that talks a deviation away | Code pairs the clauses; a missing or added clause or a changed figure (heading included) is a finding whatever the model says |
| A difference hidden by layout: an amount at the start of a wrapped line, text on the heading line, a long clause | Only the clause's own sub-numbers are ignored; headings are compared; a clause is judged whole or reported for manual review |
| Terms placed after a `PHỤ LỤC` or `ĐẠI DIỆN` line, which ends the clause | Every passage outside the clauses that the other document does not have word for word is listed in the result as not compared and stays citable; the text is shown page by page within a fixed size, and pages that do not fit are named; code also writes the count into the step the user sees |
| A long contract of unlike clauses, to stall the tool server | Pairing runs off the event loop and reads at most the first 4,000 characters of a body |
| A sentence repeated on every page to pass as a footer | Digits are compared exactly; repeated lines the template lacks are listed in the result as not compared |
| Replacing the yardstick | The default template is the newest company-wide one uploaded by an admin; a chosen template must have the template type, is named in the result and is flagged when it is not such a one, in the step the user sees too |
| Uploading the template's bytes first, so that the admin's upload is answered with that copy | An admin upload takes over a non-admin's copy in the same scope; a template is never answered with a copy from another scope |
| Reading a document the user may not read | Document ACL on both sides; `engineer` and `admin` only; read-only tool |

Not covered:

- The preamble (parties, value) is not compared. Annexes and signature blocks are only matched word for word:
  the differing ones are listed for a person to read and get no judgement or severity. One that is identical but
  moved elsewhere counts as the same.
- The text of what was not compared reaches the user through the model's answer; code guarantees only the count
  in the trace step. When there is more of it than fits, the model sees page numbers only for the rest and has to
  open those pages.
- A change of wording only (no figure), or a figure written in words, depends on the model's judgement, which text in
  the contract may influence.
- The comparison reads the extracted text. An image on a page that has a text layer is not read, a text layer may
  differ from what the page shows, and OCR can misread.
- The result is advice for a person; it is not a legal review.

## Chat platform (Microsoft Teams, off by default)

| Threat | Control |
|---|---|
| Forged requests to the public endpoint | Bot Framework token (RS256, issuer, audience, expiry) before the body is read; key endorsed for Teams; `serviceurl` claim equals the activity's; 256 KB body limit |
| The bot's own token sent to an attacker | Replies go only to an `https` host in `TEAMS_SERVICE_URL_HOSTS` |
| Another tenant or an unknown person | One tenant; accounts by Entra object id (`TEAMS_USER_MAP` with the demo sign-on; the web sign-in of the last 24 hours with company sign-on), never by name or e-mail; refusals audited (capped) |
| Answers seen by others | Personal chats only; the message extension quotes a passage into a card only from company-wide documents |
| Someone else approving, or an old card | The same `resume_run` as the web: run owner, pending `approval_id`, audited with `channel=teams` |
| Disguised links or images in cards and answers | Cards show values as literal text runs; answers are sent as plain text |
| Replayed activities, flooding | Seen activity ids ignored; the web chat's rate limit and token budgets apply |

Not covered:

- **Nothing here has run against a Microsoft tenant**: tests use locally signed tokens and a fake connector. Whether
  the Teams client previews a plain URL in an answer is also unchecked.
- Questions, answers, approval values and search results pass through and are stored by Microsoft, under its retention.
- Whoever controls a mapped Entra account is that app user; the app adds no second check.
- The map is edited by hand (removing a person needs a config change and restart), and the replay memory is per process.

## Company sign-on (Microsoft Entra ID, `AUTH_MODE=oidc`)

**Tested against the mock identity provider (`backend/devtools/mock_idp.py`) and a local Keycloak
(`backend/devtools/keycloak/`), never against Entra or any tenant.** That is our own test, not a penetration test.

| Threat | Control |
|---|---|
| A forged, replayed or foreign ID token | Code flow with PKCE, run by the api; RS256 with the tenant's published keys (2048 bits or more), exact issuer, audience, `azp`, tenant, nonce and lifetime; the issuer can be overridden only in development and only to this machine |
| Login CSRF, a stolen code, a callback link sent to a victim | `state` and the PKCE verifier live in a signed 10-minute `__Host-` cookie of the browser that started; the code is single-use at the provider |
| An open redirect or reflected text on the callback | Redirects go only to the configured portal, with one of five fixed error codes; the query is not repeated, and code and state are kept out of the proxy's and the api's logs |
| A stolen session token | Opaque random value in a `__Host-`, HttpOnly, Secure, SameSite=Lax cookie; the database holds its hash; it lasts 60 minutes, logout or a new sign-in in the same browser ends it, and an operator can revoke it |
| Cross-site requests with the cookie | Every POST, PATCH, PUT and DELETE must carry the portal's exact `Origin` |
| The demo sign-in as a back door | Its routes are not mounted, the SSO backend image does not contain the module, a validly signed demo token is ignored, demo sign-on refuses to start on a database with SSO users, and the nightly reset refuses it |
| Demo visitors' uploads and learned content becoming the company's | Company sign-on refuses to start on a database without SSO users that a demo account has used. After a reset the database passes; what a demo admin uploaded without ever chatting is not told apart from the seed |
| The next person at a shared computer, or a second tab, seeing the earlier user | Tabs tell each other about a sign-in or logout and ask the server again, also when looked at again; a different user drops the cached data. A tab nobody looks at and no other tab speaks to keeps what it showed |
| Attempts on the callback leaving no trace | Refused callbacks are audited with a fixed reason, at most 5 a minute per address; the rest are only logged |
| A restore bringing removed access back | `restore.sh --yes` ends every session and clears what Teams relies on before anything serves. **Accounts disabled after the backup are enabled again** until somebody disables them |
| A person who should get nothing | Exactly one role group or refusal; no usable group list is refusal; ACL groups are derived by the policy, not taken from a configuration file |
| Access that was removed but lingers | A refused sign-in empties the account's projects and ACL groups and ends its sessions; the agent re-reads the account before every tool call, the MCP servers on every call; `manage_users disable` and `revoke` act at once |

Not covered:

- A change in the directory is seen only at the next sign-in: up to 60 minutes on the web, 24 hours in Teams. What
  Entra does to Teams and to existing Microsoft sessions when it disables someone has not been checked.
- An open event stream (SSE) is not re-checked: a revoked user can keep reading the run that is already streaming.
- A role or project change applies from the next tool call, but text the run has already read stays in that
  conversation, and earlier conversations, answers and citations remain visible to their owner.
- Multi-factor sign-in and device rules are Entra's; the application does not check that they happened.
- Script running in the portal (XSS) cannot read the cookie but can act as the user while the page is open.
- `JWT_SECRET` signs both the service tokens between api and mcp and the sign-in cookie; whoever has it can forge a
  service token for any active account. Whoever can write to the database can create a session.
- Signing out ends this portal's session and sends the browser to the provider's logout; there is no back-channel
  logout. The app sends no `id_token_hint`, so the provider may ask to confirm: until the person does (Keycloak asks),
  the provider signs the next click in on that browser in as them without a password. What Entra shows has not been
  checked.
- The session length is absolute: there is no idle timeout and no list of a user's devices.
- Seeded demo user rows exist in an SSO database (they cannot sign in).

## Traces and eval cases

User traffic is personal data, and whatever becomes an eval case is committed to a public repository and then decides
what a change may do.

| Threat | Control |
|---|---|
| Personal or confidential text copied from production into the repository | The trace report has no field for text: a sample holds ids, names from fixed lists, counts and flags, with extra fields refused; a case is written by hand from seed data; a test refuses phone numbers, e-mail addresses, ids and names outside the seed in the committed cases |
| Traffic shaping what the gate expects (a user repeats something until it counts as correct) | No run becomes a case or a baseline by itself; a person writes the expectation, and the change is a reviewed commit |
| A break of approval, role, ACL or salary rules that nobody notices | `nightly.sh` checks every stored run before the reset and raises the alert; no model is involved |
| A report that outlives the data it came from | Text-free; deleted after 90 days |

Not covered:

- The checks read what the application itself wrote. Whoever can write to the database can make them pass; they are
  not tamper evidence.
- The checks only see what they look for. `salary_leak` matches base salary figures written as digits, not allowances,
  rounded or spelled-out amounts.
- Nothing sends the alert anywhere unless `ALERT_WEBHOOK_URL` is set, and nobody is named to read the weekly samples.
- A run, user id and role in a report are still personal data about who did what, when.

## Learned skills

A skill is model output drawn from a user's run, and once approved it is put into the prompts of others.

| Threat | Control |
|---|---|
| A skill that carries instructions, links or personal data into other people's prompts | An admin approves each version; approval refuses tags, links, override phrases, ids, personal data and unlisted tools; approved text cannot be edited; edit and approval lock the row, so what was checked is what is approved |
| A skill that makes the agent break a rule | Policy and write approval are unchanged by any skill. The replay runs the critical cases with the skill forced in, and a failure on the current real model blocks that content |
| Replay causing side effects | The draft is offered to the replay's own runs only, every approval is rejected (every write tool needs one), learning is off and the conversations are deleted |

Not covered:

- The lint is a list of patterns and can be worded around. It and the admin are the only checks that happen by
  themselves: the replay is started by hand and is not required unless `SKILL_EVAL_REQUIRED=true`.
- No replay has run on a real model. On the mock it only proves that the replay works.
- The replay says that the critical cases still pass, not that the skill is correct or useful; experiences are not
  replayed at all.
- The admin who approves can also edit (which starts a new history) or change the setting, and a row inserted straight
  into `skill_evals` counts. A changed prompt or tool description does not expire a result.
- The baseline (`evals/baseline.json`) is a committed file that a developer can edit by hand, and an `LLM_MODEL` set in
  a server's `.env` is checked by nothing.

## Operations: secrets, stored data, backups

None of this has run on a server.

| Threat | Control |
|---|---|
| A secret read from `docker inspect`, a process environment or a copied `.env` | Optional file secrets, each mounted only into the services that use it; a value given both ways stops the process; scripts print variable names, never values |
| Secrets in a copied repository, disk image or backup | Optional SOPS store encrypted with age to the server's key and a recovery key; the rendered files can live on a tmpfs, and the key can be kept off the server (a person then pastes it after a reboot) |
| A leaked signing key | `secrets.sh rotate-jwt --emergency` refuses the old key and ends the web sessions; a routine rotation accepts the old key for one token lifetime only, and the api refuses a longer window |
| A leaked database, ERP, browser or demo admin password | One command each (`secrets.sh rotate …`); the database password reaches Postgres on stdin with statement logging off; values are never process arguments |
| A broken primary database | Optional replica on the same host, promoted by hand; the old primary's container is removed and its volume is not served again, so there are not two primaries |
| A secret or a row quoted in a log | SQLAlchemy errors carry no parameters; the retention and review scripts print the error type only; settings errors do not echo input |
| Data kept longer than agreed, or deleted by mistake | Retention periods, all off by default; a dry run first; the nightly run deletes only after a backup of that night |
| A write or a permitted-tool rule broken without anyone noticing | The quarterly review re-checks stored runs and lists accounts, flags and admin actions for a person to sign |
| Lost database connections | Both pools check a connection before using it |
| Logs filling the disk | Each production container keeps at most 50 MB |

Not covered:

- The files the containers read are **plaintext** on the host, store or not, readable by the deploy user, root, whoever
  controls the Docker socket, and any code that gets to run in a container that mounts them. That includes the child
  process that parses uploaded files, which inherits the api's mounts.
- With the key stored on the server (the unattended form), the store adds no protection against whoever has that
  account. There is no record of who decrypted or read a secret, no per-person access and no expiry. Changing the age
  keys does not revoke an earlier copy of the store.
- Secrets issued elsewhere are replaced by hand. No expiry is tracked, and nothing rotates on a schedule.
- Plain secret files (no store) are not in the backups.
- The replica holds a full copy of the database, and the replication connection is not encrypted (one host's Docker
  network). Its role can read the whole data directory.
- The audit log is not tamper-evident: whoever can write to the database can change or remove rows, and so can the
  retention job when `RETENTION_AUDIT_DAYS` is set. The review reads the same database it is checking.
- Redaction is by pattern and field name. Chat messages, checkpoints and transcripts are stored as written, names and
  search terms stay in audit arguments, and a Postgres error's `DETAIL` line can quote a value into a log.
- Retention does not reach earlier backups or copies already sent to the provider, Microsoft Teams or Langfuse.
  Nothing serves a person's request to see or delete their data.
- Container logs are limited by size, not by age.
- One host and one copy of each service: no high availability. The replica does not survive the loss of the host or the
  disk, copies every mistake at once, and failover was tried only on a developer machine.

## The server: containers, proxy and database

| Threat | Control |
|---|---|
| Code running in a container that faces the network gains more than it started with | Production: `no-new-privileges`, no capabilities for api, mcp, web, embedder, transcriber, erp and browser, one for Caddy; Caddy and web are on a network with the api only |
| Known vulnerabilities in the third-party images production runs | Caddy and Postgres are built from pinned images with the distribution's updates, scanned in CI, watched by Dependabot |
| SQL run through the application reaching the database host (`COPY … FROM PROGRAM`) | **Opt-in** (`deploy/db-role.sh`, `deploy/README.md` 4.1): api and mcp log in as a role that is not a superuser, and the superuser has no password |
| Sign-in values or a restricted page left behind | `code`, `state` and `Location` are kept out of the proxy logs; page images are `no-store` |

Not covered:

- **Until `db-role.sh` has been run, api and mcp are database superusers**: the quick start, the public demo and any
  production stack that skipped it. With the role, both still share one owner of every table, so code running in either
  can read and change all application data, the audit log included.
- No read-only root file system and no process limit. Postgres keeps its default capabilities (it starts as root).
  Web can reach the api, and the embedder and transcriber are on the default network, which has internet access.
- The patched images are only as new as their last build (`dcp build --pull --no-cache caddy postgres`). Ignored in
  the scan: two findings in the Caddy binary (until 2027-02-01) and the Postgres image's `gosu` binary.
- The portal allows inline styles and sends no `Cross-Origin-Embedder-Policy` or `Cross-Origin-Resource-Policy`.

## Tested against a real model once

The injection cases for contracts, recordings and ERP pages in `evals/golden.yaml` passed on Claude Sonnet 5.5 on
2026-12-14 (`evals/report.md`). The recording case reads minutes that the mock made at seed, so the minutes prompt has
not met the planted line on a real model. One passing run does not show that other planted text would fail; the
controls in code do not depend on the model.
