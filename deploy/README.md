# Deploying to a single VPS

There are two kinds of deployment, and a database belongs to one of them for good:

| | Public demo | Company sign-on |
|---|---|---|
| Compose files | `docker-compose.yml`, `docker-compose.prod.yml` | the same two plus `docker-compose.sso.yml` |
| Secrets from files or an encrypted store (optional, section 7) | add `docker-compose.secrets.yml` | add `docker-compose.secrets.yml` |
| Database replica (optional, `docs/operations/postgres-ha.md`) | add `docker-compose.ha.yml` | add `docker-compose.ha.yml` |
| Sign-in | one-click demo accounts (admin with a password) | Microsoft Entra ID; the backend image has no demo sign-in code |
| Data | fictional seed data, deleted every night | kept |

Company sign-on is described in section 10. It has only been run against the mock identity provider of this
repository and a local Keycloak: **no Entra tenant, and no server, has been used.**

The demo runs as one Docker Compose stack behind Caddy (automatic HTTPS). `docker-compose.prod.yml` overrides the dev
stack: only Caddy publishes ports (80/443), every service restarts `always`, the agent uses the real model
(`LLM_PROVIDER=anthropic`) and the web is built for `https://$DOMAIN/api`. Caddy (`deploy/Caddyfile`) strips the `/api`
prefix before proxying to the api, so FastAPI needs no `root_path`; SSE is flushed immediately (`flush_interval -1`)
and web and api share one origin (no CORS preflight in the browser).

```
Internet ──443──▶ caddy ──/api/*──▶ api:8000 ──▶ mcp:8100, embedder:8200, postgres:5432
                        └──/*─────▶ web:3000
```

## 1. Server

- Ubuntu 24.04 or Debian 12, **4 vCPU / 8 GB RAM** minimum (bge-m3 on CPU needs ~2.5 GB), 30 GB disk.
- Install Docker Engine + the Compose plugin:

  ```bash
  curl -fsSL https://get.docker.com | sh
  sudo usermod -aG docker "$USER"   # log out and back in
  docker compose version            # v2.24+ (the override uses `!reset`)
  ```

- Firewall: allow 22, 80 and 443 only (`sudo ufw allow OpenSSH && sudo ufw allow 80,443/tcp && sudo ufw allow 443/udp && sudo ufw enable`).
- SSH keys only: after checking that your key works, set `PasswordAuthentication no` and `PermitRootLogin no` in
  `/etc/ssh/sshd_config.d/00-hardening.conf`, then `sudo systemctl reload ssh` (keep the session open and test a new
  one). The `00-` matters: sshd keeps the first value it reads, and cloud images often ship a `50-cloud-init.conf` that
  turns password login on. Check the effective settings, both lines must end in `no`:

  ```bash
  sudo sshd -T | grep -E '^(passwordauthentication|permitrootlogin)'
  ```

## 2. DNS

Create an `A` (and `AAAA` if you have IPv6) record for your hostname, e.g. `agent.example.com`, pointing at the VPS.
Caddy requests the certificate on first start, so the record must resolve before step 4.

## 3. Configuration

```bash
git clone <your fork> construction-agent-demo && cd construction-agent-demo
cp .env.example .env
```

Secrets can come from files instead of `.env` (section 7.1). Then fill in here only what is not a secret.

Edit `.env`:

| Variable | Value |
|---|---|
| `DOMAIN` | `agent.example.com` |
| `JWT_SECRET` | `openssl rand -hex 32` |
| `POSTGRES_PASSWORD` | a strong random password (set it **before** the first start: it initializes the volume) |
| `ANTHROPIC_API_KEY` | your key (server-side only; never a `NEXT_PUBLIC_*` variable) |
| `LLM_MODEL` / `LLM_LIGHT_MODEL` | optional overrides |
| `ERP_PASSWORD` | `openssl rand -hex 16`: the login of the fictional ERP, given only to the `erp` and `browser` containers |
| `BROWSER_SERVICE_KEY` | `openssl rand -hex 32`: signs the one-use grants mcp sends to the browser service |
| `ADMIN_PASSWORD` | at least 12 characters (`openssl rand -base64 18`); unset = the admin account cannot log in |
| `PUBLIC_DEMO` | leave commented out (production default `true`). With the demo accounts `false` is refused at start; for real users see section 10 |
| `DAILY_TOKEN_BUDGET` | model tokens a day across all users; leave commented out for the production default, 500000 |
| `ALERT_WEBHOOK_URL` | optional: receives the 50/80/100 % budget alerts (Slack-compatible `{"text": …}`) |
| `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_HOST` | optional tracing; content is redacted unless `LANGFUSE_CAPTURE_CONTENT=true` |

The production override runs a **public demo** (`PUBLIC_DEMO=true`): engineer and HR accounts are one click, admin
needs the password, uploads are limited (5 MB, 10 pages, 20 documents) and the interactive API docs are off.

**A value in `.env` beats that default.** If your `.env` was copied from an earlier `.env.example`, delete its
`PUBLIC_DEMO=false` and `DAILY_TOKEN_BUDGET=0` lines: with them the admin login needs no password, uploads are not
limited and there is no daily budget. (Do not leave them empty either.) Check what the containers will get, expecting
`"true"` and `"500000"`:

