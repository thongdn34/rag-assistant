"""Deterministic offline embeddings (feature hashing) so tests exercise real similarity without a model.

Features: lowercase NFC word unigrams + bigrams, plus the same from a diacritic-free copy (so `be tong`
matches `bê tông`). Each feature is hashed with blake2b into one of `dim` buckets with a sign bit
(signed hashing keeps the expected dot product of unrelated texts at zero); the vector is L2-normalized.
Texts sharing words therefore have a genuinely higher cosine similarity than unrelated texts.
"""

import hashlib
import math

from app.core.text import fold_diacritics, nfc, words
from app.embeddings.base import EmbeddingKind


def _features(text: str) -> list[str]:
    exact = words(text)
    folded = words(fold_diacritics(nfc(text)))
    feats: list[str] = []
    for prefix, tokens in (("w", exact), ("f", folded)):
        feats.extend(f"{prefix}1:{tok}" for tok in tokens)
        feats.extend(f"{prefix}2:{a} {b}" for a, b in zip(tokens, tokens[1:], strict=False))
    return feats


def _bucket(feature: str, dim: int) -> tuple[int, float]:
    digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
    value = int.from_bytes(digest, "big")
    return value % dim, (1.0 if (value >> 63) & 1 else -1.0)


def hash_embed(text: str, dim: int) -> list[float]:
    vec = [0.0] * dim
    for feature in _features(text):
        index, sign = _bucket(feature, dim)
        # Bigrams weigh a bit less than unigrams; folded features less than exact ones.
        weight = (1.0 if feature[1] == "1" else 0.5) * (1.0 if feature[0] == "w" else 0.7)
        vec[index] += sign * weight
    norm = math.sqrt(sum(v * v for v in vec))
    if norm == 0.0:
        # Empty text: a fixed unit vector (a zero vector would make cosine distance NaN in pgvector).
        vec[0] = 1.0
        return vec
    return [v / norm for v in vec]


class HashEmbeddings:
    """`Embeddings` implementation; `kind` is ignored (queries and passages share one space)."""

    def __init__(self, dim: int = 1024) -> None:
        self.dim = dim

    async def embed(self, texts: list[str], kind: EmbeddingKind) -> list[list[float]]:
        del kind
        return [hash_embed(text, self.dim) for text in texts]
