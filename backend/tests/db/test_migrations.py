import psycopg

from tests.db.conftest import _libpq_url, run_alembic


def _schema_state(url: str) -> tuple[set[str], set[str], bool]:
    with psycopg.connect(_libpq_url(url)) as conn:
        tables = {
            row[0]
            for row in conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'").fetchall()
        }
        extensions = {row[0] for row in conn.execute("SELECT extname FROM pg_extension").fetchall()}
        has_fn = conn.execute(
            "SELECT count(*) FROM pg_proc WHERE proname = 'immutable_unaccent'"
        ).fetchone() == (1,)
    return tables, extensions, has_fn


def test_migration_up_down_up(database_url: str) -> None:
    tables, extensions, has_fn = _schema_state(database_url)
    assert {"users", "chunks", "audit_log", "skills", "runs"} <= tables
    assert {"vector", "unaccent", "pgcrypto"} <= extensions
    assert has_fn

    run_alembic(database_url, "downgrade", "base")
    tables, extensions, has_fn = _schema_state(database_url)
    assert tables == {"alembic_version"}
    assert not {"vector", "unaccent", "pgcrypto"} & extensions
    assert not has_fn

    run_alembic(database_url, "upgrade", "head")
    tables, _, has_fn = _schema_state(database_url)
    assert len(tables) == 24  # 23 model tables + alembic_version
    assert has_fn
    # Models and migration agree (autogenerate finds nothing to do).
    run_alembic(database_url, "check")


def test_chunk_tsv_is_generated_and_unaccented(database_url: str) -> None:
    with psycopg.connect(_libpq_url(database_url)) as conn:
        doc_id = conn.execute(
            "INSERT INTO documents (title, filename, mime, doc_type, acl_group) "
            "VALUES ('t', 'f.pdf', 'application/pdf', 'spec', 'all-staff') RETURNING id"
        ).fetchone()
        assert doc_id is not None
        conn.execute(
            "INSERT INTO chunks (document_id, page_no, ord, text, embedding) "
            "VALUES (%s, 1, 0, 'Bê tông móng đạt cường độ', array_fill(0.1::real, ARRAY[1024])::vector)",
            (doc_id[0],),
        )
        hits = conn.execute(
            "SELECT count(*) FROM chunks WHERE tsv @@ plainto_tsquery('simple', immutable_unaccent(%s))",
            ("be tong mong dat",),
        ).fetchone()
        assert hits == (1,)
        conn.rollback()
