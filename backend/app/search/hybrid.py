"""Hybrid document search: pgvector cosine top-N + full-text top-N, fused with RRF (k=60).

All SQL lives here. Both legs and the final fetch apply the same access filter **in SQL**, mirroring
`app.policy.can_read_document` via `readable_acl_groups` / `readable_project_codes`:

    documents.status = 'ready'
    AND documents.acl_group = ANY(readable_acl_groups(ctx))
    AND (documents.project_code IS NULL OR <all projects> OR documents.project_code = ANY(<codes>))

Full text uses `websearch_to_tsquery('simple', immutable_unaccent(q))` against `chunks.tsv`, rewritten from
AND to OR semantics (top-level `&` → `|`) unless the query uses negation: Vietnamese words are single
syllables, so requiring every syllable of a natural-language question rarely matches anything, while
`ts_rank_cd` still ranks chunks covering more terms first. Quoted phrases keep their `<->` operators.
"""

import uuid
from collections.abc import Sequence
from typing import Any

from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.text import nfc
from app.embeddings import Embeddings, get_embeddings
from app.policy import UserContext, readable_acl_groups, readable_project_codes
from app.search.fusion import RRF_K, make_snippet, rrf_fuse

LEG_LIMIT = 20
HNSW_EF_SEARCH = 100
"""HNSW candidate list size (default 40); with iterative scans, filtered queries still fill the leg."""
MAX_QUERY_CHARS = 1000


class SearchHit(BaseModel):
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    title: str
    page_no: int
    text: str
    snippet: str
    score: float
    """RRF score."""
    vector_rank: int | None
    text_rank: int | None


_ACCESS_FILTER = """
    d.status = 'ready'
    AND d.acl_group = ANY(CAST(:acl_groups AS text[]))
    AND (d.project_code IS NULL
         OR CAST(:all_projects AS boolean)
         OR d.project_code = ANY(CAST(:project_codes AS text[])))
    AND (CAST(:project_code AS text) IS NULL OR d.project_code = CAST(:project_code AS text))
    AND (CAST(:doc_type AS text) IS NULL OR d.doc_type = CAST(:doc_type AS text))
"""

_VECTOR_SQL = text(
    f"""
    SELECT c.id
    FROM chunks c JOIN documents d ON d.id = c.document_id
    WHERE {_ACCESS_FILTER}
    ORDER BY c.embedding <=> CAST(:qvec AS vector)
    LIMIT :leg_limit
    """
)

_TEXT_SQL = text(
    f"""
    WITH parsed AS (
        SELECT websearch_to_tsquery('simple', immutable_unaccent(:q)) AS q_and
    ), query AS (
        SELECT CASE
                   WHEN numnode(q_and) = 0 OR strpos(q_and::text, '!') > 0 THEN q_and
                   ELSE replace(q_and::text, ' & ', ' | ')::tsquery
               END AS tq
        FROM parsed
    )
    SELECT c.id
    FROM chunks c JOIN documents d ON d.id = c.document_id, query
    WHERE c.tsv @@ query.tq AND {_ACCESS_FILTER}
    ORDER BY ts_rank_cd(c.tsv, query.tq) DESC, c.id
    LIMIT :leg_limit
    """
)

_FETCH_SQL = text(
    f"""
    SELECT c.id, c.document_id, d.title, c.page_no, c.text
    FROM chunks c JOIN documents d ON d.id = c.document_id
    WHERE c.id = ANY(CAST(:ids AS uuid[])) AND {_ACCESS_FILTER}
    """
)


def access_params(
    ctx: UserContext, *, project_code: str | None = None, doc_type: str | None = None
) -> dict[str, Any]:
    """Bind parameters for `_ACCESS_FILTER` (shared with other document queries)."""
    codes = readable_project_codes(ctx)
    return {
        "acl_groups": list(readable_acl_groups(ctx)),
        "all_projects": codes is None,
        "project_codes": list(codes or ()),
        "project_code": project_code,
        "doc_type": doc_type,
    }


def _vector_literal(vector: Sequence[float]) -> str:
    return "[" + ",".join(f"{v:.7g}" for v in vector) + "]"


async def _configure_hnsw(session: AsyncSession) -> None:
    # Transaction-scoped (SET LOCAL): the session's open transaction ends at the caller's commit/rollback.
    await session.execute(text(f"SET LOCAL hnsw.ef_search = {HNSW_EF_SEARCH}"))
    await session.execute(text("SET LOCAL hnsw.iterative_scan = strict_order"))


async def hybrid_search(
    session: AsyncSession,
    ctx: UserContext,
    query: str,
    *,
    project_code: str | None = None,
    doc_type: str | None = None,
    k: int = 8,
    embeddings: Embeddings | None = None,
) -> list[SearchHit]:
    """Top-`k` chunks `ctx` may read for `query`, fused from vector and full-text rankings."""
    query = " ".join(nfc(query).split())[:MAX_QUERY_CHARS]
    if not query or k <= 0:
        return []
    params = access_params(ctx, project_code=project_code, doc_type=doc_type)
    if not params["acl_groups"]:
        return []
    embedder = embeddings or get_embeddings()
    [query_vector] = await embedder.embed([query], "query")

    await _configure_hnsw(session)
    vector_ids: list[uuid.UUID] = list(
        (
            await session.execute(
                _VECTOR_SQL, {**params, "qvec": _vector_literal(query_vector), "leg_limit": LEG_LIMIT}
            )
        ).scalars()
    )
    text_ids: list[uuid.UUID] = list(
        (await session.execute(_TEXT_SQL, {**params, "q": query, "leg_limit": LEG_LIMIT})).scalars()
    )
    fused = rrf_fuse([vector_ids, text_ids], k=RRF_K)[:k]
    if not fused:
        return []

    rows = (await session.execute(_FETCH_SQL, {**params, "ids": [f.key for f in fused]})).mappings().all()
    by_id = {row["id"]: row for row in rows}
    hits: list[SearchHit] = []
    for item in fused:
        row = by_id.get(item.key)
        if row is None:  # removed or re-permissioned between the queries
            continue
        hits.append(
            SearchHit(
                chunk_id=row["id"],
                document_id=row["document_id"],
                title=row["title"],
                page_no=row["page_no"],
                text=row["text"],
                snippet=make_snippet(row["text"], query),
                score=round(item.score, 6),
                vector_rank=item.ranks[0],
                text_rank=item.ranks[1],
            )
        )
    return hits
