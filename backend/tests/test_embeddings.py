import json
import math

import httpx
import pytest

from app.embeddings import BgeEmbeddings, EmbeddingsError, HashEmbeddings, get_embeddings
from app.embeddings import bge as bge_module


def _cos(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


async def test_hash_embeddings_similarity() -> None:
    emb = HashEmbeddings(dim=1024)
    query, related, unrelated, unaccented = await emb.embed(
        [
            "tiêu chí nghiệm thu bê tông móng",
            "Bảng 5 – Tiêu chí nghiệm thu bê tông móng dự án MHC-A: cường độ nén tuổi 28 ngày",
            "Người lao động được nghỉ phép năm 12 ngày làm việc",
            "tieu chi nghiem thu be tong mong",
        ],
        "passage",
    )
    assert all(len(v) == 1024 for v in (query, related, unrelated))
    assert math.isclose(math.sqrt(sum(v * v for v in query)), 1.0, rel_tol=1e-9)
    assert _cos(query, related) > _cos(query, unrelated) + 0.2
    assert _cos(query, unaccented) > _cos(query, unrelated) + 0.2


async def test_hash_embeddings_deterministic_and_empty() -> None:
    emb = HashEmbeddings(dim=64)
    a = await emb.embed(["cốt thép", ""], "query")
    b = await HashEmbeddings(dim=64).embed(["cốt thép", ""], "passage")
    assert a == b
    assert a[1][0] == 1.0 and sum(abs(v) for v in a[1]) == 1.0


def test_factory(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EMBEDDINGS_PROVIDER", "hash")
    assert isinstance(get_embeddings(), HashEmbeddings)
    from app.core.settings import get_settings

    get_settings.cache_clear()
    monkeypatch.setenv("EMBEDDINGS_PROVIDER", "bge")
    monkeypatch.setenv("EMBEDDER_URL", "http://embedder.test:8200/")
    emb = get_embeddings()
    assert isinstance(emb, BgeEmbeddings) and emb.base_url == "http://embedder.test:8200"


@pytest.fixture
def no_sleep(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    slept: list[float] = []

    async def _sleep(seconds: float) -> None:
        slept.append(seconds)

    monkeypatch.setattr(bge_module.asyncio, "sleep", _sleep)
    return slept


def _ok(texts: list[str], dim: int = 4) -> httpx.Response:
    return httpx.Response(200, json={"vectors": [[float(len(t))] * dim for t in texts], "dim": dim})


async def test_bge_batches_and_retries(no_sleep: list[float]) -> None:
    calls: list[list[str]] = []
    failures = iter([True, False, False])

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert request.url.path == "/embed" and body["kind"] == "passage"
        if next(failures, False):
            return httpx.Response(503, json={"detail": "loading"})
        calls.append(body["texts"])
        return _ok(body["texts"])

    emb = BgeEmbeddings("http://e", dim=4, batch_size=2, transport=httpx.MockTransport(handler))
    vectors = await emb.embed(["a", "bb", "ccc"], "passage")
    assert calls == [["a", "bb"], ["ccc"]]
    assert [v[0] for v in vectors] == [1.0, 2.0, 3.0]
    assert no_sleep == [1.0]


async def test_bge_gives_up_after_two_retries(no_sleep: list[float]) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    emb = BgeEmbeddings("http://e", dim=4, transport=httpx.MockTransport(handler))
    with pytest.raises(EmbeddingsError, match="unavailable"):
        await emb.embed(["a"], "query")
    assert no_sleep == [1.0, 2.0]


async def test_bge_client_errors_and_bad_dims_are_not_retried(no_sleep: list[float]) -> None:
    emb = BgeEmbeddings(
        "http://e", dim=4, transport=httpx.MockTransport(lambda r: httpx.Response(413, json={}))
    )
    with pytest.raises(EmbeddingsError, match="rejected"):
        await emb.embed(["a"], "query")
    wrong_dim = BgeEmbeddings("http://e", dim=8, transport=httpx.MockTransport(lambda r: _ok(["a"], 4)))
    with pytest.raises(EmbeddingsError, match="expected 1x8"):
        await wrong_dim.embed(["a"], "query")
    assert no_sleep == []
    assert await emb.embed([], "query") == []
