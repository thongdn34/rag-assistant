-- Give the application a database role that is not a superuser (run by deploy/db-role.sh and deploy/restore.sh).
-- Run as the superuser in the application's database, after `SET mhc.app_role = '<name>'`. It can be run again.
--
-- The superuser can run programs on the database host (`COPY … FROM PROGRAM`), so code in api or mcp, or injected
-- SQL, must not be one. The role takes over the superuser's password, so no stored secret changes, and the superuser
-- is left without one: it connects over the container's local socket only, which is what every script here does.

-- `vector` is not a trusted extension: a migration run by the new role finds these already there.
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS unaccent;
CREATE EXTENSION IF NOT EXISTS pgcrypto;

DO $$
DECLARE
    app text := current_setting('mhc.app_role');
    verifier text := (SELECT rolpassword FROM pg_authid WHERE rolname = current_user);
    item record;
BEGIN
    IF app = current_user THEN
        RAISE EXCEPTION 'the application role must not be the superuser %', current_user;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = app) THEN
        IF verifier IS NULL THEN
            RAISE EXCEPTION 'role % does not exist and % has no password to hand over', app, current_user;
        END IF;
        EXECUTE format('CREATE ROLE %I', app);
    END IF;
    EXECUTE format('ALTER ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS', app);
    IF verifier IS NOT NULL THEN
        -- The stored SCRAM verifier, which Postgres takes as it is.
        EXECUTE format('ALTER ROLE %I PASSWORD %L', app, verifier);
    END IF;

    -- Owner of the database (which carries CREATE in `public`) and of what the application made in it.
    EXECUTE format('ALTER DATABASE %I OWNER TO %I', current_database(), app);
    IF EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = 'langgraph') THEN
        EXECUTE format('ALTER SCHEMA langgraph OWNER TO %I', app);
    END IF;
    FOR item IN
        SELECT c.oid::regclass AS name
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname IN ('public', 'langgraph') AND c.relkind IN ('r', 'p', 'v', 'm', 'S')
          -- Not an extension's, and not a sequence that belongs to a column (it follows its table).
          AND NOT EXISTS (
              SELECT 1 FROM pg_depend d
              WHERE d.classid = 'pg_class'::regclass AND d.objid = c.oid
                AND (d.deptype = 'e' OR (c.relkind = 'S' AND d.deptype IN ('a', 'i'))))
    LOOP
        EXECUTE format('ALTER TABLE %s OWNER TO %I', item.name, app);
    END LOOP;
    FOR item IN
        SELECT p.oid::regprocedure AS name
        FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE n.nspname IN ('public', 'langgraph')
          AND NOT EXISTS (
              SELECT 1 FROM pg_depend d
              WHERE d.classid = 'pg_proc'::regclass AND d.objid = p.oid AND d.deptype = 'e')
    LOOP
        EXECUTE format('ALTER ROUTINE %s OWNER TO %I', item.name, app);
    END LOOP;

    IF verifier IS NOT NULL THEN
        ALTER ROLE CURRENT_USER PASSWORD NULL;
    END IF;
END
$$;