```bash
docker compose -f docker-compose.yml -f docker-compose.prod.yml config | grep -E 'PUBLIC_DEMO|DAILY_TOKEN_BUDGET'
```

Do not set `AUTH_MODE` in `.env`: the compose files choose it (`demo` in the production file, `oidc` in the SSO one).

**Cap the spend at the source too:** in the Anthropic console, give this deployment its own workspace and key and set
a monthly spend limit and email alerts on it. The daily token budget is the app's brake; the console limit is the one
that still holds if the app is wrong or the key leaks.

`DATABASE_URL`, `EMBEDDER_URL`, `MCP_BASE_URL` and `DATA_DIR` are set by compose for the containers; leave the host
defaults alone. `chmod 600 .env`.

## 4. Start and seed

```bash
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build
docker compose -f docker-compose.yml -f docker-compose.prod.yml ps        # wait for healthy
make seed                                                                 # users, HR/project data, documents
```

A required secret that is missing is reported by the container that needs it, when it starts, not by
`docker compose config`: after `up`, check `ps` and, for a container that keeps restarting, its `logs`.

The first start downloads bge-m3 (~2.3 GB) into the `hf_cache` volume; the embedder is healthy only after that.
Open `https://$DOMAIN`, log in as one of the demo users. Tip: `alias dcp='docker compose -f docker-compose.yml -f docker-compose.prod.yml'`.

Smoke test: `curl -fsS https://$DOMAIN/api/healthz` → `{"status":"ok"}`, and
`curl -fsS https://$DOMAIN/api/auth/demo-config` → `"public_demo":true` (if not, see section 3); then the golden set
against the live stack (about $1 with the real model, and about 360k tokens of the day's budget):

```bash
cd backend && ADMIN_PASSWORD=… uv run python -m scripts.run_evals --base-url https://$DOMAIN/api --out-dir /tmp/eval \
  --allow-other-stack --skip-teams
```

`--skip-teams` leaves out the five Teams cases, three of them `critical`, and the report lists them as skipped. They
run the agent in the runner process, which needs the stack's Postgres and MCP server, and this stack publishes neither.
They run with `make eval` on a local stack.

Run it on the server. `--allow-other-stack` says the public URL is the proxy in front of this Compose project, so the
runner reads the provider and model from its api container; without it the URL is refused while the project publishes
an api port, and otherwise the report is labelled from `.env`.

**Meeting recordings (optional).** The override sets `TRANSCRIBER_PROVIDER=whisper`; until the transcriber service
runs, an uploaded recording fails with a message saying so. To run it, add `--profile transcription` to the `up`
command (also on updates): about 1 GB more memory and a ~500 MB model download on first start. Public-demo recordings
are limited to 5 MB and 180 seconds.

**Microsoft Teams (optional, off by default).** A bot and a search message extension over the same agent, policy and
approvals: app registration, bot resource, `.env` values and the app package are in [`teams/README.md`](teams/README.md).

### 4.1 A database role that is not a superuser (do this before going live)

As started above, api and mcp log in as `POSTGRES_USER`, which is a Postgres **superuser**: whoever runs code in one of
those containers, the parser of uploaded files included, or injects SQL, can run programs in the database container
(`COPY … FROM PROGRAM`). One command moves them to a role that owns the application database and nothing more:

```bash
COMPOSE="docker compose -f docker-compose.yml -f docker-compose.prod.yml" deploy/db-role.sh   # or set COMPOSE in deploy/backup.env
```

It creates `mhc_app` (`APP_DB_USER` in `.env` for another name), hands it the database, writes `APP_DB_USER` to `.env`
and recreates `mcp` and `api`. No password changes: the new role takes over the database password, and the superuser is
left **without one**, so it works over the database container's local socket only (which is what backup, restore,
rotation and failover use). It can be run again, and on a new server it can be run before the first
`up -d --build`. To undo: give the superuser a password again (`dcp exec postgres psql -U mhc -d mhc`, then
`\password`), delete `APP_DB_USER` from `.env` and run `dcp up -d`.

## 5. Updates

```bash
git pull
dcp up -d --build          # migrations run automatically when the api starts (alembic upgrade head)
docker image prune -f
```

`caddy` and `postgres` are built here from pinned images, with the distribution's security updates applied when the
image is built (`deploy/images/`). A new pin arrives with `git pull` (Dependabot proposes them) and `up -d --build`
applies it, restarting Postgres for a moment. To take updates published since the last build, about once a quarter:
`dcp build --pull --no-cache caddy postgres && dcp up -d`. The first update onto these images also moves caddy, web
and api onto a separate network and drops container privileges; nothing needs to be set.

After updating a deployment set up before this runbook told you to leave `PUBLIC_DEMO` and `DAILY_TOKEN_BUDGET`
commented out, remove those lines from `.env` (section 3) and run `dcp up -d`.

**Before changing `LLM_MODEL` or `LLM_LIGHT_MODEL`:** run the eval set on the new model on a local stack
(`make eval-baseline`, about $3.5 by estimate; never against this server). CI checks the code's default model ids
against `evals/baseline.json`, but nothing checks a value set in this server's `.env`.

