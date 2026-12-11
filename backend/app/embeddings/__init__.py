"""Text embeddings: `bge` (embedder service, bge-m3) and `hash` (deterministic, offline for tests)."""

from app.embeddings.base import EmbeddingKind, Embeddings, EmbeddingsError
from app.embeddings.bge import BgeEmbeddings
from app.embeddings.factory import get_embeddings
from app.embeddings.hashing import HashEmbeddings

__all__ = [
    "BgeEmbeddings",
    "EmbeddingKind",
    "Embeddings",
    "EmbeddingsError",
    "HashEmbeddings",
    "get_embeddings",
]
