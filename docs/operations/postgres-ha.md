# Postgres replica and failover

An optional second Postgres container on the **same host** that streams from the first, and a tool to promote it by
hand. SPEC section 13.

**What it is not.** It is not high availability against the loss of the server: the replica is on the same host and the
same disk, so a dead host, a failed disk or a deleted volume set takes both. Keep the off-server backups
(`deploy/README.md` section 6). It also copies every mistake at once: a dropped table or a bad update is on the replica
a moment later. Nothing fails over by itself.

**What it is for.** The primary's container or data directory is broken and the application should be back in about a
minute with the last committed data, not with last night's backup.

| | |
|---|---|
| Replication | physical, streaming, **asynchronous**, one slot (`ha_replica`) |
| Data that may be lost | planned switch: none. Primary lost: whatever had not reached the replica, which is not bounded if the replica was behind or stopped |
| Time to switch | about 20 s on a developer machine with a small database, after a person decides; no detection is automated |

## Set up

Add `docker-compose.ha.yml` after the other files (before or after the secrets file, order does not matter between the
two), and give the same list to the scripts:

```bash
alias dcp='docker compose -f docker-compose.yml -f docker-compose.prod.yml -f docker-compose.ha.yml'
```

```bash
# deploy/backup.env
COMPOSE="docker compose -f docker-compose.yml -f docker-compose.prod.yml -f docker-compose.ha.yml"
```

```bash
deploy/ha.sh init
```

`init` restarts Postgres once if the overlay is new to it (a few seconds without a database), creates the role
`replicator` with a generated password (kept only in the `pg_replication` volume), adds its `pg_hba.conf` line and the
slot, copies the database with `pg_basebackup` and starts `postgres-replica`. It needs about twice the database's disk
space. The replica publishes no port and mounts no secret file.

Do not start `postgres-replica` any other way first: with an empty or unfit data directory it does nothing but say so
in its log.

## Check

```bash
deploy/ha.sh status     # exit 0: streaming and at most HA_MAX_LAG_BYTES (16 MB) behind; else exit 1
```

`nightly.sh` runs it when `docker-compose.ha.yml` is in `COMPOSE` and posts a failure to `ALERT_WEBHOOK_URL`. That is
once a day; for anything sooner, run `status` from cron yourself and alert on its exit code.

A replica that stays away is dropped when the primary holds 2 GB of WAL for it (`HA_MAX_SLOT_WAL`), so it cannot fill
the disk. `status` then shows `slot lost`: rebuild with `deploy/ha.sh init --rebuild --yes`.

## Planned switch (the primary still answers)

```bash
deploy/ha.sh status      # must be in step
deploy/ha.sh promote
```

In order: stops `api` and `mcp`, waits for the replica to replay everything, removes the `postgres` container, promotes
the replica, writes the swapped volume names to `.env`, starts `postgres` on the promoted data and then `mcp` and `api`.
The service name stays `postgres`, so no URL, secret or script changes. Requests fail while it runs.

## Failover (the primary is broken)

1. Try the ordinary fix first: `dcp up -d postgres`, then `dcp logs postgres`. A restart loses nothing.
2. If it does not come back:

```bash
deploy/ha.sh promote --force     # accepts that what the replica lacks is lost
```

Without `--force`, `promote` refuses and prints the time of the last transaction the replica holds. Afterwards check
`curl -fsS https://$DOMAIN/api/healthz`, sign in, and tell users that changes after that time may be missing. A run
that was executing at that moment ends as failed at the next api start; one waiting for approval stays resumable.

## After either

There is no replica now. The volume of the old primary is left as it was, and `postgres-replica` refuses to serve it
(it would be a second primary). Keep it until you are sure nothing is needed from it, then:

```bash
deploy/ha.sh init --rebuild --yes     # deletes it and copies the new primary into it
```

To go back to the first volume, rebuild and `promote` once more.

`.env` now holds `PG_PRIMARY_VOLUME=pg_replica_data` and `PG_REPLICA_VOLUME=pg_data`. **Do not remove those lines**:
without them the application would start on the old data. Keep them also if you stop using the overlay.

## If `promote` is interrupted

After `ha: promoted`, run `dcp up -d`. Before that line, ask the replica:

```bash
dcp exec postgres-replica psql -U mhc -d mhc -Atc 'SELECT pg_is_in_recovery()'
```

| Answer | State | Do |
|---|---|---|
| `t` | not promoted | `dcp up -d postgres mcp api`, check `ha.sh status`, run again |
| `f` and `.env` not swapped | promoted, not switched | swap the two volume lines in `.env` yourself (`PG_PRIMARY_VOLUME=` the replica's), then `dcp up -d` |

## What was tested, and what was not

Run on a developer machine (Docker Desktop, a separate Compose project with the production, secrets and HA files, mock
model): `init`; rows written through the application visible on the replica, which refused a write; `status` with the
replica streaming, lagging (replay paused) and stopped; `promote` refused for a lagging and for a stopped replica; a
planned switch; the application signing in, searching and making an approved write on the promoted database; the old
volume refused as a second primary; the rebuild; a killed primary and a forced switch; `restore.sh` on the primary
reaching the replica.

Not tested: a real server (Linux, `restart: always` across a reboot), a large database, a second host, TLS, or any
load during the switch.

## Beyond one host

Surviving the loss of the server needs a database somewhere else, which this repository neither runs nor tests. Use a
managed Postgres 17 with the extensions `vector`, `unaccent` and `pgcrypto`, automatic failover to another zone and
point-in-time recovery, in preference to running a failover manager yourself; check the extension list first. Point
both `DATABASE_URL` and `DATABASE_URL_SYNC` at it with TLS (`?ssl=verify-full` and `?sslmode=verify-full`) through an
overlay that removes the bundled `postgres` service. A second `api` instance needs more than a second database: one
process is assumed (`recover_orphans` fails every `running` run at start-up; rate limits, the live event signal, Teams
redelivery memory and used browser grants are in memory; `DATA_DIR` is a local volume).

| To decide (owner) | Value |
|---|---|
| Recovery point objective | |
| Recovery time objective | |
| Provider and region, or a second host | |
| Who tests failover and restore, how often | |
