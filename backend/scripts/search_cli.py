"""Run a hybrid search as a demo user and print the hits (manual relevance checks).

Run in the api container: `python -m scripts.search_cli --user an.nguyen --query "độ sụt bê tông"`.
Uses the configured embeddings provider (`bge` in compose).
"""

import argparse
import asyncio

from sqlalchemy import select

from app.api.deps import load_user_context
from app.core.db import dispose_engine, get_sessionmaker
from app.models import User
from app.search import hybrid_search


async def _run(username: str, query: str, k: int, project_code: str | None, doc_type: str | None) -> int:
    try:
        async with get_sessionmaker()() as session:
            user_id = (
                await session.execute(select(User.id).where(User.username == username))
            ).scalar_one_or_none()
            ctx = await load_user_context(session, user_id) if user_id else None
            if ctx is None:
                print(f"unknown user: {username}")
                return 1
            hits = await hybrid_search(session, ctx, query, project_code=project_code, doc_type=doc_type, k=k)
            await session.rollback()
    finally:
        await dispose_engine()
    print(f"user={username} role={ctx.role} query={query!r} hits={len(hits)}")
    for rank, hit in enumerate(hits, start=1):
        print(
            f"{rank}. {hit.title} | page {hit.page_no} | score {hit.score:.4f} "
            f"(vector #{hit.vector_rank}, text #{hit.text_rank})"
        )
        print(f"   {hit.snippet}")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--user", required=True, help="demo username, e.g. an.nguyen")
    parser.add_argument("--query", required=True)
    parser.add_argument("-k", type=int, default=3)
    parser.add_argument("--project", default=None)
    parser.add_argument("--doc-type", default=None)
    args = parser.parse_args()
    raise SystemExit(asyncio.run(_run(args.user, args.query, args.k, args.project, args.doc_type)))


if __name__ == "__main__":
    main()
