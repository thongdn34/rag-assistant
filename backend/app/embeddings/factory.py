"""`get_embeddings()`: provider chosen by `EMBEDDINGS_PROVIDER` (`bge` | `hash`)."""

from app.core.settings import get_settings
from app.embeddings.base import Embeddings
from app.embeddings.bge import BgeEmbeddings
from app.embeddings.hashing import HashEmbeddings


def get_embeddings() -> Embeddings:
    settings = get_settings()
    if settings.embeddings_provider == "hash":
        return HashEmbeddings(dim=settings.embedding_dim)
    return BgeEmbeddings(settings.embedder_url, dim=settings.embedding_dim)
