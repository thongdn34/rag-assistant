"""Hybrid search (pgvector cosine + full text, RRF k=60) with the ACL filter in SQL."""

from app.search.fusion import RRF_K, Fused, make_snippet, query_terms, rrf_fuse
from app.search.hybrid import SearchHit, access_params, hybrid_search

__all__ = [
    "RRF_K",
    "Fused",
    "SearchHit",
    "access_params",
    "hybrid_search",
    "make_snippet",
    "query_terms",
    "rrf_fuse",
]