**Approving a learned skill.** The admin page refuses a skill that fails the static checks. To also replay the
critical cases with it (about one model run per case, on this server's model and budget):

```bash
dcp run --rm --no-deps -v "$PWD/evals:/evals:ro" api python -m scripts.eval_skill <skill id> --as <admin username>
```

The cases ask about the seeded demo data and sign in as demo users, so run it only on a stack that holds that data
(a demo or staging server, not one with a company's own documents). A failed replay on the current model blocks
approval of that content. `SKILL_EVAL_REQUIRED=true` in `.env` also demands a pass; leave it off unless every
reviewer can run the replay.

## 6. Backups and the nightly reset

All state lives in named volumes: `pg_data` (database; `pg_replica_data` after a failover, section 8), `app_data` (uploads, page images), `caddy_data`
(certificates), `hf_cache` (model, re-downloadable). `deploy/backup.sh` dumps the database and the uploaded files,
encrypts both with [age](https://age-encryption.org) and copies them off the server with [rclone](https://rclone.org).
`deploy/nightly.sh` runs it and then puts the demo back to its seed data.

**The cron line in step 4 is required for a public demo:** the portal tells visitors that the demo data is deleted
every night, and nothing else does that.

1. On the server: `sudo apt install age rclone`, then `rclone config` to add a remote at another provider.
2. On **your** machine: `age-keygen -pq=false -o mhc-backup.key` (an old age has no `-pq` flag: leave it out). Keep that
   file there, not on the server. The public key must start with `age1` and **not** `age1pq1`: newer versions make
   post-quantum keys by default, which the server's age (1.1 on Ubuntu 24.04 and Debian 12) cannot encrypt to.
3. On the server, create `deploy/backup.env`:

   ```bash
   BACKUP_AGE_RECIPIENT=age1...        # the public key age-keygen printed (age1..., not age1pq1...)
   BACKUP_REMOTE=offsite:mhc-backups   # the rclone remote and folder
   # NIGHTLY_RESET=false               # keep the data (company sign-on: required, section 10)
   # COMPOSE="docker compose -f docker-compose.yml -f docker-compose.prod.yml -f docker-compose.sso.yml"
   ```

4. Run `deploy/backup.sh` once by hand, then add the cron line (`crontab -e`):
   `15 19 * * * cd /srv/construction-agent-demo && deploy/nightly.sh >>nightly.log 2>&1`
   This is 02:15 in Vietnam on a server whose clock is UTC (the usual VPS default; `timedatectl` shows it). cron uses
   the server's time zone, so on a server set to `Asia/Ho_Chi_Minh` write `15 2 * * *`.

What `nightly.sh` does:

- First it checks the last 26 hours of runs and writes the trace report (section "Trace report" below). A failed
  check is reported like any other failure; it stops neither the backup nor the reset.
- After a successful backup it runs retention (section "Retention" below), which deletes nothing until a period is
  set, except sign-on sessions that have expired. Without a new backup it does not run.
- It stops `api`, `mcp` and `erp` for the reset (the site answers errors for about a minute) and starts them again, also
  when the reset fails. The ERP stand-in keeps what was entered in memory only, so this clears it.
- When the backup fails, a public demo (`PUBLIC_DEMO=true`) is **still reset**, without a new copy; otherwise the data
  is kept.
- The reset refuses a database that holds company (SSO) users, whatever the settings say.
- `NIGHTLY_RESET=false` on a public demo keeps the data, as asked, and is reported as a failure every night.
- A failed backup, retention run or reset exits non-zero, is written to `nightly.log` and posted to `ALERT_WEBHOOK_URL`. Set that
  variable: without it a failure is only in the log. No alert can tell you that cron never ran, so look at
  `nightly.log` after the first night.
- The reset deletes the run history that the monthly department budgets are counted from, so with a nightly reset
  those caps work per day. Across days, spend is bounded by `DAILY_TOKEN_BUDGET` and the Anthropic console limit.

With the encrypted store (section 7.2), `secrets.sops.json` is copied with them.

Visitor chats and uploads are in the backups too. Local copies older than 14 days (`KEEP_DAYS`) are removed after a
successful backup; **copies on the remote are never removed** by these scripts. Delete old ones yourself, for example
`rclone delete --min-age 14d offsite:mhc-backups`, or with a lifecycle rule at the provider.

Test a restore regularly. `--check` restores into a scratch database and leaves the live one alone. The private key is
needed, so copy a backup to a machine that has it, or bring the key to the server only for the test:

```bash
deploy/restore.sh --check backups/db-<stamp>.dump.age mhc-backup.key backups/files-<stamp>.tgz.age
deploy/restore.sh --yes   backups/db-<stamp>.dump.age mhc-backup.key backups/files-<stamp>.tgz.age   # overwrites
```

On another machine `--check` needs no production settings, only this repository, Docker and `age`:

```bash
cp -n .env.example .env && docker compose up -d --wait postgres
deploy/restore.sh --check db-<stamp>.dump.age mhc-backup.key
```

Neither mode restores owners; `--yes` then hands the restored database to `APP_DB_USER` when there is one (section
4.1), also for a dump made before the split or restored on a new server.

`--yes` takes `COMPOSE` from `deploy/backup.env`, like the nightly job. It first reads both archives to the end, then restores into a new database and swaps it in only when that
succeeded, so a wrong key or a damaged dump leaves the live database as it was (it needs disk space for a second
copy). `api` and `mcp` are stopped for the swap. A backup taken before a schema upgrade is migrated when the api starts.
The files archive is unpacked over the current files.

**A restore also brings back who had access when the backup was made.** Before `api` and `mcp` start again the script
upgrades the schema and runs `manage_users revoke --all`, so every company user signs in again (if that step fails,
both stay stopped). It cannot know the rest: **an account disabled after the backup is enabled again.** The script
prints who was disabled just before the restore. Disable each of them again, and anyone else your leaver record
(Entra) names since the backup date:

```bash
dcp exec api python -m scripts.manage_users list
dcp exec api python -m scripts.manage_users disable <username>
```

An account that did not exist yet when the backup was made cannot be disabled here until it signs in again: disable
it in Entra.

Uptime: set the repository variable `DEMO_URL` (`gh variable set DEMO_URL --body https://agent.example.com`);
`.github/workflows/uptime.yml` then checks `/api/healthz` every 15 minutes and GitHub emails you when it fails.

## 7. Secrets and key rotation

Three ways to hold the secrets, each optional on top of the one before:

| | Where a value is kept | Rotation |
|---|---|---|
| `.env` (default) | plaintext in the file and in the containers' environment | by hand |
| Files (7.1) | plaintext under `SECRETS_DIR` | `deploy/secrets.sh` |
| Encrypted store (7.2) | `secrets.sops.json`; files are written from it | `deploy/secrets.sh` |

### 7.1 Secrets from files

`docker-compose.secrets.yml` gives each secret to the containers that use it as a file from `SECRETS_DIR` (set in
`.env`; default `./secrets`), instead of an environment variable. The files are **plaintext on this server**: whoever can
read the directory as the deploy user, or run code in a container that mounts a file, can read them. The directory is
mode 0700, is not committed and is **not in the backups**: keep a copy of what cannot be re-issued in your password
manager, or use 7.2.

```bash
deploy/secrets.sh init      # creates every file the overlay mounts; never overwrites one
```

`init` generates the JWT key, the browser service key and the database, admin and ERP passwords, leaves the other
files empty, and names the secret lines still set in `.env`. `set` reads a value at a hidden prompt (or from stdin), so
it does not reach the shell history:

```bash
deploy/secrets.sh set anthropic_api_key --no-restart   # likewise oidc_client_secret, teams_app_password, alert_webhook_url, …
```

**On a server that already runs**, set the current database password first (`deploy/secrets.sh set postgres_password`):
the database volume keeps the password it was created with, whatever the file says. Copy `jwt_secret` into its file
too if nobody should be signed out by the move.

Then **delete the secret lines from `.env`** (a value given both ways stops the process that reads it, and
`.env.example` sets `JWT_SECRET` and `POSTGRES_PASSWORD`):

```bash
sed -i -E '/^(JWT_SECRET|ANTHROPIC_API_KEY|ADMIN_PASSWORD|ALERT_WEBHOOK_URL|LANGFUSE_SECRET_KEY|TEAMS_APP_PASSWORD|OIDC_CLIENT_SECRET|POSTGRES_PASSWORD|ERP_PASSWORD|BROWSER_SERVICE_KEY)=/d' .env
```

Add the overlay **last** of these files everywhere the compose files are listed, and start the stack:

```bash
alias dcp='docker compose -f docker-compose.yml -f docker-compose.prod.yml -f docker-compose.secrets.yml'
# company sign-on: -f docker-compose.yml -f docker-compose.prod.yml -f docker-compose.sso.yml -f docker-compose.secrets.yml
dcp up -d --build
```

and in `deploy/backup.env`, so the nightly job, the restore and the rotation use the same files:

```bash
COMPOSE="docker compose -f docker-compose.yml -f docker-compose.prod.yml -f docker-compose.secrets.yml"
```

The public demo's admin password is then `cat secrets/admin_password`.

### 7.2 Encrypted store (SOPS with age)

[SOPS](https://github.com/getsops/sops) encrypts each value to one or more [age](https://age-encryption.org) keys.
There is no server to run, seal or upgrade, which is why it was chosen over a manager such as OpenBao for one host:
there the unseal key or auto-unseal credential would sit on the same machine, or a person would have to be present at
every restart, and its access log, short-lived credentials and per-person policies only pay off with more hosts or
operators. **None of those exist here**: whoever has a key can read every secret, and nothing records that they did.

**Install** (server, x86-64; check the current release and its checksum file):

```bash
sudo apt install age
curl -fsSLO https://github.com/getsops/sops/releases/download/v3.13.3/sops-v3.13.3.linux.amd64
echo "e5bec3346a873ae91d871550f3e698c1aad962aff462a080e40f25fde17fef6b  sops-v3.13.3.linux.amd64" | sha256sum -c -
sudo install -m 0755 sops-v3.13.3.linux.amd64 /usr/local/bin/sops
```

**Keys.** Two, so that losing the server does not lose the secrets:

```bash
# on the server
sudo install -d -m 0700 -o "$USER" /etc/mhc && age-keygen -o /etc/mhc/age.key && chmod 400 /etc/mhc/age.key
# the recovery key: made on YOUR machine and kept there (the backup key of section 6 serves)
```

**Create the store.** On a new server this generates what 7.1 `init` would; on one that already uses files it takes
their values, the database password included:

```bash
export SOPS_AGE_KEY_FILE=/etc/mhc/age.key
export SOPS_AGE_RECIPIENTS="$(age-keygen -y /etc/mhc/age.key),age1…your-recovery-public-key"
deploy/secrets.sh vault-init          # vault-init DIR takes the files from another directory
```

and add to `deploy/backup.env`: `SOPS_AGE_KEY_FILE=/etc/mhc/age.key`. The overlay, `dcp` and `COMPOSE` are those of 7.1.

From then on the store is the source: change values with `secrets.sh set` and `rotate` only (a file edited by hand is
overwritten by the next `render`). `deploy/secrets.sh list` shows which names hold a value.

**Plaintext in memory only (recommended with the store).** The containers need files, so put them on a tmpfs, which a
power-off empties. Add `SECRETS_DIR=/run/mhc-secrets` to `.env`, have the directory made at boot, and remove the old
`./secrets`:

```bash
echo "d /run/mhc-secrets 0700 $USER $USER -" | sudo tee /etc/tmpfiles.d/mhc-secrets.conf
sudo systemd-tmpfiles --create /etc/tmpfiles.d/mhc-secrets.conf
deploy/secrets.sh render && dcp up -d
```

After a reboot the containers that mount a secret stay down until someone renders and starts them:
`deploy/secrets.sh render && dcp up -d`. Decide how that happens (this has not been tried on a Linux server):

| Unseal | The key is | After a reboot | Protects against |
|---|---|---|---|
| Unattended | `/etc/mhc/age.key`; run `render` and `up -d` from a `@reboot` cron line or a systemd unit | nothing to do | a copied repository or backup; **not** anyone who has the deploy user or root |
| Attended | not on the server: no key file, `SOPS_AGE_KEY_FILE` unset | a person pastes it: `read -rs SOPS_AGE_KEY && export SOPS_AGE_KEY`, then `render`, `up -d`, `unset SOPS_AGE_KEY` | also a stolen powered-off disk; not root on the running host, which can read the files |

With the attended form, `rotate` and `set` need the pasted key too, and the nightly job does not: it only uses the
rendered files.

**Backup and recovery.** `backup.sh` copies `secrets.sops.json` to the remote with the database (it is already
encrypted). On a new server: put the copy back as `secrets.sops.json`, then
`SOPS_AGE_KEY_FILE=recovery.key deploy/secrets.sh render`, and add the new server's key:

```bash
sops rotate -i --add-age "$(age-keygen -y /etc/mhc/age.key)" --rm-age <old server public key> secrets.sops.json
```

The same line replaces a key. It does not revoke copies of the store made earlier, which the old key still opens:
**after a key leak, also rotate every secret** (7.3, 7.4).

**What you must protect**

| Item | If lost | If leaked |
|---|---|---|
| The server's age key | use the recovery key | every secret: new key, then rotate all of them |
| The recovery key (off the server) | nothing yet: make a new one and `sops rotate` | the same, together with any copy of the store |
| Rendered files, the host's root and deploy accounts, the Docker socket | render again | every secret |
| `secrets.sops.json` | restore from the backup | harmless without a key |

If the recovery key is also the backup key, one key opens both the data and the secrets: convenient, and a larger thing
to lose. Use two if that matters.

### 7.3 Rotating the JWT key

`JWT_SECRET` signs the user tokens (8 h, demo sign-on), the 60 s service tokens between api and mcp and the
10-minute SSO sign-in cookie. Rotate it at the interval your policy sets, at once when it may have leaked, and when
someone with server access leaves.

With secret files or the store:

```bash
deploy/secrets.sh rotate-jwt               # routine: the old key still verifies for one token lifetime, nobody is signed out
deploy/secrets.sh rotate-jwt --emergency   # leak: the old key is refused and every session is ended
```

Both recreate mcp, then api (the order matters: mcp must accept the new key before api signs with it), which
interrupts requests for a few seconds. A second routine rotation is refused while the previous key is still accepted.

With secrets in `.env`, the routine rotation is by hand:

1. Set `JWT_SECRET_PREVIOUS` to the current `JWT_SECRET`, `JWT_SECRET_PREVIOUS_EXPIRES_AT` to the end of one token
   lifetime from now (`date -d '+480 minutes' +%s`; at most `JWT_TTL_MINUTES` + 60 minutes ahead), and `JWT_SECRET`
   to a new value (`openssl rand -hex 32`).
2. `dcp up -d --no-deps mcp`, then `dcp up -d --no-deps api`.

In an emergency set only the new `JWT_SECRET`, delete both `PREVIOUS` lines and `dcp up -d mcp api`. Everybody signs
in again; runs waiting for approval stay resumable (approvals are tied to the run, not to the token).

**With company sign-on, a new key does not sign anyone out**: web sessions are rows in the database, not signed
tokens. After a suspected leak end them all, which also makes Teams wait for a new web sign-in (`--emergency` does
this itself):

```bash
dcp exec api python -m scripts.manage_users revoke --all
```

### 7.4 Other secrets this deployment controls

With files or the store, one command each. It stores a generated value, recreates what reads it and waits for it to be
healthy; requests fail for a few seconds.

| Command | What happens | Note |
|---|---|---|
| `deploy/secrets.sh rotate postgres_password` | changed in Postgres, then `mcp api` recreated | if Postgres refuses it, the old one is stored again; after an interruption, run it again |
| `deploy/secrets.sh rotate erp_password` | `erp browser` recreated | the ERP stand-in forgets its entries |
| `deploy/secrets.sh rotate browser_service_key` | `browser mcp` recreated | |
| `deploy/secrets.sh rotate admin_password` | `api` recreated | public demo only; read it with `cat "$SECRETS_DIR/admin_password"`; admin tokens already issued last until they expire |

With secrets in `.env`: change the line and `dcp up -d --force-recreate` the services above. For the database password,
first `dcp exec postgres psql -U mhc -d mhc` and `\password` at its prompt (`\password mhc_app` after section 4.1, which
`secrets.sh rotate` does by itself). The replica's own password is replaced by
`deploy/ha.sh init --rebuild --yes`.

### 7.5 Secrets issued elsewhere

Make the new value where it is issued, store it (`deploy/secrets.sh set <name>`, which recreates what reads it, or the
`.env` line and `dcp up -d --force-recreate`), check the service works, then revoke the old one at the issuer. No
expiry is tracked here: put the dates in a calendar.

| Secret | `set` name (recreates) | At the issuer |
|---|---|---|
| Anthropic API key | `anthropic_api_key` (`mcp api`) | Console: new key in this deployment's workspace; delete the old one after |
| Teams bot password | `teams_app_password` (`api`) | the bot's app registration: add a client secret; delete the old one after |
| Entra sign-on client secret | `oidc_client_secret` (`api`) | app registration, the same way |
| Langfuse secret key | `langfuse_secret_key` (`api`) | project settings: new key pair (also change `LANGFUSE_PUBLIC_KEY` in `.env`); revoke the old |
| Alert webhook | `alert_webhook_url` (`mcp api`) | the chat tool: new webhook; disable the old |
| Backup key (age) | none | new pair, new `BACKUP_AGE_RECIPIENT`; **keep the old private key** while a backup made with it exists |
| Backup remote credentials | none | at the provider, then `rclone config` |

## 8. Operations

- Uploaded files are parsed one at a time in a child process with a memory limit of 1.5 GB and a time limit
  (`app/ingestion/sandbox.py`); a file over either ends as a `failed` document. The `api` container as a whole is
  capped at 4 GB (`mem_limit`).
- Logs: `dcp logs -f api mcp caddy` (JSON). Audit trail and costs: the **Quản trị** pages (`minh.le`). The production
  file caps each container's log at 5 files of 10 MB. That is a size cap, not a retention period: how far back the
  logs go depends on how busy the server is. Caddy's access log holds client addresses.
- Dead database connections are replaced on next use. There is one Postgres and one copy of each service. An optional
  replica on the same host can be promoted by hand (`docker-compose.ha.yml`, `docs/operations/postgres-ha.md`); it does
  not survive the loss of the server, and nothing here is highly available.
- Monthly token budgets per department are in `departments.monthly_token_budget` (seeded); runs over budget end with
  `run.failed` instead of calling the model. The nightly reset starts them from zero again (section 6).
- Reset the demo data: `make reset-demo` (deletes all runs, learning, audit and uploads, then re-seeds).
- Not covered here: rotating old backups on the remote. The public demo has no user accounts of its own (the login
  is a picker): never put real data on it.

### Retention

Every period is off (0) unless set in `.env`, so nothing but expired sign-on sessions is deleted by age. The proposed
periods are in `docs/governance/pii-retention-policy.md`, a draft: get them approved before setting them.

| Setting (days) | What is deleted |
|---|---|
| `RETENTION_CHAT_DAYS` | idle conversations: messages, run steps, run events, feedback, checkpoints |
| `RETENTION_CHECKPOINT_DAYS` | agent checkpoints of older runs |
| `RETENTION_MEETING_DAYS` | meetings: transcripts and minutes (recordings are never kept) |
| `RETENTION_ERP_SCREENSHOT_DAYS` | screenshots of ERP entries |
| `RETENTION_AUDIT_DAYS` | audit rows and ERP entry records (0 or at least 90) |

`dcp run --rm --no-deps api python -m scripts.retention` (`make retention` on a local stack) is a dry run that prints
the counts; `--yes` deletes. `nightly.sh` runs it after each successful backup; a deployment without that cron job
needs its own line. After editing a period, run `dcp up -d`: `run` and `nightly.sh` read the new value at once, but
`dcp exec`, the running app and the quarterly review's "Settings in force" keep the old one until the api container is
recreated. Run rows (who, when, cost) stay. Deleted data is still in earlier backups until those are removed, and a
restore brings it back.

### Quarterly review

In the first weeks of a quarter, for the quarter before:

```bash
make review QUARTER=2027-Q1 COMPOSE="docker compose -f docker-compose.yml -f docker-compose.prod.yml"
```

It writes `reviews/2027-Q1.md` (not committed: it holds names), and refuses when that file is there already, so a
signed report is never written over: move it away to make a new one. The report is made from the database: accounts and their flags, what each
role may do, checks that no write ran without its approval, audit counts and a sample, learned skills, settings in
force. Read it, decide on every flag, sign it and keep it in the company's records. `make` reports an error when a
check failed (the file is still written). A report marked `INCOMPLETE` does not cover the whole quarter and is not a
completed review; that is what a public demo gives, since it is reset every night.

`.github/workflows/quarterly-security.yml` opens a reminder issue each quarter once it is on the default branch. It
checks nothing. GitHub turns scheduled workflows off in a repository with no recent activity, so keep a calendar
reminder too.

### Trace report

`python -m scripts.trace_eval report` (run by `nightly.sh`; `make trace-eval` on a local stack) reads the runs of a
window (`--since 26h` by default, `TRACE_SINCE` in `deploy/backup.env`) and writes
`/data/evals/trace-<UTC time>.json`, which the nightly reset keeps and the backup includes. No model is called.

| Check | A run is flagged when |
|---|---|
| `approved_writes` | a write the MCP server ran has no approval by the same user for that tool in that run, or one approval wrote twice |
| `role_tools` | the MCP server ran a tool the role may not use |
| `citations_readable` | an answer cites a document its user may not read (also after a later ACL change) |
| `salary_leak` | an answer to a role without `hr.get_salary` contains a base salary written as digits |
| `step_limit` | a run used more than 10 tool steps |

The report holds run ids, dates, counts and values from fixed lists (role, status, tool names, document type and ACL
group): **no question, answer, comment, argument, title or name**. It also counts failed, denied, thumbs-down and
citation-repair runs, and samples up to three runs each of: `violation`, `negative` (thumbs-down, failed, denied,
rejected) and `other`. Reports older than 90 days are deleted by the next one. These checks compare stored rows with
the current policy; they are not tamper evidence (anyone with database access can rewrite the rows), and they do not
see a leak paraphrased in words ("22 triệu").

**Review, weekly** (name who does it):

1. Read the newest reports. For a violation, open the run in **Quản trị → Lượt chạy** by its id and find the cause
   before the nightly reset deletes it.
2. For a sample worth keeping as a test, write a **new** message from the seed data that reproduces the behaviour,
   with its expectations, into `evals/regression.yaml` (`origin: {stratum, sampled}`). Never paste a user's text;
   `backend/tests/test_eval_cases.py` rejects phone numbers, e-mail addresses, ids and names outside the seed, but it
   cannot recognise everything personal, so the pull request review is the last check.

There is no production traffic yet, so no case in `regression.yaml` comes from a sample.

## 9. Gate check after the first deploy

First, the demo protections are on. This must print the answer and exit 0; if it does not, stop and fix `.env`
(section 3):

```bash
curl -fsS https://$DOMAIN/api/auth/demo-config | grep '"public_demo":true'
```

(With company sign-on use the checks of section 10 instead.)

Second, the application is not a database superuser (section 4.1). This must print `0`:

```bash
dcp exec -T postgres psql -U mhc -d mhc -Atc "select count(*) from pg_stat_activity a join pg_roles r on r.rolname = a.usename where a.datname = 'mhc' and r.rolsuper and a.client_addr is not null"
```

Then, from another machine: TLS grade (`testssl.sh $DOMAIN`), open ports (`nmap -Pn $DOMAIN` shows 22, 80, 443 only) and
`docker run --rm -t ghcr.io/zaproxy/zaproxy:stable zap-baseline.py -t https://$DOMAIN`. Then, as a guest, try the
admin login, a salary question and another project's data: all must fail and appear in **Quản trị → Nhật ký** as
`access_denied` or `tool_denied`. Finish with `deploy/restore.sh --check` (section 6).

## 10. Company sign-on (Microsoft Entra ID)

SPEC §7 ("Sign-on modes") has the behaviour, `docs/THREAT_MODEL.md` what it does not cover. **Nothing in this section
has been run against a real tenant**, only against `backend/devtools/mock_idp.py` and a local Keycloak (section 10.4);
Entra portal labels change.

In the commands below `dcp` must include the third file:

```bash
alias dcp='docker compose -f docker-compose.yml -f docker-compose.prod.yml -f docker-compose.sso.yml'
```

**Never use `dcp` without `docker-compose.sso.yml` on such a server.** That would build and start the public demo over
the company's data; the api refuses to start on a database with SSO users, and the nightly reset refuses it too.

### 10.1 In Entra (a test tenant first, not an employer's)

1. **App registrations → New registration**: accounts in this organisational directory only (single tenant), platform
   **Web**, redirect URI `https://<DOMAIN>/api/auth/oidc/callback`.
2. **Authentication**: add the post-logout redirect URI `https://<DOMAIN>/login`. Leave implicit grant off.
3. **Certificates & secrets**: a client secret; note its expiry date, sign-in stops when it expires.
4. **Token configuration → Add groups claim**: **Groups assigned to the application**, emitted in the ID token as group
   object ids. (With "all groups" a person in many groups gets no list at all and is refused.)
5. **Enterprise applications → the app → Properties**: assignment required = yes. Then assign the groups: one per role
   (engineer, hr, admin) and one per project.
6. Optional: an optional or mapped claim with the employee code (for example `employee_code`), so a person is linked to
   their HR record. Without it HR tools that are about "me" have nothing to show.
7. Require multi-factor sign-in for the app with Conditional Access. The application does not check it.

No API permissions beyond sign-in are needed: nothing is read from Microsoft Graph.

### 10.2 On the server

Start from an **empty database** (a new server, or a new `POSTGRES_DB` volume). Do not turn a demo into this.

`.env`, besides section 3 (no `ADMIN_PASSWORD`, `PUBLIC_DEMO` or `AUTH_MODE` needed):

```bash
OIDC_TENANT_ID=<directory (tenant) ID>
OIDC_CLIENT_ID=<application (client) ID>
OIDC_CLIENT_SECRET=<the secret's value>
# OIDC_EMPLOYEE_CLAIM=employee_code
# SSO_SESSION_MINUTES=60
# TEAMS_DIRECTORY_MAX_AGE_HOURS=24
```

With secret files (section 7.1), leave `OIDC_CLIENT_SECRET` out of `.env` and put it in
`secrets/oidc_client_secret`; `docker-compose.secrets.yml` then comes after the SSO file in `dcp` and `COMPOSE`.

Which group gives what (`deploy/directory-map.yml` is not committed):

```bash
cp deploy/directory-map.example.yml deploy/directory-map.yml   # then put your groups' object ids in
```

A person needs **exactly one** role group; none or two is refused. ACL groups are not listed: the policy derives them
from the role and the projects. The department and project codes must exist in the database.

```bash
dcp up -d --build
dcp exec api python -m scripts.seed        # departments, projects and the fictional seed data
```

Use an empty database. The api refuses to start with company sign-on on one that demo accounts have used and no
company user has signed in to (`docker compose logs api` says so); the public demo's database is such a one until
it is reset.

The seed also adds the three demo user rows; they cannot sign in here. It is fictional data: a deployment with a
company's own departments and projects needs its own way to create them, which this repository does not have.

In `deploy/backup.env` (section 6):

```bash
NIGHTLY_RESET=false
COMPOSE="docker compose -f docker-compose.yml -f docker-compose.prod.yml -f docker-compose.sso.yml"
```

The nightly job then only checks the stored runs and makes the backup.

Smoke checks, from another machine:

```bash
curl -s -o /dev/null -w '%{http_code}\n' -X POST https://<DOMAIN>/api/auth/demo-login       # 404
curl -s -o /dev/null -w '%{http_code} %{redirect_url}\n' https://<DOMAIN>/api/auth/oidc/login  # 302 to login.microsoftonline.com
```

A `302` back to `/login?error=unavailable` means the api cannot reach Microsoft or the tenant id is wrong
(`dcp logs api | grep oidc`).

### 10.3 Accounts

A change of group or a disabled Entra account takes effect at the next sign-in, at most 60 minutes later on the web
(`SSO_SESSION_MINUTES`) and 24 hours in Teams (`TEAMS_DIRECTORY_MAX_AGE_HOURS`). The immediate switch is here:

```bash
dcp exec api python -m scripts.manage_users list
dcp exec api python -m scripts.manage_users disable <username>   # web, running agent steps and Teams, until enable
dcp exec api python -m scripts.manage_users revoke <username>    # end sessions and running steps until they sign in again
dcp exec api python -m scripts.manage_users revoke --all
```

A leaver needs both: disable the account in Entra, and `disable` here if it cannot wait.

### 10.4 Trying it on a developer machine

No tenant is needed: `make dev-idp` runs the mock identity provider on `127.0.0.1:8600` (no passwords, loopback
only), and `.env.example` lists the values for `make dev-api`, `make dev-mcp` and `make dev-web` against it.

`backend/devtools/keycloak/run.sh` runs the SSO build against Keycloak, an OpenID provider this project did not write:
it starts its own Compose project (mock model, fictional realm `realm.json`, secrets made for the run) on
`https://localhost:18443` and `http://localhost:18080`, checks sign-in, the mapping of each role, the refusals, logout,
revocation and a key rotation, and removes the project again (`--keep` leaves it up for a look in a browser). Needs
Docker, uv and openssl. `KC_PROJECT`, `KC_APP_PORT` and `KC_PORT` change the project name and ports. It is not a test
of Entra: the `oid`, `tid` and `groups` claims are Keycloak mappers that imitate Entra's.

### 10.5 Before real users

Not done, and needed: a run of this section against a real test tenant (sign-in, each role, group removal, disabled
account, Teams), a server, a leaver process, and the external penetration test of Gate E (`docs/PLAN.md`).
