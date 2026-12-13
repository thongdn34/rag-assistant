# Highly available Postgres

Status: DRAFT, not implemented. Nothing in this repository runs a second database, and nothing here was tested
against a failover. The production file runs one Postgres container on one host.

## Recommendation

Use a managed Postgres 17 that offers the extensions `vector`, `unaccent` and `pgcrypto`, automatic failover to a
standby in another zone and point-in-time recovery, in preference to running Patroni or a similar manager yourself.
Check the extension list of the offer first: without `vector` the application cannot start.

A primary and a standby as two containers on one host would not be high availability (the host is still single), so
none is provided.

## Connecting (untested)

Both URLs must point at the managed endpoint, with TLS:

```bash
DATABASE_URL=postgresql+asyncpg://<user>@<host>:5432/mhc?ssl=verify-full
DATABASE_URL_SYNC=postgresql://<user>@<host>:5432/mhc?sslmode=verify-full
# DATABASE_PASSWORD_FILE=/run/secrets/postgres_password
```

The compose files set both URLs to the bundled `postgres` service, so this needs an overlay that replaces them and
removes that service. A libpq URL may list several hosts (`host1,host2` with `target_session_attrs=read-write`);
the asyncpg URL form for the same differs. Neither has been tried.

What the application already does when the database goes away: SQLAlchemy checks a connection before using it
(`pool_pre_ping`), and so does the LangGraph checkpointer pool. Requests and agent runs in flight at the moment of a
failover fail; a run left `running` is closed at the next api start, and one waiting for approval stays resumable.

## To decide (owner)

| | Value |
|---|---|
| Recovery point objective (data that may be lost) | |
| Recovery time objective (time to be back) | |
| Provider and region | |
| Who tests failover and point-in-time restore, how often | |

## A highly available database does not make the application highly available

One `api` process is assumed. Before running two:

- `recover_orphans` at start-up fails every `running` run, also another replica's.
- Rate limits, the live event signal of the run stream, Teams redelivery memory and the browser service's used
  grants are kept in memory, per process.
- `DATA_DIR` (uploads, page images, screenshots, trace reports) is a local volume.
- The nightly job and the backup assume one host.

Also: `docker-compose.prod.yml` still falls back to the password `mhc` when `POSTGRES_PASSWORD` is unset and the
secrets overlay is not used. The database publishes no port there, but set one.
