"""Embeddings protocol shared by every provider."""

from typing import Literal, Protocol

EmbeddingKind = Literal["query", "passage"]


class EmbeddingsError(RuntimeError):
    """The provider could not produce embeddings (service down, bad response, wrong dimension)."""


class Embeddings(Protocol):
    dim: int

    async def embed(self, texts: list[str], kind: EmbeddingKind) -> list[list[float]]:
        """One L2-normalized vector of length `dim` per input text, in order."""
        ...
